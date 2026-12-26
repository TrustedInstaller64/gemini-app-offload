import ApplicationServices
import Cocoa
import CryptoKit
import Darwin
import Foundation

// MARK: - Constants & JSON Output

let kHelperVersion = "1.3.1"
let kGeminiBundleID = "com.google.GeminiMacOS"

struct HelperOutput: Codable {
    var ok: Bool
    var code: Int
    var version: String?
    var message: String?
    var error: String?
    var app_installed: Bool?
    var app_path: String?
    var app_running: Bool?
    var app_auto_launched: Bool?
    var ax_trusted: Bool?
    var window_count: Int?
    var worker_window_title: String?
    var current_model: String?
    var model_actual: String?
    var model_changed: Bool?
    var model_matched: Bool?
    var available_models: [String]?
    var menu_capabilities: [String: Bool]?
    var canvas_identifiers_ready: Bool?
    var response: String?
    var research_plan: String?
    var ready_to_start: Bool?
    var canvas_content: String?
    var canvas_mode: String?
    var rate_limited: Bool?
    var quota_exhausted: Bool?
    var conv_id: String?
    var conv_ids: [String]?
    var conv_found: Bool?
    var in_progress: Bool?
    var needs_attention: Bool?
    var confirmation_title: String?
    var confirmation_body: String?
    var confirmation_sha256: String?
    var confirmation_truncated: Bool?
    var confirmation_details_expanded: Bool?
    var approved_tool: String?
    var approved_button_tier: String?
    var denied_card: Bool?
    var last_assistant_text: String?
    var body_text: String?
    var backup_skipped: Bool?
    var maybe_sent: Bool?
    var session_mode: String?
    var chat_deleted: Bool?
    var bound_folder: String?
}

func sha256Hex(_ text: String) -> String {
    let digest = SHA256.hash(data: Data(text.utf8))
    return digest.map { String(format: "%02x", $0) }.joined()
}

/// 跨进程 UI 派发临界区互斥锁（默认与 gemini-app-subagents 共用 ax_ui.lock）。
func acquireUiDispatchLock() -> Int32 {
    let rawDir: String
    if let envDir = ProcessInfo.processInfo.environment["GEMINI_SUBAGENT_STATE_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines),
       !envDir.isEmpty {
        rawDir = envDir
    } else {
        rawDir = "~/.cache/gemini-app-subagents"
    }
    let dirPath = (rawDir as NSString).expandingTildeInPath
    try? FileManager.default.createDirectory(atPath: dirPath, withIntermediateDirectories: true, attributes: nil)
    let lockPath = (dirPath as NSString).appendingPathComponent("ax_ui.lock")
    let fd = open(lockPath, O_CREAT | O_RDWR, 0o600)
    if fd >= 0 {
        _ = flock(fd, LOCK_EX)
    } else if let msg = "[warn] 无法打开 UI 互斥锁文件 \(lockPath) (errno=\(errno))\n".data(using: .utf8) {
        FileHandle.standardError.write(msg)
    }
    return fd
}

func releaseUiDispatchLock(_ fd: Int32) {
    guard fd >= 0 else { return }
    _ = flock(fd, LOCK_UN)
    _ = close(fd)
}

func emitAndExit(_ out: HelperOutput) -> Never {
    let enc = JSONEncoder()
    enc.outputFormatting = [.sortedKeys]
    if let data = try? enc.encode(out), let str = String(data: data, encoding: .utf8) {
        print(str)
    } else {
        print("{\"ok\":false,\"code\":1,\"error\":\"JSON编码失败\"}")
    }
    exit(Int32(out.code))
}

// MARK: - Safe CoreFoundation / AXUIElement Helpers

func asAXUIElement(_ ref: CFTypeRef?) -> AXUIElement? {
    guard let r = ref, CFGetTypeID(r) == AXUIElementGetTypeID() else { return nil }
    return unsafeBitCast(r, to: AXUIElement.self)
}

func axAttr(_ el: AXUIElement, _ attr: String) -> CFTypeRef? {
    var val: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(el, attr as CFString, &val)
    return err == .success ? val : nil
}

func axString(_ el: AXUIElement, _ attr: String) -> String {
    guard let val = axAttr(el, attr) else { return "" }
    if let s = val as? String { return s }
    if let n = val as? NSNumber { return n.stringValue }
    return ""
}

func axBool(_ el: AXUIElement, _ attr: String) -> Bool? {
    guard let val = axAttr(el, attr) else { return nil }
    if let b = val as? Bool { return b }
    if let n = val as? NSNumber { return n.boolValue }
    return nil
}

func axChildren(_ el: AXUIElement) -> [AXUIElement] {
    guard let arr = axAttr(el, kAXChildrenAttribute) as? [AXUIElement] else { return [] }
    return arr
}

func axParent(_ el: AXUIElement) -> AXUIElement? {
    return asAXUIElement(axAttr(el, kAXParentAttribute))
}

@discardableResult
func axPress(_ el: AXUIElement) -> AXError {
    return AXUIElementPerformAction(el, kAXPressAction as CFString)
}

@discardableResult
func axCancel(_ el: AXUIElement) -> AXError {
    return AXUIElementPerformAction(el, kAXCancelAction as CFString)
}

func axActionNames(_ el: AXUIElement) -> [String] {
    var names: CFArray?
    let err = AXUIElementCopyActionNames(el, &names)
    guard err == .success, let arr = names as? [String] else { return [] }
    return arr
}

func axFind(_ root: AXUIElement, maxDepth: Int = 18, depth: Int = 0, pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if depth > maxDepth { return nil }
    if pred(root) { return root }
    for c in axChildren(root) {
        if let found = axFind(c, maxDepth: maxDepth, depth: depth + 1, pred: pred) {
            return found
        }
    }
    return nil
}

func axFindAll(_ root: AXUIElement, maxDepth: Int = 18, depth: Int = 0, pred: (AXUIElement) -> Bool, out: inout [AXUIElement]) {
    if depth > maxDepth { return }
    if pred(root) { out.append(root) }
    for c in axChildren(root) {
        axFindAll(c, maxDepth: maxDepth, depth: depth + 1, pred: pred, out: &out)
    }
}

func waitUntil(timeoutSec: Double, intervalMs: UInt32 = 80, cond: () -> Bool) -> Bool {
    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    while CFAbsoluteTimeGetCurrent() < deadline {
        if cond() { return true }
        usleep(intervalMs * 1000)
    }
    return cond()
}

// MARK: - Model Spec Parsing & Exact Matching (Fixes Substring False-Positive)

struct ModelSpec: Equatable {
    var family: String
    var tier: String // "xhigh" | "high" | "medium" | "low" | "default"
}

func normalizeModelTokens(_ raw: String) -> [String] {
    var s = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let zhMap: [(String, String)] = [
        ("极高", " xhigh "),
        ("超高", " xhigh "),
        ("最高", " xhigh "),
        ("高", " high "),
        ("中", " medium "),
        ("低", " low "),
        ("标准", " low "),
        ("自动", " auto "),
        ("碳", " carbon "),
        ("氖", " neon "),
        ("氢", " hydrogen "),
        ("氦", " helium "),
    ]
    for (k, v) in zhMap {
        s = s.replacingOccurrences(of: k, with: v)
    }
    let sep = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "-_/()[]（）·,:，"))
    return s.components(separatedBy: sep).filter { !$0.isEmpty }
}

func parseModelSpec(_ raw: String) -> ModelSpec {
    let tokens = normalizeModelTokens(raw)
    if tokens.isEmpty {
        return ModelSpec(family: "", tier: "default")
    }
    let knownFamilies: Set<String> = ["carbon", "neon", "hydrogen", "helium", "auto", "pro", "flash", "ultra"]
    var family = ""
    for tok in tokens {
        if knownFamilies.contains(tok) {
            family = tok
            break
        }
    }
    if family.isEmpty {
        family = tokens[0]
    }
    var tier = "default"
    for tok in tokens {
        if tok == "xhigh" || tok == "extra" {
            tier = "xhigh"
            break
        } else if tok == "high" {
            tier = "high"
            break
        } else if tok == "medium" || tok == "med" {
            tier = "medium"
            break
        } else if tok == "low" || tok == "standard" || tok == "base" {
            tier = "low"
            break
        }
    }
    return ModelSpec(family: family, tier: tier)
}

/// 精确模型族 + 思考档位匹配：
/// - 任务模式（isTaskMode=true）：服务端锁定 think=1，无高低后缀，family 一致即匹配；
/// - 对话模式（isTaskMode=false）：请求 high/medium/xhigh 必须精确等值；请求 default/low 仅匹配 default 或 low，
///   彻底杜绝 "Carbon 高" 被误判为匹配低/标准档 "Carbon"。
func modelMatchesTarget(_ actual: String, target: String, isTaskMode: Bool = false) -> Bool {
    let a = parseModelSpec(actual)
    let t = parseModelSpec(target)
    if a.family.isEmpty || t.family.isEmpty { return false }
    if a.family != t.family { return false }
    if isTaskMode || t.family == "auto" {
        return true
    }
    if t.tier == "high" || t.tier == "medium" || t.tier == "xhigh" {
        return a.tier == t.tier
    }
    return a.tier == "default" || a.tier == "low"
}

// MARK: - Gemini App Discovery, Silent Background Launch & Parent Window Protection

func getGeminiApp() -> NSRunningApplication? {
    return NSRunningApplication.runningApplications(withBundleIdentifier: kGeminiBundleID).first
}

/// 若 Gemini.app 未运行且允许自动拉起，使用 open -gj 后台无焦点静默启动并等待菜单栏就绪。
func ensureGeminiRunning(autoLaunch: Bool, timeoutSec: Double = 12.0) -> (app: NSRunningApplication?, launched: Bool, error: String?) {
    if let existing = getGeminiApp() {
        return (existing, false, nil)
    }
    guard autoLaunch else {
        return (nil, false, "Gemini.app 当前未运行，请先打开并登录 Gemini.app")
    }
    guard NSWorkspace.shared.urlForApplication(withBundleIdentifier: kGeminiBundleID) != nil else {
        return (nil, false, "未在本机检测到正版 Gemini.app（\(kGeminiBundleID)）")
    }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    proc.arguments = ["-g", "-j", "-b", kGeminiBundleID]
    proc.standardOutput = FileHandle.nullDevice
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
    } catch {
        return (nil, false, "后台静默启动 Gemini.app 失败: \(error.localizedDescription)")
    }

    var foundApp: NSRunningApplication? = nil
    let ready = waitUntil(timeoutSec: timeoutSec, intervalMs: 250) {
        guard let candidate = getGeminiApp() else { return false }
        let axApp = AXUIElementCreateApplication(candidate.processIdentifier)
        if axAttr(axApp, kAXMenuBarAttribute) != nil {
            foundApp = candidate
            return true
        }
        return false
    }
    if ready, let app = foundApp ?? getGeminiApp() {
        return (app, true, nil)
    }
    return (nil, true, "已尝试后台静默启动 Gemini.app，但等待无障碍菜单就绪超时")
}

func getStandardWindows(_ axApp: AXUIElement) -> [AXUIElement] {
    // 严格仅返回标准应用窗口 AXStandardWindow，绝不将 Mini Chat (AXDialog) 混入导致误关标准窗或无侧边栏；
    // 合并 kAXMainWindowAttribute 与 kAXFocusedWindowAttribute（CFEqual 去重）支持跨 Space 窗口发现
    var result: [AXUIElement] = []
    func appendIfStandard(_ w: AXUIElement) {
        let role = axString(w, kAXRoleAttribute)
        let sub = axString(w, kAXSubroleAttribute)
        guard role == "AXWindow" && sub == "AXStandardWindow" else { return }
        if !result.contains(where: { CFEqual($0, w) }) {
            result.append(w)
        }
    }
    if let wins = axAttr(axApp, kAXWindowsAttribute) as? [AXUIElement] {
        for w in wins {
            appendIfStandard(w)
        }
    }
    if let mw = asAXUIElement(axAttr(axApp, kAXMainWindowAttribute)) {
        appendIfStandard(mw)
    }
    if let fw = asAXUIElement(axAttr(axApp, kAXFocusedWindowAttribute)) {
        appendIfStandard(fw)
    }
    return result
}

func getMainWindow(_ axApp: AXUIElement) -> AXUIElement? {
    if let mw = asAXUIElement(axAttr(axApp, kAXMainWindowAttribute)),
       axString(mw, kAXSubroleAttribute) == "AXStandardWindow" {
        return mw
    }
    return getStandardWindows(axApp).first
}

/// 静默将目标后台标准窗口设为 Gemini.app 内部 MainWindow（绝不激活应用到屏幕前台），确保菜单栏动作精准指向目标窗。
func setAppMainWindowQuietly(_ win: AXUIElement) {
    _ = AXUIElementSetAttributeValue(win, kAXMainAttribute as CFString, kCFBooleanTrue)
    usleep(100_000)
}

func findMenuItem(_ axApp: AXUIElement, titles: [String]) -> AXUIElement? {
    guard let mb = asAXUIElement(axAttr(axApp, kAXMenuBarAttribute)) else { return nil }
    let targetSet = Set(titles.map { $0.lowercased() })
    return axFind(mb, maxDepth: 8) { el in
        let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return targetSet.contains(t)
    }
}

func hasSidebarCapability(_ win: AXUIElement) -> Bool {
    if findSidebarContainer(win) != nil { return true }
    return axFind(win, maxDepth: 10, pred: { axString($0, "AXIdentifier") == "sidebar_toggle" }) != nil
}

/// 全程复用 Gemini.app 唯一主窗口（100% 永不调用“新窗口 / New Window”，避免弹窗抢占桌面）。
func ensurePrimaryMainWindow(_ axApp: AXUIElement) -> (window: AXUIElement?, created: Bool, error: String?) {
    let prevFrontApp = NSWorkspace.shared.frontmostApplication
    func restoreFrontmostIfStolen() {
        if let prev = prevFrontApp,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            _ = prev.activate(options: [])
        }
    }

    let wins = getStandardWindows(axApp)
    let mainWin = getMainWindow(axApp)
    let sidebarWins = wins.filter { hasSidebarCapability($0) }
    if !sidebarWins.isEmpty {
        if let mw = mainWin, sidebarWins.contains(where: { CFEqual($0, mw) }) {
            return (mw, false, nil)
        }
        return (sidebarWins.first, false, nil)
    }

    if let existing = mainWin ?? wins.first {
        return (existing, false, nil)
    }

    if let openItem = findMenuItem(axApp, titles: ["打开应用", "Open App", "Open Gemini"]) {
        _ = axPress(openItem)
        let appeared = waitUntil(timeoutSec: 4.5, intervalMs: 100) {
            !getStandardWindows(axApp).isEmpty
        }
        restoreFrontmostIfStolen()
        if appeared {
            let afterWins = getStandardWindows(axApp)
            let picked = afterWins.first(where: { hasSidebarCapability($0) }) ?? afterWins.first
            return (picked, false, nil)
        }
    }

    return (nil, false, "未能定位或唤出 Gemini.app 后台主窗口（AXStandardWindow）")
}

func ensureDedicatedWorkerWindow(_ axApp: AXUIElement, forceNewWindow: Bool = false) -> (window: AXUIElement?, created: Bool, error: String?) {
    _ = forceNewWindow
    return ensurePrimaryMainWindow(axApp)
}

func ensureSidebarWindow(_ axApp: AXUIElement) -> (window: AXUIElement?, error: String?) {
    let res = ensurePrimaryMainWindow(axApp)
    return (res.window, res.error)
}

func closeWorkerWindowSafely(_ axApp: AXUIElement, _ window: AXUIElement) {
    // 绝不关闭用户主窗口（带侧边栏的完整主窗或唯一标准窗）
    if hasSidebarCapability(window) { return }
    let wins = getStandardWindows(axApp)
    guard wins.count > 1 else { return }
    if let closeBtn = asAXUIElement(axAttr(window, kAXCloseButtonAttribute)) {
        _ = axPress(closeBtn)
    }
}

