import XCTest
@testable import HelperCore

/// A file under the repo's `tests/fixtures/` (this file is five levels below the repo root).
func fixtureURL(_ name: String) -> URL {
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("tests/fixtures").appendingPathComponent(name)
}

final class ContinuationTests: XCTestCase {
    let workspace = "11111111-1111-4111-8111-111111111111"
    let source = "22222222-2222-4222-8222-222222222222"
    let turn = "33333333-3333-4333-8333-333333333333"
    let destination = "44444444-4444-4444-8444-444444444444"
    let intent = String(repeating: "a", count: 32)
    let binding = String(repeating: "b", count: 64)

    /// The JSON body the engine sends; a Codex send gets a witness unless one is given.
    func continuationBody(phase: String = "prepare", _ changes: [String: Any] = [:]) -> [String: Any] {
        var body: [String: Any] = [
            "version": 2, "command": "conductor.continue_new_chat", "phase": phase,
            "workspace": workspace, "session": source, "turn": turn,
            "model": "sonnet-5-5-1m", "effort": "high", "source_event": "quota-event",
            "intent": intent, "binding": binding, "target_model": "gpt-6.2-sol",
            "target_effort": "high", "source_harness": "claude", "target_harness": "codex",
        ]
        if phase == "send" { body["destination"] = destination }
        body.merge(changes) { _, new in new }
        if body["phase"] as? String == "send", body["target_harness"] as? String == "codex",
           body["witness"] == nil {
            body["witness"] = [
                "conductor": 12, "codex": 13, "started": 100,
                "expires": 120, "profile": "/profile", "files": [["1", "2", "3", "4"], NSNull()]
            ] as [String: Any]
        }
        return body
    }

    func request(_ changes: [String: Any] = [:]) throws -> ContinuationRequest {
        let body = continuationBody(phase: changes["phase"] as? String ?? "prepare", changes)
        return try ContinuationRequest(data: JSONSerialization.data(withJSONObject: body))
    }

    func testProtocolRejectsOverridesAndUnsupportedTargets() throws {
        XCTAssertEqual(try request().source.workspace, workspace)
        XCTAssertThrowsError(try request(["prompt": "unexpected"]))
        XCTAssertEqual(try request(["target_model": "gpt-5.5"]).targetModel, "gpt-5.5")
        XCTAssertThrowsError(try request(["target_model": "bad model"]))
        XCTAssertThrowsError(try request(["target_effort": ""]))
        XCTAssertThrowsError(try request(["phase": "send", "destination": source]))
    }

    let fixture = fixtureURL("model-catalog-cache.json")

