import XCTest
@testable import HelperCore

final class ContinuationTests: XCTestCase {
    let workspace = "11111111-1111-4111-8111-111111111111"
    let source = "22222222-2222-4222-8222-222222222222"
    let turn = "33333333-3333-4333-8333-333333333333"
    let destination = "44444444-4444-4444-8444-444444444444"
    let intent = String(repeating: "a", count: 32)
    let binding = String(repeating: "b", count: 64)

    func request(_ changes: [String: Any] = [:]) throws -> ContinuationRequest {
        var body: [String: Any] = [
            "version": 2, "command": "conductor.continue_new_chat", "phase": "prepare",
            "workspace": workspace, "session": source, "turn": turn,
            "model": "sonnet-5-5-1m", "effort": "high", "source_event": "quota-event",
            "intent": intent, "binding": binding, "target_model": "gpt-6.2-sol",
            "target_effort": "high",
        ]
        body.merge(changes) { _, new in new }
        if body["phase"] as? String == "send", body["witness"] == nil {
            body["witness"] = [
                "conductor": 12, "codex": 13, "started": 100,
                "expires": 120, "profile": "/profile", "files": [["1", "2", "3", "4"], NSNull()]
            ] as [String: Any]
        }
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

    let fixture = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("tests/fixtures/model-catalog-cache.json")

    func testCatalogResolvesLabelsAndRefusesUnknownModels() throws {
        let catalog = try CodexCatalog(data: Data(contentsOf: fixture))
        let target = try catalog.target(model: "gpt-6.2-sol", effort: "high")
        XCTAssertEqual(target.searchText, "GPT-6.2 Sol")
        XCTAssertEqual(target.pickerLabel, "GPT-6.2 Sol Codex")
        XCTAssertEqual(target.composerLabel, "Change agent (GPT-6.2 Sol · High)")
        XCTAssertEqual(try catalog.target(model: "gpt-5.5", effort: "medium").composerLabel,
                       "Change agent (GPT-5.5 · Medium)")
        XCTAssertThrowsError(try catalog.target(model: "gpt-6-astra", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "missing", effort: "high"))
        XCTAssertThrowsError(try catalog.target(model: "gpt-6.2-sol", effort: "low"))
        XCTAssertThrowsError(try CodexCatalog(data: Data("{".utf8)))
        XCTAssertThrowsError(try CodexCatalog(data: Data(#"{"catalog": 7}"#.utf8)))
    }

    func testOnlyCodexMenuItemCanSelectTheDestination() throws {
        let target = try CodexCatalog(data: Data(contentsOf: fixture)).target(model: "gpt-6.2-sol", effort: "high")
        XCTAssertTrue(target.matchesPickerOption(role: "AXMenuItem", title: " GPT-6.2 Sol\nCodex Opens in new chat "))
        XCTAssertTrue(target.matchesPickerOption(role: "AXMenuItem", title: "GPT-6.2 Sol Codex"))
        XCTAssertFalse(target.matchesPickerOption(role: "AXStaticText", title: "GPT-6.2 Sol Codex"))
        XCTAssertFalse(target.matchesPickerOption(role: "AXMenuItem", title: "GPT-6.2 Sol Mini Codex"))
    }

    func testSendWitnessHasAShortDeadline() throws {
        let send = try request(["phase": "send", "destination": destination])
        let witness = try XCTUnwrap(send.witness)
        XCTAssertTrue(witness.isFresh(now: 110))
        XCTAssertFalse(witness.isFresh(now: 103))
        XCTAssertFalse(witness.isFresh(now: 120))
        XCTAssertThrowsError(try request(["phase": "send", "destination": destination, "witness": [:]]))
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
        try db.execute("CREATE TABLE sessions(id TEXT,workspace_id TEXT,agent_type TEXT,model TEXT,codex_thinking_level TEXT,status TEXT,closed_at TEXT,is_hidden INTEGER)")
        try db.execute("CREATE TABLE session_messages(session_id TEXT)")
        try db.execute("INSERT INTO workspaces VALUES(?,'ready',NULL)", [workspace])
        try db.execute("INSERT INTO sessions VALUES(?,?,'codex','gpt-6.2-sol','high','idle',NULL,0)", [destination, workspace])
        let req = try request()
        try validateContinuationDestination(req, destination: destination, db: db)
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: source, db: db))
        try db.execute("UPDATE sessions SET workspace_id=?", [source])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET workspace_id=?,model='other'", [workspace])
        XCTAssertThrowsError(try validateContinuationDestination(req, destination: destination, db: db))
        try db.execute("UPDATE sessions SET model='gpt-6.2-sol'")
        try db.execute("INSERT INTO session_messages VALUES(?)", [destination])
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