func pressWindowNewChatButton(_ axApp: AXUIElement, _ win: AXUIElement) {
    if let btn = axFind(win, maxDepth: 12, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute)
        let t = axString(el, kAXTitleAttribute)
        return d == "发起新对话" || d.lowercased() == "new chat" || t == "发起新对话" || t.lowercased() == "new chat"
    }) {
        _ = axPress(btn)
        usleep(350_000)
        return
    }
    setAppMainWindowQuietly(win)
    if let newChat = findMenuItem(axApp, titles: ["发起新对话", "New Chat", "New chat"]) {
        _ = axPress(newChat)
        usleep(450_000)
    }
}

func isTemporaryChatComposer(_ w: AXUIElement) -> Bool {
    if let ta = findComposerTextArea(w) {
        let d = axString(ta, kAXDescriptionAttribute).lowercased()
        if d.contains("临时对话") || d.contains("temporary") {
            return true
        }
    }
    return false
}

func findTempChatToggleButton(_ w: AXUIElement) -> AXUIElement? {
    return axFind(w, maxDepth: 15) { el in
        if axString(el, "AXIdentifier") == "tempChat_button" { return true }
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        return d.contains("临时对话") || t.contains("临时对话") || d.contains("temporary chat") || t.contains("temporary chat")
    }
}

/// 在主窗口后台开启全新空白普通对话（确保退出任何残留临时对话开关，回到普通对话模式）。
@discardableResult
func activateFreshStandardChat(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    pressWindowNewChatButton(axApp, win)
    if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
        _ = axPress(askBtn)
        usleep(250_000)
    } else {
        setAppMainWindowQuietly(win)
        if let swChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) {
            _ = axPress(swChat)
            usleep(250_000)
        }
    }
    if isTemporaryChatComposer(win) {
        if let tempBtn = findTempChatToggleButton(win) {
            _ = axPress(tempBtn)
            _ = waitUntil(timeoutSec: 2.0, intervalMs: 80) { !isTemporaryChatComposer(win) }
        }
    }
    return !isTemporaryChatComposer(win)
}

/// 在主窗口后台精准开启全新空白临时对话（先回到空白新对话对话态，再直点窗口内 tempChat_button）。
@discardableResult
func activateFreshTemporaryChat(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    // 若当前不在空白临时对话（例如停留在历史对话、任务槽位或非空临时对话），先回到新对话并切回对话模式
    if !isTemporaryChatComposer(win) || countCopyButtons(win) > 0 {
        pressWindowNewChatButton(axApp, win)
        if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
            _ = axPress(askBtn)
            usleep(250_000)
        }
    }

    if !isTemporaryChatComposer(win) {
        _ = waitUntil(timeoutSec: 1.5, intervalMs: 80) { findTempChatToggleButton(win) != nil }
        if let tempBtn = findTempChatToggleButton(win) {
            _ = axPress(tempBtn)
            if waitUntil(timeoutSec: 2.5, intervalMs: 80, cond: { isTemporaryChatComposer(win) }) {
                return true
            }
        }
        setAppMainWindowQuietly(win)
        if let tempItem = findMenuItem(axApp, titles: ["发起新的临时对话", "New Temporary Chat"]) {
            _ = axPress(tempItem)
            if waitUntil(timeoutSec: 2.5, intervalMs: 80, cond: { isTemporaryChatComposer(win) }) {
                return true
            }
        }
    }
    return isTemporaryChatComposer(win)
}

/// 判定窗口当前是否真正处于任务模式（且非临时对话）。
func isTaskModeComposer(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    if isTemporaryChatComposer(win) {
        return false
    }
    if let assignBtn = axFind(win, maxDepth: 16, pred: {
        axString($0, "AXIdentifier") == "chat-input-mode-assign" && axString($0, kAXRoleAttribute) == "AXButton"
    }) {
        if axBool(assignBtn, "AXSelected") == true {
            return true
        }
        let help = axString(assignBtn, kAXHelpAttribute)
        if help.contains("切换到对话") || help.lowercased().contains("switch to chat") {
            return true
        }
    }
    if let composer = findComposerTextArea(win) {
        let desc = axString(composer, kAXDescriptionAttribute)
        if desc.contains("分配任务") || desc.localizedCaseInsensitiveContains("Assign") {
            return true
        }
    }
    let hasSwitchToChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil
    let switchToTaskItem = findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"])
    let hasEnabledSwitchToTask = switchToTaskItem.map { axBool($0, kAXEnabledAttribute) ?? true } ?? false
    if hasSwitchToChat && !hasEnabledSwitchToTask {
        return true
    }
    return false
}

/// 强制确保窗口切入任务模式并通过 UI 指纹核验。
@discardableResult
func ensureTaskModeActive(_ axApp: AXUIElement, _ win: AXUIElement, timeoutSec: Double = 3.0) -> Bool {
    if isTaskModeComposer(axApp, win) {
        return true
    }
    if let assignBtn = axFind(win, maxDepth: 16, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) {
        _ = axPress(assignBtn)
        if waitUntil(timeoutSec: timeoutSec, intervalMs: 80, cond: { isTaskModeComposer(axApp, win) }) {
            return true
        }
    }
    setAppMainWindowQuietly(win)
    if let swTask = findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"]) {
        _ = axPress(swTask)
        if waitUntil(timeoutSec: timeoutSec, intervalMs: 80, cond: { isTaskModeComposer(axApp, win) }) {
            return true
        }
    }
    return isTaskModeComposer(axApp, win)
}

/// 规范化本地路径（展开 ~、解析符号链接、去除末尾 /，保留根目录 "/"）。
func canonicalizePath(_ raw: String) -> String {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return "" }
    let expanded = (trimmed as NSString).expandingTildeInPath
    var resolved = (expanded as NSString).resolvingSymlinksInPath
    while resolved.count > 1 && resolved.hasSuffix("/") {
        resolved.removeLast()
    }
    return resolved
}

func findTaskFolderButton(_ win: AXUIElement) -> AXUIElement? {
    let content = findContentContainer(win)
    // 1. 优先精确匹配未绑定时的文件夹按钮（desc/help/title == "文件夹" / "Folder" / "Folders"）
    if let explicit = axFind(content, maxDepth: 20, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let vals = [
            axString(el, kAXDescriptionAttribute),
            axString(el, kAXHelpAttribute),
            axString(el, kAXTitleAttribute),
        ].map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        return vals.contains("文件夹") || vals.contains("folder") || vals.contains("folders")
    }) {
        return explicit
    }

    // 2. 历史槽位已绑定过目录时，定位输入栏中位于 附加/Attach 与 共享屏幕/tab_stop_model_selector 之间的按钮
    var searchRoot: AXUIElement = content
    if let composer = findComposerTextArea(win) {
        var cur: AXUIElement? = axParent(composer)
        for _ in 0..<6 {
            guard let node = cur else { break }
            let hasModelOrSend = axFind(node, maxDepth: 8, pred: { el in
                let ident = axString(el, "AXIdentifier")
                return ident == "tab_stop_model_selector" || ident == "send_button" || ident == "stop_button"
            }) != nil
            if hasModelOrSend {
                searchRoot = node
                break
            }
            cur = axParent(node)
        }
    }

    var buttons: [AXUIElement] = []
    axFindAll(searchRoot, maxDepth: 12, pred: { axString($0, kAXRoleAttribute) == "AXButton" }, out: &buttons)

    let excludedIds: Set<String> = [
        "tab_stop_model_selector",
        "mic_button",
        "stc_button",
        "send_button",
        "stop_button",
    ]

    func isAttachBtn(_ el: AXUIElement) -> Bool {
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let h = axString(el, kAXHelpAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        return d.contains("附加") || h.contains("附加") || t.contains("附加") ||
            d.contains("attach") || h.contains("attach") || t.contains("attach")
    }

    func isRightAnchorBtn(_ el: AXUIElement) -> Bool {
        let ident = axString(el, "AXIdentifier")
        if ident == "tab_stop_model_selector" { return true }
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let h = axString(el, kAXHelpAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        return d.contains("共享屏幕") || h.contains("共享屏幕") || t.contains("共享屏幕") ||
            d.contains("share screen") || h.contains("share screen") || t.contains("share screen")
    }

    func isExcludedBtn(_ el: AXUIElement) -> Bool {
        let ident = axString(el, "AXIdentifier")
        if excludedIds.contains(ident) ||
            ident.hasPrefix("chat-input-mode-") ||
            ident.hasPrefix("zero_state_") ||
            ident.hasPrefix("sidebar.") ||
            ident.lowercased().contains("tempchat") {
            return true
        }
        if isAttachBtn(el) || isRightAnchorBtn(el) {
            return true
        }
        let combined = [
            axString(el, kAXDescriptionAttribute),
            axString(el, kAXHelpAttribute),
            axString(el, kAXTitleAttribute),
        ].joined(separator: " ").lowercased()
        let noiseKeywords = [
            "选择模型", "choose model", "select model",
            "发送", "send", "停止", "stop",
            "新对话", "new chat", "临时对话", "temporary chat",
            "麦克风", "microphone", "语音", "voice",
            "工具", "tools", "deep research", "canvas",
            "复制", "copy", "编辑", "edit", "重做", "retry", "返回", "back",
        ]
        for kw in noiseKeywords {
            if combined.contains(kw) { return true }
        }
        return false
    }

    let attachIdx = buttons.firstIndex(where: isAttachBtn)
    let rightIdx = buttons.firstIndex(where: isRightAnchorBtn)
    if let aIdx = attachIdx, let rIdx = rightIdx, aIdx < rIdx {
        for idx in (aIdx + 1)..<rIdx {
            if !isExcludedBtn(buttons[idx]) {
                return buttons[idx]
            }
        }
    }
    return buttons.first(where: { btn in
        guard !isExcludedBtn(btn) else { return false }
        let label = [
            axString(btn, kAXTitleAttribute),
            axString(btn, kAXDescriptionAttribute),
            axString(btn, kAXHelpAttribute),
        ].joined().trimmingCharacters(in: .whitespacesAndNewlines)
        return !label.isEmpty
    })
}

func findTaskFolderMenu(_ win: AXUIElement) -> AXUIElement? {
    var menus: [AXUIElement] = []
    axFindAll(win, maxDepth: 16, pred: { axString($0, kAXRoleAttribute) == "AXMenu" }, out: &menus)
    if let exact = menus.first(where: { menu in
        axFind(menu, maxDepth: 6, pred: { el in
            let desc = axString(el, kAXDescriptionAttribute).lowercased()
            let title = axString(el, kAXTitleAttribute)
            let ident = axString(el, "AXIdentifier")
            return desc.contains("搜索文件夹") || desc.contains("search folders") ||
                ident == "performAction" || title.contains("添加新文件夹") || title.lowercased().contains("add new folder")
        }) != nil
    }) {
        return exact
    }
    return menus.first
}

func extractFolderMenuItemPath(_ item: AXUIElement) -> String {
    for attr in [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute] {
        let s = axString(item, attr).trimmingCharacters(in: .whitespacesAndNewlines)
        if s.hasPrefix("/") || s.hasPrefix("~") {
            return s
        }
    }
    var texts: [AXUIElement] = []
    axFindAll(item, maxDepth: 4, pred: { axString($0, kAXRoleAttribute) == "AXStaticText" }, out: &texts)
    for t in texts {
        for attr in [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute] {
            let s = axString(t, attr).trimmingCharacters(in: .whitespacesAndNewlines)
            if s.hasPrefix("/") || s.hasPrefix("~") {
                return s
            }
        }
    }
    return ""
}

/// 在任务模式输入栏通过真实 AXMenu 绑定目标目录（优先精确匹配，其次最深已关联祖先目录；未关联时收起菜单并报错，绝不点击添加新文件夹）。
func bindTaskFolderInComposer(_ win: AXUIElement, mountDir: String) -> (ok: Bool, boundPath: String?, error: String?) {
    let targetReal = canonicalizePath(mountDir)
    guard !targetReal.isEmpty else {
        return (false, nil, "任务模式目标目录为空")
    }
    guard let folderBtn = findTaskFolderButton(win) else {
        return (false, nil, "未在任务模式输入栏找到文件夹绑定按钮（无法绑定目录 \(targetReal)）")
    }

    _ = axPress(folderBtn)
    var menuEl: AXUIElement? = nil
    _ = waitUntil(timeoutSec: 2.0, intervalMs: 60) {
        if let m = findTaskFolderMenu(win) {
            menuEl = m
            return true
        }
        return false
    }
    guard let menu = menuEl else {
        return (false, nil, "点击任务模式文件夹按钮后未检测到关联目录弹窗菜单（目标目录 \(targetReal)）")
    }

    var menuItems: [AXUIElement] = []
    axFindAll(menu, maxDepth: 8, pred: { axString($0, kAXRoleAttribute) == "AXMenuItem" }, out: &menuItems)

    var candidates: [(el: AXUIElement, real: String)] = []
    for item in menuItems {
        let ident = axString(item, "AXIdentifier")
        let title = axString(item, kAXTitleAttribute)
        if ident == "performAction" || title.contains("添加新文件夹") || title.lowercased().contains("add new folder") {
            continue
        }
        let rawPath = extractFolderMenuItemPath(item)
        if rawPath.isEmpty { continue }
        let itemReal = canonicalizePath(rawPath)
        if itemReal.isEmpty || itemReal == "/" { continue }
        if itemReal == targetReal || targetReal.hasPrefix(itemReal + "/") {
            candidates.append((item, itemReal))
        }
    }

    candidates.sort { $0.real.count > $1.real.count }
    guard let best = candidates.first else {
        _ = axCancel(menu)
        _ = waitUntil(timeoutSec: 1.0, intervalMs: 50) { findTaskFolderMenu(win) == nil }
        return (
            false,
            nil,
            "目标目录 \(targetReal) 未在 Gemini.app 任务模式中关联，请先在 Gemini.app 设置 → 任务 → 关联的文件夹中添加该目录或其父目录"
        )
    }

    _ = axPress(best.el)
    if !waitUntil(timeoutSec: 1.5, intervalMs: 60, cond: { findTaskFolderMenu(win) == nil }) {
        if let residual = findTaskFolderMenu(win) {
            _ = axCancel(residual)
            _ = waitUntil(timeoutSec: 0.8, intervalMs: 50) { findTaskFolderMenu(win) == nil }
        }
    }
    usleep(150_000)
    return (true, best.real, nil)
}

// MARK: - Composer, Mode, Model & Tool Selectors

func findComposerTextArea(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 20) { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let desc = axString(el, kAXDescriptionAttribute)
        let help = axString(el, kAXHelpAttribute)
        if desc.contains("源代码编辑器") || desc.lowercased().contains("source editor") {
            return false
        }
        return desc.contains("分配任务") || desc.contains("接下来做什么") || desc.contains("问问") ||
            desc.contains("你想研究什么") || desc.contains("Assign") || desc.contains("Ask") ||
            desc.lowercased().contains("what do you want to research") ||
            desc.lowercased().contains("what's next") || help.contains("Gemini") || !desc.isEmpty
    } ?? axFind(win, maxDepth: 20) { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let desc = axString(el, kAXDescriptionAttribute)
        return !desc.contains("源代码编辑器") && !desc.lowercased().contains("source editor")
    }
}

func findSendButton(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 18) { axString($0, "AXIdentifier") == "send_button" }
}

func findStopButton(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 24) { axString($0, "AXIdentifier") == "stop_button" }
}

func findModelSelectorButton(_ win: AXUIElement) -> AXUIElement? {
    if let exact = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "tab_stop_model_selector" }) {
        return exact
    }
    return axFind(win, maxDepth: 18) { el in
        let role = axString(el, kAXRoleAttribute)
        guard role == "AXButton" || role == "AXPopUpButton" || role == "AXMenuButton" else { return false }
        let desc = axString(el, kAXDescriptionAttribute).lowercased()
        let help = axString(el, kAXHelpAttribute).lowercased()
        return desc.contains("选择模型") || desc.contains("choose model") || desc.contains("select model") ||
            help.contains("下一个模型") || help.contains("next model")
    }
}

func parseModelName(_ btn: AXUIElement) -> String {
    let raw = [
        axString(btn, kAXDescriptionAttribute),
        axString(btn, kAXTitleAttribute),
        axString(btn, kAXValueAttribute),
    ].first { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty } ?? ""
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return "" }
    let suffixes = ["，选择模型", ", 选择模型", "，Choose model", ", Choose model", "，Select model", ", Select model", "选择模型", "Choose model", "Select model"]
    for s in suffixes {
        if let r = trimmed.range(of: s, options: [.caseInsensitive]) {
            let head = String(trimmed[..<r.lowerBound]).trimmingCharacters(in: CharacterSet(charactersIn: " ,，\t\n"))
            if !head.isEmpty { return head }
        }
    }
    return trimmed
}

