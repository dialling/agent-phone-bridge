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
import CoreMediaIO
import CoreImage
import ImageIO
import UniformTypeIdentifiers
import Vision

func runOCR(imagePath: String) -> Int32 {
    let url = URL(fileURLWithPath: imagePath)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        let err = ["ok": false, "error": "Failed to load image: \(imagePath)"] as [String: Any]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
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
        let err = ["ok": false, "error": "Vision OCR error: \(error.localizedDescription)"] as [String: Any]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
        return 1
    }

    let out: [String: Any] = [
        "ok": true,
        "line_count": lines.count,
        "lines": lines,
        "text": lines.joined(separator: "\n")
    ]
    if let d = try? JSONSerialization.data(withJSONObject: out, options: []) {
        print(String(data: d, encoding: .utf8) ?? "{}")
    }
    return 0
}

final class SingleFrameGrabber: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let semaphore = DispatchSemaphore(value: 0)
    var capturedImage: CGImage?
    private let ciCtx = CIContext()
    private var frameCount = 0

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        if capturedImage != nil { return }
        frameCount += 1
        // Skip first 2 warm-up frames if black/initializing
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

    // Official CoreMediaIO USB iOS screen devices expose mediaType `.muxed`
    let muxed = AVCaptureDevice.devices(for: .muxed)
    guard let device = muxed.first else {
        let err: [String: Any] = [
            "ok": false,
            "error": "未检测到通过 USB Type-C 投屏就绪的 iPhone（请确认数据线已插紧、iPhone 已解锁并点击信任此电脑）。"
        ]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
        return 2
    }

    let session = AVCaptureSession()
    session.sessionPreset = .high
    do {
        let input = try AVCaptureDeviceInput(device: device)
        if session.canAddInput(input) { session.addInput(input) }
    } catch {
        let err: [String: Any] = ["ok": false, "error": "无法打开 iPhone USB 屏幕流: \(error.localizedDescription)"]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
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
        let err: [String: Any] = ["ok": false, "error": "等待 iPhone 屏幕画面超时（请确认手机未锁屏）"]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
        return 4
    }

    let outURL = URL(fileURLWithPath: outPath)
    guard let dest = CGImageDestinationCreateWithURL(outURL as CFURL, UTType.png.identifier as CFString, 1, nil) else {
        let err: [String: Any] = ["ok": false, "error": "无法创建输出 PNG 文件"]
        if let d = try? JSONSerialization.data(withJSONObject: err) {
            print(String(data: d, encoding: .utf8) ?? "{}")
        }
        return 5
    }
    CGImageDestinationAddImage(dest, cgImg, nil)
    CGImageDestinationFinalize(dest)

    let info: [String: Any] = [
        "ok": true,
        "device_name": device.localizedName,
        "model_id": device.modelID,
        "width": cgImg.width,
        "height": cgImg.height,
        "path": outPath
    ]
    if let d = try? JSONSerialization.data(withJSONObject: info) {
        print(String(data: d, encoding: .utf8) ?? "{}")
    }
    return 0
}

let args = CommandLine.arguments
if args.count >= 3 && args[1] == "ocr" {
    exit(runOCR(imagePath: args[2]))
} else if args.count >= 3 && args[1] == "capture" {
    exit(runCaptureUSBiOS(outPath: args[2]))
} else {
    print("{\"ok\":false,\"error\":\"Usage: ag-ios-vision <ocr|capture> <path>\"}")
    exit(1)
}
'''


def _helper_binary_path() -> Path:
    cache_dir = Path.home() / ".cache" / "antigravity-phone-bridge"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sig = hashlib.sha256(_SWIFT_HELPER_SOURCE.encode("utf-8")).hexdigest()[:10]
    return cache_dir / f"ag-ios-vision-{sig}"


def ensure_vision_helper() -> Optional[Path]:
    """Compile and cache the tiny macOS CoreMediaIO + Apple Vision CLI helper once."""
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
                "CoreMediaIO",
                "-framework",
                "CoreImage",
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
