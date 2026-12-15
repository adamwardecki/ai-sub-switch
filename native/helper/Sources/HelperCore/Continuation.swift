import CoreFoundation
import CryptoKit
import Foundation

public struct ContinuationRequest {
    public let source: Request
    public let phase: String
    public let intent: String
    public let event: String
    public let destination: String?
    public let witness: ContinuationWitness?
    let correlation: String

    public let targetModel: String
    public let targetEffort: String
    public let sourceHarness: String
    public let targetHarness: String

    public init(data: Data) throws {
        guard data.count <= 16384,
              let body = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let version = body["version"] as? NSNumber,
              CFGetTypeID(version) != CFBooleanGetTypeID(), version == 2,
              body["command"] as? String == "conductor.continue_new_chat",
              let phase = body["phase"] as? String, ["prepare", "send"].contains(phase),
              let sourceHarness = body["source_harness"] as? String,
              let targetHarness = body["target_harness"] as? String,
              Set([sourceHarness, targetHarness]) == ["claude", "codex"],
              let targetModel = body["target_model"] as? String,
              targetModel.range(of: #"\A[A-Za-z0-9._-]{1,64}\z"#, options: .regularExpression) != nil,
              let targetEffort = body["target_effort"] as? String,
              targetEffort.range(of: #"\A[a-z]{1,16}\z"#, options: .regularExpression) != nil,
              let intent = body["intent"] as? String,
              intent.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil,
              let binding = body["binding"] as? String,
              binding.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil,
              let event = body["source_event"] as? String,
              event.range(of: #"\A[A-Za-z0-9_-]{1,128}\z"#, options: .regularExpression) != nil
        else { throw HelperError.refused("Invalid continuation request") }

        let sourceKeys: Set<String> = ["workspace", "session", "turn", "model", "effort"]
        var keys = sourceKeys.union(["version", "command", "phase", "intent", "binding", "source_event",
                                     "target_model", "target_effort", "source_harness", "target_harness"])
        if phase == "send" {
            keys.insert("destination")
            // Only a Codex destination has a bound profile to witness.
            if targetHarness == "codex" { keys.insert("witness") }
        }
        guard Set(body.keys) == keys else { throw HelperError.refused("Unexpected continuation request fields") }

        var sourceBody = body.filter { sourceKeys.contains($0.key) }
        sourceBody["version"] = 1
        sourceBody["command"] = "prepare-retry"
        source = try Request(data: JSONSerialization.data(withJSONObject: sourceBody))
        self.phase = phase
        self.targetModel = targetModel
        self.targetEffort = targetEffort
        self.sourceHarness = sourceHarness
        self.targetHarness = targetHarness
        self.intent = intent
        self.event = event
        if phase == "send" {
            guard let raw = body["destination"] as? String, let uuid = UUID(uuidString: raw),
                  uuid.uuidString.lowercased() != source.session
            else { throw HelperError.refused("Invalid destination chat") }
            destination = uuid.uuidString.lowercased()
            witness = targetHarness == "codex" ? try ContinuationWitness(body["witness"]) : nil
        } else {
            destination = nil
            witness = nil
        }
        let identity = [source.workspace, source.session, source.turn, source.model,
                        source.effort ?? "", event, binding, targetModel, targetEffort,
                        sourceHarness, targetHarness]
        correlation = Self.digest(try JSONSerialization.data(withJSONObject: identity))
    }

    public var prompt: String {
        "Read the attached transcript and continue the unfinished request. Handoff reference AISUB-\(intent)."
    }

    public func matchesComposerValue(_ value: String, transcriptLabel: String) -> Bool {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if text == prompt { return true }
        let prefix = transcriptLabel + "\n"
        return text.hasPrefix(prefix) &&
            text.dropFirst(prefix.count).trimmingCharacters(in: .whitespacesAndNewlines) == prompt
    }

    public func matchesDraft(_ markdown: String, withPrompt: Bool = true) -> Bool {
        let prefix = #"\A@⟦[^⟦⟧\r\n]+⟧\(\.context%2Fattachments%2F[A-Za-z0-9_-]+%2F"#
        let file = NSRegularExpression.escapedPattern(for: "session-transcript-\(source.session).md")
        let suffix = withPrompt ? #"[ \r\n]+"# + NSRegularExpression.escapedPattern(for: prompt) : #"[ \r\n]*"#
        return markdown.range(of: prefix + file + #"\)"# + suffix + #"\z"#, options: .regularExpression) != nil
    }

    public func transcriptPath(_ markdown: String, withPrompt: Bool = true) -> String? {
        guard matchesDraft(markdown, withPrompt: withPrompt), let start = markdown.range(of: "⟧("),
              let end = markdown[start.upperBound...].firstIndex(of: ")") else { return nil }
        return String(markdown[start.upperBound..<end]).removingPercentEncoding
    }

    public static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
}

public struct ContinuationWitness {
    public let conductor: Int32
    public let codex: Int32
    public let started: UInt64
    public let expires: UInt64
    public let profile: String
    public let files: [[String]?]

    init(_ value: Any?) throws {
        guard let body = value as? [String: Any],
              Set(body.keys) == ["conductor", "codex", "started", "expires", "profile", "files"],
              let conductor = body["conductor"] as? Int32, conductor > 0,
              let codex = body["codex"] as? Int32, codex > 0, codex != conductor,
              let started = body["started"] as? UInt64, started > 0,
              let expires = body["expires"] as? UInt64, expires > started,
              let profile = body["profile"] as? String, profile.hasPrefix("/"),
              profile.utf8.count < 2048, !profile.contains("\0"),
              let rawFiles = body["files"] as? [Any], rawFiles.count == 2
        else { throw HelperError.refused("Invalid destination runtime evidence") }
        self.conductor = conductor
        self.codex = codex
        self.started = started
        self.expires = expires
        self.profile = profile
        files = try rawFiles.map { item in
            if item is NSNull { return nil }
            guard let fields = item as? [String], fields.count == 4,
                  fields.allSatisfy({ UInt64($0) != nil })
            else { throw HelperError.refused("Invalid destination profile snapshot") }
            return fields
        }
        guard files[0] != nil else { throw HelperError.refused("Missing destination subscription snapshot") }
    }

    public func isFresh(now: TimeInterval) -> Bool {
        let remaining = Double(expires) - now
        return remaining > 0 && remaining <= 15
    }
}

public func continuationDraftMarkdown(_ bytes: Data, session: String) throws -> String {
    guard bytes.count <= 5 * 1024 * 1024,
          let drafts = try JSONSerialization.jsonObject(with: bytes) as? [String: Any]
    else { throw HelperError.refused("Cannot verify persisted Conductor draft") }
    guard let value = drafts[session] else { return "" }
    let entry: Any
    if let serialized = value as? String {
        entry = try JSONSerialization.jsonObject(with: Data(serialized.utf8), options: .fragmentsAllowed)
    } else {
        entry = value
    }
    if let markdown = entry as? String { return markdown }
    guard let object = entry as? [String: Any], let message = object["message"] as? String,
          let attachments = object["attachments"] as? [Any], attachments.isEmpty
    else { throw HelperError.refused("Draft has additional or unverified attachments") }
    return message
}

public func validateContinuationDestination(
    _ request: ContinuationRequest, destination: String, db: Database
) throws {
    // One of two fixed column names, never request text.
    let effort = request.targetHarness == "codex" ? "codex_thinking_level" : "claude_effort_level"
    let rows = try db.rows("""
        SELECT s.id FROM sessions s JOIN workspaces w ON w.local_id=s.workspace_id
        WHERE s.id=? AND s.workspace_id=? AND s.agent_type=? AND s.model=?
        AND s.\(effort)=? AND s.status='idle' AND s.closed_at IS NULL AND COALESCE(s.is_hidden,0)=0
        AND w.state='ready' AND COALESCE(w.hosting_server_url,'') IN ('','/')
        AND NOT EXISTS(SELECT 1 FROM session_events e WHERE e.session_id=s.id AND e.event_type='userMessage')
        """, [destination, request.source.workspace, request.targetHarness, request.targetModel, request.targetEffort])
    guard rows.count == 1, destination != request.source.session else {
        throw HelperError.refused("Destination is no longer the expected empty chat")
    }
}

public struct ContinuationLookup {
    let intent: String
    let workspace: String
    let session: String
    let turn: String

    public init(data: Data) throws {
        guard data.count <= 16384,
              let body = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              Set(body.keys) == ["version", "command", "intent", "workspace", "session", "turn"],
              body["version"] as? Int == 2, body["command"] as? String == "conductor.reconcile",
              let intent = body["intent"] as? String,
              intent.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil,
              let workspace = (body["workspace"] as? String).flatMap(UUID.init(uuidString:)),
              let session = (body["session"] as? String).flatMap(UUID.init(uuidString:)),
              let turn = (body["turn"] as? String).flatMap(UUID.init(uuidString:))
        else { throw HelperError.refused("Invalid continuation reconciliation") }
        self.intent = intent
        self.workspace = workspace.uuidString.lowercased()
        self.session = session.uuidString.lowercased()
        self.turn = turn.uuidString.lowercased()
    }
}

extension IntentLedger {
    public func beginContinuation(_ request: ContinuationRequest) throws {
        guard request.phase == "prepare" else { throw HelperError.refused("Continuation is not preparing") }
        try transaction {
            try reserve(request.source)
            try db.execute("""
                INSERT INTO continuations(intent,correlation,workspace,session,turn,phase)
                VALUES(?,?,?,?,?,'creating')
                """, [request.intent, request.correlation, request.source.workspace,
                      request.source.session, request.source.turn])
        }
    }

    public func recordContinuationDraft(
        _ request: ContinuationRequest, destination: String, digest: String
    ) throws {
        guard request.phase == "prepare", let id = UUID(uuidString: destination),
              id.uuidString.lowercased() != request.source.session
        else { throw HelperError.refused("Invalid continuation draft") }
        try transaction {
            let row = try continuation(request)
            guard row?["phase"] == "creating" else { throw HelperError.refused("Draft creation is not pending") }
            try db.execute("UPDATE continuations SET destination=?,digest=?,phase='prepared' WHERE intent=?",
                           [id.uuidString.lowercased(), digest, request.intent])
        }
    }

    public func authorizeContinuationSend(_ request: ContinuationRequest, digest: String) throws {
        guard request.phase == "send", let destination = request.destination else {
            throw HelperError.refused("Continuation is not sending")
        }
        try transaction {
            let row = try continuation(request)
            guard row?["phase"] == "prepared", row?["destination"] == destination,
                  row?["digest"] == digest
            else { throw HelperError.refused("Draft changed or submission already attempted") }
            try db.execute("UPDATE continuations SET phase='submitting' WHERE intent=?", [request.intent])
        }
    }

    private func continuation(_ request: ContinuationRequest) throws -> [String: String]? {
        try db.rows("SELECT destination,digest,phase FROM continuations WHERE intent=? AND correlation=?",
                    [request.intent, request.correlation]).first
    }

    public func lookupContinuation(_ lookup: ContinuationLookup) throws -> [String: String] {
        let rows = try db.rows(
            "SELECT destination,phase FROM continuations WHERE intent=? AND workspace=? AND session=? AND turn=?",
            [lookup.intent, lookup.workspace, lookup.session, lookup.turn]
        )
        return rows.first ?? ["phase": "unstarted"]
    }
}