func readModelName(_ win: AXUIElement) -> String {
    guard let btn = findModelSelectorButton(win) else { return "" }
    return parseModelName(btn)
}

func selectModelFromCandidates(
    _ axApp: AXUIElement,
    _ win: AXUIElement,
    candidates: [String],
    isTaskMode: Bool = false
) -> (ok: Bool, actual: String, changed: Bool, startModel: String, seen: [String]) {
    let startModel = readModelName(win)
    if candidates.isEmpty {
        return (true, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
    }
    let effectiveCandidates: [String]
    if isTaskMode {
        var seenFamilies: Set<String> = []
        var deduped: [String] = []
        for raw in candidates {
            let fam = parseModelSpec(raw).family
            if fam.isEmpty || fam == "auto" || seenFamilies.contains(fam) {
                continue
            }
            seenFamilies.insert(fam)
            deduped.append(fam)
        }
        if deduped.isEmpty {
            return (false, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
        }
        effectiveCandidates = deduped
    } else {
        effectiveCandidates = candidates
    }
    if let primary = effectiveCandidates.first, modelMatchesTarget(startModel, target: primary, isTaskMode: isTaskMode) {
        return (true, startModel, false, startModel, [startModel])
    }
    guard let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) else {
        return (false, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
    }
    setAppMainWindowQuietly(win)

    var seen: [String] = startModel.isEmpty ? [] : [startModel]
    var cur = startModel
    var failedSpecs: [ModelSpec] = []

    for cand in effectiveCandidates {
        let candSpec = parseModelSpec(cand)
        if failedSpecs.contains(candSpec) {
            continue
        }
        if modelMatchesTarget(cur, target: cand, isTaskMode: isTaskMode) {
            return (true, cur, cur != startModel, startModel, seen)
        }
        let loopStart = cur
        var completedFullCycle = false
        for _ in 0..<16 {
            _ = axPress(nextItem)
            let prev = cur
            _ = waitUntil(timeoutSec: 1.2, intervalMs: 50) {
                let now = readModelName(win)
                if !now.isEmpty && now != prev {
                    cur = now
                    return true
                }
                return false
            }
            if !cur.isEmpty && !seen.contains(cur) { seen.append(cur) }
            if modelMatchesTarget(cur, target: cand, isTaskMode: isTaskMode) {
                return (true, cur, cur != startModel, startModel, seen)
            }
            if cur == loopStart {
                completedFullCycle = true
                break
            }
        }
        if completedFullCycle {
            failedSpecs.append(candSpec)
        }
    }
    return (false, cur, cur != startModel, startModel, seen)
}

func restoreModelIfChanged(_ axApp: AXUIElement, _ win: AXUIElement, originalModel: String) {
    guard !originalModel.isEmpty else { return }
    let cur = readModelName(win)
    if cur == originalModel { return }
    guard let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) else { return }
    setAppMainWindowQuietly(win)
    var now = cur
    for _ in 0..<16 {
        _ = axPress(nextItem)
        let prev = now
        _ = waitUntil(timeoutSec: 1.0, intervalMs: 50) {
            let m = readModelName(win)
            if !m.isEmpty && m != prev {
                now = m
                return true
            }
            return false
        }
        if now == originalModel { break }
    }
}

// MARK: - Split Panes, Content Extraction & Rate/Quota Detection

func findSplitPanes(_ win: AXUIElement) -> [AXUIElement] {
    guard let split = axFind(win, maxDepth: 4, pred: { axString($0, kAXRoleAttribute) == "AXSplitGroup" }) else {
        return []
    }
    return axChildren(split).filter { axString($0, kAXRoleAttribute) != "AXSplitter" }
}

func findSidebarContainer(_ win: AXUIElement) -> AXUIElement? {
    let panes = findSplitPanes(win)
    if panes.count >= 2 { return panes[0] }
    return nil
}

func findContentContainer(_ win: AXUIElement) -> AXUIElement {
    let panes = findSplitPanes(win)
    if panes.count >= 2, let last = panes.last { return last }
    return panes.first ?? win
}

func collectNonSidebarPanes(_ win: AXUIElement) -> [AXUIElement] {
    let panes = findSplitPanes(win)
    guard !panes.isEmpty else { return [win] }
    if panes.count == 1 { return panes }
    let nonSidebar = panes.filter { pane in
        let isSidebar = axFind(pane, maxDepth: 8, pred: { el in
            let id = axString(el, "AXIdentifier")
            let role = axString(el, kAXRoleAttribute)
            return id.hasPrefix("sidebar.conversation.") || id.hasPrefix("sidebar.") || role == "AXOutline"
        }) != nil
        return !isSidebar
    }
    if !nonSidebar.isEmpty { return nonSidebar }
    return Array(panes.dropFirst())
}

func collectNonSidebarContentTexts(_ win: AXUIElement, maxDepth: Int = 28) -> [String] {
    var allTexts: [String] = []
    for pane in collectNonSidebarPanes(win) {
        var paneTexts: [String] = []
        collectContentTexts(pane, maxDepth: maxDepth, out: &paneTexts)
        for raw in paneTexts {
            let cleaned = raw
                .replacingOccurrences(of: "\u{FFFC}", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !cleaned.isEmpty {
                allTexts.append(cleaned)
            }
        }
    }
    return allTexts
}

func hasCanvasEntryChip(_ win: AXUIElement) -> Bool {
    var roots = collectNonSidebarPanes(win)
    if !roots.contains(where: { CFEqual($0, win) }) {
        roots.append(win)
    }
    for root in roots {
        if axFind(root, maxDepth: 28, pred: { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button" || id == "canvas-panel-title" || id == "canvas-close-button"
        }) != nil {
            return true
        }
    }
    return false
}

func isUiChromeNoise(_ raw: String, winTitle: String = "") -> Bool {
    let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if t.isEmpty { return true }
    let strippedObj = t.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
    if strippedObj.isEmpty { return true }
    let low = t.lowercased()
    let fixedNoise: Set<String> = [
        "发起新对话",
        "new chat",
        "临时对话",
        "temporary chat",
        "有可用更新",
        "update available",
        "gemini 是一款 ai 工具，其回答未必正确无误。",
        "gemini is an ai tool and its responses may not always be accurate.",
        "gemini may display inaccurate info",
    ]
    if fixedNoise.contains(low) { return true }
    if t.contains("临时对话不会显示在") || low.contains("temporary chats won't appear") ||
        t.contains("回答未必正确无误") || low.contains("responses may not always be accurate") {
        return true
    }
    let wt = winTitle.trimmingCharacters(in: .whitespacesAndNewlines)
    if !wt.isEmpty {
        if t == wt { return true }
        let prefixes = ["Gemini - ", "Gemini — ", "Gemini – "]
        for p in prefixes where wt.hasPrefix(p) {
            let bare = String(wt.dropFirst(p.count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !bare.isEmpty && t == bare { return true }
        }
    }
    return false
}

func countCopyButtons(_ win: AXUIElement) -> Int {
    var btns: [AXUIElement] = []
    axFindAll(findContentContainer(win), maxDepth: 22, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let id = axString(el, "AXIdentifier")
        return id == "copy-button" || id == "thumb-up-unselected" || id == "thumb-up-selected"
    }, out: &btns)
    // 每个已完成的回答同时渲染 copy-button 与 thumb-up；以 copy-button 为主、无 copy-button 时退回 thumb-up 计数
    let copyCount = btns.filter { axString($0, "AXIdentifier") == "copy-button" }.count
    return copyCount > 0 ? copyCount : btns.count
}

func collectContentTexts(
    _ el: AXUIElement,
    maxDepth: Int = 22,
    depth: Int = 0,
    skipEl: AXUIElement? = nil,
    includeHeadings: Bool = false,
    out: inout [String]
) {
    if depth > maxDepth { return }
    if let skip = skipEl, CFEqual(el, skip) { return }
    let role = axString(el, kAXRoleAttribute)
    if role == "AXOutline" || role == "AXTextArea" { return }
    if role == "AXStaticText" || (includeHeadings && role == "AXHeading") {
        let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
        if !picked.isEmpty { out.append(picked) }
    }
    for c in axChildren(el) {
        collectContentTexts(c, maxDepth: maxDepth, depth: depth + 1, skipEl: skipEl, includeHeadings: includeHeadings, out: &out)
    }
}

/// 按文档树顺序提取右侧内容区最后一轮用户提问 (AXHeading) 之后的全部完整助手段落文本，并标注是否检测到提问头。
func extractLatestAssistantTurn(_ win: AXUIElement) -> (text: String?, sawHeading: Bool) {
    let root = findContentContainer(win)
    let winTitle = axString(win, kAXTitleAttribute)
    var currentTurn: [String] = []
    var sawHeading = false

    func walk(_ el: AXUIElement, _ depth: Int) {
        if depth > 24 { return }
        let role = axString(el, kAXRoleAttribute)
        if role == "AXOutline" || role == "AXTextArea" { return }
        if role == "AXHeading" {
            let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let headingTxt = !v.isEmpty ? v : d
            if !headingTxt.isEmpty && !isUiChromeNoise(headingTxt, winTitle: winTitle) {
                sawHeading = true
                currentTurn.removeAll()
            }
        } else if role == "AXStaticText" {
            let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
            if !picked.isEmpty && !isUiChromeNoise(picked, winTitle: winTitle) {
                currentTurn.append(picked)
            }
        }
        for c in axChildren(el) {
            walk(c, depth + 1)
        }
    }
    walk(root, 0)
    guard sawHeading || !currentTurn.isEmpty else { return (nil, false) }
    let joined = currentTurn.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    return (joined.isEmpty ? nil : joined, sawHeading)
}

func extractLatestAssistantTurnText(_ win: AXUIElement) -> String? {
    return extractLatestAssistantTurn(win).text
}

func detectRateLimitOrQuota(_ text: String) -> (rateLimited: Bool, quotaExhausted: Bool) {
    let low = text.lowercased()
    let rl = low.contains("too many requests") || text.contains("短时间内请求次数过多")
    let qe = low.contains("reached your usage limit") || low.contains("reached your current usage limit") ||
        text.contains("已达到用量限额") || text.contains("已达到当前用量限额")
    return (rl, qe)
}

func detectRateLimitOrQuotaFromNodes(_ nodes: [String]) -> (rateLimited: Bool, quotaExhausted: Bool) {
    let nonEmpty = nodes.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    guard !nonEmpty.isEmpty, nonEmpty.count <= 4 else { return (false, false) }
    var rl = false
    var qe = false
    for node in nonEmpty where node.count <= 240 {
        let f = detectRateLimitOrQuota(node)
        if f.rateLimited { rl = true }
        if f.quotaExhausted { qe = true }
    }
    return (rl, qe)
}

/// 检测 Gemini.app 内容区是否弹出服务端回合错误卡片 (id="chat.failedTurnErrorView")，并可按需点击“返回”清理死锁卡片。
func inspectFailedTurnError(_ win: AXUIElement, dismissIfPresent: Bool = false) -> (present: Bool, message: String?, dismissed: Bool) {
    var errNodes: [AXUIElement] = []
    for pane in collectNonSidebarPanes(win) {
        axFindAll(pane, maxDepth: 28, pred: { axString($0, "AXIdentifier") == "chat.failedTurnErrorView" }, out: &errNodes)
    }
    guard !errNodes.isEmpty else {
        return (false, nil, false)
    }

    var rawTexts: [String] = []
    var backBtn: AXUIElement? = nil
    for node in errNodes {
        let role = axString(node, kAXRoleAttribute)
        if role == "AXStaticText" {
            let v = axString(node, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(node, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(node, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
            if !picked.isEmpty && picked.lowercased() != "warning" && !rawTexts.contains(picked) {
                rawTexts.append(picked)
            }
        } else if role == "AXButton" && backBtn == nil {
            let d = axString(node, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(node, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let dl = d.lowercased()
            let tl = t.lowercased()
            if d == "返回" || t == "返回" || dl == "back" || tl == "back" || dl == "dismiss" || tl == "dismiss" {
                backBtn = node
            }
        }
    }

    // 去除被其他更长复合提示包含的短重复片段，保留最完整错误原文
    let cleanedTexts = rawTexts.filter { cand in
        !rawTexts.contains(where: { other in other.count > cand.count && other.contains(cand) })
    }
    let errMsg = (cleanedTexts.isEmpty ? rawTexts : cleanedTexts).joined(separator: " / ")

    var dismissed = false
    if dismissIfPresent, let btn = backBtn {
        _ = axPress(btn)
        dismissed = waitUntil(timeoutSec: 2.0, intervalMs: 80) {
            var left: [AXUIElement] = []
            for pane in collectNonSidebarPanes(win) {
                axFindAll(pane, maxDepth: 28, pred: { axString($0, "AXIdentifier") == "chat.failedTurnErrorView" }, out: &left)
            }
            return left.isEmpty
        }
    }
    return (true, errMsg.isEmpty ? nil : errMsg, dismissed)
}

func dismissBackupCardIfPresent(_ win: AXUIElement) -> Bool {
    var groups: [AXUIElement] = []
    axFindAll(win, maxDepth: 16, pred: { axString($0, kAXRoleAttribute) == "AXGroup" }, out: &groups)
    for g in groups {
        var texts: [String] = []
        collectContentTexts(g, maxDepth: 3, out: &texts)
        let joined = texts.joined(separator: " ")
        let isBackup = joined.contains("无法完成备份") || joined.contains("备份上限") ||
            joined.lowercased().contains("continue without a backup")
        if isBackup {
            if let contBtn = axFind(g, maxDepth: 4, pred: { el in
                guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
                let id = axString(el, "AXIdentifier")
                let d = axString(el, kAXDescriptionAttribute)
                return id == "tab_stop_继续" || id == "tab_stop_Continue" || d == "继续" || d == "Continue"
            }) {
                _ = axPress(contBtn)
                usleep(300_000)
                return true
            }
        }
    }
    return false
}

func writeAndSendPrompt(_ win: AXUIElement, prompt: String) -> (ok: Bool, backupSkipped: Bool, maybeSent: Bool, error: String?) {
    guard let ta = findComposerTextArea(win) else {
        return (false, false, false, "未找到 Gemini.app 输入框(AXTextArea)")
    }
    var writeOk = false
    for _ in 0..<2 {
        let err = AXUIElementSetAttributeValue(ta, kAXValueAttribute as CFString, prompt as CFTypeRef)
        usleep(180_000)
        let rb = axString(ta, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        if err == .success && !rb.isEmpty {
            writeOk = true
            break
        }
        usleep(150_000)
    }
    guard writeOk else {
        return (false, false, false, "后台写入 AXValue 失败，请检查辅助功能授权")
    }

    let sendReady = waitUntil(timeoutSec: 3.0, intervalMs: 60) {
        guard let sb = findSendButton(win) else { return false }
        return axBool(sb, kAXEnabledAttribute) ?? false
    }
    guard sendReady, let sendBtn = findSendButton(win) else {
        return (false, false, false, "未找到可用的发送按钮(send_button)")
    }

    _ = axPress(sendBtn)
    usleep(350_000)
    let backupSkipped = dismissBackupCardIfPresent(win)

    let submitted = waitUntil(timeoutSec: 6.0, intervalMs: 100) {
        if findStopButton(win) != nil { return true }
        if let ta2 = findComposerTextArea(win) {
            return axString(ta2, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return true
    }
    if !submitted {
        return (false, backupSkipped, true, "点击发送后输入框未清空（MAYBE_SENT），为防止重复发送已停止重试")
    }
    return (true, backupSkipped, false, nil)
}

// MARK: - Deep Research & Canvas Native Controls

func isDeepResearchToolActive(_ win: AXUIElement) -> Bool {
    if let ta = findComposerTextArea(win) {
        let desc = axString(ta, kAXDescriptionAttribute)
        if desc.contains("你想研究什么") || desc.lowercased().contains("what do you want to research") {
            return true
        }
    }
    return axFind(win, maxDepth: 16, pred: { el in
        let d = axString(el, kAXDescriptionAttribute)
        let t = axString(el, kAXTitleAttribute)
        return (d.contains("移除工具") || d.contains("移除此选择") || d.lowercased().contains("remove tool")) &&
            (d.lowercased().contains("deep research") || t.lowercased().contains("deep research") || d.contains("研究") || t.contains("研究"))
    }) != nil
}

func activateDeepResearchTool(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    if isDeepResearchToolActive(win) { return true }

    // 优先在输入栏区域查找附加/工具按钮
    if let attachBtn = axFind(win, maxDepth: 18, pred: { el in
        let role = axString(el, kAXRoleAttribute)
        guard role == "AXButton" || role == "AXMenuButton" || role == "AXPopUpButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        let h = axString(el, kAXHelpAttribute).lowercased()
        let id = axString(el, "AXIdentifier").lowercased()
        return d == "附加" || d == "attach" || d.contains("工具") || d.contains("tools") ||
            t.contains("deep research") || h.contains("deep research") || id.contains("tool_picker")
    }) {
        _ = axPress(attachBtn)
        usleep(350_000)

        let searchRoots: [AXUIElement] = [win, axApp]
        for root in searchRoots {
            if let drItem = axFind(root, maxDepth: 16, pred: { el in
                let role = axString(el, kAXRoleAttribute)
                guard role == "AXMenuItem" || role == "AXButton" || role == "AXCheckBox" || role == "AXRow" else { return false }
                let t = axString(el, kAXTitleAttribute).lowercased()
                let d = axString(el, kAXDescriptionAttribute).lowercased()
                return t.contains("deep research") || d.contains("deep research") ||
                    t.contains("深度研究") || d.contains("深度研究") || t == "研究"
            }) {
                _ = axPress(drItem)
                let ok = waitUntil(timeoutSec: 3.0, intervalMs: 100) { isDeepResearchToolActive(win) }
                if ok { return true }
            }
        }
    }

    if let menuDr = findMenuItem(axApp, titles: ["Deep Research", "深度研究"]) {
        _ = axPress(menuDr)
        return waitUntil(timeoutSec: 3.0, intervalMs: 100) { isDeepResearchToolActive(win) }
    }
    return isDeepResearchToolActive(win)
}

private func isPermanentResearchChromeIdentifier(_ rawId: String) -> Bool {
    let id = rawId.trimmingCharacters(in: .whitespacesAndNewlines)
    if id.isEmpty { return false }
    let low = id.lowercased()
    if low.hasPrefix("sidebar.") || low == "sidebar_toggle" { return true }
    if low == "send_button" || low == "stop_button" || low == "mic_button" { return true }
    if low == "thinkingbubbleheader" || low.contains("thinkingbubble") { return true }
    if low == "copy-button" || low.hasPrefix("thumb-") || low.hasPrefix("chat-input-mode-") { return true }
    if low == "canvas-close-button" || low == "new_chat" || low == "new-chat" { return true }
    return false
}

private func axFindInResearchContent(_ root: AXUIElement, maxDepth: Int, depth: Int = 0, pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if depth > maxDepth { return nil }
    let role = axString(root, kAXRoleAttribute)
    if role == "AXOutline" || role == "AXTextArea" { return nil }
    let ident = axString(root, "AXIdentifier")
    if ident.hasPrefix("sidebar.") { return nil }
    if pred(root) { return root }
    for c in axChildren(root) {
        if let found = axFindInResearchContent(c, maxDepth: maxDepth, depth: depth + 1, pred: pred) {
            return found
        }
    }
    return nil
}

private func collectResearchControlLabels(_ el: AXUIElement) -> [String] {
    var labels: [String] = []
    func add(_ raw: String) {
        let cleaned = raw
            .replacingOccurrences(of: "\u{FFFC}", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleaned.isEmpty && !labels.contains(cleaned) {
            labels.append(cleaned)
        }
    }
    add(axString(el, kAXTitleAttribute))
    add(axString(el, kAXDescriptionAttribute))
    add(axString(el, kAXValueAttribute))
    add(axString(el, kAXHelpAttribute))
    var staticTexts: [AXUIElement] = []
    axFindAll(el, maxDepth: 4, pred: { node in
        !CFEqual(node, el) && axString(node, kAXRoleAttribute) == "AXStaticText"
    }, out: &staticTexts)
    for st in staticTexts {
        add(axString(st, kAXValueAttribute))
        add(axString(st, kAXTitleAttribute))
        add(axString(st, kAXDescriptionAttribute))
    }
    return labels
}

private func findDeepResearchActionButton(
    _ win: AXUIElement,
    idExact: Set<String>,
    idSubstrings: [String],
    labelTokens: [String]
) -> AXUIElement? {
    let escapeTokens = ["without", "不使用", "try again", "重试", "取消", "cancel", "移除", "remove"]
    var roots = collectNonSidebarPanes(win)
    if !roots.contains(where: { CFEqual($0, win) }) {
        roots.append(win)
    }

    func matchesControl(_ el: AXUIElement, allowGroup: Bool) -> Bool {
        guard axBool(el, kAXEnabledAttribute) != false else { return false }
        let id = axString(el, "AXIdentifier").trimmingCharacters(in: .whitespacesAndNewlines)
        if isPermanentResearchChromeIdentifier(id) { return false }

        let role = axString(el, kAXRoleAttribute)
        if role == "AXButton" || role == "AXLink" {
            if allowGroup { return false }
        } else if allowGroup && role == "AXGroup" {
            guard axActionNames(el).contains(kAXPressAction) else { return false }
            let hasChildButton = axFind(el, maxDepth: 4, pred: { child in
                !CFEqual(child, el) && axString(child, kAXRoleAttribute) == "AXButton"
            }) != nil
            if hasChildButton { return false }
        } else {
            return false
        }

        let labels = collectResearchControlLabels(el)
        let idLow = id.lowercased()
        let combinedLow = (labels + [id]).joined(separator: " ").lowercased()
        if escapeTokens.contains(where: { combinedLow.contains($0) }) { return false }

        if idExact.contains(idLow) || idSubstrings.contains(where: { idLow.contains($0) }) {
            return true
        }
        guard !labels.isEmpty else { return false }
        let joined = labels.joined(separator: " ")
        guard joined.count <= 80 else { return false }
        for lbl in labels where lbl.count <= 40 {
            let low = lbl.lowercased()
            if labelTokens.contains(where: { low == $0 || low.contains($0) }) {
                return true
            }
        }
        return false
    }

    for root in roots {
        if let btn = axFindInResearchContent(root, maxDepth: 34, pred: { matchesControl($0, allowGroup: false) }) {
            return btn
        }
        if let grp = axFindInResearchContent(root, maxDepth: 34, pred: { matchesControl($0, allowGroup: true) }) {
            return grp
        }
    }
    return nil
}

func findStartResearchButton(_ win: AXUIElement) -> AXUIElement? {
    return findDeepResearchActionButton(
        win,
        idExact: ["tab_stop_开始研究", "tab_stop_start research"],
        idSubstrings: ["start_research", "start-research"],
        labelTokens: ["开始研究", "启动研究", "立即开始研究", "start research", "begin research", "start deep research"]
    )
}

func findEditPlanButton(_ win: AXUIElement) -> AXUIElement? {
    return findDeepResearchActionButton(
        win,
        idExact: ["tab_stop_修改计划", "tab_stop_edit plan"],
        idSubstrings: ["edit_plan", "edit-plan"],
        labelTokens: ["修改计划", "编辑计划", "调整计划", "edit plan", "modify plan", "revise plan"]
    )
}

func isDeepResearchStillRunning(_ win: AXUIElement) -> Bool {
    if findStopButton(win) != nil { return true }
    // 若确认卡片的「开始研究」按钮仍可见且无 stop_button，说明处于待确认态而非研究中，避免计划正文含“预计需要/个网站”误判运行中
    if findStartResearchButton(win) != nil { return false }
    let texts = collectNonSidebarContentTexts(win, maxDepth: 28)
    let shortTail = texts
        .suffix(10)
        .filter { $0.count <= 160 }
        .joined(separator: " ")
        .lowercased()
    if shortTail.contains("正在研究网站") ||
        shortTail.contains("正在研究") ||
        shortTail.contains("预计需要") ||
        shortTail.contains("正在加载研究计划") ||
        shortTail.contains("正在生成研究计划") ||
        shortTail.contains("researching") ||
        shortTail.contains("estimating time") ||
        shortTail.contains("loading research plan") ||
        shortTail.contains("generating research plan") {
        return true
    }
    if !hasCanvasEntryChip(win) && shortTail.contains("个网站") {
        return true
    }
    return false
}

func extractDeepResearchPlanText(_ win: AXUIElement) -> String {
    let winTitle = axString(win, kAXTitleAttribute)
    let isolatedChipNoise: Set<String> = [
        "研究",
        "research",
        "deep research",
        "深度研究",
    ]
    let rawNodes = collectNonSidebarContentTexts(win, maxDepth: 32)
    let filtered = rawNodes.filter { raw in
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { return false }
        if isUiChromeNoise(t, winTitle: winTitle) { return false }
        if isolatedChipNoise.contains(t.lowercased()) { return false }
        return true
    }
    return filtered.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
}

private func isStartResearchTriggered(_ win: AXUIElement) -> Bool {
    if inspectFailedTurnError(win, dismissIfPresent: false).present { return false }
    if findStopButton(win) != nil { return true }
    if hasCanvasEntryChip(win) { return true }
    if isDeepResearchStillRunning(win) { return true }
    if findStartResearchButton(win) == nil { return true }
    return false
}

/// 三级闭环校验触发 Deep Research「开始研究」：
/// Step 1: setAppMainWindowQuietly + axPress 等待 3.0s 校验生效；
/// Step 2: 重抓按钮句柄设焦点再 axPress / 子元素 axPress 等待 3.5s；
/// Step 3: 官方 confirmButtonQuery 协议级保底发送 "开始研究" 等待 5.0s。
func triggerStartResearchWithVerification(_ win: AXUIElement, initialButton: AXUIElement) -> (started: Bool, method: String, error: String?) {
    // Step 1: 主句柄无焦点静默按压 + 3.0s 生效校验
    setAppMainWindowQuietly(win)
    _ = axPress(initialButton)
    _ = waitUntil(timeoutSec: 3.0, intervalMs: 120) {
        isStartResearchTriggered(win) || inspectFailedTurnError(win, dismissIfPresent: false).present
    }
    if isStartResearchTriggered(win) {
        return (true, "ax_press_primary", nil)
    }
    if inspectFailedTurnError(win, dismissIfPresent: false).present {
        return (false, "failed_turn_error", nil)
    }

    // Step 2: 重抓按钮句柄设焦点再 axPress / 子元素 axPress + 3.5s 生效校验
    if let freshBtn = findStartResearchButton(win) {
        setAppMainWindowQuietly(win)
        _ = AXUIElementSetAttributeValue(freshBtn, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        usleep(120_000)
        _ = axPress(freshBtn)
        _ = waitUntil(timeoutSec: 1.5, intervalMs: 120) {
            isStartResearchTriggered(win) || inspectFailedTurnError(win, dismissIfPresent: false).present
        }
        if isStartResearchTriggered(win) {
            return (true, "ax_press_refetched_focused", nil)
        }
        if inspectFailedTurnError(win, dismissIfPresent: false).present {
            return (false, "failed_turn_error", nil)
        }

        var childPressables: [AXUIElement] = []
        axFindAll(freshBtn, maxDepth: 3, pred: { child in
            guard !CFEqual(child, freshBtn) else { return false }
            let r = axString(child, kAXRoleAttribute)
            return r == "AXButton" || r == "AXLink" || axActionNames(child).contains(kAXPressAction)
        }, out: &childPressables)
        for child in childPressables.prefix(3) {
            _ = axPress(child)
            usleep(150_000)
            if isStartResearchTriggered(win) {
                return (true, "ax_press_child_fallback", nil)
            }
        }
        _ = waitUntil(timeoutSec: 2.0, intervalMs: 120) {
            isStartResearchTriggered(win) || inspectFailedTurnError(win, dismissIfPresent: false).present
        }
        if isStartResearchTriggered(win) {
            return (true, "ax_press_refetched_focused", nil)
        }
        if inspectFailedTurnError(win, dismissIfPresent: false).present {
            return (false, "failed_turn_error", nil)
        }
    } else if isStartResearchTriggered(win) {
        return (true, "ax_press_primary_delayed", nil)
    }

    // Step 3: 官方 confirmButtonQuery 协议保底发送 "开始研究" + 5.0s 生效校验
    let fallbackSend = writeAndSendPrompt(win, prompt: "开始研究")
    if fallbackSend.ok {
        _ = waitUntil(timeoutSec: 5.0, intervalMs: 150) {
            isStartResearchTriggered(win) || inspectFailedTurnError(win, dismissIfPresent: false).present
        }
    }
    if isStartResearchTriggered(win) {
        return (true, "confirm_query_fallback", nil)
    }
    if inspectFailedTurnError(win, dismissIfPresent: false).present {
        return (false, "failed_turn_error", nil)
    }
    return (
        false,
        "failed",
        "已尝试三级闭环触发 Deep Research「开始研究」（axPress -> 设焦点重抓/子元素 axPress -> confirmButtonQuery 发送「开始研究」），但未检测到研究启动"
    )
}

func extractCanvasContent(_ win: AXUIElement, preferCode: Bool) -> (content: String?, mode: String?) {
    // 1. 若右侧 Canvas 尚未打开，点击 canvas-entry-chip 或 canvas-open-button 展开
    let hasCanvasPanel = axFind(win, maxDepth: 24, pred: { el in
        let id = axString(el, "AXIdentifier")
        return id == "canvas-panel-title" || id == "canvas-close-button"
    }) != nil

    if !hasCanvasPanel {
        if let entry = axFind(win, maxDepth: 28, pred: { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button"
        }) {
            _ = axPress(entry)
            _ = waitUntil(timeoutSec: 4.0, intervalMs: 120) {
                axFind(win, maxDepth: 24, pred: { el in
                    let id = axString(el, "AXIdentifier")
                    return id == "canvas-panel-title" || id == "canvas-close-button"
                }) != nil
            }
            usleep(250_000)
        }
    }

    var actualMode = "document"
    if preferCode {
        if let codeBtn = axFind(win, maxDepth: 18, pred: { el in
            let id = axString(el, "AXIdentifier")
            let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            return id == "canvas-code-button" || t == "代码" || t.lowercased() == "code" || d == "代码" || d.lowercased() == "code"
        }) {
            _ = axPress(codeBtn)
            usleep(350_000)
            actualMode = "code"
        } else if let toggleBtn = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "canvas-code-preview-toggle" }) {
            _ = axPress(toggleBtn)
            usleep(350_000)
            actualMode = "code"
        }
    }

    var extracted: String? = nil

    // 2. 优先读取 Canvas 源码编辑器（Source editor / 源代码编辑器）
    if let editor = axFind(win, maxDepth: 22, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let d = axString(el, kAXDescriptionAttribute)
        let h = axString(el, kAXHelpAttribute)
        return d.contains("源代码编辑器") || d.lowercased().contains("source editor") || h.lowercased().contains("source")
    }) {
        let val = axString(editor, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        if !val.isEmpty {
            extracted = val
            actualMode = "code"
        }
    }

    // 3. 回退：定位包含 canvas-panel-title 或 canvas-close-button 的右侧面板读取全部静态文本
    if extracted == nil {
        if let closeBtn = axFind(win, maxDepth: 24, pred: { axString($0, "AXIdentifier") == "canvas-close-button" }) {
            var panel = axParent(closeBtn)
            for _ in 0..<4 {
                guard let cur = panel, !CFEqual(cur, win) else { break }
                var texts: [String] = []
                collectContentTexts(cur, maxDepth: 28, out: &texts)
                let joined = texts.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
                if joined.count >= 40 {
                    extracted = joined
                    break
                }
                panel = axParent(cur)
            }
        }
    }

    // 4. 提取完成后点击 canvas-close-button 收起面板保持界面整洁
    if let closeBtn = axFind(win, maxDepth: 24, pred: { axString($0, "AXIdentifier") == "canvas-close-button" }) {
        _ = axPress(closeBtn)
        usleep(180_000)
    }

    return (extracted, extracted == nil ? nil : actualMode)
}

// MARK: - Confirmation Card Extraction, Detail Auto-Expand & Verified Approve/Deny

func matchToolConfirmationTitle(_ text: String) -> String? {
    let patterns = [
        #"^要运行\s*[“「『"]([^”」』"\r\n]+)[”」』"]\s*吗\s*[?？]$"#,
        #"^(?:Do you want to run|Run)\s+[“"]([^”"\r\n]+)[”"]\s*[?？]$"#,
    ]
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    for pat in patterns {
        if let rx = try? NSRegularExpression(pattern: pat, options: [.caseInsensitive]),
           let m = rx.firstMatch(in: trimmed, range: NSRange(trimmed.startIndex..., in: trimmed)),
           let r = Range(m.range(at: 1), in: trimmed) {
            return String(trimmed[r])
        }
    }
    return nil
}

func matchConfirmationCardCategory(_ text: String) -> (category: String, toolName: String?)? {
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty, trimmed.count <= 220 else { return nil }
    if let tool = matchToolConfirmationTitle(trimmed) {
        return ("tool", tool)
    }
    let low = trimmed.lowercased()

    // 7. 外发消息确认（Apple 信息 / Mail）
    if (trimmed.contains("信息") && trimmed.contains("发送此消息")) ||
        trimmed.contains("使用 Apple 的") && trimmed.contains("发送") ||
        low.contains("send message via messages") ||
        low.contains("send this message") ||
        trimmed.contains("发送邮件") ||
        low.contains("send this email") {
        return ("outbound_message", nil)
    }

    // 8a. 支付结账
    if low.contains("google pay") || low.contains("google wallet") ||
        low.contains("check out") || trimmed.contains("结账") || trimmed.contains("购买授权") {
        return ("payment_checkout", nil)
    }

    // 8b. 账号身份 2FA 验证
    if trimmed.contains("验证你的身份") || low.contains("verify it's you") || low.contains("verify it’s you") ||
        trimmed.contains("共享密码") {
        return ("auth_2fa", nil)
    }

    // 8c. 用户 UI 删除/移除/重置管理确认框
    if trimmed.contains("要删除此对话吗") || low.contains("delete this conversation") ||
        trimmed.contains("移除关联文件夹") || low.contains("remove associated folder") || low.contains("remove folder") ||
        trimmed.contains("重置 MCP") || low.contains("reset mcp") ||
        trimmed.contains("停止任务") || low.contains("stop task") {
        return ("user_ui_dialog", nil)
    }

    // 4. 精确备份降级
    if trimmed.contains("无法完成备份") || trimmed.contains("备份上限") || low.contains("continue without a backup") {
        return ("backup_fallback", nil)
    }

    // 2. 文件夹访问与控制授权
    if (trimmed.contains("允许") && trimmed.contains("访问") && (trimmed.contains("文件") || trimmed.contains("文件夹"))) ||
        low.contains("allow gemini to access files") ||
        low.contains("allow access to") ||
        trimmed.hasPrefix("查看和控制") ||
        low.hasPrefix("view and control") {
        return ("folder_access", nil)
    }

    // 3a. 网络 / 浏览器 / Canvas 代码预览
    if (trimmed.contains("允许") && (trimmed.contains("访问网络") || trimmed.contains("访问网站") || trimmed.contains("浏览器"))) ||
        low.contains("access the network") || low.contains("network access") ||
        trimmed.contains("Canvas 代码预览") || low.contains("canvas code preview") ||
        low.contains("canvas preview") || low.contains("run canvas") {
        return ("network_canvas", nil)
    }

    // 3b. MCP / Computer Use 确认
    if low.contains("computer use") || trimmed.contains("控制你的电脑") || low.contains("control your computer") ||
        ((trimmed.contains("MCP") || low.contains("mcp")) && (trimmed.contains("启动") || trimmed.contains("连接") || trimmed.contains("允许") || low.contains("start") || low.contains("connect") || low.contains("allow"))) {
        return ("mcp_computer_use", nil)
    }

    return nil
}

func isAlwaysAllowButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let id = axString(el, "AXIdentifier")
    if id == "tab_stop_始终允许" || id.lowercased() == "tab_stop_always allow" { return true }
    let labels = [
        axString(el, kAXTitleAttribute),
        axString(el, kAXDescriptionAttribute),
    ].map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
    for lbl in labels where !lbl.isEmpty {
        if lbl.contains("不允许") || lbl.contains("don't allow") || lbl.contains("don’t allow") {
            return false
        }
        if lbl == "始终允许" || lbl == "always allow" || lbl == "allow always" ||
            lbl == "全部允许" || lbl.hasPrefix("始终允许") || lbl.hasPrefix("always allow") {
            return true
        }
    }
    return false
}

func isAllowOnceButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    if isAlwaysAllowButton(el) { return false }
    let id = axString(el, "AXIdentifier")
    if id == "tab_stop_允许" || id == "tab_stop_Allow" ||
        id == "tab_stop_允许一次" || id.lowercased() == "tab_stop_allow once" {
        return true
    }
    let labels = [
        axString(el, kAXTitleAttribute),
        axString(el, kAXDescriptionAttribute),
    ].map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
    let exactAllowed: Set<String> = [
        "允许", "allow", "允许一次", "allow once",
        "仅允许这一次", "仅这一次", "allow this time", "本次允许",
    ]
    for lbl in labels where !lbl.isEmpty {
        if lbl.contains("不允许") || lbl.contains("don't allow") || lbl.contains("don’t allow") {
            return false
        }
        if exactAllowed.contains(lbl) {
            return true
        }
    }
    return false
}

func isContinueButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let id = axString(el, "AXIdentifier")
    if id == "tab_stop_继续" || id.lowercased() == "tab_stop_continue" { return true }
    let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return t == "继续" || t == "continue" || d == "继续" || d == "continue"
}

func isDenyButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let id = axString(el, "AXIdentifier")
    if id == "tab_stop_拒绝" || id == "tab_stop_不允许" ||
        id.lowercased() == "tab_stop_deny" || id.lowercased() == "tab_stop_don't allow" {
        return true
    }
    let labels = [
        axString(el, kAXTitleAttribute),
        axString(el, kAXDescriptionAttribute),
    ].map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
    let exactDenied: Set<String> = [
        "拒绝", "不允许", "deny", "don't allow", "don’t allow", "do not allow", "decline", "reject",
    ]
    return labels.contains { exactDenied.contains($0) }
}

func isAllowButton(_ el: AXUIElement) -> Bool {
    return isAllowOnceButton(el) || isAlwaysAllowButton(el)
}

func isCardActionButton(_ el: AXUIElement) -> Bool {
    if isAllowButton(el) || isContinueButton(el) || isDenyButton(el) { return true }
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let labels = [t, d]
    let keywords = ["取消", "cancel", "结账", "check out", "登录", "sign in", "验证", "verify", "购买", "pay", "删除", "delete", "移除", "remove", "重置", "reset", "停止", "stop"]
    return labels.contains { lbl in
        !lbl.isEmpty && keywords.contains(where: { lbl == $0 || lbl.contains($0) })
    }
}

func isExpandDetailsControl(_ el: AXUIElement) -> Bool {
    let role = axString(el, kAXRoleAttribute)
    if role == "AXDisclosureTriangle" {
        guard axBool(el, kAXEnabledAttribute) ?? true else { return false }
        if let expanded = axBool(el, kAXValueAttribute) {
            return !expanded
        }
        return axString(el, kAXValueAttribute) == "0"
    }
    guard (role == "AXButton" || role == "AXLink" || role == "AXCheckBox"),
          axBool(el, kAXEnabledAttribute) == true else { return false }
    if isAllowButton(el) || isContinueButton(el) || isDenyButton(el) { return false }
    let combined = [
        axString(el, kAXTitleAttribute),
        axString(el, kAXDescriptionAttribute),
        axString(el, kAXHelpAttribute),
    ].map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.joined(separator: " ")
    guard !combined.isEmpty else { return false }
    let collapseWords = ["隐藏", "收起", "hide", "collapse", "show less", "less details"]
    if collapseWords.contains(where: { combined.contains($0) }) {
        return false
    }
    let expandWords = [
        "显示详情", "查看详情", "展开详情", "展开", "显示更多", "显示命令", "显示代码",
        "show details", "view details", "more details", "expand", "show more", "show command", "show code",
    ]
    return expandWords.contains(where: { combined.contains($0) })
}

func expandCollapsedCardDetails(_ container: AXUIElement) -> Bool {
    var controls: [AXUIElement] = []
    axFindAll(container, maxDepth: 6, pred: isExpandDetailsControl, out: &controls)
    guard !controls.isEmpty else { return false }
    var expandedAny = false
    for ctrl in controls.prefix(3) {
        if axPress(ctrl) == .success {
            expandedAny = true
        }
    }
    if expandedAny {
        usleep(220_000)
    }
    return expandedAny
}

func inspectConfirmationCard(
    _ win: AXUIElement,
    approveIfVerified: Bool,
    expectedCardSha256: String? = nil,
    sidebarNeedsAttention: Bool = false,
    preferAlwaysAllow: Bool = false,
    denyIfVerified: Bool = false
) -> (title: String?, body: String?, sha256: String?, truncated: Bool, approvedTool: String?, approvedTier: String?, denied: Bool, expandedDetails: Bool) {
    var searchRoots: [AXUIElement] = []
    // 1. 先扫描附着在主窗上的 AXSheet / AXDialog / AXSystemDialog（文件夹授权、删除确认等常以 Sheet 呈现）
    var sheets: [AXUIElement] = []
    axFindAll(win, maxDepth: 6, pred: { el in
        let r = axString(el, kAXRoleAttribute)
        let s = axString(el, kAXSubroleAttribute)
        return r == "AXSheet" || r == "AXPopover" || s == "AXDialog" || s == "AXSystemDialog"
    }, out: &sheets)
    searchRoots.append(contentsOf: sheets)
    // 2. 再扫描右侧内容区内嵌确认卡片
    searchRoots.append(findContentContainer(win))

    var titleCandidates: [(el: AXUIElement, root: AXUIElement, isSheet: Bool)] = []
    for (idx, root) in searchRoots.enumerated() {
        let isSheet = idx < sheets.count
        var found: [AXUIElement] = []
        axFindAll(root, maxDepth: 18, pred: { el in
            let role = axString(el, kAXRoleAttribute)
            guard role == "AXStaticText" || role == "AXHeading" else { return false }
            let candidates = [axString(el, kAXValueAttribute), axString(el, kAXTitleAttribute), axString(el, kAXDescriptionAttribute)]
            return candidates.contains { matchConfirmationCardCategory($0) != nil }
        }, out: &found)
        for el in found.reversed() {
            titleCandidates.append((el, root, isSheet))
        }
    }

    guard !titleCandidates.isEmpty else {
        return (nil, nil, nil, false, nil, nil, false, false)
    }

    let uiLabelNoise: Set<String> = [
        "允许", "Allow", "允许一次", "Allow once", "仅允许这一次", "Allow this time",
        "始终允许", "Always Allow", "Always allow",
        "拒绝", "Deny", "不允许", "Don't allow", "Don’t allow", "Do not allow",
        "取消", "Cancel", "继续", "Continue",
        "显示详情", "隐藏详情", "展开", "收起", "Show details", "Hide details", "Expand", "Collapse",
    ]

    for item in titleCandidates {
        let titleEl = item.el
        let rawTitle = [axString(titleEl, kAXValueAttribute), axString(titleEl, kAXTitleAttribute), axString(titleEl, kAXDescriptionAttribute)]
            .first { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty } ?? ""
        guard let catInfo = matchConfirmationCardCategory(rawTitle) else { continue }
        let category = catInfo.category
        let matchedTool = catInfo.toolName

        var cardContainer = axParent(titleEl)
        var resolvedContainer: AXUIElement? = nil
        var allowOnceBtn: AXUIElement? = nil
        var alwaysAllowBtn: AXUIElement? = nil
        var continueBtn: AXUIElement? = nil
        var denyBtn: AXUIElement? = nil
        var hasActionBtn = false

        for _ in 0..<5 {
            guard let container = cardContainer, !CFEqual(container, win) else { break }
            var onceBtns: [AXUIElement] = []
            var alwaysBtns: [AXUIElement] = []
            var contBtns: [AXUIElement] = []
            var denyBtns: [AXUIElement] = []
            var actionBtns: [AXUIElement] = []
            axFindAll(container, maxDepth: 5, pred: isAllowOnceButton, out: &onceBtns)
            axFindAll(container, maxDepth: 5, pred: isAlwaysAllowButton, out: &alwaysBtns)
            axFindAll(container, maxDepth: 5, pred: isContinueButton, out: &contBtns)
            axFindAll(container, maxDepth: 5, pred: isDenyButton, out: &denyBtns)
            axFindAll(container, maxDepth: 5, pred: isCardActionButton, out: &actionBtns)

            let primaryCount = onceBtns.count + alwaysBtns.count + contBtns.count + denyBtns.count
            if primaryCount > 0 && onceBtns.count <= 1 && alwaysBtns.count <= 1 && contBtns.count <= 1 && denyBtns.count <= 1 && actionBtns.count <= 8 {
                allowOnceBtn = onceBtns.first
                alwaysAllowBtn = alwaysBtns.first
                continueBtn = contBtns.first
                denyBtn = denyBtns.first
                hasActionBtn = true
                resolvedContainer = container
                break
            }
            if !actionBtns.isEmpty && actionBtns.count <= 8 {
                hasActionBtn = true
                if resolvedContainer == nil {
                    resolvedContainer = container
                }
            }
            cardContainer = axParent(container)
        }

        if resolvedContainer == nil && item.isSheet {
            resolvedContainer = item.root
        }

        let requiresStrictBtn = (category == "tool" || category == "folder_access" || category == "network_canvas" || category == "backup_fallback" || category == "mcp_computer_use")
        if requiresStrictBtn {
            guard allowOnceBtn != nil || alwaysAllowBtn != nil || continueBtn != nil || denyBtn != nil else { continue }
        } else {
            guard item.isSheet || sidebarNeedsAttention || hasActionBtn else { continue }
        }

        guard let finalContainer = resolvedContainer else { continue }

        // 自动点击折叠的“显示详情 / 展开”后再提取正文并计算 SHA-256，防止折叠隐藏恶意载荷
        let expandedDetails = expandCollapsedCardDetails(finalContainer)
        if expandedDetails {
            var onceBtns: [AXUIElement] = []
            var alwaysBtns: [AXUIElement] = []
            var contBtns: [AXUIElement] = []
            var denyBtns: [AXUIElement] = []
            axFindAll(finalContainer, maxDepth: 5, pred: isAllowOnceButton, out: &onceBtns)
            axFindAll(finalContainer, maxDepth: 5, pred: isAlwaysAllowButton, out: &alwaysBtns)
            axFindAll(finalContainer, maxDepth: 5, pred: isContinueButton, out: &contBtns)
            axFindAll(finalContainer, maxDepth: 5, pred: isDenyButton, out: &denyBtns)
            allowOnceBtn = onceBtns.first ?? allowOnceBtn
            alwaysAllowBtn = alwaysBtns.first ?? alwaysAllowBtn
            continueBtn = contBtns.first ?? continueBtn
            denyBtn = denyBtns.first ?? denyBtn
        }

        var texts: [String] = []
        collectContentTexts(finalContainer, maxDepth: 6, skipEl: titleEl, out: &texts)
        let cardBodyTexts = texts.filter { t in
            t != rawTitle && !uiLabelNoise.contains(t)
        }

        let fullBody = cardBodyTexts.joined(separator: "\n")
        let maxBodyChars = 16384
        let isTruncated = fullBody.count > maxBodyChars
        let bodyJoined = isTruncated ? String(fullBody.prefix(maxBodyChars)) : fullBody
        let cardSha = sha256Hex("\(rawTitle.trimmingCharacters(in: .whitespacesAndNewlines))\n---\n\(bodyJoined.trimmingCharacters(in: .whitespacesAndNewlines))")

        var approved: String? = nil
        var approvedTier: String? = nil
        var denied = false

        let shaMatched = !isTruncated && (expectedCardSha256?.isEmpty == false) &&
            (expectedCardSha256!.lowercased() == cardSha.lowercased())

        if denyIfVerified && shaMatched {
            if let dBtn = denyBtn, axPress(dBtn) == .success {
                denied = true
            }
        } else if approveIfVerified && shaMatched {
            var chosenBtn: AXUIElement? = nil
            var chosenTier: String? = nil
            if category == "backup_fallback" {
                if let cBtn = continueBtn {
                    chosenBtn = cBtn
                    chosenTier = "continue"
                } else if let oBtn = allowOnceBtn {
                    chosenBtn = oBtn
                    chosenTier = "allow_once"
                }
            } else if preferAlwaysAllow {
                if let aBtn = alwaysAllowBtn {
                    chosenBtn = aBtn
                    chosenTier = "always_allow"
                } else if let oBtn = allowOnceBtn {
                    chosenBtn = oBtn
                    chosenTier = "allow_once"
                }
            } else {
                if let oBtn = allowOnceBtn {
                    chosenBtn = oBtn
                    chosenTier = "allow_once"
                }
            }
            if let btn = chosenBtn, axPress(btn) == .success {
                approved = matchedTool ?? category
                approvedTier = chosenTier
            }
        }
        return (rawTitle, bodyJoined, cardSha, isTruncated, approved, approvedTier, denied, expandedDetails)
    }

    return (nil, nil, nil, false, nil, nil, false, false)
}

// MARK: - Sidebar Conversation Lookup

func ensureSidebarOpen(_ win: AXUIElement) -> Bool {
    if findSidebarContainer(win) != nil { return true }
    if let toggle = axFind(win, maxDepth: 10, pred: { axString($0, "AXIdentifier") == "sidebar_toggle" }) {
        _ = axPress(toggle)
        return waitUntil(timeoutSec: 2.0, intervalMs: 80) { findSidebarContainer(win) != nil }
    }
    return false
}

func findSidebarConv(_ win: AXUIElement, convId: String) -> (el: AXUIElement, desc: String)? {
    let root = findSidebarContainer(win) ?? win
    guard let btn = axFind(root, maxDepth: 14, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton" && axString(el, "AXIdentifier") == convId
    }) else { return nil }
    return (btn, axString(btn, kAXDescriptionAttribute))
}

func listSidebarConvIds(_ win: AXUIElement) -> [String] {
    let root = findSidebarContainer(win) ?? win
    var btns: [AXUIElement] = []
    axFindAll(root, maxDepth: 14, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton" && axString(el, "AXIdentifier").hasPrefix("sidebar.conversation.")
    }, out: &btns)
    return btns.map { axString($0, "AXIdentifier") }
}

/// 精确删除侧边栏中指定 convId 的单条普通对话记录（通过 AXShowMenu 上下文菜单 + 删除确认框，不触碰其他会话）。
func deleteSidebarConversation(_ axApp: AXUIElement, _ win: AXUIElement, convId: String) -> Bool {
    guard convId.hasPrefix("sidebar.conversation."), !convId.isEmpty else { return false }
    _ = ensureSidebarOpen(win)
    guard let target = findSidebarConv(win, convId: convId) else { return true }

    let prevFront = NSWorkspace.shared.frontmostApplication
    defer {
        if let prev = prevFront,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            let prevAx = AXUIElementCreateApplication(prev.processIdentifier)
            _ = AXUIElementSetAttributeValue(prevAx, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
            _ = prev.activate(options: [])
        }
    }

    func findContextDeleteMenuItem() -> AXUIElement? {
        func searchIn(_ root: AXUIElement, depth: Int) -> AXUIElement? {
            return axFind(root, maxDepth: depth) { el in
                guard axString(el, kAXRoleAttribute) == "AXMenuItem" else { return false }
                let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                return t == "删除" || t.lowercased() == "delete"
            }
        }
        if let p = axParent(target.el), let item = searchIn(p, depth: 6) { return item }
        if let item = searchIn(target.el, depth: 6) { return item }
        if let item = searchIn(win, depth: 12) { return item }
        // 在应用子节点中排查弹出菜单（排除顶部菜单栏中的“编辑 -> 删除”）
        for child in axChildren(axApp) {
            if axString(child, kAXRoleAttribute) == "AXMenuBar" { continue }
            if let item = searchIn(child, depth: 10) { return item }
        }
        return nil
    }

    func findDeleteConfirmButton() -> AXUIElement? {
        var sheets: [AXUIElement] = []
        axFindAll(win, maxDepth: 6, pred: { el in
            let r = axString(el, kAXRoleAttribute)
            let s = axString(el, kAXSubroleAttribute)
            return r == "AXSheet" || s == "AXDialog" || s == "AXSystemDialog"
        }, out: &sheets)
        for c in sheets {
            if let btn = axFind(c, maxDepth: 10, pred: { el in
                guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
                let id = axString(el, "AXIdentifier")
                let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                if t == "取消" || d == "取消" || t.lowercased() == "cancel" || d.lowercased() == "cancel" {
                    return false
                }
                return id == "action-button-1" || t == "删除" || d == "删除" || t.lowercased() == "delete" || d.lowercased() == "delete"
            }) {
                return btn
            }
        }
        return nil
    }

    setAppMainWindowQuietly(win)

    func triggerMenuAsyncAndClickDelete() -> Bool {
        // 先检查是否已有该会话的上下文删除菜单打开，避免重复触发
        var deleteItem: AXUIElement? = findContextDeleteMenuItem()
        if deleteItem == nil {
            guard let curTarget = findSidebarConv(win, convId: convId) else { return false }
            let targetEl = curTarget.el
            // AppKit AXShowMenu 会在目标进程主线程进入模态 NSMenu 循环并阻塞 IPC 直至菜单关闭，
            // 必须在后台队列异步发起，再由主线程立即定位并点击“删除”以瞬间解除模态循环。
            DispatchQueue.global(qos: .userInitiated).async {
                _ = AXUIElementPerformAction(targetEl, "AXShowMenu" as CFString)
            }
            _ = waitUntil(timeoutSec: 2.5, intervalMs: 60) {
                if let item = findContextDeleteMenuItem() {
                    deleteItem = item
                    return true
                }
                return false
            }
        }
        guard let delMenu = deleteItem else { return false }
        usleep(150_000)
        return axPress(delMenu) == .success
    }

    guard triggerMenuAsyncAndClickDelete() else { return false }

    var confirmBtn: AXUIElement? = nil
    _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) {
        if let btn = findDeleteConfirmButton() {
            confirmBtn = btn
            return true
        }
        return false
    }

    if confirmBtn == nil {
        _ = triggerMenuAsyncAndClickDelete()
        _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) {
            if let btn = findDeleteConfirmButton() {
                confirmBtn = btn
                return true
            }
            return false
        }
    }

    if let btn = confirmBtn {
        usleep(150_000)
        _ = axPress(btn)
        let goneFast = waitUntil(timeoutSec: 2.0, intervalMs: 100) {
            findSidebarConv(win, convId: convId) == nil
        }
        if goneFast { return true }
        if let retryBtn = findDeleteConfirmButton() {
            _ = axPress(retryBtn)
        }
    }

    return waitUntil(timeoutSec: 4.0, intervalMs: 120) {
        findSidebarConv(win, convId: convId) == nil
    }
}

func sidebarFlags(_ desc: String) -> (inProgress: Bool, needsAttention: Bool) {
    let low = desc.lowercased()
    let needs = desc.contains("需要注意") || low.contains("needs attention") || desc.contains("需要回应") || low.contains("needs input")
    let busy = desc.contains("进行中") || desc.contains("正在") || low.contains("in progress") || low.contains("running") || low.contains("working")
    return (busy, needs)
}

// MARK: - Subcommands

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    emitAndExit(HelperOutput(ok: false, code: 2, error: "用法: gemini-ax-offload <check|ensure-worker-window|run-temp-chat|run-deep-research|run-canvas|prepare-task-pool|dispatch-task-slot|poll-task-slot|test-model-match|--version|--help>"))
}

func argValue(_ flag: String) -> String? {
    guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
    return args[idx + 1]
}

func hasFlag(_ flag: String) -> Bool {
    return args.contains(flag)
}

if cmd == "--version" || cmd == "-v" {
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, message: "gemini-ax-offload \(kHelperVersion)"))
}

