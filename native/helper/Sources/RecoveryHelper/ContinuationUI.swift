import AppKit
import ApplicationServices
import Darwin
import HelperCore

private let draftsURL = URL(fileURLWithPath: conductorDatabase)
    .deletingLastPathComponent().appendingPathComponent("local-storage.subsystem.composer-drafts.json")
private let catalogURL = URL(fileURLWithPath: conductorDatabase)
    .deletingLastPathComponent().appendingPathComponent("local-storage.subsystem.model-catalog-cache-v1.json")

/// The Claude Code version Conductor manages: bin/claude links to
/// agent-binaries/claude/<version>/claude in Conductor's data directory.
/// Anything else is refused rather than guessed.
private func managedClaudeVersion() throws -> String {
    let data = URL(fileURLWithPath: conductorDatabase).deletingLastPathComponent()
    let binary = data.appendingPathComponent("bin/claude").resolvingSymlinksInPath()
    let parts = Array(binary.pathComponents.suffix(4))
    guard parts.count == 4, parts[0] == "agent-binaries", parts[1] == "claude", parts[3] == "claude",
          parts[2].range(of: #"\A[0-9]+(\.[0-9]+)*\z"#, options: .regularExpression) != nil,
          binary.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().path == data.resolvingSymlinksInPath().path
    else { throw HelperError.refused("The installed Claude Code version is unknown") }
    return parts[2]
}

/// Resolve the requested model in Conductor's own catalog; unknown ids are refused.
private func harnessTarget(_ request: ContinuationRequest) throws -> HarnessTarget {
    let version = request.targetHarness == "claude" ? try managedClaudeVersion() : nil
    return try HarnessCatalog(data: Data(contentsOf: catalogURL), harness: request.targetHarness, version: version)
        .target(model: request.targetModel, effort: request.targetEffort)
}
private let composerLabel = "What do you want to work on?"
private let modelSearch = "Search models"

private struct ChatUI {
    let pid: pid_t
    let session: String
    let nodes: [Node]

    func one(_ predicate: (Node) -> Bool) throws -> Node {
        let candidates = nodes.filter(predicate)
        guard candidates.count == 1 else {
            throw HelperError.refused("Cannot identify a unique Conductor control")
        }
        return candidates[0]
    }
}

private func accessibleName(_ element: AXUIElement, role: String) -> String {
    for name in [kAXTitleAttribute, kAXDescriptionAttribute, "AXPlaceholderValue"] {
        if let label = attribute(element, name as String) as? String, !label.isEmpty { return label }
    }
    if role == "AXStaticText" || role == "AXMenuItem" {
        return attribute(element, kAXValueAttribute as String) as? String ?? ""
    }
    return ""
}

private func walk(_ root: AXUIElement, skipWebAreas: Bool = false) throws -> [Node] {
    var stack = [root]
    var result = [Node]()
    let deadline = Date().addingTimeInterval(3)
    while let element = stack.popLast() {
        guard result.count < 2000, Date() < deadline else { throw HelperError.refused("Conductor view is too large") }
        let role = attribute(element, kAXRoleAttribute as String) as? String ?? ""
        if role == "AXWebArea", skipWebAreas, !CFEqual(element, root) { continue }
        result.append(Node(element: element, role: role, title: accessibleName(element, role: role)))
        if let children = attribute(element, kAXChildrenAttribute as String) as? [AXUIElement] {
            stack.append(contentsOf: children.reversed())
        }
    }
    return result
}

private func chatUI(workspace: String, pid expectedPID: pid_t? = nil) throws -> ChatUI {
    let pid = try front()
    guard expectedPID == nil || expectedPID == pid else { throw HelperError.refused("Conductor changed") }
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.5)
    guard let current = attribute(app, kAXFocusedWindowAttribute as String),
          CFGetTypeID(current) == AXUIElementGetTypeID()
    else { throw HelperError.refused("Conductor has no focused window") }
    let window = unsafeBitCast(current, to: AXUIElement.self)
    let matches = try walk(window).compactMap { node -> (Node, String)? in
        guard node.role == "AXWebArea", let raw = attribute(node.element, "AXURL"),
              let url = (raw as? URL) ?? (raw as? String).flatMap(URL.init(string:)),
              let route = URLComponents(url: url, resolvingAgainstBaseURL: false),
              route.scheme == "tauri", route.host == "localhost",
              route.path.range(of: #"\A/project/[a-f0-9-]{36}/workspace/"# + workspace + #"\z"#, options: .regularExpression) != nil
        else { return nil }
        let items = route.queryItems?.filter { $0.name == "sessionId" }
        guard items?.count == 1, let value = items?.first?.value, let id = UUID(uuidString: value)
        else { return nil }
        return (node, id.uuidString.lowercased())
    }
    guard matches.count == 1 else { throw HelperError.refused("Conductor workspace changed") }
    let (webArea, session) = matches[0]
    return ChatUI(pid: pid, session: session, nodes: try walk(webArea.element, skipWebAreas: true))
}

private func requireChat(_ ui: ChatUI, _ session: String) throws {
    guard ui.session == session else { throw HelperError.refused("Conductor chat changed") }
}

private func button(_ ui: ChatUI, title: String) throws -> Node {
    try ui.one { $0.role == "AXButton" && $0.title == title }
}

private func poll<T>(
    seconds: TimeInterval,
    timeoutMessage: String = "Conductor did not show the expected draft state",
    _ block: () throws -> T?
) throws -> T {
    let deadline = Date().addingTimeInterval(seconds)
    repeat {
        if let result = try block() { return result }
        Thread.sleep(forTimeInterval: 0.12)
    } while Date() < deadline
    throw HelperError.refused(timeoutMessage)
}

private func database() throws -> Database {
    try Database(path: conductorDatabase, readOnly: true)
}

private func verifySource(_ request: ContinuationRequest) throws -> String {
    let db = try database()
    try db.execute("BEGIN")
    try validateSource(request.source, harness: request.sourceHarness, db: db)
    // SQLite may evaluate json_extract before json_valid, so each one is guarded.
    // `failure` is one of two fixed strings, never request text.
    let failure = request.sourceHarness == "codex"
        ? """
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.event.type') END='turn.failed'
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.event.error.codexErrorInfo') END='usageLimitExceeded'
          """
        : """
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.type') END='assistant'
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.error') END='rate_limit'
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.api_error_status') END=429
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.parent_tool_use_id') END IS NULL
          AND CASE WHEN json_valid(content) THEN json_extract(content,'$.rawPayload.agent_id') END IS NULL
          """
    let latest = try db.rows("""
        SELECT event_id FROM session_events WHERE session_id=? AND event_type='agent'
        AND reverted_at IS NULL AND json_valid(content)
        AND CASE WHEN json_valid(content) THEN json_extract(content,'$.turnId') END=?
        \(failure)
        ORDER BY session_index DESC LIMIT 1
        """, [request.source.session, request.source.turn])
    guard latest.first?["event_id"] == request.event else { throw HelperError.refused("Usage limit failure changed") }
    let titles = try db.rows("""
        SELECT s.id,s.title FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
        WHERE s.workspace_id=? AND w.state='ready' AND COALESCE(w.hosting_server_url,'') IN ('','/')
        AND s.closed_at IS NULL AND COALESCE(s.is_hidden,0)=0
        """, [request.source.workspace])
    guard let title = titles.first(where: { $0["id"] == request.source.session })?["title"],
          !title.isEmpty, title.utf8.count <= 240, !title.contains("\n"),
          titles.filter({ $0["title"] == title }).count == 1
    else { throw HelperError.refused("Source transcript title is missing or ambiguous") }
    return title
}

private func workspaceSessions(_ workspace: String) throws -> Set<String> {
    Set(try database().rows("SELECT id FROM sessions WHERE workspace_id=?", [workspace]).compactMap { $0["id"] })
}

private func draftMarkdown(_ destination: String) throws -> String {
    let file: FileHandle
    do { file = try FileHandle(forReadingFrom: draftsURL) }
    catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError { return "" }
    defer { try? file.close() }
    let bytes = try file.read(upToCount: 5 * 1024 * 1024 + 1) ?? Data()
    return try continuationDraftMarkdown(bytes, session: destination)
}

private func activeEditor(_ ui: ChatUI) throws -> Node {
    try ui.one { ($0.role == "AXTextArea" || $0.role == "AXTextField") && $0.title == composerLabel }
}

private func hasFocus(_ node: Node, pid: pid_t) -> Bool {
    let app = AXUIElementCreateApplication(pid)
    guard let focused = attribute(app, kAXFocusedUIElementAttribute as String),
          CFGetTypeID(focused) == AXUIElementGetTypeID()
    else { return false }
    return CFEqual(focused, node.element)
}

private func typeFixedText(_ text: String, into node: Node, pid: pid_t, atEnd: Bool = false) throws {
    guard try front() == pid, hasFocus(node, pid: pid)
    else { throw HelperError.refused("Conductor text focus changed") }
    if atEnd {
        for keyDown in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: 125, keyDown: keyDown)
            else { throw HelperError.refused("Cannot position the destination composer") }
            event.flags = .maskCommand
            event.postToPid(pid)
        }
    }
    let characters = Array(text.utf16)
    for start in stride(from: 0, to: characters.count, by: 12) {
        let chunk = Array(characters[start..<min(start + 12, characters.count)])
        for keyDown in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: keyDown)
            else { throw HelperError.refused("Cannot enter the fixed Conductor text") }
            event.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
            event.postToPid(pid)
        }
    }
}

