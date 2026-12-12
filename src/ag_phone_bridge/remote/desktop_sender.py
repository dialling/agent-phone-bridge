from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

_SWIFT_SOURCE = r'''
import Cocoa
import ApplicationServices
import Foundation

struct SendReq: Decodable {
    let conv_id: String
    let text: String
    let title: String?
    let send_mode: String?
    let action: String?
    let restore_focus: Bool?
}

struct SendResp: Encodable {
    let ok: Bool
    let error: String?
    let method: String?
    let conv_id: String?
    let was_already_open: Bool?
    let queued_with_send_now: Bool?
    let send_now_triggered: Bool?
    let elapsed_ms: Int
}

func emit(_ resp: SendResp) -> Never {
    let enc = JSONEncoder()
    if let data = try? enc.encode(resp), let s = String(data: data, encoding: .utf8) {
        print(s)
    } else {
        print("{\"ok\":false,\"error\":\"encode_failed\",\"elapsed_ms\":0}")
    }
    exit(resp.ok ? 0 : 1)
}

func getAttr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var val: AnyObject?
    return AXUIElementCopyAttributeValue(el, name as CFString, &val) == .success ? val : nil
}

func getStringAttr(_ el: AXUIElement, _ name: String) -> String {
    if let s = getAttr(el, name) as? String { return s }
    if let u = getAttr(el, name) as? URL { return u.absoluteString }
    return ""
}

func getPoint(_ el: AXUIElement) -> CGPoint? {
    guard let v = getAttr(el, kAXPositionAttribute), CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
    var pt = CGPoint.zero
    return AXValueGetValue(v as! AXValue, .cgPoint, &pt) ? pt : nil
}

func getSize(_ el: AXUIElement) -> CGSize? {
    guard let v = getAttr(el, kAXSizeAttribute), CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
    var sz = CGSize.zero
    return AXValueGetValue(v as! AXValue, .cgSize, &sz) ? sz : nil
}

func walkTree(_ root: AXUIElement, maxDepth: Int = 60, maxNodes: Int = 14000, _ visit: (AXUIElement, Int, String) -> Bool) {
    var count = 0
    var stopped = false
    func rec(_ el: AXUIElement, _ depth: Int) {
        if stopped || depth > maxDepth || count >= maxNodes { return }
        count += 1
        let role = getStringAttr(el, kAXRoleAttribute)
        if !visit(el, depth, role) {
            stopped = true
            return
        }
        if let children = getAttr(el, kAXChildrenAttribute) as? [AXUIElement] {
            for c in children {
                if stopped { return }
                rec(c, depth + 1)
            }
        }
    }
    rec(root, 0)
}

func getCurrentWebAreaURL(_ win: AXUIElement) -> String {
    var found = ""
    walkTree(win, maxDepth: 14, maxNodes: 400) { el, _, role in
        if role == "AXWebArea" {
            let u = getStringAttr(el, kAXURLAttribute)
            if u.hasPrefix("http") {
                found = u
                return false
            }
        }
        return true
    }
    return found
}

func findConversationLink(_ win: AXUIElement, convId: String) -> AXUIElement? {
    let needle = "/c/" + convId
    var match: AXUIElement? = nil
    walkTree(win, maxDepth: 36, maxNodes: 8000) { el, _, role in
        if role == "AXLink" {
            let u = getStringAttr(el, kAXURLAttribute)
            if u.contains(needle) {
                match = el
                return false
            }
        }
        return true
    }
    return match
}

func expandSidebarMoreButtons(_ win: AXUIElement) -> Int {
    var pressed = 0
    var btns: [AXUIElement] = []
    walkTree(win, maxDepth: 36, maxNodes: 6000) { el, _, role in
        if role == "AXButton" {
            let t = getStringAttr(el, kAXTitleAttribute)
            let d = getStringAttr(el, kAXDescriptionAttribute)
            let lbl = t.isEmpty ? d : t
            if (lbl.hasPrefix("Show ") && lbl.contains("More")) || lbl.contains("显示更多") {
                btns.append(el)
            }
        }
        return true
    }
    for b in btns.prefix(8) {
        if AXUIElementPerformAction(b, kAXPressAction as CFString) == .success {
            pressed += 1
        }
    }
    return pressed
}

func findSearchButton(_ win: AXUIElement) -> AXUIElement? {
    var found: AXUIElement? = nil
    walkTree(win, maxDepth: 25, maxNodes: 2500) { el, _, role in
        if role == "AXButton" {
            let d = getStringAttr(el, kAXDescriptionAttribute)
            let t = getStringAttr(el, kAXTitleAttribute)
            let lbl = (d.isEmpty ? t : d).lowercased()
            if lbl.contains("搜索对话") || lbl.contains("search conversation") || lbl == "search" {
                found = el
                return false
            }
        }
        return true
    }
    return found
}

func findSearchTextField(_ win: AXUIElement) -> AXUIElement? {
    var found: AXUIElement? = nil
    walkTree(win, maxDepth: 45, maxNodes: 6000) { el, _, role in
        if role == "AXTextField" {
            let sub = getStringAttr(el, kAXSubroleAttribute)
            let ph = getStringAttr(el, "AXPlaceholderValue").lowercased()
            let desc = getStringAttr(el, kAXDescriptionAttribute).lowercased()
            if sub == "AXSearchField" || ph.contains("搜索") || ph.contains("search") || desc.contains("搜索") || desc.contains("search") {
                found = el
                return false
            }
        }
        return true
    }
    return found
}

func findChatTextArea(_ win: AXUIElement) -> AXUIElement? {
    var best: AXUIElement? = nil
    var bestScore = -1
    walkTree(win, maxDepth: 55, maxNodes: 12000) { el, _, role in
        if role == "AXTextArea" {
            let desc = getStringAttr(el, kAXDescriptionAttribute).lowercased()
            let ph = getStringAttr(el, "AXPlaceholderValue").lowercased()
            let sz = getSize(el) ?? .zero
            let pt = getPoint(el) ?? .zero
            var score = Int(sz.width) + Int(pt.y)
            if desc.contains("消息输入框") || desc.contains("message") || desc.contains("chat") || desc.contains("prompt") || ph.contains("想问") || ph.contains("ask") {
                score += 10000
            }
            if score > bestScore {
                bestScore = score
                best = el
            }
        }
        return true
    }
    return best
}

func findSubmitButton(_ win: AXUIElement) -> AXUIElement? {
    var found: AXUIElement? = nil
    walkTree(win, maxDepth: 55, maxNodes: 12000) { el, _, role in
        if role == "AXButton" {
            let desc = getStringAttr(el, kAXDescriptionAttribute)
            let title = getStringAttr(el, kAXTitleAttribute)
            let lbl = (desc.isEmpty ? title : desc).trimmingCharacters(in: .whitespacesAndNewlines)
            let low = lbl.lowercased()
            if low.hasPrefix("send now") || low.contains("语音") || low.contains("voice") || low.contains("取消") || low.contains("cancel") {
                return true
            }
            if low == "send" || low == "发送" || low == "submit" || low == "queue" || low == "排队" || low.contains("发送消息") || low.contains("send message") || low.contains("queue message") {
                found = el
                return false
            }
        }
        return true
    }
    return found
}

func findSendNowButton(_ win: AXUIElement, textPrefix: String) -> AXUIElement? {
    let cleanPrefix = textPrefix.trimmingCharacters(in: .whitespacesAndNewlines)
    var exact: AXUIElement? = nil
    var fallback: AXUIElement? = nil
    walkTree(win, maxDepth: 55, maxNodes: 12000) { el, _, role in
        if role == "AXButton" {
            let desc = getStringAttr(el, kAXDescriptionAttribute)
            let title = getStringAttr(el, kAXTitleAttribute)
            let lbl = desc.isEmpty ? title : desc
            let low = lbl.lowercased()
            if low.hasPrefix("send now") || low.hasPrefix("立即发送") || low.hasPrefix("立刻发送") || low.hasPrefix("马上发送") {
                fallback = el
                if !cleanPrefix.isEmpty && lbl.contains(cleanPrefix) {
                    exact = el
                    return false
                }
            }
        }
        return true
    }
    return exact ?? fallback
}

func postKey(keyCode: CGKeyCode, flags: CGEventFlags = []) {
    guard let src = CGEventSource(stateID: .combinedSessionState) else { return }
    if let down = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true) {
        down.flags = flags
        down.post(tap: .cghidEventTap)
    }
    usleep(14_000)
    if let up = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
        up.flags = flags
        up.post(tap: .cghidEventTap)
    }
}

func postClick(at pt: CGPoint) {
    guard let src = CGEventSource(stateID: .combinedSessionState) else { return }
    if let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left) {
        down.post(tap: .cghidEventTap)
    }
    usleep(16_000)
    if let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
        up.post(tap: .cghidEventTap)
    }
}

let t0 = CFAbsoluteTimeGetCurrent()
func elapsedMs() -> Int { Int((CFAbsoluteTimeGetCurrent() - t0) * 1000) }

let stdinData = FileHandle.standardInput.readDataToEndOfFile()
guard let req = try? JSONDecoder().decode(SendReq.self, from: stdinData) else {
    emit(SendResp(ok: false, error: "invalid_json_stdin", method: nil, conv_id: nil, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

let convId = req.conv_id.trimmingCharacters(in: .whitespacesAndNewlines)
let msgText = req.text
let titleHint = (req.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
let sendMode = (req.send_mode ?? "auto").lowercased()
let actionKind = (req.action ?? "send").lowercased()
let restoreFocus = req.restore_focus ?? true

if !AXIsProcessTrusted() {
    emit(SendResp(ok: false, error: "accessibility_not_trusted", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

// Save clipboard early so BOTH Antigravity & WorkBuddy branches never overwrite user's copied content
let pb = NSPasteboard.general
var savedClipboard: [[NSPasteboard.PasteboardType: Data]] = []
if let items = pb.pasteboardItems {
    for item in items {
        var entry: [NSPasteboard.PasteboardType: Data] = [:]
        for t in item.types {
            if let d = item.data(forType: t) { entry[t] = d }
        }
        if !entry.isEmpty { savedClipboard.append(entry) }
    }
}
func restoreClipboard() {
    pb.clearContents()
    if !savedClipboard.isEmpty {
        var newItems: [NSPasteboardItem] = []
        for entry in savedClipboard {
            let ni = NSPasteboardItem()
            for (t, d) in entry { ni.setData(d, forType: t) }
            newItems.append(ni)
        }
        pb.writeObjects(newItems)
    }
}

let prevFront = NSWorkspace.shared.frontmostApplication

// ------------------------------------------------------------------
// Branch A: Native WorkBuddy AI Desktop App delivery (`action == "workbuddy_send"`)
// ------------------------------------------------------------------
if actionKind == "workbuddy_send" {
    func findWorkBuddyApp() -> NSRunningApplication? {
        let running = NSWorkspace.shared.runningApplications
        if let exact = running.first(where: { ($0.localizedName ?? "") == "WorkBuddy AI" }) { return exact }
        if let exact2 = running.first(where: { ($0.localizedName ?? "") == "WorkBuddy" }) { return exact2 }
        return running.first(where: {
            let n = $0.localizedName ?? ""
            return n.hasPrefix("WorkBuddy") && !n.contains("Helper") && !n.contains("Networking") && !n.contains("Computer Use")
        })
    }

    var wbApp = findWorkBuddyApp()
    if wbApp == nil {
        for appPath in ["/Applications/WorkBuddy AI.app", "/Applications/WorkBuddy.app"] {
            if FileManager.default.fileExists(atPath: appPath) {
                _ = NSWorkspace.shared.open(URL(fileURLWithPath: appPath))
                for _ in 0..<40 {
                    usleep(120_000)
                    wbApp = findWorkBuddyApp()
                    if wbApp != nil { break }
                }
                break
            }
        }
    }
    guard let targetWb = wbApp else {
        restoreClipboard()
        emit(SendResp(ok: false, error: "workbuddy_not_running", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
    }

    let wbAx = AXUIElementCreateApplication(targetWb.processIdentifier)
    AXUIElementSetAttributeValue(wbAx, "AXManualAccessibility" as CFString, kCFBooleanTrue)

    var wbWins = getAttr(wbAx, kAXWindowsAttribute) as? [AXUIElement] ?? []
    if wbWins.isEmpty {
        targetWb.unhide()
        targetWb.activate(options: [.activateIgnoringOtherApps])
        for _ in 0..<25 {
            usleep(120_000)
            wbWins = getAttr(wbAx, kAXWindowsAttribute) as? [AXUIElement] ?? []
            if !wbWins.isEmpty { break }
        }
    }
    guard let wbWin = wbWins.first else {
        restoreClipboard()
        emit(SendResp(ok: false, error: "workbuddy_no_window", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
    }

    let wantNewChat = (sendMode == "new") || convId == "new" || titleHint.isEmpty
    if wantNewChat {
        var newBtn: AXUIElement? = nil
        walkTree(wbWin, maxDepth: 22, maxNodes: 6000) { el, _, role in
            if role == "AXRadioButton" || role == "AXButton" {
                let t = getStringAttr(el, kAXTitleAttribute)
                let d = getStringAttr(el, kAXDescriptionAttribute)
                if t == "新建任务" || d == "新建任务" || t == "新建对话" || d == "新建对话" || t == "New Task" {
                    newBtn = el
                    return false
                }
            }
            return true
        }
        if let nb = newBtn {
            _ = AXUIElementPerformAction(nb, kAXPressAction as CFString)
            usleep(280_000)
        }
    } else {
        let needleTitle = String(titleHint.prefix(24))
        var convBtn: AXUIElement? = nil
        walkTree(wbWin, maxDepth: 22, maxNodes: 6000) { el, _, role in
            if role == "AXButton" {
                let t = getStringAttr(el, kAXTitleAttribute)
                if !needleTitle.isEmpty && t.contains(needleTitle) {
                    convBtn = el
                    return false
                }
            }
            return true
        }
        if let cb = convBtn {
            _ = AXUIElementPerformAction(cb, kAXPressAction as CFString)
            usleep(260_000)
        }
    }

    var wbInput: AXUIElement? = nil
    for _ in 0..<24 {
        var best: AXUIElement? = nil
        var bestScore: CGFloat = -1
        walkTree(wbWin, maxDepth: 32, maxNodes: 10000) { el, _, role in
            if role == "AXTextArea" {
                let pt = getPoint(el) ?? CGPoint.zero
                let sz = getSize(el) ?? CGSize.zero
                let score = pt.y * 2.0 + sz.width
                if score > bestScore {
                    bestScore = score
                    best = el
                }
            }
            return true
        }
        if best != nil {
            wbInput = best
            break
        }
        usleep(50_000)
    }

    guard let chatBox = wbInput else {
        restoreClipboard()
        emit(SendResp(ok: false, error: "workbuddy_input_not_found", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
    }

    let savedMouse = CGEvent(source: nil)?.location
    targetWb.unhide()
    _ = AXUIElementPerformAction(wbWin, kAXRaiseAction as CFString)
    targetWb.activate(options: [.activateIgnoringOtherApps])
    for _ in 0..<25 {
        if targetWb.isActive { break }
        usleep(40_000)
    }
    usleep(120_000)

    func findWbSendBtn() -> (AXUIElement?, Bool) {
        var foundBtn: AXUIElement? = nil
        var bestSendY: CGFloat = -1
        var isEnabled = false
        walkTree(wbWin, maxDepth: 32, maxNodes: 10000) { el, _, role in
            if role == "AXButton" {
                let t = getStringAttr(el, kAXTitleAttribute)
                let d = getStringAttr(el, kAXDescriptionAttribute)
                let dl = d.lowercased()
                let tl = t.lowercased()
                if d == "发送" || t == "发送" || dl == "send" || tl == "send" || d.hasPrefix("发送") {
                    let y = (getPoint(el) ?? CGPoint.zero).y
                    if y >= bestSendY {
                        bestSendY = y
                        foundBtn = el
                        if let en = getAttr(el, kAXEnabledAttribute) as? Bool {
                            isEnabled = en
                        } else if let enNum = getAttr(el, kAXEnabledAttribute) as? NSNumber {
                            isEnabled = enNum.boolValue
                        }
                    }
                }
            }
            return true
        }
        return (foundBtn, isEnabled)
    }

    pb.clearContents()
    pb.setString(msgText, forType: .string)
    usleep(30_000)

    var pasteConfirmed = false
    for attempt in 0..<2 {
        _ = AXUIElementPerformAction(chatBox, kAXPressAction as CFString)
        _ = AXUIElementSetAttributeValue(chatBox, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        if let pt = getPoint(chatBox), let sz = getSize(chatBox), sz.width > 10, sz.height > 10 {
            let clickX = pt.x + min(80, sz.width * (attempt == 0 ? 0.25 : 0.5))
            let clickY = pt.y + sz.height * 0.5
            postClick(at: CGPoint(x: clickX, y: clickY))
        }
        usleep(90_000)
        postKey(keyCode: 9, flags: .maskCommand) // Cmd+V
        for _ in 0..<10 {
            usleep(60_000)
            let (_, en) = findWbSendBtn()
            if en {
                pasteConfirmed = true
                break
            }
        }
        if pasteConfirmed { break }
    }

    if !pasteConfirmed {
        restoreClipboard()
        if let sm = savedMouse { CGWarpMouseCursorPosition(sm) }
        if restoreFocus, let pf = prevFront, pf.processIdentifier != targetWb.processIdentifier {
            pf.activate(options: [])
        }
        emit(SendResp(ok: false, error: "workbuddy_paste_not_accepted", method: nil, conv_id: convId, was_already_open: !wantNewChat, queued_with_send_now: false, send_now_triggered: false, elapsed_ms: elapsedMs()))
    }

    var methodUsed = "workbuddy_ax_enter"
    let (sb0, _) = findWbSendBtn()
    if let sb = sb0 {
        if AXUIElementPerformAction(sb, kAXPressAction as CFString) == .success {
            methodUsed = "workbuddy_ax_btn"
        }
        usleep(180_000)
        let (sbAfter, stillEnabled) = findWbSendBtn()
        if stillEnabled, let sba = sbAfter, let pt = getPoint(sba), let sz = getSize(sba), sz.width > 4, sz.height > 4 {
            postClick(at: CGPoint(x: pt.x + sz.width * 0.5, y: pt.y + sz.height * 0.5))
            methodUsed = "workbuddy_ax_click"
            usleep(180_000)
        }
    } else {
        postKey(keyCode: 36)
        usleep(180_000)
    }

    let (_, stillEnabledFinal) = findWbSendBtn()
    var submitted = !stillEnabledFinal
    if !submitted {
        // Fallback: press Return inside focused editor
        postKey(keyCode: 36)
        usleep(220_000)
        let (_, stillEn2) = findWbSendBtn()
        submitted = !stillEn2
        if submitted { methodUsed = "workbuddy_ax_enter" }
    }

    restoreClipboard()
    if let sm = savedMouse {
        CGWarpMouseCursorPosition(sm)
    }
    if restoreFocus, let pf = prevFront, pf.processIdentifier != targetWb.processIdentifier {
        pf.activate(options: [])
    }
    emit(SendResp(
        ok: submitted,
        error: submitted ? nil : "workbuddy_submit_not_confirmed",
        method: methodUsed,
        conv_id: convId,
        was_already_open: !wantNewChat,
        queued_with_send_now: false,
        send_now_triggered: false,
        elapsed_ms: elapsedMs()
    ))
}

let agApps = NSWorkspace.shared.runningApplications.filter {
    $0.bundleIdentifier == "com.google.antigravity" || $0.localizedName == "Antigravity"
}
guard let agApp = agApps.first else {
    restoreClipboard()
    emit(SendResp(ok: false, error: "antigravity_not_running", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

let axApp = AXUIElementCreateApplication(agApp.processIdentifier)
AXUIElementSetAttributeValue(axApp, "AXManualAccessibility" as CFString, kCFBooleanTrue)

var wins = getAttr(axApp, kAXWindowsAttribute) as? [AXUIElement] ?? []
if wins.isEmpty {
    agApp.unhide()
    usleep(120_000)
    wins = getAttr(axApp, kAXWindowsAttribute) as? [AXUIElement] ?? []
}
guard let win = wins.first else {
    restoreClipboard()
    emit(SendResp(ok: false, error: "antigravity_no_window", method: nil, conv_id: convId, was_already_open: nil, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

var curURL = getCurrentWebAreaURL(win)
if curURL.isEmpty {
    for _ in 0..<12 {
        usleep(40_000)
        curURL = getCurrentWebAreaURL(win)
        if !curURL.isEmpty { break }
    }
}

let needle = "/c/" + convId
let wasAlreadyOpen = curURL.contains(needle)

if !wasAlreadyOpen {
    var link = findConversationLink(win, convId: convId)
    if link == nil {
        let expanded = expandSidebarMoreButtons(win)
        if expanded > 0 {
            usleep(160_000)
            link = findConversationLink(win, convId: convId)
        }
    }
    if link == nil && !titleHint.isEmpty {
        if let searchBtn = findSearchButton(win) {
            agApp.activate(options: [.activateIgnoringOtherApps])
            usleep(60_000)
            _ = AXUIElementPerformAction(searchBtn, kAXPressAction as CFString)
            usleep(140_000)
            if let sf = findSearchTextField(win) {
                _ = AXUIElementSetAttributeValue(sf, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                pb.clearContents()
                pb.setString(String(titleHint.prefix(32)), forType: .string)
                usleep(20_000)
                postKey(keyCode: 9, flags: .maskCommand)
                usleep(220_000)
                link = findConversationLink(win, convId: convId)
                if link == nil {
                    postKey(keyCode: 53) // Escape search modal cleanly if not found
                }
            }
        }
    }
    guard let targetLink = link else {
        restoreClipboard()
        emit(SendResp(ok: false, error: "conversation_not_in_sidebar", method: nil, conv_id: convId, was_already_open: false, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
    }
    _ = AXUIElementPerformAction(targetLink, kAXPressAction as CFString)
    var switched = false
    for _ in 0..<45 {
        usleep(35_000)
        if getCurrentWebAreaURL(win).contains(needle) {
            switched = true
            break
        }
    }
    if !switched {
        restoreClipboard()
        emit(SendResp(ok: false, error: "conversation_switch_timeout", method: nil, conv_id: convId, was_already_open: false, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
    }
    usleep(90_000)
}

// Optional action: trigger native "Send now" on an already-queued message inside this conversation
if actionKind == "send_now" {
    let firstLine = msgText.split(separator: "\n").first.map(String.init) ?? msgText
    let matchSlice = String(firstLine.prefix(18))
    var triggered = false
    for _ in 0..<6 {
        if let snBtn = findSendNowButton(win, textPrefix: matchSlice) {
            triggered = (AXUIElementPerformAction(snBtn, kAXPressAction as CFString) == .success)
            break
        }
        usleep(40_000)
    }
    restoreClipboard()
    emit(SendResp(ok: triggered, error: triggered ? nil : "send_now_not_found", method: "ax_send_now", conv_id: convId, was_already_open: wasAlreadyOpen, queued_with_send_now: triggered, send_now_triggered: triggered, elapsed_ms: elapsedMs()))
}

var inputEl: AXUIElement? = nil
for _ in 0..<20 {
    inputEl = findChatTextArea(win)
    if inputEl != nil { break }
    usleep(40_000)
}
guard let chatInput = inputEl else {
    restoreClipboard()
    emit(SendResp(ok: false, error: "chat_input_not_found", method: nil, conv_id: convId, was_already_open: wasAlreadyOpen, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

// Guard: strictly verify URL still matches target conversation UUID before injecting text
if !getCurrentWebAreaURL(win).contains(needle) {
    restoreClipboard()
    emit(SendResp(ok: false, error: "conversation_mismatch_guard", method: nil, conv_id: convId, was_already_open: wasAlreadyOpen, queued_with_send_now: nil, send_now_triggered: nil, elapsed_ms: elapsedMs()))
}

let savedMouse = CGEvent(source: nil)?.location
agApp.activate(options: [.activateIgnoringOtherApps])
usleep(70_000)

_ = AXUIElementPerformAction(chatInput, kAXPressAction as CFString)
_ = AXUIElementSetAttributeValue(chatInput, kAXFocusedAttribute as CFString, kCFBooleanTrue)
if let pt = getPoint(chatInput), let sz = getSize(chatInput), sz.width > 10, sz.height > 10 {
    postClick(at: CGPoint(x: pt.x + min(60, sz.width * 0.25), y: pt.y + sz.height * 0.5))
}
usleep(45_000)

pb.clearContents()
pb.setString(msgText, forType: .string)
usleep(20_000)
postKey(keyCode: 9, flags: .maskCommand) // Cmd+V
usleep(95_000)

var methodUsed = "ax_paste_enter"
if let sendBtn = findSubmitButton(win) {
    _ = AXUIElementPerformAction(sendBtn, kAXPressAction as CFString)
    methodUsed = "ax_paste_btn"
} else {
    postKey(keyCode: 36) // Return
}
usleep(120_000)

let remaining = getStringAttr(chatInput, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
let submitted = remaining.isEmpty || remaining != msgText.trimmingCharacters(in: .whitespacesAndNewlines)

restoreClipboard()
if let sm = savedMouse {
    CGWarpMouseCursorPosition(sm)
}

if !submitted {
    if restoreFocus, let pf = prevFront, pf.processIdentifier != agApp.processIdentifier {
        pf.activate(options: [])
    }
    emit(SendResp(ok: false, error: "submit_not_confirmed", method: methodUsed, conv_id: convId, was_already_open: wasAlreadyOpen, queued_with_send_now: false, send_now_triggered: false, elapsed_ms: elapsedMs()))
}

let firstLine = msgText.split(separator: "\n").first.map(String.init) ?? msgText
let matchSlice = String(firstLine.prefix(18))
var hasSendNow = false
var sendNowTriggered = false

let maxChecks = (sendMode == "immediate") ? 10 : 2
for i in 0..<maxChecks {
    if i > 0 { usleep(60_000) }
    if let snBtn = findSendNowButton(win, textPrefix: matchSlice) {
        hasSendNow = true
        if sendMode == "immediate" {
            if AXUIElementPerformAction(snBtn, kAXPressAction as CFString) == .success {
                sendNowTriggered = true
            }
        }
        break
    }
}

if restoreFocus, let pf = prevFront, pf.processIdentifier != agApp.processIdentifier {
    pf.activate(options: [])
}

emit(SendResp(
    ok: true,
    error: nil,
    method: methodUsed,
    conv_id: convId,
    was_already_open: wasAlreadyOpen,
    queued_with_send_now: hasSendNow,
    send_now_triggered: sendNowTriggered,
    elapsed_ms: elapsedMs()
))
'''


