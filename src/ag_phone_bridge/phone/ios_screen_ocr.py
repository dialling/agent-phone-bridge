from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

_SWIFT_HELPER_SOURCE = r'''
import Foundation
import AVFoundation
import CoreMedia
import CoreMediaIO
import CoreImage
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers
import Vision

func printJSON(_ obj: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let s = String(data: d, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

func runOCR(imagePath: String) -> Int32 {
    let url = URL(fileURLWithPath: imagePath)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        printJSON(["ok": false, "error": "Failed to load image: \(imagePath)"])
        return 1
    }

    var lines: [String] = []
    let request = VNRecognizeTextRequest { req, _ in
        guard let obs = req.results as? [VNRecognizedTextObservation] else { return }
        for item in obs {
            if let top = item.topCandidates(1).first {
                let txt = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                if !txt.isEmpty { lines.append(txt) }
            }
        }
    }
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
    request.usesLanguageCorrection = true

    let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
    do {
        try handler.perform([request])
    } catch {
        printJSON(["ok": false, "error": "Vision OCR error: \(error.localizedDescription)"])
        return 1
    }

    printJSON([
        "ok": true,
        "line_count": lines.count,
        "lines": lines,
        "text": lines.joined(separator: "\n")
    ])
    return 0
}

func enableCoreMediaIOScreenDevices() {
    var prop = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain)
    )
    var allow: UInt32 = 1
    CMIOObjectSetPropertyData(
        CMIOObjectID(kCMIOObjectSystemObject),
        &prop,
        0,
        nil,
        UInt32(MemoryLayout<UInt32>.size),
        &allow
    )
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 1.4))
}

func writeJPEG(cgImage: CGImage, to url: URL, quality: CGFloat = 0.76) -> Bool {
    let tmpURL = url.appendingPathExtension("tmp.\(UUID().uuidString.prefix(6))")
    guard let dest = CGImageDestinationCreateWithURL(tmpURL as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else {
        return false
    }
    let opts: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: quality]
    CGImageDestinationAddImage(dest, cgImage, opts as CFDictionary)
    guard CGImageDestinationFinalize(dest) else {
        try? FileManager.default.removeItem(at: tmpURL)
        return false
    }
    do {
        if FileManager.default.fileExists(atPath: url.path) {
            _ = try FileManager.default.replaceItemAt(url, withItemAt: tmpURL)
        } else {
            try FileManager.default.moveItem(at: tmpURL, to: url)
        }
        return true
    } catch {
        try? FileManager.default.removeItem(at: tmpURL)
        return false
    }
}

func computeLumaGrid(_ cgImg: CGImage) -> [UInt8] {
    let w = 16
    let h = 16
    var pixels = [UInt8](repeating: 0, count: w * h)
    let cs = CGColorSpaceCreateDeviceGray()
    if let ctx = CGContext(
        data: &pixels,
        width: w,
        height: h,
        bitsPerComponent: 8,
        bytesPerRow: w,
        space: cs,
        bitmapInfo: CGImageAlphaInfo.none.rawValue
    ) {
        ctx.interpolationQuality = .low
        ctx.draw(cgImg, in: CGRect(x: 0, y: 0, width: w, height: h))
    }
    return pixels
}

func gridDelta(_ a: [UInt8], _ b: [UInt8]) -> Double {
    guard a.count == b.count && !a.isEmpty else { return 1.0 }
    var diffSum: Int = 0
    for i in 0..<a.count {
        diffSum += abs(Int(a[i]) - Int(b[i]))
    }
    return Double(diffSum) / Double(a.count * 255)
}

final class SingleFrameGrabber: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let semaphore = DispatchSemaphore(value: 0)
    var capturedImage: CGImage?
    private let ciCtx = CIContext()
    private var frameCount = 0

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        if capturedImage != nil { return }
        frameCount += 1
        guard let pix = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let ci = CIImage(cvPixelBuffer: pix)
        if let cg = ciCtx.createCGImage(ci, from: ci.extent) {
            if frameCount >= 2 {
                capturedImage = cg
                semaphore.signal()
            }
        }
    }
}

func runCaptureUSBiOS(outPath: String) -> Int32 {
    enableCoreMediaIOScreenDevices()
    let muxed = AVCaptureDevice.devices(for: .muxed)
    guard let device = muxed.first else {
        printJSON([
            "ok": false,
            "error": "未检测到通过 USB Type-C 投屏就绪的 iPhone（请确认数据线已插紧、iPhone 已解锁并点击信任此电脑）。"
        ])
        return 2
    }

    let session = AVCaptureSession()
    session.sessionPreset = .high
    do {
        let input = try AVCaptureDeviceInput(device: device)
        if session.canAddInput(input) { session.addInput(input) }
    } catch {
        printJSON(["ok": false, "error": "无法打开 iPhone USB 屏幕流: \(error.localizedDescription)"])
        return 3
    }

    let output = AVCaptureVideoDataOutput()
    output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
    let grabber = SingleFrameGrabber()
    let queue = DispatchQueue(label: "ag.phone.ios.screen")
    output.setSampleBufferDelegate(grabber, queue: queue)
    if session.canAddOutput(output) { session.addOutput(output) }

    session.startRunning()
    let waitResult = grabber.semaphore.wait(timeout: .now() + 5.0)
    session.stopRunning()

    guard waitResult == .success, let cgImg = grabber.capturedImage else {
        printJSON(["ok": false, "error": "等待 iPhone 屏幕画面超时（请确认手机未锁屏）"])
        return 4
    }

    let outURL = URL(fileURLWithPath: outPath)
    guard let dest = CGImageDestinationCreateWithURL(outURL as CFURL, UTType.png.identifier as CFString, 1, nil) else {
        printJSON(["ok": false, "error": "无法创建输出 PNG 文件"])
        return 5
    }
    CGImageDestinationAddImage(dest, cgImg, nil)
    CGImageDestinationFinalize(dest)

    printJSON([
        "ok": true,
        "device_name": device.localizedName,
        "model_id": device.modelID,
        "width": cgImg.width,
        "height": cgImg.height,
        "path": outPath
    ])
    return 0
}

var gStreamStopRequested = false

final class LiveVideoStreamer: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let outDir: URL
    let keyframesDir: URL
    let latestURL: URL
    let videoURL: URL
    let targetFPS: Double
    let maxWidth: Int
    let recordMP4: Bool
    let keyframeThreshold: Double

    private let ciCtx = CIContext()
    private var lastFrameWall: Double = 0
    private var lastGrid: [UInt8] = []
    private var lastKeyframeWall: Double = 0
    private var writer: AVAssetWriter?
    private var writerInput: AVAssetWriterInput?
    private var adaptor: AVAssetWriterInputPixelBufferAdaptor?
    private var writerStarted = false
    private var videoWidth = 0
    private var videoHeight = 0

    var emittedFrames = 0
    var keyframeCount = 0
    var firstFrameTime: Double = 0

    init(outDir: URL, fps: Double, maxWidth: Int, recordMP4: Bool, keyframeThreshold: Double = 0.038) {
        self.outDir = outDir
        self.keyframesDir = outDir.appendingPathComponent("keyframes", isDirectory: true)
        self.latestURL = outDir.appendingPathComponent("latest.jpg")
        self.videoURL = outDir.appendingPathComponent("live.mp4")
        self.targetFPS = max(1.0, min(30.0, fps))
        self.maxWidth = max(320, min(1440, maxWidth))
        self.recordMP4 = recordMP4
        self.keyframeThreshold = keyframeThreshold
        super.init()
        try? FileManager.default.createDirectory(at: keyframesDir, withIntermediateDirectories: true)
    }

    private func ensureWriter(width: Int, height: Int, startPTS: CMTime) {
        guard recordMP4, writer == nil else { return }
        // H.264 requires even dimensions
        let evenW = max(2, width & ~1)
        let evenH = max(2, height & ~1)
        self.videoWidth = evenW
        self.videoHeight = evenH
        try? FileManager.default.removeItem(at: videoURL)
        do {
            let w = try AVAssetWriter(outputURL: videoURL, fileType: .mp4)
            let settings: [String: Any] = [
                AVVideoCodecKey: AVVideoCodecType.h264,
                AVVideoWidthKey: evenW,
                AVVideoHeightKey: evenH,
                AVVideoCompressionPropertiesKey: [
                    AVVideoAverageBitRateKey: max(900_000, evenW * evenH * 3),
                    AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
                    AVVideoMaxKeyFrameIntervalKey: Int(max(10, targetFPS * 2)),
                ]
            ]
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
            input.expectsMediaDataInRealTime = true
            let attrs: [String: Any] = [
                kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
                kCVPixelBufferWidthKey as String: evenW,
                kCVPixelBufferHeightKey as String: evenH,
            ]
            let adp = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: attrs)
            if w.canAdd(input) {
                w.add(input)
                w.startWriting()
                w.startSession(atSourceTime: startPTS)
                self.writer = w
                self.writerInput = input
                self.adaptor = adp
                self.writerStarted = true
            }
        } catch {
            printJSON(["event": "warn", "message": "AVAssetWriter init failed: \(error.localizedDescription)"])
        }
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        if gStreamStopRequested { return }
        guard let pix = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

        let now = Date().timeIntervalSince1970
        let minInterval = 1.0 / targetFPS
        if lastFrameWall > 0 && (now - lastFrameWall) < minInterval {
            return
        }
        lastFrameWall = now

        let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
        let srcW = CVPixelBufferGetWidth(pix)
        let srcH = CVPixelBufferGetHeight(pix)
        guard srcW > 0 && srcH > 0 else { return }

        var ci = CIImage(cvPixelBuffer: pix)
        var outW = srcW
        var outH = srcH
        if srcW > maxWidth {
            let scale = CGFloat(maxWidth) / CGFloat(srcW)
            ci = ci.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            outW = Int(round(CGFloat(srcW) * scale))
            outH = Int(round(CGFloat(srcH) * scale))
        }
        outW = max(2, outW & ~1)
        outH = max(2, outH & ~1)

        // Append scaled frame into real H.264 MP4 stream
        if recordMP4 {
            ensureWriter(width: outW, height: outH, startPTS: pts)
            if let input = writerInput, let adp = adaptor, writerStarted, input.isReadyForMoreMediaData,
               let pool = adp.pixelBufferPool {
                var outBuf: CVPixelBuffer?
                if CVPixelBufferPoolCreatePixelBuffer(nil, pool, &outBuf) == kCVReturnSuccess, let dst = outBuf {
                    ciCtx.render(ci, to: dst)
                    adp.append(dst, withPresentationTime: pts)
                }
            }
        }

        guard let cgImg = ciCtx.createCGImage(ci, from: ci.extent) else { return }
        _ = writeJPEG(cgImage: cgImg, to: latestURL, quality: 0.72)

        emittedFrames += 1
        if firstFrameTime == 0 { firstFrameTime = now }

        let grid = computeLumaGrid(cgImg)
        let delta = lastGrid.isEmpty ? 1.0 : gridDelta(lastGrid, grid)
        let isKeyframe = lastGrid.isEmpty || (delta >= keyframeThreshold && (now - lastKeyframeWall) >= 0.65)
        var kfPath = ""
        if isKeyframe {
            keyframeCount += 1
            lastGrid = grid
            lastKeyframeWall = now
            let kfName = String(format: "kf_%04d.jpg", keyframeCount)
            let kfURL = keyframesDir.appendingPathComponent(kfName)
            if writeJPEG(cgImage: cgImg, to: kfURL, quality: 0.84) {
                kfPath = kfURL.path
            }
        }

        if isKeyframe || emittedFrames % max(1, Int(targetFPS)) == 0 {
            printJSON([
                "event": "frame",
                "seq": emittedFrames,
                "ts": now,
                "width": outW,
                "height": outH,
                "delta": round(delta * 1000.0) / 1000.0,
                "keyframe": isKeyframe,
                "kf_index": keyframeCount,
                "kf_path": kfPath
            ])
        }
    }

    func finishWriter() {
        guard let w = writer, let input = writerInput, writerStarted else { return }
        input.markAsFinished()
        let sem = DispatchSemaphore(value: 0)
        w.finishWriting {
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 5.0)
        writerStarted = false
    }
}

func runStreamUSBiOS(outDirPath: String, fps: Double, maxWidth: Int, durationSec: Double, recordMP4: Bool) -> Int32 {
    signal(SIGTERM) { _ in gStreamStopRequested = true }
    signal(SIGINT) { _ in gStreamStopRequested = true }

    enableCoreMediaIOScreenDevices()
    let muxed = AVCaptureDevice.devices(for: .muxed)
    guard let device = muxed.first else {
        printJSON([
            "event": "error",
            "ok": false,
            "error": "未检测到通过 USB Type-C 投屏就绪的 iPhone（请确认数据线已插紧、iPhone 已解锁并点击信任此电脑）。"
        ])
        return 2
    }

    let outDir = URL(fileURLWithPath: outDirPath, isDirectory: true)
    try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

    let session = AVCaptureSession()
    session.sessionPreset = .high
    do {
        let input = try AVCaptureDeviceInput(device: device)
        if session.canAddInput(input) { session.addInput(input) }
    } catch {
        printJSON(["event": "error", "ok": false, "error": "无法打开 iPhone USB 屏幕流: \(error.localizedDescription)"])
        return 3
    }

    let output = AVCaptureVideoDataOutput()
    output.alwaysDiscardsLateVideoFrames = true
    output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
    let streamer = LiveVideoStreamer(outDir: outDir, fps: fps, maxWidth: maxWidth, recordMP4: recordMP4)
    let queue = DispatchQueue(label: "ag.phone.ios.livestream")
    output.setSampleBufferDelegate(streamer, queue: queue)
    if session.canAddOutput(output) { session.addOutput(output) }

    printJSON([
        "event": "started",
        "ok": true,
        "device_name": device.localizedName,
        "model_id": device.modelID,
        "fps": fps,
        "max_width": maxWidth,
        "record_mp4": recordMP4,
        "video_path": recordMP4 ? streamer.videoURL.path : "",
        "latest_path": streamer.latestURL.path
    ])

    session.startRunning()
    let startedAt = Date().timeIntervalSince1970
    while !gStreamStopRequested {
        if durationSec > 0 && (Date().timeIntervalSince1970 - startedAt) >= durationSec {
            break
        }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.1))
    }
    session.stopRunning()
    // Drain queue before finalizing MP4
    queue.sync {
        streamer.finishWriter()
    }

    let elapsed = max(0.0, Date().timeIntervalSince1970 - startedAt)
    printJSON([
        "event": "stopped",
        "ok": true,
        "frames": streamer.emittedFrames,
        "keyframes": streamer.keyframeCount,
        "elapsed_seconds": round(elapsed * 100.0) / 100.0,
        "video_path": (recordMP4 && FileManager.default.fileExists(atPath: streamer.videoURL.path)) ? streamer.videoURL.path : ""
    ])
    return 0
}

let args = CommandLine.arguments
if args.count >= 3 && args[1] == "ocr" {
    exit(runOCR(imagePath: args[2]))
} else if args.count >= 3 && args[1] == "capture" {
    exit(runCaptureUSBiOS(outPath: args[2]))
} else if args.count >= 3 && args[1] == "stream" {
    let outDir = args[2]
    let fps = args.count >= 4 ? (Double(args[3]) ?? 10.0) : 10.0
    let maxW = args.count >= 5 ? (Int(args[4]) ?? 720) : 720
    let dur = args.count >= 6 ? (Double(args[5]) ?? 0.0) : 0.0
    let rec = args.count >= 7 ? (args[6] != "0" && args[6].lowercased() != "false") : true
    exit(runStreamUSBiOS(outDirPath: outDir, fps: fps, maxWidth: maxW, durationSec: dur, recordMP4: rec))
} else {
    printJSON(["ok": false, "error": "Usage: ag-ios-vision <ocr|capture|stream> <path> [fps] [max_width] [duration_sec] [record_mp4]"])
    exit(1)
}
'''


