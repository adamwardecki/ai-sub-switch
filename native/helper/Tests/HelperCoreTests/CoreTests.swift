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
    func testSourceValidationRejectsStaleOrCancelledTurns() throws {
        let db = try Database(path: ":memory:", readOnly: false)
        try db.execute("CREATE TABLE workspaces(local_id TEXT,state TEXT)")
        try db.execute("CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,status TEXT,is_hidden INTEGER,model TEXT,claude_effort_level TEXT)")
        try db.execute("CREATE TABLE session_messages(session_id TEXT,role TEXT,turn_id TEXT,cancelled_at TEXT,sent_at TEXT,created_at TEXT)")
        try db.execute("CREATE TABLE session_events(session_id TEXT,event_type TEXT,reverted_at TEXT,content TEXT,session_index INTEGER)")
        try db.execute("INSERT INTO workspaces VALUES(?, 'ready')", [workspace])
        try db.execute("INSERT INTO sessions VALUES(?,?,'claude','idle',0,'sonnet','high')", [session,workspace])
        try db.execute("INSERT INTO session_messages VALUES(?,'user',?,NULL,'2026-11-26T10:00:00Z','2026-11-26T10:00:00Z')", [session,turn])
        for (index, raw) in [
            ["type":"rate_limit_event","rate_limit_info":["status":"rejected","rateLimitType":"five_hour","resetsAt":1795700000]],
            ["type":"assistant","error":"rate_limit","api_error_status":429]
        ].enumerated() {
            let data = try JSONSerialization.data(withJSONObject: ["turnId":turn,"rawPayload":raw])
            try db.execute("INSERT INTO session_events VALUES(?,'agent',NULL,?,?)", [session,String(data:data,encoding:.utf8)!,String(index)])
        }
        try validateSource(try request(), db: db)
        XCTAssertThrowsError(try validateSource(try request(["model":"opus"]), db: db))
        try db.execute("UPDATE session_messages SET cancelled_at='now'")
        XCTAssertThrowsError(try validateSource(try request(), db: db))
        try db.execute("UPDATE session_messages SET cancelled_at=NULL,turn_id=?", [UUID().uuidString])
        XCTAssertThrowsError(try validateSource(try request(), db: db))
    }
}
