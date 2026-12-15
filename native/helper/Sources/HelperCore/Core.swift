import Foundation
import CoreFoundation
import SQLite3
import Darwin

public enum HelperError: Error, CustomStringConvertible {
    case refused(String)
    public var description: String { switch self { case .refused(let message): return message } }
}

public struct Request {
    public let command: String
    public let workspace: String
    public let session: String
    public let turn: String
    public let model: String
    public let effort: String?
    public init(data: Data) throws {
        guard data.count <= 16384,
              let body = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let version = body["version"] as? NSNumber,
              CFGetTypeID(version) != CFBooleanGetTypeID(), version == 1,
              let command = body["command"] as? String,
              ["status", "request-access", "prepare-retry", "restart-retry", "retry"].contains(command)
        else { throw HelperError.refused("Invalid helper request") }
        self.command = command
        let mutation = ["prepare-retry", "restart-retry", "retry"].contains(command)
        let keys: Set<String> = mutation ? ["version","command","workspace","session","turn","model","effort"] : ["version","command"]
        guard Set(body.keys) == keys else { throw HelperError.refused("Unexpected helper request fields") }
        func uuid(_ key: String) throws -> String {
            guard let value = body[key] as? String, let id = UUID(uuidString: value)
            else { throw HelperError.refused("Invalid chat identifier") }
            return id.uuidString.lowercased()
        }
        workspace = mutation ? try uuid("workspace") : ""
        session = mutation ? try uuid("session") : ""
        turn = mutation ? try uuid("turn") : ""
        if mutation {
            guard let model = body["model"] as? String, !model.isEmpty, model.utf8.count <= 128,
                  body["effort"] is NSNull || (body["effort"] as? String).map({ !$0.isEmpty && $0.utf8.count <= 32 }) == true
            else { throw HelperError.refused("Invalid expected model or effort") }
            self.model = model
            self.effort = body["effort"] as? String
        } else { model = ""; effort = nil }
    }
}

public final class Database {
    private var handle: OpaquePointer?
    public init(path: String, readOnly: Bool) throws {
        let flags = readOnly ? SQLITE_OPEN_READONLY : SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE
        guard sqlite3_open_v2(path, &handle, flags, nil) == SQLITE_OK else {
            if let handle { sqlite3_close(handle) }
            handle = nil
            throw HelperError.refused("Cannot open recovery database")
        }
        sqlite3_busy_timeout(handle, 1000)
        if readOnly { try execute("PRAGMA query_only=ON") }
    }
    deinit { sqlite3_close(handle) }
    public func rows(_ sql: String, _ bindings: [String] = []) throws -> [[String: String]] {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(handle, sql, -1, &statement, nil) == SQLITE_OK else { throw HelperError.refused("Unsupported recovery database schema") }
        defer { sqlite3_finalize(statement) }
        for (i, value) in bindings.enumerated() {
            let code = value.withCString { sqlite3_bind_text(statement, Int32(i + 1), $0, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self)) }
            guard code == SQLITE_OK else { throw HelperError.refused("Cannot bind database query") }
        }
        var results = [[String: String]]()
        var bytes = 0
        while true {
            let code = sqlite3_step(statement)
            if code == SQLITE_DONE { return results }
            guard code == SQLITE_ROW else { throw HelperError.refused("Database request refused or recovery intent already exists") }
            var row = [String: String]()
            for i in 0..<sqlite3_column_count(statement) {
                if let text = sqlite3_column_text(statement, i) {
                    let value = String(cString: text)
                    bytes += value.utf8.count
                    guard bytes <= 16 * 1024 * 1024 else { throw HelperError.refused("Source evidence exceeds helper limit") }
                    row[String(cString: sqlite3_column_name(statement, i))] = value
                }
            }
            results.append(row)
        }
    }
    public func execute(_ sql: String, _ bindings: [String] = []) throws { _ = try rows(sql, bindings) }
}