if cmd == "--help" || cmd == "-h" {
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, message: "用法: gemini-ax-offload <check|ensure-worker-window|run-temp-chat [--standard-chat] [--delete-chat]|run-deep-research|run-canvas|prepare-task-pool|dispatch-task-slot|poll-task-slot [--approve-verified-card] [--prefer-always-allow] [--deny-card] [--expected-card-sha256 <hex>]|test-model-match|--version>"))
}

// 零 GUI 依赖纯算法自测入口（供本地与 GitHub Actions macOS CI 校验精确模型匹配算法）
if cmd == "test-model-match" {
    let actual = argValue("--actual") ?? ""
    let target = argValue("--target") ?? ""
    let isTask = hasFlag("--task-mode")
    let matched = modelMatchesTarget(actual, target: target, isTaskMode: isTask)
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, model_actual: actual, model_matched: matched))
}

if cmd == "check" {
    let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: kGeminiBundleID)
    let autoLaunch = hasFlag("--ensure-running")
    var runningApp = getGeminiApp()
    var autoLaunched = false
    if runningApp == nil && autoLaunch && appURL != nil && AXIsProcessTrusted() {
        let launchRes = ensureGeminiRunning(autoLaunch: true)
        runningApp = launchRes.app
        autoLaunched = launchRes.launched
    }
    let trusted = AXIsProcessTrusted()
    var winCount = 0
    var curModel = ""
    var caps: [String: Bool] = [:]
    if let app = runningApp, trusted {
        let axApp = AXUIElementCreateApplication(app.processIdentifier)
        let wins = getStandardWindows(axApp)
        winCount = wins.count
        if let mw = wins.first {
            curModel = readModelName(mw)
        }
        caps["new_window"] = findMenuItem(axApp, titles: ["新窗口", "新建窗口", "New Window"]) != nil
        caps["new_temp_chat"] = findMenuItem(axApp, titles: ["发起新的临时对话", "New Temporary Chat"]) != nil
        caps["next_model"] = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) != nil
        caps["switch_to_task"] = (findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"]) != nil) ||
            (findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil) ||
            (wins.first.flatMap { axFind($0, maxDepth: 16, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) } != nil)
        caps["switch_to_chat"] = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil
    }
    emitAndExit(HelperOutput(
        ok: appURL != nil && trusted,
        code: (appURL != nil && trusted) ? 0 : (trusted ? 11 : 10),
        version: kHelperVersion,
        message: trusted ? "AX 辅助功能已授权" : "缺少 macOS 辅助功能权限，请在系统设置开启",
        app_installed: appURL != nil,
        app_path: appURL?.path,
        app_running: runningApp != nil,
        app_auto_launched: autoLaunched,
        ax_trusted: trusted,
        window_count: winCount,
        current_model: curModel.isEmpty ? nil : curModel,
        menu_capabilities: caps,
        canvas_identifiers_ready: true
    ))
}