class AntigravityDesktopSender:
    """Delivers mobile replies straight into ANY existing Antigravity conversation on macOS via Accessibility.

    Uses standard macOS Accessibility (`AXUIElement`) to locate the exact conversation by UUID
    (`/c/<conv_id>`) in the sidebar and submit the message directly into its native chat box:
      - Idle conversation -> publishes immediately inside the original conversation
      - Running conversation -> natively queues as a queued message (`排队消息`) inside the original
        conversation (or presses native `Send now` when `send_mode == "immediate"`)
    Zero requirement to manually open any sidebar pane, and zero branched `续：` conversations!
    """

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self._cache_dir = (
            cache_dir.expanduser().resolve()
            if cache_dir is not None
            else (Path.home() / ".cache" / "antigravity-phone-bridge").resolve()
        )
        self._lock = asyncio.Lock()
        self._bin_path: Optional[Path] = None

    @staticmethod
    def _find_swiftc() -> str:
        found = shutil.which("swiftc")
        if found:
            return found
        return "/usr/bin/swiftc" if os.path.exists("/usr/bin/swiftc") else ""

    @classmethod
    def is_supported_platform(cls) -> bool:
        return platform.system() == "Darwin" and bool(cls._find_swiftc())

    def is_available(self) -> bool:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return False
        if os.getenv("AG_PHONE_DISABLE_DESKTOP_AX", "").strip().lower() in {"1", "true", "yes"}:
            return False
        if not self.is_supported_platform():
            return False
        try:
            import ctypes

            app_svc = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            app_svc.AXIsProcessTrusted.restype = ctypes.c_bool
            return bool(app_svc.AXIsProcessTrusted())
        except Exception:
            return False

    def _ensure_binary_sync(self) -> Path:
        digest = hashlib.sha256(_SWIFT_SOURCE.encode("utf-8")).hexdigest()[:12]
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        bin_path = self._cache_dir / f"ag_ax_send_{digest}"
        if bin_path.exists() and os.access(bin_path, os.X_OK):
            self._bin_path = bin_path
            return bin_path

        src_path = self._cache_dir / f"ag_ax_send_{digest}.swift"
        tmp_bin = self._cache_dir / f"ag_ax_send_{digest}.tmp"
        src_path.write_text(_SWIFT_SOURCE, encoding="utf-8")
        proc = subprocess.run(
            [self._find_swiftc() or "swiftc", "-O", str(src_path), "-o", str(tmp_bin)],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if proc.returncode != 0 or not tmp_bin.exists():
            raise RuntimeError(f"编译桌面直投助手失败：{(proc.stderr or proc.stdout)[:300]}")
        os.replace(tmp_bin, bin_path)
        os.chmod(bin_path, 0o755)
        self._bin_path = bin_path
        return bin_path

    async def ensure_binary(self) -> Path:
        if self._bin_path is not None and self._bin_path.exists():
            return self._bin_path
        return await asyncio.to_thread(self._ensure_binary_sync)

    async def send_to_conversation(
        self,
        *,
        conv_id: str,
        text: str,
        title: str = "",
        send_mode: str = "auto",
        action: str = "send",
        restore_focus: bool = True,
        timeout: float = 12.0,
    ) -> Dict[str, Any]:
        """Deliver `text` directly into Antigravity conversation `conv_id`."""
        if not self.is_available():
            return {"ok": False, "error": "desktop_ax_unavailable"}
        clean_id = (conv_id or "").strip()
        if not clean_id or (action != "send_now" and not (text or "").strip()):
            return {"ok": False, "error": "empty_args"}

        async with self._lock:
            try:
                bin_path = await self.ensure_binary()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            payload = json.dumps(
                {
                    "conv_id": clean_id,
                    "text": text,
                    "title": title,
                    "send_mode": (send_mode or "auto").strip().lower(),
                    "action": (action or "send").strip().lower(),
                    "restore_focus": bool(restore_focus),
                },
                ensure_ascii=False,
            ).encode("utf-8")

            try:
                proc = await asyncio.create_subprocess_exec(
                    str(bin_path),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(input=payload), timeout=timeout)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except Exception:
                    pass
                return {"ok": False, "error": "desktop_ax_timeout"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            raw = stdout_b.decode("utf-8", errors="replace").strip()
            if raw:
                try:
                    data = json.loads(raw.splitlines()[-1])
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
            err = stderr_b.decode("utf-8", errors="replace").strip()
            return {"ok": False, "error": err or raw or f"exit_{proc.returncode}"}

    async def send_to_workbuddy(
        self,
        *,
        text: str,
        new_chat: bool = True,
        title: str = "",
        restore_focus: bool = True,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        """Deliver `text` directly into the native macOS WorkBuddy AI.app window via Accessibility."""
        return await self.send_to_conversation(
            conv_id="new" if new_chat else (title or "current"),
            text=text,
            title="" if new_chat else title,
            send_mode="new" if new_chat else "continue",
            action="workbuddy_send",
            restore_focus=restore_focus,
            timeout=timeout,
        )