public func validateSource(_ request: Request, harness: String, db: Database) throws {
    guard ["claude", "codex"].contains(harness) else { throw HelperError.refused("Unsupported source harness") }
    // One of two fixed column names, never request text.
    let effort = harness == "codex" ? "codex_thinking_level" : "claude_effort_level"
    let sessions = try db.rows("""
        SELECT s.* FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
        WHERE s.id=? AND s.workspace_id=? AND s.agent_type=?
        AND s.status IN ('idle','error') AND COALESCE(s.is_hidden,0)=0 AND w.state='ready'
        """, [request.session, request.workspace, harness])
    guard let source = sessions.first, sessions.count == 1,
          source["model"] == request.model, source[effort] == request.effort
    else { throw HelperError.refused("Source chat or model changed") }
    // User turns are session_events since Conductor 0.103.0. The newest one
    // must be this turn, sent; an unreadable newest row is refused, not skipped.
    let turns = try db.rows("""
        SELECT CASE WHEN json_valid(content) THEN json_extract(content,'$.turnId') END turn,
               CASE WHEN json_valid(content) THEN json_extract(content,'$.state') END state
        FROM session_events WHERE session_id=? AND event_type='userMessage' AND reverted_at IS NULL
        ORDER BY session_index DESC LIMIT 1
        """, [request.session])
    guard let latest = turns.first, latest["turn"] == request.turn, latest["state"] == "sent"
    else { throw HelperError.refused("Source turn changed or was cancelled") }
    let events = try db.rows("""
        SELECT content FROM session_events WHERE session_id=? AND event_type='agent'
        AND reverted_at IS NULL AND json_valid(content)
        AND CASE WHEN json_valid(content) THEN json_extract(content,'$.turnId') END=?
        ORDER BY session_index
        """, [request.session, request.turn])
    if harness == "codex" {
        // Conductor can reuse the failed turnId when the chat resumes: any turn
        // start, completion or failure after the latest usage-limit failure
        // ends the block. Other events (codex.subAgentStatus…) do not.
        var limited = false
        for event in events {
            guard let content = event["content"],
                  let body = try JSONSerialization.jsonObject(with: Data(content.utf8)) as? [String: Any],
                  let raw = body["rawPayload"] as? [String: Any],
                  let inner = raw["event"] as? [String: Any],
                  let type = inner["type"] as? String
            else { continue }
            if type == "turn.failed", let error = inner["error"] as? [String: Any],
               error["codexErrorInfo"] as? String == "usageLimitExceeded" {
                limited = true
            } else if ["turn.started", "turn.completed", "turn.failed"].contains(type) {
                limited = false
            }
        }
        guard limited else { throw HelperError.refused("Source is not a confirmed Codex usage limit") }
        return
    }
    var rejection = false
    var failure = false
    for event in events {
        guard let content = event["content"],
              let body = try JSONSerialization.jsonObject(with: Data(content.utf8)) as? [String: Any],
              let raw = body["rawPayload"] as? [String: Any],
              raw["parent_tool_use_id"] == nil || raw["parent_tool_use_id"] is NSNull,
              raw["agent_id"] == nil || raw["agent_id"] is NSNull else { continue }
        if raw["type"] as? String == "rate_limit_event",
           let info = raw["rate_limit_info"] as? [String: Any], info["status"] as? String == "rejected",
           ["five_hour","seven_day"].contains(info["rateLimitType"] as? String ?? ""),
           let reset = info["resetsAt"] as? Int, reset > 0, reset < 4_102_444_800 { rejection = true }
        if raw["type"] as? String == "assistant", raw["error"] as? String == "rate_limit",
           raw["api_error_status"] as? Int == 429 { failure = true }
    }
    guard rejection && failure else { throw HelperError.refused("Source is not a confirmed Claude subscription failure") }
}