    func testCatalogResolvesLabelsAndRefusesUnknownModels() throws {
        let catalog = try HarnessCatalog(data: Data(contentsOf: fixture), harness: "codex", version: nil)
        let target = try catalog.target(model: "gpt-6.2-sol", effort: "high")
        XCTAssertEqual(target.harness, "codex")
        XCTAssertEqual(target.searchText, "GPT-6.2 Sol")
        XCTAssertEqual(target.pickerLabel, "GPT-6.2 Sol Codex")
        XCTAssertEqual(target.composerLabel, "Change agent (GPT-6.2 Sol · High)")
        XCTAssertEqual(try catalog.target(model: "gpt-5.5", effort: "medium").composerLabel,
                       "Change agent (GPT-5.5 · Medium)")
        XCTAssertThrowsError(try catalog.target(model: "gpt-6-astra", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "missing", effort: "high")) {
            XCTAssertEqual(String(describing: $0), "missing is not in Conductor's picker")
        }
        XCTAssertThrowsError(try catalog.target(model: "gpt-6.2-sol", effort: "low")) {
            XCTAssertEqual(String(describing: $0), "gpt-6.2-sol has no low default in Conductor's picker")
        }
        XCTAssertThrowsError(try HarnessCatalog(data: Data("{".utf8), harness: "codex", version: nil))
        XCTAssertThrowsError(try HarnessCatalog(data: Data(#"{"catalog": 7}"#.utf8), harness: "codex", version: nil))
        XCTAssertThrowsError(try HarnessCatalog(data: Data(contentsOf: fixture), harness: "gemini", version: nil))
    }

    func testClaudeCatalogUsesTheConfigForTheInstalledVersion() throws {
        let data = try Data(contentsOf: fixtureURL("model-catalog-cache.json"))
        let catalog = try HarnessCatalog(data: data, harness: "claude", version: "2.1.332")
        let target = try catalog.target(model: "opus-5-5-1m", effort: "high")
        XCTAssertEqual(target.harness, "claude")
        XCTAssertEqual(target.pickerLabel, "Opus 5.5 Claude Code")
        XCTAssertEqual(target.composerLabel, "Change agent (Opus 5.5 · High)")
        XCTAssertEqual(try catalog.target(model: "sonnet-5-5-1m", effort: "high").searchText, "Sonnet 5.5")
        XCTAssertThrowsError(try catalog.target(model: "opus-4-8", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "opus-old", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "haiku", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "haiku-4-5", effort: "high"))
        XCTAssertEqual(try HarnessCatalog(data: data, harness: "claude", version: "2.1.1000")
            .target(model: "future", effort: "high").searchText, "Future")
        XCTAssertEqual(try HarnessCatalog(data: data, harness: "claude", version: "2.1.299")
            .target(model: "opus-old", effort: "high").searchText, "Opus Old")
        XCTAssertThrowsError(try HarnessCatalog(data: data, harness: "claude", version: nil))
        XCTAssertThrowsError(try HarnessCatalog(data: data, harness: "claude", version: ""))
        XCTAssertThrowsError(try HarnessCatalog(data: data, harness: "claude", version: "2.1.x"))
    }

    func testCatalogRefusesInvalidVersionsAndEffortRows() throws {
        func catalog(_ configs: [[String: Any]]) throws -> Data {
            let inner: [String: Any] = ["catalog": ["harnesses": ["claude": [
                "label": "Claude Code", "configs": configs,
            ]]]]
            let text = String(decoding: try JSONSerialization.data(withJSONObject: inner), as: UTF8.self)
            return try JSONSerialization.data(withJSONObject: ["catalog": text])
        }
        func row(_ fields: [String: Any]) -> [String: Any] {
            ["id": "m", "label": "M", "status": "picker", "effortLevels": ["high"], "defaultEffortLevel": "high"]
                .merging(fields) { _, new in new }
        }
        let good = ["minHarnessVersion": "0.0.0", "models": [row([:])]] as [String: Any]
        XCTAssertNoThrow(try HarnessCatalog(data: catalog([good, good]), harness: "claude", version: "1.0.0"))
        XCTAssertThrowsError(try HarnessCatalog(
            data: catalog([good, ["minHarnessVersion": "two", "models": []]]), harness: "claude", version: "1.0.0"))
        XCTAssertThrowsError(try HarnessCatalog(
            data: catalog([["models": [row(["effortLevels": ["high"], "defaultEffortLevel": NSNull()])]]]),
            harness: "claude", version: nil))
        XCTAssertThrowsError(try HarnessCatalog(
            data: catalog([["models": [row(["effortLevels": ["low"], "defaultEffortLevel": "high"])]]]),
            harness: "claude", version: nil))
        var missing = row([:])
        missing["defaultEffortLevel"] = nil
        XCTAssertThrowsError(try HarnessCatalog(data: catalog([["models": [missing]]]), harness: "claude", version: nil))
        missing["effortLevels"] = [String]()
        XCTAssertThrowsError(try HarnessCatalog(data: catalog([["models": [missing]]]), harness: "claude", version: nil)
            .target(model: "m", effort: "high"))
    }

    func testOnlyCodexMenuItemCanSelectTheDestination() throws {
        let target = try HarnessCatalog(data: Data(contentsOf: fixture), harness: "codex", version: nil)
            .target(model: "gpt-6.2-sol", effort: "high")
        XCTAssertTrue(target.matchesPickerOption(role: "AXMenuItem", title: " GPT-6.2 Sol\nCodex Opens in new chat "))
        XCTAssertTrue(target.matchesPickerOption(role: "AXMenuItem", title: "GPT-6.2 Sol Codex"))
        XCTAssertFalse(target.matchesPickerOption(role: "AXStaticText", title: "GPT-6.2 Sol Codex"))
        XCTAssertFalse(target.matchesPickerOption(role: "AXMenuItem", title: "GPT-6.2 Sol Mini Codex"))
    }

    func testCapturedClaudeMenuItemSelectsTheClaudeDestination() throws {
        let item = try XCTUnwrap(try String(contentsOf: fixtureURL("ax/codex-limit-view.txt"), encoding: .utf8)
            .split(separator: "\n").first { $0.hasPrefix("AXMenuItem|") })
        let parts = item.split(separator: "|", maxSplits: 1).map(String.init)
        XCTAssertEqual(parts, ["AXMenuItem", "Opus 5.5 Claude Code"])
        let target = try HarnessCatalog(data: Data(contentsOf: fixture), harness: "claude", version: "2.1.332")
            .target(model: "opus-5-5-1m", effort: "high")
        XCTAssertTrue(target.matchesPickerOption(role: parts[0], title: parts[1]))
        XCTAssertFalse(try HarnessCatalog(data: Data(contentsOf: fixture), harness: "claude", version: "2.1.332")
            .target(model: "sonnet-5-5-1m", effort: "high").matchesPickerOption(role: parts[0], title: parts[1]))
    }

    func testSendWitnessHasAShortDeadline() throws {
        let send = try request(["phase": "send", "destination": destination])
        let witness = try XCTUnwrap(send.witness)
        XCTAssertTrue(witness.isFresh(now: 110))
        XCTAssertFalse(witness.isFresh(now: 103))
        XCTAssertFalse(witness.isFresh(now: 120))
        XCTAssertThrowsError(try request(["phase": "send", "destination": destination, "witness": [:]]))
    }

    func testRequestNamesBothHarnessesAndOnlyCodexSendsCarryAWitness() throws {
        var body = continuationBody(phase: "send")
        body["source_harness"] = "codex"
        body["target_harness"] = "claude"
        body["witness"] = nil
        let claude = try ContinuationRequest(data: JSONSerialization.data(withJSONObject: body))
        XCTAssertEqual(claude.sourceHarness, "codex")
        XCTAssertEqual(claude.targetHarness, "claude")
        XCTAssertNil(claude.witness)
        body["target_harness"] = "codex"
        XCTAssertThrowsError(try ContinuationRequest(data: JSONSerialization.data(withJSONObject: body)))
        body["target_harness"] = "claude"
        body["source_harness"] = "claude"
        XCTAssertThrowsError(try ContinuationRequest(data: JSONSerialization.data(withJSONObject: body)))
        // A Claude target never takes a witness; a Codex target always needs one.
        body["source_harness"] = "codex"
        body["witness"] = continuationBody(phase: "send")["witness"]
        XCTAssertThrowsError(try ContinuationRequest(data: JSONSerialization.data(withJSONObject: body)))
        var codex = continuationBody(phase: "send")
        codex["witness"] = nil
        XCTAssertThrowsError(try ContinuationRequest(data: JSONSerialization.data(withJSONObject: codex)))
        // Prepare carries both harnesses but never a destination or witness.
        XCTAssertEqual(try request(["source_harness": "codex", "target_harness": "claude"]).sourceHarness, "codex")
        XCTAssertThrowsError(try request(["source_harness": "gemini"]))
        var noHarness = continuationBody()
        noHarness["target_harness"] = nil
        XCTAssertThrowsError(try ContinuationRequest(data: JSONSerialization.data(withJSONObject: noHarness)))
    }

    func testCorrelationCoversBothHarnesses() throws {
        let forward = try request()
        let backward = try request(["source_harness": "codex", "target_harness": "claude"])
        XCTAssertNotEqual(forward.correlation, backward.correlation)
    }

    func testValidatesExactTranscriptAndComposerText() throws {
        let req = try request()
        let mention = "@⟦Transcript of Source.md⟧(.context%2Fattachments%2FaBc123%2Fsession-transcript-\(source).md)"
        XCTAssertTrue(req.matchesDraft(mention + " " + req.prompt))
        XCTAssertFalse(req.matchesDraft(req.prompt))
        XCTAssertFalse(req.matchesDraft(mention + " " + req.prompt + " edited"))
        XCTAssertFalse(req.matchesDraft(mention.replacingOccurrences(of: source, with: destination) + " " + req.prompt))
        XCTAssertFalse(req.matchesDraft(mention + " " + mention + " " + req.prompt))
    }

    func testValidatesComposerValueWithNativeAttachmentLabel() throws {
        let req = try request()
        let label = "Transcript of Disposable Source.md"
        XCTAssertTrue(req.matchesComposerValue("\n\(label)\n \(req.prompt)", transcriptLabel: label))
        XCTAssertTrue(req.matchesComposerValue(req.prompt, transcriptLabel: label))
        XCTAssertFalse(req.matchesComposerValue("\nOther attachment\n \(req.prompt)", transcriptLabel: label))
        XCTAssertFalse(req.matchesComposerValue("\n\(label)\n \(req.prompt) edited", transcriptLabel: label))
    }

    func testDecodesSerializedConductorDraftAndRejectsExtraAttachments() throws {
        let req = try request()
        let message = "@⟦Transcript of Source.md⟧(.context%2Fattachments%2Fab12%2Fsession-transcript-\(source).md) " + req.prompt
        let serialized = try JSONSerialization.data(withJSONObject: message, options: .fragmentsAllowed)
        let native = try JSONSerialization.data(withJSONObject: [destination: String(decoding: serialized, as: UTF8.self)])
        XCTAssertEqual(try continuationDraftMarkdown(native, session: destination), message)
        XCTAssertEqual(try continuationDraftMarkdown(native, session: source), "")
        let edited = try JSONSerialization.data(withJSONObject: [destination: ["message": message, "attachments": ["other"]]])
        XCTAssertThrowsError(try continuationDraftMarkdown(edited, session: destination))
    }

    func testRequiresExpectedLocalEmptyDestination() throws {
        let db = try Database(path: ":memory:", readOnly: false)
        try db.execute("CREATE TABLE workspaces(local_id TEXT,state TEXT,hosting_server_url TEXT)")
        try db.execute("CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,model TEXT,codex_thinking_level TEXT,claude_effort_level TEXT,status TEXT,closed_at TEXT,is_hidden INTEGER)")
        try db.execute("CREATE TABLE session_events(session_id TEXT,event_type TEXT)")
        try db.execute("INSERT INTO workspaces VALUES(?,'ready',NULL)", [workspace])
        try db.execute("INSERT INTO sessions VALUES(?,?,'codex','gpt-6.2-sol','high','low','idle',NULL,0)", [destination, workspace])
        let req = try request()
        try validateContinuationDestination(req, destination: destination, db: db)
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: source, db: db))
        try db.execute("UPDATE sessions SET workspace_id=?", [source])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET workspace_id=?,model='other'", [workspace])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET model='gpt-6.2-sol'")
        // The Codex effort column decides a Codex destination, not the Claude one.
        try db.execute("UPDATE sessions SET codex_thinking_level='low',claude_effort_level='high'")
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET codex_thinking_level='high',claude_effort_level='low'")
        try db.execute("INSERT INTO session_events VALUES(?,'agent')", [destination])
        try validateContinuationDestination(req, destination: destination, db: db)
        try db.execute("INSERT INTO session_events VALUES(?,'userMessage')", [destination])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
    }

