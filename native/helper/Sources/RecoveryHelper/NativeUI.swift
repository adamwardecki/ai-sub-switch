import AppKit
import ApplicationServices
import Security
import HelperCore

let conductorID = "com.conductor.app"
let conductorPath = URL(fileURLWithPath: "/Applications/Conductor.app")
let conductorDatabase = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/com.conductor.app/conductor.db").path

func sessionState() -> String {
    let session = onMainThread { CGSessionCopyCurrentDictionary() as? [String: Any] }
    guard let state = session,
          state["kCGSSessionOnConsoleKey"] as? Bool == true,
          state["kCGSessionLoginDoneKey"] as? Bool == true else { return "unknown" }
    return state["CGSSessionScreenIsLocked"] as? Bool == true ? "locked" : "unlocked"
}

func verifyConductor(_ app: NSRunningApplication) throws {
    guard app.bundleIdentifier == conductorID, app.bundleURL?.standardizedFileURL == conductorPath else {
        throw HelperError.refused("Waiting for Conductor to be the foreground app")
    }
    var code: SecCode?
    let attributes = [kSecGuestAttributePid as String: app.processIdentifier] as CFDictionary
    var requirement: SecRequirement?
    // Pin the app identity as well as its signing team; an unrelated signed app
    // using the same bundle identifier must not become an automation target.
    let rule = "identifier \"com.conductor.app\" and anchor apple generic and certificate leaf[subject.OU] = \"27XN666UJ7\""
    guard SecCodeCopyGuestWithAttributes(nil, attributes, [], &code) == errSecSuccess,
          SecRequirementCreateWithString(rule as CFString, [], &requirement) == errSecSuccess,
          let code, SecCodeCheckValidity(code, [], requirement) == errSecSuccess else {
        throw HelperError.refused("Conductor signature could not be verified")
    }
}

func front() throws -> pid_t {
    guard sessionState() == "unlocked" else { throw HelperError.refused("Waiting for an unlocked desktop") }
    guard AXIsProcessTrusted() else { throw HelperError.refused("Grant Accessibility to AI Subscription Switcher Helper") }
    guard let app = onMainThread({ NSWorkspace.shared.frontmostApplication }) else { throw HelperError.refused("No foreground application") }
    try verifyConductor(app)
    return app.processIdentifier
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

struct Node {
    let element: AXUIElement
    let role: String
    let title: String
}

func snapshot(_ request: Request) throws -> (pid_t, [Node]) {
    let pid = try front()
    let root = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(root, 0.5)
    guard let value = attribute(root, kAXFocusedWindowAttribute as String),
          CFGetTypeID(value) == AXUIElementGetTypeID() else { throw HelperError.refused("Conductor has no focused window") }
    var stack = [unsafeBitCast(value, to: AXUIElement.self)]
    var nodes = [Node]()
    var matchedRoute = false
    let deadline = Date().addingTimeInterval(4)
    while let node = stack.popLast() {
        guard nodes.count < 2000, Date() < deadline else { throw HelperError.refused("Conductor accessibility tree exceeds helper limit") }
        let role = attribute(node, kAXRoleAttribute as String) as? String ?? ""
        var title = attribute(node, kAXTitleAttribute as String) as? String
            ?? attribute(node, kAXDescriptionAttribute as String) as? String ?? ""
        if title.isEmpty && role == "AXStaticText" { title = attribute(node, kAXValueAttribute as String) as? String ?? "" }
        nodes.append(Node(element: node, role: role, title: title))
        if role == "AXWebArea", let urlValue = attribute(node, "AXURL") {
            let url = (urlValue as? URL) ?? (urlValue as? String).flatMap(URL.init(string:))
            if let url, let route = URLComponents(url: url, resolvingAgainstBaseURL: false),
               route.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).hasSuffix("workspace/\(request.workspace)"),
               route.queryItems?.filter({ $0.name == "sessionId" }).map(\.value) == [request.session] { matchedRoute = true }
        }
        if let children = attribute(node, kAXChildrenAttribute as String) as? [AXUIElement] { stack.append(contentsOf: children.reversed()) }
    }
    guard matchedRoute else { throw HelperError.refused("Conductor is not showing the requested workspace and chat") }
    return (pid, nodes)
}

func validate(_ request: Request) throws {
    let db = try Database(path: conductorDatabase, readOnly: true)
    try db.execute("BEGIN")
    try validateSource(request, harness: "claude", db: db)
}

func retryButton(_ request: Request) throws -> (pid_t, AXUIElement) {
    let (pid, nodes) = try snapshot(request)
    guard let index = quotaRetryIndex(nodes.map { ($0.role, $0.title) }),
          attribute(nodes[index].element, kAXEnabledAttribute as String) as? Bool == true else {
        throw HelperError.refused("Cannot identify an enabled Retry for the latest Claude quota error")
    }
    return (pid, nodes[index].element)
}