guard AXIsProcessTrusted() else {
    emitAndExit(HelperOutput(ok: false, code: 10, error: "缺少 macOS 辅助功能授权（AXIsProcessTrusted=false）", ax_trusted: false))
}

let autoLaunchEnabled = !hasFlag("--no-auto-launch")
let runRes = ensureGeminiRunning(autoLaunch: autoLaunchEnabled)
guard let app = runRes.app else {
    emitAndExit(HelperOutput(
        ok: false,
        code: 11,
        error: runRes.error ?? "Gemini.app 当前未运行，请先打开并登录 Gemini.app",
        app_running: false,
        app_auto_launched: runRes.launched
    ))
}

let axApp = AXUIElementCreateApplication(app.processIdentifier)

if cmd == "ensure-worker-window" {
    _ = hasFlag("--new")
    let uiLockFd = acquireUiDispatchLock()
    let res = ensurePrimaryMainWindow(axApp)
    let winCount = getStandardWindows(axApp).count
    let winTitle = res.window.map { axString($0, kAXTitleAttribute) }
    releaseUiDispatchLock(uiLockFd)
    guard res.window != nil else {
        emitAndExit(HelperOutput(ok: false, code: 12, error: res.error ?? "定位后台主窗口失败"))
    }
    emitAndExit(HelperOutput(
        ok: true,
        code: 0,
        message: "已后台定位并复用 Gemini.app 主窗口（零新建弹窗）",
        app_auto_launched: runRes.launched,
        window_count: winCount,
        worker_window_title: winTitle
    ))
}