func restartRetry(_ request: Request) throws {
    let db = try database()
    let local = try db.rows("""
        SELECT s.id FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
        WHERE s.id=? AND s.workspace_id=? AND s.closed_at IS NULL
        AND COALESCE(w.hosting_server_url,'') IN ('','/')
        """, [request.session, request.workspace])
    guard local.count == 1 else { throw HelperError.refused("Claude restart requires a local chat") }
    try validate(request)
    let (pid, _) = try retryButton(request)
    let ui = try chatUI(workspace: request.workspace, pid: pid)
    try requireChat(ui, request.session)

    let command = "/restart"
    let confirmation = "Restarted Claude Code"
    let failure = "Failed to restart Claude Code"
    func current() throws -> ChatUI {
        let ui = try chatUI(workspace: request.workspace, pid: pid)
        try requireChat(ui, request.session)
        return ui
    }
    func value(_ editor: Node) -> String {
        (attribute(editor.element, kAXValueAttribute as String) as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
    func notification(_ ui: ChatUI, _ title: String) throws -> Bool {
        for node in ui.nodes where node.title.hasPrefix("Notifications") {
            if try walk(node.element).contains(where: { $0.role == "AXHeading" && $0.title == title }) {
                return true
            }
        }
        return false
    }

    let initial = try activeEditor(ui)
    guard (value(initial).isEmpty || value(initial) == composerLabel),
          try draftMarkdown(request.session).isEmpty,
          try !notification(ui, confirmation), try !notification(ui, failure)
    else { throw HelperError.refused("Conductor has an existing draft or restart result") }
    if !hasFocus(initial, pid: pid) {
        _ = AXUIElementSetAttributeValue(initial.element, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    }
    let editor = try activeEditor(current())
    guard (value(editor).isEmpty || value(editor) == composerLabel),
          try draftMarkdown(request.session).isEmpty
    else { throw HelperError.refused("The Conductor draft changed") }
    try typeFixedText(command + " ", into: editor, pid: pid)

    let send = try poll(seconds: 3, timeoutMessage: "Conductor did not enable Send for /restart") {
        let ui = try current()
        let editor = try activeEditor(ui)
        guard value(editor) == command, hasFocus(editor, pid: pid),
              !ui.nodes.contains(where: { $0.role == "AXButton" && $0.title.hasPrefix("Remove ") })
        else { return nil as Node? }
        return try? enabledSendControl(ui, editor: editor)
    }
    let draft = try draftMarkdown(request.session).trimmingCharacters(in: .whitespacesAndNewlines)
    guard draft.isEmpty || draft == command else { throw HelperError.refused("The Conductor draft changed") }
    try validate(request)
    let final = try current()
    let selected = try activeEditor(final)
    guard hasFocus(selected, pid: pid), value(selected) == command,
          !final.nodes.contains(where: { $0.role == "AXButton" && $0.title.hasPrefix("Remove ") }),
          CFEqual(try enabledSendControl(final, editor: selected).element, send.element)
    else { throw HelperError.refused("The Conductor restart command changed") }
    // Conductor's Send can be keyboard-focusable even when its AX hit-test
    // returns a surrounding group. Activate the verified button with Space.
    guard AXUIElementSetAttributeValue(send.element, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success
    else { throw HelperError.refused("Cannot focus Send for /restart") }
    let focusedSend = try poll(seconds: 2, timeoutMessage: "Conductor did not focus Send for /restart") {
        let ui = try current()
        let editor = try activeEditor(ui)
        guard value(editor) == command,
              !ui.nodes.contains(where: { $0.role == "AXButton" && $0.title.hasPrefix("Remove ") }),
              let control = try? enabledSendControl(ui, editor: editor),
              CFEqual(control.element, send.element), hasFocus(control, pid: pid)
        else { return nil as Node? }
        return control
    }
    guard try front() == pid, hasFocus(focusedSend, pid: pid),
          let down = CGEvent(keyboardEventSource: nil, virtualKey: 49, keyDown: true),
          let up = CGEvent(keyboardEventSource: nil, virtualKey: 49, keyDown: false)
    else { throw HelperError.refused("Conductor Send focus changed before /restart") }
    down.postToPid(pid)
    up.postToPid(pid)
    let _: Bool = try poll(seconds: 7, timeoutMessage: "Conductor did not confirm the Claude restart after Send") {
        let ui = try current()
        if try notification(ui, failure) { throw HelperError.refused("Conductor rejected the Claude restart") }
        return try notification(ui, confirmation) ? true : nil
    }
    try validate(request)
    _ = try retryButton(request)
}

private func sendControl(_ request: ContinuationRequest, ui: ChatUI, title: String) throws -> Node {
    let composerLabel = try harnessTarget(request).composerLabel
    _ = try ui.one { $0.role == "AXPopUpButton" && $0.title == composerLabel }
    let attachment = try ui.one { $0.role == "AXButton" && $0.title.hasPrefix("Remove ") }
    let transcriptLabel = "Transcript of \(title).md"
    guard attachment.title == "Remove \(transcriptLabel)"
    else { throw HelperError.refused("The live composer attachments changed") }
    let editor = try activeEditor(ui)
    guard let value = attribute(editor.element, kAXValueAttribute as String) as? String,
          request.matchesComposerValue(value, transcriptLabel: transcriptLabel)
    else { throw HelperError.refused("The continuation composer was edited") }
    return try enabledSendControl(ui, editor: editor)
}

private func enabledSendControl(_ ui: ChatUI, editor: Node) throws -> Node {
    let composer = try ui.one { $0.role == "AXGroup" && $0.title == "composer" }
    let nodes = try walk(composer.element, skipWebAreas: true)
    guard nodes.contains(where: { CFEqual($0.element, editor.element) }) else {
        throw HelperError.refused("Conductor editor is outside the composer")
    }
    let candidates = nodes.filter {
        $0.role == "AXButton" && ($0.title == "Send message" || $0.title.hasPrefix("Send message "))
            && attribute($0.element, kAXEnabledAttribute as String) as? Bool == true
    }
    guard candidates.count == 1 else {
        throw HelperError.refused("Cannot identify a unique Send in the Conductor composer")
    }
    return candidates[0]
}

private func transcriptDigest(_ request: ContinuationRequest, markdown: String, withPrompt: Bool = true) throws -> String {
    guard let path = request.transcriptPath(markdown, withPrompt: withPrompt),
          let directory = try database().rows("SELECT workspace_path FROM workspaces WHERE local_id=?",
                                              [request.source.workspace]).first?["workspace_path"],
          directory.hasPrefix("/")
    else { throw HelperError.refused("Missing verified transcript path") }
    let root = URL(fileURLWithPath: directory, isDirectory: true).resolvingSymlinksInPath()
    let transcript = root.appendingPathComponent(path)
    guard transcript.resolvingSymlinksInPath().path == transcript.path
    else { throw HelperError.refused("Transcript path is not directly inside the workspace") }
    let fd = open(transcript.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard fd >= 0 else { throw HelperError.refused("Cannot read the source transcript export") }
    let reader = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { try? reader.close() }
    var info = stat()
    let limit = 16 * 1024 * 1024
    guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size > 0, info.st_size <= limit,
          let bytes = try reader.read(upToCount: limit + 1), bytes.count == info.st_size
    else { throw HelperError.refused("Source transcript export is unavailable or too large") }
    return ContinuationRequest.digest(bytes)
}

private func verifiedLaunch(_ witness: ContinuationWitness, conductor: pid_t) throws {
    guard conductor == witness.conductor, witness.isFresh(now: Date().timeIntervalSince1970)
    else { throw HelperError.refused("Destination subscription evidence expired or Conductor restarted") }
    var pid = witness.codex
    for level in 0..<3 {
        var process = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &process, size) == size,
              process.pbi_uid == getuid(),
              level != 0 || process.pbi_start_tvsec == witness.started
        else { throw HelperError.refused("Verified Codex process changed") }
        pid = Int32(process.pbi_ppid)
    }
    guard pid == conductor else { throw HelperError.refused("Verified Codex process left Conductor") }
    for (index, name) in ["auth.json", "config.toml"].enumerated() {
        let path = URL(fileURLWithPath: witness.profile).appendingPathComponent(name).path
        var info = stat()
        if lstat(path, &info) != 0 {
            guard errno == ENOENT, witness.files[index] == nil
            else { throw HelperError.refused("Verified Codex profile files changed") }
            continue
        }
        let changed = info.st_ctimespec.tv_sec * 1_000_000_000 + info.st_ctimespec.tv_nsec
        let modified = info.st_mtimespec.tv_sec * 1_000_000_000 + info.st_mtimespec.tv_nsec
        guard info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid(),
              witness.files[index] == [String(info.st_dev), String(info.st_ino), String(changed), String(modified)]
        else { throw HelperError.refused("Verified Codex profile files changed") }
    }
}

func prepareContinuation(_ request: ContinuationRequest, ledger: IntentLedger) throws -> String {
    let target = try harnessTarget(request)
    let source = request.source
    _ = try verifySource(request)
    try openRecoveryChat(source)
    let initial = try poll(seconds: 5) {
        let ui = try? chatUI(workspace: source.workspace)
        return ui?.session == source.session ? ui : nil
    }
    let title = try verifySource(request)
    let sourceEditor = try activeEditor(initial)
    let sourceValue = (attribute(sourceEditor.element, kAXValueAttribute as String) as? String)?
        .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let view = initial.nodes.map { ($0.role, $0.title) }
    let limited = request.sourceHarness == "codex" ? codexLimitIndex(view) : quotaRetryIndex(view)
    guard try draftMarkdown(source.session).isEmpty,
          sourceValue.isEmpty || sourceValue == composerLabel,
          limited != nil
    else { throw HelperError.refused("Source usage limit view or draft has changed") }
    let picker = try initial.one { $0.role == "AXPopUpButton" && $0.title.hasPrefix("Change agent (") }
    let existing = try workspaceSessions(source.workspace)
    try ledger.beginContinuation(request)
    try clickNode(picker.element, pid: initial.pid)

    let search = try poll(seconds: 3) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        try requireChat(ui, source.session)
        guard let field = try? ui.one({
            $0.role == "AXTextField" && $0.title == modelSearch
                && (attribute($0.element, kAXValueAttribute as String) as? String ?? "").isEmpty
        }) else { return nil as Node? }
        if !hasFocus(field, pid: initial.pid) {
            _ = AXUIElementSetAttributeValue(field.element, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        }
        return hasFocus(field, pid: initial.pid) ? field : nil
    }
    try typeFixedText(target.searchText, into: search, pid: initial.pid)
    let option = try poll(seconds: 3) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        try requireChat(ui, source.session)
        _ = try ui.one { $0.role == "AXTextField" && $0.title == modelSearch }
        return try? ui.one {
            target.matchesPickerOption(role: $0.role, title: $0.title)
                && (attribute($0.element, kAXEnabledAttribute as String) as? Bool ?? true)
        }
    }
    _ = try verifySource(request)
    try clickNode(option.element, pid: initial.pid)
    let draft = try poll(seconds: 5) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        if ui.session == source.session { return nil as ChatUI? }
        guard try workspaceSessions(source.workspace).subtracting(existing) == [ui.session]
        else { throw HelperError.refused("Conductor did not create a unique destination") }
        try validateContinuationDestination(request, destination: ui.session, db: database())
        return ui
    }
    guard try draftMarkdown(draft.session).isEmpty else { throw HelperError.refused("New destination already contains a draft") }
    _ = try draft.one { $0.role == "AXStaticText" && $0.title == "Add chat transcripts:" }
    let transcript: Node
    if let visible = try? button(draft, title: title) {
        transcript = visible
    } else {
        let overflow = try draft.one {
            ($0.role == "AXButton" || $0.role == "AXPopUpButton")
                && $0.title.range(of: #"\A\+[1-9][0-9]* more\z"#, options: .regularExpression) != nil
        }
        try clickNode(overflow.element, pid: initial.pid)
        transcript = try poll(seconds: 3) {
            let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
            try requireChat(ui, draft.session)
            return try? button(ui, title: title)
        }
    }
    try clickNode(transcript.element, pid: initial.pid)
    let (editor, exportedDigest) = try poll(seconds: 6) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        try requireChat(ui, draft.session)
        let markdown = try draftMarkdown(draft.session)
        guard !markdown.isEmpty else { return nil as (Node, String)? }
        guard request.matchesDraft(markdown, withPrompt: false)
        else { throw HelperError.refused("Source transcript could not be verified") }
        _ = try button(ui, title: "Remove Transcript of \(title).md")
        return (try activeEditor(ui), try transcriptDigest(request, markdown: markdown, withPrompt: false))
    }
    _ = AXUIElementSetAttributeValue(editor.element, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    if !hasFocus(editor, pid: initial.pid) {
        let center = try checkedClickPoint(editor.element, pid: initial.pid)
        try postClick(center, pid: initial.pid)
    }
    let focusedEditor = try poll(seconds: 2) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        try requireChat(ui, draft.session)
        let editor = try activeEditor(ui)
        return hasFocus(editor, pid: initial.pid) ? editor : nil
    }
    try typeFixedText(request.prompt, into: focusedEditor, pid: initial.pid, atEnd: true)
    let markdown = try poll(seconds: 5) {
        let ui = try chatUI(workspace: source.workspace, pid: initial.pid)
        try requireChat(ui, draft.session)
        let markdown = try draftMarkdown(draft.session)
        if request.matchesDraft(markdown, withPrompt: false) { return nil as String? }
        guard request.matchesDraft(markdown) else { throw HelperError.refused("The continuation text was changed") }
        _ = try sendControl(request, ui: ui, title: title)
        return markdown
    }
    guard try transcriptDigest(request, markdown: markdown) == exportedDigest
    else { throw HelperError.refused("Transcript changed during preparation") }
    try ledger.recordContinuationDraft(request, destination: draft.session,
        digest: ContinuationRequest.digest(Data(markdown.utf8)) + exportedDigest)
    return draft.session
}

func sendContinuation(_ request: ContinuationRequest, ledger: IntentLedger) throws {
    guard let destination = request.destination
    else { throw HelperError.refused("Missing continuation destination") }
    // Only a Codex destination runs from a bound profile the engine witnessed.
    let witness: ContinuationWitness?
    if request.targetHarness == "codex" {
        guard let evidence = request.witness else { throw HelperError.refused("Missing destination evidence") }
        witness = evidence
    } else {
        witness = nil
    }
    let title = try verifySource(request)
    try validateContinuationDestination(request, destination: destination, db: database())
    let ui = try chatUI(workspace: request.source.workspace)
    try requireChat(ui, destination)
    if let witness { try verifiedLaunch(witness, conductor: ui.pid) }
    let markdown = try draftMarkdown(destination)
    guard request.matchesDraft(markdown) else { throw HelperError.refused("The saved continuation draft was edited") }
    _ = try sendControl(request, ui: ui, title: title)
    let exportedDigest = try transcriptDigest(request, markdown: markdown)
    // Revalidate durable state before discovering the final live Send control.
    try validateContinuationDestination(request, destination: destination, db: database())
    guard try draftMarkdown(destination) == markdown,
          try transcriptDigest(request, markdown: markdown) == exportedDigest,
          try verifySource(request) == title
    else { throw HelperError.refused("Continuation changed before Send") }
    let checked = try chatUI(workspace: request.source.workspace, pid: ui.pid)
    try requireChat(checked, destination)
    let currentSend = try sendControl(request, ui: checked, title: title)
    var actions: CFArray?
    guard AXUIElementCopyActionNames(currentSend.element, &actions) == .success,
          (actions as? [String])?.contains(kAXPressAction as String) == true
    else { throw HelperError.refused("Conductor Send is unavailable to the helper") }
    try ledger.authorizeContinuationSend(
        request, digest: ContinuationRequest.digest(Data(markdown.utf8)) + exportedDigest
    )
    if let witness {
        try verifiedLaunch(witness, conductor: front())
    } else {
        guard try front() == ui.pid else { throw HelperError.refused("Conductor changed") }
    }
    guard AXUIElementPerformAction(currentSend.element, kAXPressAction as CFString) == .success
    else { throw HelperError.refused("Conductor Send is unconfirmed") }
}