func openRecoveryChat(_ request: Request) throws {
    _ = try front()
    var components = URLComponents()
    components.scheme = "conductor"
    components.host = "workspace"
    components.queryItems = [URLQueryItem(name: "id", value: request.workspace), URLQueryItem(name: "session", value: request.session)]
    guard let url = components.url else { throw HelperError.refused("Cannot construct Conductor route") }
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.activates = false
    // Only the verified, already-running Conductor app may receive this fixed URL.
    NSWorkspace.shared.open([url], withApplicationAt: conductorPath, configuration: configuration)
}

func prepareRetry(_ request: Request) throws {
    try validate(request)
    try openRecoveryChat(request)
    let deadline = Date().addingTimeInterval(6)
    var last: Error = HelperError.refused("Waiting for source chat")
    while Date() < deadline {
        do { _ = try retryButton(request); try validate(request); return }
        catch { last = error }
        Thread.sleep(forTimeInterval: 0.2)
    }
    throw last
}

func checkedClickPoint(_ button: AXUIElement, pid: pid_t) throws -> CGPoint {
    guard let p = attribute(button, kAXPositionAttribute as String),
          let s = attribute(button, kAXSizeAttribute as String),
          CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else {
        throw HelperError.refused("Conductor control has no accessible bounds")
    }
    var point = CGPoint.zero
    var size = CGSize.zero
    guard AXValueGetValue(unsafeBitCast(p, to: AXValue.self), .cgPoint, &point),
          AXValueGetValue(unsafeBitCast(s, to: AXValue.self), .cgSize, &size),
          size.width > 0, size.height > 0, size.width < 1000, size.height < 300 else {
        throw HelperError.refused("Conductor control has invalid bounds")
    }
    let center = CGPoint(x: point.x + size.width / 2, y: point.y + size.height / 2)
    // Hit-test the derived location: never click an overlay or another app.
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(center.x), Float(center.y), &hit) == .success,
          let hit else { throw HelperError.refused("Cannot verify Conductor click location") }
    var ancestor: AXUIElement? = hit
    var matches = false
    for _ in 0..<8 {
        guard let current = ancestor else { break }
        if CFEqual(current, button) { matches = true; break }
        ancestor = attribute(current, kAXParentAttribute as String).map { unsafeBitCast($0, to: AXUIElement.self) }
    }
    guard matches, try front() == pid else { throw HelperError.refused("Conductor control is obscured or focus changed") }
    return center
}

func postClick(_ center: CGPoint, pid: pid_t) throws {
    guard try front() == pid else { throw HelperError.refused("Conductor focus changed") }
    for type in [CGEventType.leftMouseDown, .leftMouseUp] {
        guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: center, mouseButton: .left) else {
            throw HelperError.refused("Cannot create Conductor click event")
        }
        event.post(tap: .cghidEventTap)
    }
}

func clickNode(_ element: AXUIElement, pid: pid_t) throws {
    var actions: CFArray?
    if AXUIElementCopyActionNames(element, &actions) == .success,
       let available = actions as? [String] {
        var owner: pid_t = 0
        guard AXUIElementGetPid(element, &owner) == .success, owner == pid,
              try front() == pid else {
            throw HelperError.refused("Conductor control or focus changed")
        }
        if available.contains(kAXPressAction as String) {
            let result = AXUIElementPerformAction(element, kAXPressAction as CFString)
            if result == .success { return }
            guard result == .actionUnsupported else {
                throw HelperError.refused("Conductor control activation is unconfirmed")
            }
        } else if (attribute(element, kAXRoleAttribute as String) as? String) == "AXPopUpButton",
                  available.contains(kAXShowMenuAction as String) {
            // Conductor's web pop-up advertises AXShowMenu, but opens on Space.
            let app = AXUIElementCreateApplication(pid)
            guard AXUIElementSetAttributeValue(element, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success,
                  try front() == pid, let focused = attribute(app, kAXFocusedUIElementAttribute as String),
                  CFEqual(focused, element),
                  let down = CGEvent(keyboardEventSource: nil, virtualKey: 49, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: 49, keyDown: false)
            else { throw HelperError.refused("Cannot focus the Conductor menu control") }
            down.postToPid(pid)
            up.postToPid(pid)
            return
        }
    }
    try postClick(checkedClickPoint(element, pid: pid), pid: pid)
}

func submitRetry(_ request: Request, ledger: IntentLedger) throws {
    try validate(request)
    let (pid, button) = try retryButton(request)
    let center = try checkedClickPoint(button, pid: pid)
    try validate(request)
    try ledger.record(request)
    try postClick(center, pid: pid)
}