if cmd == "run-temp-chat" {
    guard let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-temp-chat 需要有效的 --prompt-file"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "300") ?? 300.0
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let closeWin = hasFlag("--close-window")
    let useStandardChat = hasFlag("--standard-chat") || (argValue("--session-mode")?.lowercased() == "standard")
    let deleteChatAfter = hasFlag("--delete-chat")
    let activeSessionMode = useStandardChat ? "standard" : "temporary"

    let initialFrontApp = NSWorkspace.shared.frontmostApplication
    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Gemini.app 主窗口"))
    }

    var startModelToRestore = ""
    var modelRestored = false
    var beforeConvIds: Set<String> = []
    var createdConvId: String? = nil

    func captureCreatedConvIdIfNeeded() {
        guard useStandardChat && deleteChatAfter && createdConvId == nil else { return }
        let nowIds = listSidebarConvIds(win)
        if let diff = nowIds.first(where: { !beforeConvIds.contains($0) }) {
            createdConvId = diff
        }
    }

    func cleanupAndEmit(_ outIn: HelperOutput) -> Never {
        var out = outIn
        out.session_mode = activeSessionMode
        var tempRestoreLockFd: Int32 = -1
        if uiLockFd < 0 {
            tempRestoreLockFd = acquireUiDispatchLock()
        }
        if !modelRestored && !startModelToRestore.isEmpty {
            restoreModelIfChanged(axApp, win, originalModel: startModelToRestore)
            modelRestored = true
        }
        if useStandardChat && deleteChatAfter {
            captureCreatedConvIdIfNeeded()
        }
        if closeWin && out.ok && (countCopyButtons(win) > 0 || (useStandardChat && deleteChatAfter)) {
            // 先将主窗口切回空白新对话页，使刚结束的分流会话脱离当前活跃视图，且绝不关闭主窗口
            pressWindowNewChatButton(axApp, win)
        }
        if useStandardChat && deleteChatAfter {
            if let cid = createdConvId {
                out.conv_id = cid
                out.chat_deleted = deleteSidebarConversation(axApp, win, convId: cid)
            } else {
                out.chat_deleted = false
            }
        }
        if let prev = initialFrontApp,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            let prevAx = AXUIElementCreateApplication(prev.processIdentifier)
            _ = AXUIElementSetAttributeValue(prevAx, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
            _ = prev.activate(options: [])
            usleep(80_000)
        }
        if tempRestoreLockFd >= 0 {
            releaseUiDispatchLock(tempRestoreLockFd)
        }
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    if useStandardChat {
        if deleteChatAfter {
            _ = ensureSidebarOpen(win)
            beforeConvIds = Set(listSidebarConvIds(win))
        }
        _ = activateFreshStandardChat(axApp, win)
    } else {
        _ = activateFreshTemporaryChat(axApp, win)
    }

    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
    startModelToRestore = modelSel.startModel
    let beforeCopyCount = countCopyButtons(win)
    let beforeTexts: [String] = {
        var t: [String] = []
        collectContentTexts(findContentContainer(win), out: &t)
        return t
    }()

    let sendRes = writeAndSendPrompt(win, prompt: prompt)

    if !sendRes.ok {
        cleanupAndEmit(HelperOutput(
            ok: false,
            code: 14,
            error: sendRes.error,
            model_actual: modelSel.actual,
            model_changed: modelSel.changed,
            maybe_sent: sendRes.maybeSent
        ))
    }

    let promptTrimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
    let beforeSet = Set(beforeTexts)
    func filterAssistantDelta(_ texts: [String]) -> [String] {
        let curWinTitle = axString(win, kAXTitleAttribute)
        return texts.compactMap { raw -> String? in
            let t = raw.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
            if t.isEmpty || beforeSet.contains(raw) || beforeSet.contains(t) { return nil }
            if isUiChromeNoise(t, winTitle: curWinTitle) { return nil }
            if t == promptTrimmed { return nil }
            return t
        }
    }

    var sawRunning = waitUntil(timeoutSec: 10.0, intervalMs: 120) {
        findStopButton(win) != nil || countCopyButtons(win) > beforeCopyCount
    }

    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    var lastAnswerJoined = ""
    var stableTicks = 0
    var fallbackStableTicks = 0
    var finished = false

    while CFAbsoluteTimeGetCurrent() < deadline {
        captureCreatedConvIdIfNeeded()
        let isRunning = (findStopButton(win) != nil)
        if isRunning { sawRunning = true }

        var curTexts: [String] = []
        collectContentTexts(findContentContainer(win), out: &curTexts)
        let answerDelta = filterAssistantDelta(curTexts)
        let flags = detectRateLimitOrQuotaFromNodes(answerDelta)
        if !isRunning && (flags.rateLimited || flags.quotaExhausted) {
            cleanupAndEmit(HelperOutput(
                ok: false,
                code: 19,
                error: flags.quotaExhausted ? "Gemini App 用量限额已达上限" : "触发短时间限流（Too many requests）",
                model_actual: modelSel.actual,
                rate_limited: flags.rateLimited,
                quota_exhausted: flags.quotaExhausted
            ))
        }
        if !isRunning {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                cleanupAndEmit(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual
                ))
            }
        }

        let hasCompletedAnchor = countCopyButtons(win) > beforeCopyCount
        let answerJoined = answerDelta.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !isRunning && !answerJoined.isEmpty && hasCompletedAnchor {
            if answerJoined == lastAnswerJoined {
                stableTicks += 1
                if stableTicks >= 2 {
                    finished = true
                    break
                }
            } else {
                lastAnswerJoined = answerJoined
                stableTicks = 0
            }
        } else if !isRunning && !answerJoined.isEmpty && sawRunning {
            // 无 copy-button 的特殊系统卡片回退稳态（必须先见过运行态且连续稳定 3.2s）
            if answerJoined == lastAnswerJoined {
                fallbackStableTicks += 1
                if fallbackStableTicks >= 8 {
                    finished = true
                    break
                }
            } else {
                lastAnswerJoined = answerJoined
                fallbackStableTicks = 0
            }
        } else {
            stableTicks = 0
            fallbackStableTicks = 0
        }
        usleep(400_000)
    }

    var finalTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &finalTexts)
    let answer = filterAssistantDelta(finalTexts).joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)

    if !finished {
        cleanupAndEmit(HelperOutput(
            ok: false,
            code: 124,
            error: useStandardChat ? "普通对话等待回答超时" : "临时对话等待回答超时",
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            body_text: answer.isEmpty ? nil : answer
        ))
    }
    cleanupAndEmit(HelperOutput(
        ok: true,
        code: 0,
        message: useStandardChat ? "普通对话完成" : "临时对话完成",
        app_auto_launched: runRes.launched,
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        model_changed: modelSel.changed,
        available_models: modelSel.seen,
        response: answer,
        backup_skipped: sendRes.backupSkipped
    ))
}

