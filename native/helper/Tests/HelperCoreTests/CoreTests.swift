import XCTest
@testable import HelperCore

final class CoreTests: XCTestCase {
    let workspace = "11111111-1111-4111-8111-111111111111"
    let session = "22222222-2222-4222-8222-222222222222"
    let turn = "33333333-3333-4333-8333-333333333333"
    func request(_ extra: [String: Any] = [:]) throws -> Request {
        var body: [String: Any] = ["version": 1, "command": "retry", "workspace": workspace,
                                  "session": session, "turn": turn, "model": "sonnet", "effort": "high"]
        body.merge(extra) { _, new in new }
        return try Request(data: JSONSerialization.data(withJSONObject: body))
    }
    func testDesktopReadsRunOnMainThread() {
        let done = expectation(description: "main-thread desktop read")
        DispatchQueue.global().async {
            let isMain = onMainThread { Thread.isMainThread }
            XCTAssertTrue(isMain)
            done.fulfill()
        }
        wait(for: [done], timeout: 2)
    }
    func testProtocolRejectsUnboundedActions() throws {
        XCTAssertEqual(try request().session, session)
        XCTAssertThrowsError(try request(["command": "click"]))
        XCTAssertThrowsError(try request(["url": "file:///tmp/test"]))
        XCTAssertThrowsError(try request(["session": "not-a-uuid"]))
        XCTAssertThrowsError(try request(["version": true]))
        XCTAssertThrowsError(try Request(data: Data(repeating: 32, count: 16385)))
        XCTAssertThrowsError(try Request(data: Data("{\"version\":1,\"command\":\"status\",\"model\":\"x\"}".utf8)))
    }
    func testQuotaButtonMustBelongToLatestError() {
        let nodes = [("AXStaticText", "Claude Code error: You've hit your 5-hour limit"), ("AXButton", "Retry")]
        XCTAssertEqual(quotaRetryIndex(nodes), 1)
        XCTAssertNil(quotaRetryIndex(nodes + [("AXStaticText", "Claude Code error: Server unavailable"), ("AXButton", "Retry")]))
        XCTAssertNil(quotaRetryIndex([("AXButton", "Retry")]))
    }
    func testRestartRequestAcceptsOnlyTheScopedAction() throws {
        XCTAssertEqual(try request(["command": "restart-retry"]).session, session)
        XCTAssertThrowsError(try request(["command": "restart-retry", "text": "/clear"]))
    }
    func testIntentIsDurableAndCannotBeRepeated() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let path = dir.appendingPathComponent("intents.sqlite").path
        try IntentLedger(path: path).record(try request())
        XCTAssertThrowsError(try IntentLedger(path: path).record(try request()))
    }
    func testLedgerIsVersionOneAndRefusesOtherVersions() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let path = dir.appendingPathComponent("intents.sqlite").path
        _ = try IntentLedger(path: path)
        let created = try Database(path: path, readOnly: true)
        XCTAssertEqual(try created.rows("PRAGMA user_version").first?["user_version"], "1")

        let other = dir.appendingPathComponent("other.sqlite").path
        XCTAssertTrue(FileManager.default.createFile(atPath: other, contents: nil, attributes: [.posixPermissions: 0o600]))
        try Database(path: other, readOnly: false).execute("PRAGMA user_version=2")
        XCTAssertThrowsError(try IntentLedger(path: other))
    }
    /// A Conductor database with the real column names, one source chat and its user turn.
    func sourceDatabase(harness: String, model: String) throws -> Database {
        let db = try Database(path: ":memory:", readOnly: false)
        try db.execute("CREATE TABLE workspaces(local_id TEXT,state TEXT)")
        try db.execute("CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,status TEXT,is_hidden INTEGER,model TEXT,claude_effort_level TEXT,codex_thinking_level TEXT)")
        try db.execute("CREATE TABLE session_events(session_id TEXT,event_type TEXT,reverted_at TEXT,content TEXT,session_index INTEGER,event_id TEXT)")
        try db.execute("INSERT INTO workspaces VALUES(?, 'ready')", [workspace])
        // Both effort columns are set on every chat; give them different values.
        let (claude, codex) = harness == "codex" ? ("low", "high") : ("high", "low")
        try db.execute("INSERT INTO sessions VALUES(?,?,?,'idle',0,?,?,?)", [session, workspace, harness, model, claude, codex])
        try userTurn(db, turn: turn, index: 0)
        return db
    }
    func userTurn(_ db: Database, turn: String, index: Int, state: String = "sent") throws {
        let data = try JSONSerialization.data(withJSONObject: ["turnId": turn, "state": state, "message": "go"])
        try db.execute("INSERT INTO session_events VALUES(?,'userMessage',NULL,?,?,?)",
                       [session, String(decoding: data, as: UTF8.self), String(index), "user-\(index)"])
    }
    /// An agent row whose content is not JSON; it must be ignored, not break the query.
    func malformedAgentEvent(_ db: Database, index: Int) throws {
        try db.execute("INSERT INTO session_events VALUES(?,'agent',NULL,'{not json',?,?)",
                       [session, String(index), "bad-\(index)"])
    }
    func agentEvent(_ db: Database, _ raw: [String: Any], index: Int) throws {
        let data = try JSONSerialization.data(withJSONObject: ["turnId": turn, "rawPayload": raw])
        try db.execute("INSERT INTO session_events VALUES(?,'agent',NULL,?,?,?)",
                       [session, String(decoding: data, as: UTF8.self), String(index), "agent-\(index)"])
    }
    func testSourceValidationRejectsStaleOrCancelledTurns() throws {
        let db = try sourceDatabase(harness: "claude", model: "sonnet")
        try malformedAgentEvent(db, index: 1)
        try agentEvent(db, ["type":"rate_limit_event","rate_limit_info":["status":"rejected","rateLimitType":"five_hour","resetsAt":1795700000]], index: 1)
        try agentEvent(db, ["type":"assistant","error":"rate_limit","api_error_status":429], index: 2)
        try validateSource(try request(), harness: "claude", db: db)
        XCTAssertThrowsError(try validateSource(try request(["model":"opus"]), harness: "claude", db: db))
        XCTAssertThrowsError(try validateSource(try request(["effort":"low"]), harness: "claude", db: db))
        XCTAssertThrowsError(try validateSource(try request(), harness: "codex", db: db))
        try db.execute("UPDATE session_events SET content=json_set(content,'$.state','cancelled') WHERE event_type='userMessage'")
        XCTAssertThrowsError(try validateSource(try request(), harness: "claude", db: db))
        try db.execute("UPDATE session_events SET content=json_set(content,'$.state','sent','$.turnId',?) WHERE event_type='userMessage'",
                       [UUID().uuidString.lowercased()])
        XCTAssertThrowsError(try validateSource(try request(), harness: "claude", db: db))
    }
    func testSourceValidationUsesTheNewestUserTurnAndFailsClosed() throws {
        let db = try sourceDatabase(harness: "claude", model: "sonnet")
        try agentEvent(db, ["type":"rate_limit_event","rate_limit_info":["status":"rejected","rateLimitType":"five_hour","resetsAt":1795700000]], index: 1)
        try agentEvent(db, ["type":"assistant","error":"rate_limit","api_error_status":429], index: 2)
        try validateSource(try request(), harness: "claude", db: db)
        // A newer turn replaces the blocked one.
        try userTurn(db, turn: UUID().uuidString.lowercased(), index: 3)
        XCTAssertThrowsError(try validateSource(try request(), harness: "claude", db: db))
        // A reverted newer turn does not count.
        try db.execute("UPDATE session_events SET reverted_at='now' WHERE session_index=3")
        try validateSource(try request(), harness: "claude", db: db)
        // An unreadable newest user turn is refused, not skipped.
        try db.execute("INSERT INTO session_events VALUES(?,'userMessage',NULL,'not json',4,'bad')", [session])
        XCTAssertThrowsError(try validateSource(try request(), harness: "claude", db: db))
    }
    func testCodexSourceNeedsTheUsageLimitEvent() throws {
        let db = try sourceDatabase(harness: "codex", model: "gpt-6.2-sol")
        try malformedAgentEvent(db, index: 1)
        try agentEvent(db, ["event": ["type": "turn.failed", "error": [
            "message": "You've hit your usage limit. try again at Dec 5th, 2026 3:03 AM.",
            "codexErrorInfo": "usageLimitExceeded"]]], index: 1)
        let codex = try request(["model": "gpt-6.2-sol"])
        try validateSource(codex, harness: "codex", db: db)
        XCTAssertThrowsError(try validateSource(codex, harness: "claude", db: db))
        // The Codex chat's effort is codex_thinking_level, not claude_effort_level.
        XCTAssertThrowsError(try validateSource(try request(["model": "gpt-6.2-sol", "effort": "low"]), harness: "codex", db: db))
        try db.execute("UPDATE session_events SET content=json_set(content,'$.rawPayload.event.error.codexErrorInfo','other') WHERE event_id='agent-1'")
        XCTAssertThrowsError(try validateSource(codex, harness: "codex", db: db))
        try db.execute("UPDATE session_events SET content=json_set(content,'$.rawPayload.event.error.codexErrorInfo','usageLimitExceeded','$.rawPayload.event.type','turn.completed') WHERE event_id='agent-1'")
        XCTAssertThrowsError(try validateSource(codex, harness: "codex", db: db))
        try db.execute("UPDATE session_events SET content=json_set(content,'$.rawPayload.event.type','turn.failed','$.turnId',?) WHERE event_id='agent-1'",
                       [UUID().uuidString.lowercased()])
        XCTAssertThrowsError(try validateSource(codex, harness: "codex", db: db))
    }
    func codexLimit() -> [String: Any] {
        ["event": ["type": "turn.failed", "error": [
            "message": "You've hit your usage limit.", "codexErrorInfo": "usageLimitExceeded"]]]
    }
    func testCodexSourceThatResumedOnTheSameTurnIsRefused() throws {
        // Conductor can reuse the failed turnId when the chat resumes.
        let db = try sourceDatabase(harness: "codex", model: "gpt-6.2-sol")
        try agentEvent(db, codexLimit(), index: 1)
        let codex = try request(["model": "gpt-6.2-sol"])
        try validateSource(codex, harness: "codex", db: db)
        try agentEvent(db, ["event": ["type": "turn.started"]], index: 2)
        try agentEvent(db, ["event": ["type": "turn.completed"]], index: 3)
        XCTAssertThrowsError(try validateSource(codex, harness: "codex", db: db))
        // A new usage limit after the resume blocks the turn again.
        try agentEvent(db, codexLimit(), index: 4)
        try validateSource(codex, harness: "codex", db: db)
    }
    func testCodexSourceStaysBlockedAfterEventsThatAreNotATurnBoundary() throws {
        let db = try sourceDatabase(harness: "codex", model: "gpt-6.2-sol")
        try agentEvent(db, codexLimit(), index: 1)
        try agentEvent(db, ["event": ["type": "codex.subAgentStatus"]], index: 2)
        try validateSource(try request(["model": "gpt-6.2-sol"]), harness: "codex", db: db)
    }
    func testCodexLimitViewIsRecognisedFromTheCapture() throws {
        let lines = try String(contentsOf: fixtureURL("ax/codex-limit-view.txt"), encoding: .utf8)
            .split(separator: "\n").map { line -> (String, String) in
                let parts = line.split(separator: "|", maxSplits: 1).map(String.init)
                return (parts[0], parts.count > 1 ? parts[1] : "")
            }
        // The capture is Conductor's post-reset view: the limit has passed.
        XCTAssertNil(codexLimitIndex(lines))
        let banner: Set<String> = ["Usage limit has reset", "Resume now", "Turn on auto-resume"]
        XCTAssertEqual(codexLimitIndex(lines.filter { !banner.contains($0.1) }), 0)
        XCTAssertNil(codexLimitIndex([("AXStaticText", "All good")]))
    }
    func testCodexLimitViewAfterTheResetIsRefused() {
        let pair = [("AXStaticText", "Usage limit reached"), ("AXButton", "see error")]
        let reset = ("AXStaticText", "Usage limit has reset")
        XCTAssertNil(codexLimitIndex(pair + [("AXGroup", ""), reset]))
        // A new limit after the reset is the view again.
        XCTAssertEqual(codexLimitIndex(pair + [reset] + pair), 3)
    }
    func testCodexLimitViewNeedsTheExactPair() {
        let pair = [("AXStaticText", "Usage limit reached"), ("AXButton", "see error")]
        // The live walk includes containers the capture filtered out.
        XCTAssertEqual(codexLimitIndex([("AXGroup", ""), pair[0], ("AXGroup", ""), pair[1]]), 1)
        XCTAssertEqual(codexLimitIndex(pair + [("AXStaticText", "later")] + pair), 3)
        // A chat message that only mentions the limit is not the view.
        XCTAssertNil(codexLimitIndex([("AXStaticText", "You’ve hit your usage limit. Usage limit reached?"),
                                      ("AXButton", "see error")]))
        XCTAssertNil(codexLimitIndex([("AXStaticText", "We talked about the usage limit"), ("AXButton", "Retry")]))
        // The text alone, or followed by anything but "see error", is not the view.
        XCTAssertNil(codexLimitIndex([pair[0]]))
        XCTAssertNil(codexLimitIndex([pair[0], ("AXButton", "Retry"), pair[1]]))
        XCTAssertNil(codexLimitIndex([pair[0], ("AXStaticText", "see error")]))
        XCTAssertNil(codexLimitIndex([pair[1], pair[0]]))
    }
    func testCodexLimitPairSkipsOnlyRolesTheCaptureLeftOut() {
        let text = ("AXStaticText", "Usage limit reached")
        let button = ("AXButton", "see error")
        // Roles scripts/ax-dump.swift prints break the pair…
        XCTAssertNil(codexLimitIndex([text, ("AXPopUpButton", "More"), button]))
        XCTAssertNil(codexLimitIndex([text, ("AXTextField", ""), button]))
        // …roles it does not print are skipped.
        XCTAssertEqual(codexLimitIndex([text, ("AXLink", "Details"), button]), 0)
        XCTAssertEqual(codexLimitIndex([text, ("AXHeading", "Codex"), ("AXLink", ""), button]), 0)
    }
    func testManagedVersionComesOnlyFromTheDataFolder() {
        let data = URL(fileURLWithPath: "/Users/me/Library/Application Support/com.conductor.app")
        func version(_ path: String, name: String = "claude") -> String? {
            managedVersion(resolved: URL(fileURLWithPath: path), data: data, name: name)
        }
        let root = data.path
        XCTAssertEqual(version("\(root)/agent-binaries/claude/2.1.332/claude"), "2.1.332")
        XCTAssertEqual(version("\(root)/./agent-binaries/claude/2.1.332/claude"), "2.1.332")
        XCTAssertEqual(version("\(root)/agent-binaries/codex/0.172.0/codex", name: "codex"), "0.172.0")
        // A link outside the data folder, or a resolution that failed (still bin/claude).
        XCTAssertNil(version("/opt/agent-binaries/claude/2.1.332/claude"))
        XCTAssertNil(version("\(root)/other/agent-binaries/claude/2.1.332/claude"))
        XCTAssertNil(version("\(root)/bin/claude"))
        // A non-numeric version folder.
        XCTAssertNil(version("\(root)/agent-binaries/claude/latest/claude"))
        XCTAssertNil(version("\(root)/agent-binaries/claude/2.1.x/claude"))
        XCTAssertNil(version("\(root)/agent-binaries/claude/2..1/claude"))
        // The wrong leaf name or harness folder.
        XCTAssertNil(version("\(root)/agent-binaries/claude/2.1.332/claude-helper"))
        XCTAssertNil(version("\(root)/agent-binaries/codex/2.1.332/claude"))
        XCTAssertNil(version("\(root)/agent-binaries/claude/2.1.332/claude", name: "codex"))
    }
}