    func testRequiresExpectedEmptyClaudeDestination() throws {
        let db = try Database(path: ":memory:", readOnly: false)
        try db.execute("CREATE TABLE workspaces(local_id TEXT,state TEXT,hosting_server_url TEXT)")
        try db.execute("CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,model TEXT,codex_thinking_level TEXT,claude_effort_level TEXT,status TEXT,closed_at TEXT,is_hidden INTEGER)")
        try db.execute("CREATE TABLE session_events(session_id TEXT,event_type TEXT)")
        try db.execute("INSERT INTO workspaces VALUES(?,'ready',NULL)", [workspace])
        try db.execute("INSERT INTO sessions VALUES(?,?,'claude','opus-5-5-1m','low','high','idle',NULL,0)", [destination, workspace])
        let req = try request(["source_harness": "codex", "target_harness": "claude",
                               "model": "gpt-6.2-sol", "target_model": "opus-5-5-1m"])
        try validateContinuationDestination(req, destination: destination, db: db)
        try db.execute("UPDATE sessions SET agent_type='codex'")
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET agent_type='claude',claude_effort_level='low',codex_thinking_level='high'")
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET claude_effort_level='high',codex_thinking_level='low'")
        try db.execute("INSERT INTO session_events VALUES(?,'userMessage')", [destination])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
    }