public func quotaRetryIndex(_ nodes: [(String, String)]) -> Int? {
    var error = ""
    var candidate: Int?
    let pattern = #"you(?:'|’)ve hit your (?:[0-9]+-hour|[0-9]+-day|weekly|daily) limit"#
    for (index, node) in nodes.enumerated() {
        if node.0 == "AXStaticText", node.1.hasPrefix("Claude Code error:") { error = node.1; candidate = nil }
        if node.0 == "AXButton", node.1 == "Retry" {
            candidate = error.range(of: pattern, options: [.regularExpression,.caseInsensitive]) != nil ? index : nil
            error = ""
        }
    }
    return candidate
}

/// The Codex limit view, as captured from Conductor 0.103.0
/// (tests/fixtures/ax/codex-limit-view.txt): the text "Usage limit reached"
/// directly followed by the button "see error". "Directly" is counted among the
/// six roles scripts/ax-dump.swift prints (the set below), as in the capture:
/// every other role between the two (groups, links, headings, images…) is
/// skipped, while any of the six in between breaks the pair. The capture also
/// shows the post-reset view: a later text "Usage limit has reset" means the
/// limit has passed, so the view is refused.
public func codexLimitIndex(_ nodes: [(String, String)]) -> Int? {
    let captured: Set<String> = ["AXStaticText", "AXButton", "AXPopUpButton", "AXMenuItem", "AXTextField", "AXTextArea"]
    let shown = nodes.indices.filter { captured.contains(nodes[$0].0) }
    guard let (text, button) = zip(shown, shown.dropFirst()).reversed().first(where: { text, button in
        nodes[text] == ("AXStaticText", "Usage limit reached") && nodes[button] == ("AXButton", "see error")
    }) else { return nil }
    let reset = shown.contains { $0 > button && nodes[$0] == ("AXStaticText", "Usage limit has reset") }
    return reset ? nil : text
}

public final class IntentLedger {
    let db: Database
    public init(path: String) throws {
        let fd = Darwin.open(path, O_CREAT | O_RDWR | O_NOFOLLOW, S_IRUSR | S_IWUSR)
        guard fd >= 0 else { throw HelperError.refused("Cannot open private helper ledger") }
        defer { Darwin.close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_uid == getuid(), info.st_mode & S_IFMT == S_IFREG,
              info.st_mode & 0o077 == 0 else { throw HelperError.refused("Helper ledger must be a private regular file") }
        db = try Database(path: path, readOnly: false)
        try transaction {
            let version = try db.rows("PRAGMA user_version").first?["user_version"]
            guard version == "0" || version == "1" else { throw HelperError.refused("Unsupported helper ledger version") }
            try db.execute("CREATE TABLE IF NOT EXISTS intents(session TEXT,turn TEXT,created REAL,PRIMARY KEY(session,turn))")
            try db.execute("""
                CREATE TABLE IF NOT EXISTS continuations(
                    intent TEXT PRIMARY KEY, correlation TEXT NOT NULL,
                    workspace TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL,
                    destination TEXT UNIQUE, digest TEXT, phase TEXT NOT NULL
                )
                """)
            try db.execute("PRAGMA user_version=1")
        }
    }
    func transaction(_ operation: () throws -> Void) throws {
        try db.execute("BEGIN IMMEDIATE")
        do {
            try operation()
            try db.execute("COMMIT")
        } catch { try? db.execute("ROLLBACK"); throw error }
    }
    func reserve(_ request: Request) throws {
        let now = Date().timeIntervalSince1970
        let recent = try db.rows("SELECT COUNT(*) n FROM intents WHERE session=? AND created>?", [request.session, String(now - 300)])
        guard let value = recent.first?["n"], let count = Int(value), count < 3 else {
            throw HelperError.refused("Helper retry budget reached")
        }
        try db.execute("INSERT INTO intents VALUES(?,?,?)", [request.session, request.turn, String(now)])
    }
    public func record(_ request: Request) throws {
        try transaction { try reserve(request) }
    }
}

// AppKit's process/desktop state follows the main run loop. IPC workers must
// not create/read their own NSWorkspace view on a thread without a run loop.
public func onMainThread<T>(_ read: () -> T) -> T {
    if Thread.isMainThread { return read() }
    return DispatchQueue.main.sync(execute: read)
}