if cmd == "run-deep-research" {
    let phase = (argValue("--phase") ?? "auto").lowercased()
    guard phase == "plan" || phase == "confirm" || phase == "auto" else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-deep-research --phase 仅支持 plan | confirm | auto"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "900") ?? 900.0
    _ = hasFlag("--close-window")
    let modelCandidates = (argValue("--model") ?? "Carbon High,Carbon 高,Neon High,Neon 高")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }

    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Deep Research 主窗口"))
    }

    func finishDr(_ out: HelperOutput) -> Never {
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    var trackedConvId = argValue("--conv-id")
    var capturedPlan = ""
    var actualModel = ""

    if phase == "plan" || phase == "auto" {
        guard let pfile = argValue("--prompt-file"),
              let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
              !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            finishDr(HelperOutput(ok: false, code: 2, error: "run-deep-research (\(phase)) 需要有效的 --prompt-file"))
        }

        _ = ensureSidebarOpen(win)
        let beforeIds = Set(listSidebarConvIds(win))

        pressWindowNewChatButton(axApp, win)
        if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
            _ = axPress(askBtn)
            usleep(250_000)
        } else {
            setAppMainWindowQuietly(win)
            if let swChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) {
                _ = axPress(swChat)
                usleep(250_000)
            }
        }

        let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
        actualModel = modelSel.actual

        let drActivated = activateDeepResearchTool(axApp, win)
        if !drActivated {
            finishDr(HelperOutput(
                ok: false,
                code: 15,
                error: "未能激活 Gemini.app Deep Research 工具芯片，请确认账号已开通 Deep Research 或改用 dual_blind 策略",
                model_actual: actualModel.isEmpty ? nil : actualModel
            ))
        }

        let sendRes = writeAndSendPrompt(win, prompt: prompt)
        if !sendRes.ok {
            finishDr(HelperOutput(ok: false, code: 14, error: sendRes.error, model_actual: actualModel, maybe_sent: sendRes.maybeSent))
        }

        _ = waitUntil(timeoutSec: 6.0, intervalMs: 200) {
            let nowIds = listSidebarConvIds(win)
            if let diff = nowIds.first(where: { !beforeIds.contains($0) }) {
                trackedConvId = diff
                return true
            }
            return false
        }

        let planWaitStart = CFAbsoluteTimeGetCurrent()
        let planWaitSec = min(max(300.0, timeoutSec * 0.6), max(180.0, timeoutSec))
        let planThinkingCapSec = max(planWaitSec, timeoutSec * 0.85)
        var planReady = false
        var planRateFlags: (rateLimited: Bool, quotaExhausted: Bool) = (false, false)
        var planFailedTurnMsg: String? = nil

        while true {
            if findStartResearchButton(win) != nil {
                planReady = true
                break
            }
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                planFailedTurnMsg = failedTurn.message ?? "未知错误"
                break
            }
            let nodes = collectNonSidebarContentTexts(win, maxDepth: 28)
            let flags = detectRateLimitOrQuotaFromNodes(Array(nodes.suffix(4)))
            if flags.rateLimited || flags.quotaExhausted {
                planRateFlags = flags
                break
            }
            let elapsed = CFAbsoluteTimeGetCurrent() - planWaitStart
            let stillThinking = (findStopButton(win) != nil)
            if elapsed >= planWaitSec {
                if !stillThinking || elapsed >= planThinkingCapSec {
                    break
                }
            }
            usleep(400_000)
        }

        if let errMsg = planFailedTurnMsg {
            finishDr(HelperOutput(
                ok: false,
                code: 18,
                error: "Gemini.app 服务端回合错误: \(errMsg)",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }

        let planNodesForFlags = collectNonSidebarContentTexts(win, maxDepth: 28)
        let tailFlags = detectRateLimitOrQuotaFromNodes(Array(planNodesForFlags.suffix(4)))
        let finalRateLimited = planRateFlags.rateLimited || tailFlags.rateLimited
        let finalQuotaExhausted = planRateFlags.quotaExhausted || tailFlags.quotaExhausted
        if finalRateLimited || finalQuotaExhausted {
            finishDr(HelperOutput(
                ok: false,
                code: 19,
                error: finalQuotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                rate_limited: finalRateLimited,
                quota_exhausted: finalQuotaExhausted,
                conv_id: trackedConvId
            ))
        }

        capturedPlan = extractDeepResearchPlanText(win)
        if !planReady || findStartResearchButton(win) == nil {
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: "等待 Deep Research 研究计划卡片超时",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                ready_to_start: false,
                conv_id: trackedConvId
            ))
        }

        if phase == "plan" {
            finishDr(HelperOutput(
                ok: true,
                code: 0,
                message: "Deep Research 研究计划已就绪，等待确认开跑",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan,
                ready_to_start: true,
                conv_id: trackedConvId
            ))
        }
    } else {
        // confirm 阶段：如有 --conv-id 先在侧边栏定位该对话
        if let cid = trackedConvId, !cid.isEmpty {
            if ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: cid) {
                _ = axPress(slot.el)
                usleep(350_000)
            }
        }
    }

    // 如提供修改计划文件，先点击 Edit plan 发送修订指令，等待旧按钮消失或正文刷新后再等新按钮就绪
    if let editFile = argValue("--edit-prompt-file") {
        guard let editPrompt = try? String(contentsOfFile: editFile, encoding: .utf8),
              !editPrompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            finishDr(HelperOutput(ok: false, code: 2, error: "run-deep-research --edit-prompt-file 无法读取或为空", conv_id: trackedConvId))
        }
        guard let editBtn = findEditPlanButton(win) else {
            finishDr(HelperOutput(ok: false, code: 16, error: "未找到 Deep Research 修改计划按钮（tab_stop_修改计划 / Edit plan）", conv_id: trackedConvId))
        }
        let preEditJoined = collectNonSidebarContentTexts(win, maxDepth: 28).joined(separator: "\n")

        _ = axPress(editBtn)
        usleep(350_000)
        let editSend = writeAndSendPrompt(win, prompt: editPrompt)
        if !editSend.ok {
            finishDr(HelperOutput(
                ok: false,
                code: 14,
                error: editSend.error ?? "发送 Deep Research 计划修改指令失败",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId,
                maybe_sent: editSend.maybeSent
            ))
        }

        var sawOldGoneOrBusy = false
        _ = waitUntil(timeoutSec: 15.0, intervalMs: 300) {
            if findStartResearchButton(win) == nil || isDeepResearchStillRunning(win) {
                sawOldGoneOrBusy = true
                return true
            }
            let curJoined = collectNonSidebarContentTexts(win, maxDepth: 28).joined(separator: "\n")
            return curJoined != preEditJoined
        }

        let editWaitStart = CFAbsoluteTimeGetCurrent()
        let editPlanWaitSec = min(max(300.0, timeoutSec * 0.6), max(180.0, timeoutSec))
        let editThinkingCapSec = max(editPlanWaitSec, timeoutSec * 0.85)
        var editRateFlags: (rateLimited: Bool, quotaExhausted: Bool) = (false, false)
        var editFailedTurnMsg: String? = nil
        var revisedReady = false

        while true {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                editFailedTurnMsg = failedTurn.message ?? "未知错误"
                break
            }
            let curTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
            let curJoined = curTexts.joined(separator: "\n")
            let busy = isDeepResearchStillRunning(win)
            if !busy {
                let flags = detectRateLimitOrQuotaFromNodes(Array(curTexts.suffix(4)))
                if flags.rateLimited || flags.quotaExhausted {
                    editRateFlags = flags
                    break
                }
            } else {
                sawOldGoneOrBusy = true
            }
            if !busy, findStartResearchButton(win) != nil, (sawOldGoneOrBusy || curJoined != preEditJoined) {
                revisedReady = true
                break
            }
            let elapsed = CFAbsoluteTimeGetCurrent() - editWaitStart
            let stillThinking = (findStopButton(win) != nil)
            if elapsed >= editPlanWaitSec {
                if !stillThinking || elapsed >= editThinkingCapSec {
                    break
                }
            }
            usleep(400_000)
        }
        if let errMsg = editFailedTurnMsg {
            finishDr(HelperOutput(
                ok: false,
                code: 18,
                error: "Gemini.app 服务端回合错误: \(errMsg)",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }
        if editRateFlags.rateLimited || editRateFlags.quotaExhausted {
            finishDr(HelperOutput(
                ok: false,
                code: 19,
                error: editRateFlags.quotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                rate_limited: editRateFlags.rateLimited,
                quota_exhausted: editRateFlags.quotaExhausted,
                conv_id: trackedConvId
            ))
        }
        if !revisedReady {
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: "等待修订后的 Deep Research 研究计划就绪超时",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }
        capturedPlan = extractDeepResearchPlanText(win)
    }

    let alreadyRunningOrCanvas = (phase == "confirm") &&
        (isDeepResearchStillRunning(win) || hasCanvasEntryChip(win)) &&
        (findStartResearchButton(win) == nil)
    var preStartSet = Set<String>()

    if !alreadyRunningOrCanvas {
        guard let startBtn = findStartResearchButton(win) else {
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: "未找到 Deep Research 开始研究按钮（tab_stop_开始研究 / Start research）",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                conv_id: trackedConvId
            ))
        }

        preStartSet = Set(collectNonSidebarContentTexts(win, maxDepth: 28))
        let triggerRes = triggerStartResearchWithVerification(win, initialButton: startBtn)
        if !triggerRes.started {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                finishDr(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    conv_id: trackedConvId
                ))
            }
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: triggerRes.error ?? "触发 Deep Research 开始研究后未检测到研究启动",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                ready_to_start: findStartResearchButton(win) != nil,
                conv_id: trackedConvId
            ))
        }
        usleep(500_000)
    }

    // 单主窗口全程持锁等待 Deep Research 完成（支持 Canvas 与无 Canvas 双稳态收敛 + 限流/配额/1076 早退）
    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    var canvasReadyTicks = 0
    var textStableTicks = 0
    var lastDeltaJoined = ""
    var finished = false
    while CFAbsoluteTimeGetCurrent() < deadline {
        let busy = isDeepResearchStillRunning(win)
        let hasCanvas = hasCanvasEntryChip(win)

        let curTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
        let deltaNodes = curTexts.filter { !$0.isEmpty && !preStartSet.contains($0) }

        if !busy {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                finishDr(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    conv_id: trackedConvId
                ))
            }
            let flags = detectRateLimitOrQuotaFromNodes(Array(deltaNodes.suffix(4)))
            if flags.rateLimited || flags.quotaExhausted {
                finishDr(HelperOutput(
                    ok: false,
                    code: 19,
                    error: flags.quotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    rate_limited: flags.rateLimited,
                    quota_exhausted: flags.quotaExhausted,
                    conv_id: trackedConvId
                ))
            }
        }

        if !busy && hasCanvas {
            canvasReadyTicks += 1
            textStableTicks = 0
            if canvasReadyTicks >= 3 {
                finished = true
                break
            }
        } else if !busy && !hasCanvas {
            canvasReadyTicks = 0
            let deltaJoined = deltaNodes.joined(separator: "\n")
            if deltaJoined.count >= 80 {
                if deltaJoined == lastDeltaJoined {
                    textStableTicks += 1
                    if textStableTicks >= 4 {
                        finished = true
                        break
                    }
                } else {
                    lastDeltaJoined = deltaJoined
                    textStableTicks = 0
                }
            } else {
                textStableTicks = 0
            }
        } else {
            canvasReadyTicks = 0
            textStableTicks = 0
        }
        usleep(1_000_000)
    }

    let canvasRes = extractCanvasContent(win, preferCode: false)
    let bodyTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
    let deltaFallback = bodyTexts
        .filter { !$0.isEmpty && !preStartSet.contains($0) }
        .joined(separator: "\n")
    let finalReport = (canvasRes.content?.isEmpty == false) ? canvasRes.content! : deltaFallback

    if !finished {
        finishDr(HelperOutput(
            ok: false,
            code: 124,
            error: "Deep Research 等待完成超时",
            model_actual: actualModel.isEmpty ? nil : actualModel,
            research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
            conv_id: trackedConvId,
            body_text: finalReport.isEmpty ? nil : finalReport
        ))
    }

    finishDr(HelperOutput(
        ok: true,
        code: 0,
        message: "Deep Research 完成并已提取报告",
        model_actual: actualModel.isEmpty ? nil : actualModel,
        response: finalReport,
        research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
        canvas_content: canvasRes.content,
        canvas_mode: canvasRes.mode,
        conv_id: trackedConvId
    ))
}