    func testLedgerRefusesReplayedOrMismatchedSendAcrossRestarts() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let path = folder.appendingPathComponent("ledger.sqlite").path
        let prepare = try request()
        let send = try request(["phase": "send", "destination": destination])
        let lookup = try ContinuationLookup(data: JSONSerialization.data(withJSONObject: [
            "version": 2, "command": "conductor.reconcile", "intent": intent,
            "workspace": workspace, "session": source, "turn": turn
        ]))
        let ledger = try IntentLedger(path: path)
        XCTAssertEqual(try ledger.lookupContinuation(lookup)["phase"], "unstarted")
        try ledger.beginContinuation(prepare)
        XCTAssertEqual(try ledger.lookupContinuation(lookup)["phase"], "creating")
        XCTAssertThrowsError(try ledger.beginContinuation(prepare))
        XCTAssertThrowsError(try ledger.authorizeContinuationSend(send, digest: binding))
        try ledger.recordContinuationDraft(prepare, destination: destination, digest: binding)
        let reopened = try IntentLedger(path: path)
        XCTAssertEqual(try reopened.lookupContinuation(lookup), ["phase": "prepared", "destination": destination])
        XCTAssertThrowsError(try reopened.authorizeContinuationSend(request([
            "phase": "send", "destination": destination, "binding": String(repeating: "c", count: 64)
        ]), digest: binding))
        XCTAssertThrowsError(try reopened.authorizeContinuationSend(send, digest: String(repeating: "c", count: 64)))
        try reopened.authorizeContinuationSend(send, digest: binding)
        XCTAssertEqual(try IntentLedger(path: path).lookupContinuation(lookup)["phase"], "submitting")
        XCTAssertThrowsError(try IntentLedger(path: path).authorizeContinuationSend(send, digest: binding))
        XCTAssertThrowsError(try ledger.record(prepare.source))
    }
}