def _helper_binary_path() -> Path:
    cache_dir = Path.home() / ".cache" / "antigravity-phone-bridge"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sig = hashlib.sha256(_SWIFT_HELPER_SOURCE.encode("utf-8")).hexdigest()[:10]
    return cache_dir / f"ag-ios-vision-{sig}"


def ensure_vision_helper() -> Optional[Path]:
    """Compile and cache the tiny macOS CoreMediaIO + AVAssetWriter + Apple Vision CLI helper once."""
    bin_path = _helper_binary_path()
    if bin_path.exists() and os.access(bin_path, os.X_OK):
        return bin_path
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "ag_ios_vision.swift"
        src.write_text(_SWIFT_HELPER_SOURCE, encoding="utf-8")
        proc = subprocess.run(
            [
                swiftc,
                "-O",
                "-suppress-warnings",
                str(src),
                "-o",
                str(bin_path),
                "-framework",
                "AVFoundation",
                "-framework",
                "CoreMedia",
                "-framework",
                "CoreMediaIO",
                "-framework",
                "CoreImage",
                "-framework",
                "CoreGraphics",
                "-framework",
                "ImageIO",
                "-framework",
                "Vision",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if proc.returncode == 0 and bin_path.exists():
            try:
                os.chmod(bin_path, 0o755)
            except Exception:
                pass
            return bin_path
    return None


def ocr_image_sync(image_path: Path) -> Dict[str, Any]:
    """Run on-device Apple Vision Chinese/English OCR on any PNG/JPG/HEIC screenshot."""
    helper = ensure_vision_helper()
    if helper is None:
        return {"ok": False, "error": "macOS swiftc 不可用，跳过本地 OCR。", "text": "", "lines": []}
    proc = subprocess.run(
        [str(helper), "ocr", str(image_path.expanduser().resolve())],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
    )
    raw = proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        return json.loads(raw)
    except Exception:
        return {"ok": False, "error": raw or proc.stderr.decode("utf-8", errors="replace")[:200], "text": "", "lines": []}


def capture_ios_usb_screen_sync(out_png: Path) -> Dict[str, Any]:
    """Capture one live frame from a USB Type-C connected iPhone via Apple CoreMediaIO (QuickTime protocol)."""
    helper = ensure_vision_helper()
    if helper is None:
        return {"ok": False, "error": "macOS swiftc 不可用，无法启动 CoreMediaIO USB 投屏采集。"}
    out_png.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(helper), "capture", str(out_png.expanduser().resolve())],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    raw = proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        return json.loads(raw)
    except Exception:
        return {"ok": False, "error": raw or proc.stderr.decode("utf-8", errors="replace")[:200]}


async def ocr_image_async(image_path: Path) -> Dict[str, Any]:
    return await asyncio.to_thread(ocr_image_sync, image_path)


async def capture_ios_usb_screen_async(out_png: Path) -> Dict[str, Any]:
    return await asyncio.to_thread(capture_ios_usb_screen_sync, out_png)