if cmd == "run-canvas" {
    guard let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-canvas 需要有效的 --prompt-file"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "300") ?? 300.0
    let preferCode = !hasFlag("--no-prefer-code")
    _ = hasFlag("--close-window")
    let modelCandidates = (argValue("--model") ?? "Carbon High,Carbon 高,Neon High,Neon 高")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }

    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Canvas 主窗口"))
    }

    var startModelToRestore = ""
    var modelRestored = false
    func finishCanvas(_ out: HelperOutput) -> Never {
        var tempRestoreLockFd: Int32 = -1
        if uiLockFd < 0 {
            tempRestoreLockFd = acquireUiDispatchLock()
        }
        if !modelRestored && !startModelToRestore.isEmpty {
            restoreModelIfChanged(axApp, win, originalModel: startModelToRestore)
            modelRestored = true
        }
        if tempRestoreLockFd >= 0 {
            releaseUiDispatchLock(tempRestoreLockFd)
        }
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    pressWindowNewChatButton(axApp, win)
    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
    startModelToRestore = modelSel.startModel

    let beforeCopyCount = countCopyButtons(win)
    var beforeTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &beforeTexts)
    let beforeSet = Set(beforeTexts)

    let sendRes = writeAndSendPrompt(win, prompt: prompt)

    if !sendRes.ok {
        finishCanvas(HelperOutput(ok: false, code: 14, error: sendRes.error, model_actual: modelSel.actual, maybe_sent: sendRes.maybeSent))
    }

    let promptTrimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
    func filterCanvasAssistantDelta(_ texts: [String]) -> [String] {
        let curWinTitle = axString(win, kAXTitleAttribute)
        return texts.compactMap { raw -> String? in
            let t = raw.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
            if t.isEmpty || beforeSet.contains(raw) || beforeSet.contains(t) { return nil }
            if isUiChromeNoise(t, winTitle: curWinTitle) { return nil }
            if t == promptTrimmed { return nil }
            return t
        }
    }

    var sawRunning = waitUntil(timeoutSec: 10.0, intervalMs: 120) {
        findStopButton(win) != nil || countCopyButtons(win) > beforeCopyCount
    }
    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    var stableTicks = 0
    var lastStateKey = ""
    var finished = false
    while CFAbsoluteTimeGetCurrent() < deadline {
        let isRunning = (findStopButton(win) != nil)
        if isRunning { sawRunning = true }

        var texts: [String] = []
        collectContentTexts(findContentContainer(win), out: &texts)
        let answerDelta = filterCanvasAssistantDelta(texts)
        let flags = detectRateLimitOrQuotaFromNodes(answerDelta)
        if !isRunning && (flags.rateLimited || flags.quotaExhausted) {
            finishCanvas(HelperOutput(
                ok: false,
                code: 19,
                error: flags.quotaExhausted ? "Gemini App Canvas 用量限额已达上限" : "Gemini App Canvas 触发短时间限流",
                model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
                rate_limited: flags.rateLimited,
                quota_exhausted: flags.quotaExhausted
            ))
        }
        if !isRunning {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                finishCanvas(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual
                ))
            }
        }

        let hasCanvasChip = axFind(win, maxDepth: 18, pred: { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button" || id == "canvas-panel-title"
        }) != nil
        let hasCompletedAnchor = countCopyButtons(win) > beforeCopyCount
        let answerJoined = answerDelta.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !isRunning && (hasCanvasChip || (hasCompletedAnchor && !answerJoined.isEmpty)) {
            let stateKey = "\(hasCanvasChip ? "1" : "0")|\(answerJoined)"
            if stateKey == lastStateKey {
                stableTicks += 1
                if stableTicks >= 2 {
                    finished = true
                    break
                }
            } else {
                lastStateKey = stateKey
                stableTicks = 0
            }
        } else if !isRunning && !answerJoined.isEmpty && sawRunning {
            let stateKey = "fallback|\(answerJoined)"
            if stateKey == lastStateKey {
                stableTicks += 1
                if stableTicks >= 8 {
                    finished = true
                    break
                }
            } else {
                lastStateKey = stateKey
                stableTicks = 0
            }
        } else {
            stableTicks = 0
        }
        usleep(400_000)
    }

    let canvasRes = extractCanvasContent(win, preferCode: preferCode)
    var chatTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &chatTexts)
    let chatJoined = filterCanvasAssistantDelta(chatTexts).joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)

    let finalOut = (canvasRes.content?.isEmpty == false) ? canvasRes.content! : chatJoined
    if !finished {
        finishCanvas(HelperOutput(
            ok: false,
            code: 124,
            error: "Canvas 等待回答完成超时",
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            body_text: finalOut.isEmpty ? nil : finalOut
        ))
    }

    finishCanvas(HelperOutput(
        ok: !finalOut.isEmpty,
        code: finalOut.isEmpty ? 124 : 0,
        message: canvasRes.content != nil ? "已提取 Canvas 源码/内容" : "未检测到独立 Canvas，已回退提取聊天区内容",
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        response: finalOut,
        canvas_content: canvasRes.content,
        canvas_mode: canvasRes.mode ?? "chat_fallback"
    ))
}

if cmd == "dispatch-task-slot" {
    guard let convId = argValue("--conv-id"), !convId.isEmpty,
          let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "dispatch-task-slot 需要 --conv-id 与 --prompt-file"))
    }
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let mountDir = (argValue("--mount-dir") ?? argValue("--dir") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)

    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    guard ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: convId) else {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "侧边栏未找到预建任务槽位: \(convId)", conv_id: convId, conv_found: false))
    }
    let st = sidebarFlags(slot.desc)
    if st.inProgress {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位 \(convId) 正处于运行中", conv_id: convId, in_progress: true, needs_attention: st.needsAttention))
    }

    _ = axPress(slot.el)
    _ = waitUntil(timeoutSec: 3.0, intervalMs: 80) {
        findComposerTextArea(win) != nil || inspectFailedTurnError(win, dismissIfPresent: false).present
    }
    usleep(200_000)

    if st.needsAttention || inspectFailedTurnError(win, dismissIfPresent: false).present {
        let card = inspectConfirmationCard(
            win,
            approveIfVerified: false,
            expectedCardSha256: nil,
            sidebarNeedsAttention: st.needsAttention
        )
        if let cardTitle = card.title {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: "任务槽位 \(convId) 存在待确认安全卡片: \(cardTitle)",
                conv_id: convId,
                in_progress: false,
                needs_attention: true,
                confirmation_title: cardTitle
            ))
        }
        let failedTurn = inspectFailedTurnError(win, dismissIfPresent: true)
        if failedTurn.present {
            if !failedTurn.dismissed {
                unlockAndEmit(HelperOutput(
                    ok: false,
                    code: 13,
                    error: "任务槽位 \(convId) 遗留服务端错误卡片且未能自动返回清除: \(failedTurn.message ?? "未知错误")",
                    conv_id: convId,
                    in_progress: false,
                    needs_attention: true
                ))
            }
            _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) { findComposerTextArea(win) != nil }
            usleep(150_000)
        } else if st.needsAttention && findComposerTextArea(win) == nil {
            unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位 \(convId) 正处于待确认态且输入框不可用", conv_id: convId, in_progress: false, needs_attention: true))
        }
    }

    if findStopButton(win) != nil {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位正文仍有运行中 stop_button", conv_id: convId, in_progress: true))
    }

    if !ensureTaskModeActive(axApp, win) {
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 13,
            error: "任务槽位 \(convId) 未处于任务模式且无法切换至任务模式",
            conv_id: convId,
            conv_found: true
        ))
    }

    var boundFolder: String? = nil
    if !mountDir.isEmpty {
        let bindRes = bindTaskFolderInComposer(win, mountDir: mountDir)
        if !bindRes.ok {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: bindRes.error ?? "任务槽位文件夹绑定失败: \(mountDir)",
                conv_id: convId,
                conv_found: true
            ))
        }
        boundFolder = bindRes.boundPath
    }

    let baselineLastText = extractLatestAssistantTurnText(win)

    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: true)
    if !modelCandidates.isEmpty && !modelSel.ok {
        restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 15,
            error: "任务模式未能切换至目标模型（期望: \(modelCandidates.joined(separator: ", "))，当前: \(modelSel.actual)）",
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            available_models: modelSel.seen,
            conv_id: convId,
            conv_found: true,
            bound_folder: boundFolder
        ))
    }
    let sendRes = writeAndSendPrompt(win, prompt: prompt)
    if !sendRes.ok {
        restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 14,
            error: sendRes.error,
            model_actual: modelSel.actual,
            conv_id: convId,
            maybe_sent: sendRes.maybeSent,
            bound_folder: boundFolder
        ))
    }

    unlockAndEmit(HelperOutput(
        ok: true,
        code: 0,
        message: "已后台零弹窗派发至只读任务槽位",
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        model_changed: modelSel.changed,
        conv_id: convId,
        last_assistant_text: baselineLastText,
        backup_skipped: sendRes.backupSkipped,
        bound_folder: boundFolder
    ))
}

if cmd == "poll-task-slot" {
    guard let convId = argValue("--conv-id"), !convId.isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "poll-task-slot 需要 --conv-id"))
    }
    let approveVerified = hasFlag("--approve-verified-card")
    let preferAlwaysAllow = hasFlag("--prefer-always-allow")
    let denyCard = hasFlag("--deny-card")
    let expectedCardSha = argValue("--expected-card-sha256")
    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    guard ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: convId) else {
        unlockAndEmit(HelperOutput(ok: true, code: 0, conv_id: convId, conv_found: false, in_progress: false, needs_attention: false))
    }

    let flags = sidebarFlags(slot.desc)
    var cardTitle: String? = nil
    var cardBody: String? = nil
    var cardSha: String? = nil
    var cardTruncated: Bool? = nil
    var cardDetailsExpanded: Bool? = nil
    var approvedTool: String? = nil
    var approvedTier: String? = nil
    var deniedCard: Bool? = nil
    var lastText: String? = nil
    var bodyJoined = ""
    var tailBannerNodes: [String] = []
    var failedTurnErr: String? = nil

    if flags.needsAttention || approveVerified || denyCard || !flags.inProgress {
        _ = axPress(slot.el)
        usleep(350_000)
        let card = inspectConfirmationCard(
            win,
            approveIfVerified: approveVerified,
            expectedCardSha256: expectedCardSha,
            sidebarNeedsAttention: flags.needsAttention,
            preferAlwaysAllow: preferAlwaysAllow,
            denyIfVerified: denyCard
        )
        cardTitle = card.title
        cardBody = card.body
        cardSha = card.sha256
        cardTruncated = card.truncated ? true : nil
        cardDetailsExpanded = card.expandedDetails ? true : nil
        approvedTool = card.approvedTool
        approvedTier = card.approvedTier
        deniedCard = card.denied ? true : nil

        if cardTitle == nil {
            let ft = inspectFailedTurnError(win, dismissIfPresent: false)
            if ft.present {
                failedTurnErr = ft.message ?? "未知服务端回合错误"
            }
        }

        var texts: [String] = []
        collectContentTexts(findContentContainer(win), out: &texts)
        let curWinTitle = axString(win, kAXTitleAttribute)
        let cleanTexts = texts.filter { !isUiChromeNoise($0, winTitle: curWinTitle) }
        bodyJoined = String(cleanTexts.joined(separator: "\n").suffix(4000))
        let latestTurn = extractLatestAssistantTurn(win)
        // 已检测到提问头时严格只取最新轮次助手回复，绝不回退抓取上一轮历史片段
        lastText = latestTurn.sawHeading ? latestTurn.text : (latestTurn.text ?? cleanTexts.last)
        tailBannerNodes = Array(cleanTexts.suffix(2))
    }

    let limitFlags = detectRateLimitOrQuotaFromNodes(tailBannerNodes)
    let hasStop = findStopButton(win) != nil
    if let ftErr = failedTurnErr, !flags.inProgress && !hasStop && cardTitle == nil {
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 18,
            error: "Gemini.app 服务端回合错误: \(ftErr)",
            conv_id: convId,
            conv_found: true,
            in_progress: false,
            needs_attention: false,
            body_text: bodyJoined
        ))
    }
    unlockAndEmit(HelperOutput(
        ok: true,
        code: 0,
        rate_limited: limitFlags.rateLimited,
        quota_exhausted: limitFlags.quotaExhausted,
        conv_id: convId,
        conv_found: true,
        in_progress: flags.inProgress || hasStop,
        needs_attention: flags.needsAttention || (cardTitle != nil && approvedTool == nil && deniedCard != true),
        confirmation_title: cardTitle,
        confirmation_body: cardBody,
        confirmation_sha256: cardSha,
        confirmation_truncated: cardTruncated,
        confirmation_details_expanded: cardDetailsExpanded,
        approved_tool: approvedTool,
        approved_button_tier: approvedTier,
        denied_card: deniedCard,
        last_assistant_text: lastText,
        body_text: bodyJoined
    ))
}

if cmd == "prepare-task-pool" {
    guard let mountDir = (argValue("--mount-dir") ?? argValue("--dir")), !mountDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "prepare-task-pool 需要 --dir 或 --mount-dir"))
    }
    let count = max(1, min(6, Int(argValue("--count") ?? "6") ?? 6))
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    _ = ensureSidebarOpen(win)
    var createdIds: [String] = []
    var lastServerErr: String? = nil
    var lastBoundFolder: String? = nil

    for idx in 1...count {
        let beforeIds = Set(listSidebarConvIds(win))
        pressWindowNewChatButton(axApp, win)
        _ = waitUntil(timeoutSec: 2.5, intervalMs: 100) {
            axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) != nil
        }
        if !ensureTaskModeActive(axApp, win) {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: "无法切换至 Gemini.app 任务模式（槽位 \(idx)/\(count)）",
                conv_ids: createdIds.isEmpty ? nil : createdIds,
                bound_folder: lastBoundFolder
            ))
        }

        let bindRes = bindTaskFolderInComposer(win, mountDir: mountDir)
        if !bindRes.ok {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: bindRes.error ?? "任务模式文件夹绑定失败: \(mountDir)",
                conv_ids: createdIds.isEmpty ? nil : createdIds,
                bound_folder: lastBoundFolder
            ))
        }
        lastBoundFolder = bindRes.boundPath

        if !modelCandidates.isEmpty {
            let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: true)
            if !modelSel.ok {
                restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
                unlockAndEmit(HelperOutput(
                    ok: false,
                    code: 15,
                    error: "任务模式未能切换至目标模型（期望: \(modelCandidates.joined(separator: ", "))，当前: \(modelSel.actual)）",
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
                    available_models: modelSel.seen,
                    conv_ids: createdIds.isEmpty ? nil : createdIds,
                    bound_folder: lastBoundFolder
                ))
            }
        }

        let seed = "[gemini-offload-pool slot=\(idx)/\(count) mount=\(mountDir)] 初始化只读任务复用槽位，请仅回复 OK。"
        let sent = writeAndSendPrompt(win, prompt: seed)
        if !sent.ok {
            break
        }
        var newId: String? = nil
        _ = waitUntil(timeoutSec: 8.0, intervalMs: 250) {
            let nowIds = listSidebarConvIds(win)
            if let diff = nowIds.first(where: { !beforeIds.contains($0) }) {
                newId = diff
                return true
            }
            return false
        }
        if let cid = newId {
            createdIds.append(cid)
            // 观察 2.2s：若任务模式当前模型速报服务端错误卡片（如 1076），自动点“返回”清卡并尝试换模重试一次
            let sawErr = waitUntil(timeoutSec: 2.2, intervalMs: 150) {
                inspectFailedTurnError(win, dismissIfPresent: false).present
            }
            if sawErr {
                let ft1 = inspectFailedTurnError(win, dismissIfPresent: true)
                lastServerErr = ft1.message
                if ft1.dismissed {
                    let prevModel = readModelName(win)
                    setAppMainWindowQuietly(win)
                    if let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) {
                        _ = axPress(nextItem)
                        _ = waitUntil(timeoutSec: 1.0, intervalMs: 80) {
                            let cur = readModelName(win)
                            return !cur.isEmpty && cur != prevModel
                        }
                    }
                    let switchedModel = readModelName(win)
                    if !switchedModel.isEmpty && switchedModel != prevModel && findComposerTextArea(win) != nil {
                        let retrySent = writeAndSendPrompt(win, prompt: seed)
                        if retrySent.ok {
                            let sawErr2 = waitUntil(timeoutSec: 2.5, intervalMs: 150) {
                                inspectFailedTurnError(win, dismissIfPresent: false).present
                            }
                            if sawErr2 {
                                let ft2 = inspectFailedTurnError(win, dismissIfPresent: true)
                                lastServerErr = ft2.message ?? lastServerErr
                            } else {
                                lastServerErr = nil
                            }
                        }
                    }
                }
            }
        }
        usleep(600_000)
    }

    let serverNote = lastServerErr != nil ? "；注意：Gemini.app 任务模式服务端返回错误: \(lastServerErr!)" : ""
    unlockAndEmit(HelperOutput(
        ok: !createdIds.isEmpty,
        code: createdIds.isEmpty ? 13 : 0,
        message: "已预建 \(createdIds.count)/\(count) 个后台只读任务复用槽位（已绑定目录 \(lastBoundFolder ?? mountDir)）\(serverNote)",
        conv_ids: createdIds,
        bound_folder: lastBoundFolder
    ))
}

emitAndExit(HelperOutput(ok: false, code: 2, error: "未知子命令: \(cmd)"))
