import AppKit
import Darwin
import Foundation
import SwiftUI

private func helperURL(_ component: String) -> URL {
    Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/\(component)")
}

private var engineURL: URL {
    helperURL("Engine.app/Contents/MacOS/engine")
}

private func runProbe(_ arguments: [String]) -> Never {
    let child = Process()
    switch arguments.first {
    case "--gui-status-probe" where arguments.count == 1:
        do {
            for _ in 0..<2 { _ = try Snapshot.request(.status) }
            print("Native engine client read two replies")
            exit(0)
        } catch {
            FileHandle.standardError.write(Data("Native engine client could not read status.\n".utf8))
            exit(1)
        }
    case "--engine":
        child.executableURL = engineURL
        child.arguments = Array(arguments.dropFirst())
    case "--helper-probe" where arguments.count == 1:
        child.executableURL = helperURL(
            "AI Subscription Switcher Helper.app/Contents/MacOS/RecoveryHelper"
        )
        child.arguments = ["--probe-access"]
    default:
        FileHandle.standardError.write(Data("Use --engine or --helper-probe.\n".utf8))
        exit(2)
    }
    child.standardInput = FileHandle.standardInput
    child.standardOutput = FileHandle.standardOutput
    child.standardError = FileHandle.standardError
    do {
        try child.run()
        child.waitUntilExit()
        exit(child.terminationStatus)
    } catch {
        FileHandle.standardError.write(Data("Cannot launch bundled component.\n".utf8))
        exit(1)
    }
}

private final class EngineConnection: @unchecked Sendable {
    static let shared = EngineConnection()

    private struct Worker {
        let process: Process
        let input: FileHandle
        let output: FileHandle
    }

    private let lock = NSLock()
    private var worker: Worker?

    private func start() throws -> Worker {
        let command = Process()
        command.executableURL = engineURL
        command.arguments = ["app-server"]
        command.environment = [
            "HOME": NSHomeDirectory(),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "en_US.UTF-8",
        ]
        let input = Pipe()
        let output = Pipe()
        command.standardOutput = output
        command.standardError = FileHandle.nullDevice
        command.standardInput = input
        try command.run()
        return Worker(
            process: command,
            input: input.fileHandleForWriting,
            output: output.fileHandleForReading
        )
    }

    private func discard() {
        guard let worker else { return }
        self.worker = nil
        try? worker.input.close()
        if worker.process.isRunning { worker.process.terminate() }
        try? worker.output.close()
    }

    func exchange(_ frame: Data, seconds: Int) throws -> Data {
        lock.lock()
        defer { lock.unlock() }
        if worker?.process.isRunning != true {
            discard()
            worker = try start()
        }
        guard let worker else { throw CocoaError(.fileReadUnknown) }

        let timeout = DispatchSource.makeTimerSource()
        timeout.schedule(deadline: .now() + .seconds(seconds))
        timeout.setEventHandler {
            if worker.process.isRunning { kill(worker.process.processIdentifier, SIGKILL) }
        }
        timeout.resume()
        defer { timeout.cancel() }

        do {
            try worker.input.write(contentsOf: frame)
            var response = Data()
            while response.count <= 1024 * 1024 {
                let data = worker.output.availableData
                if data.isEmpty { break }
                response.append(data)
                if let newline = response.firstIndex(of: 10) {
                    guard response.count <= 1024 * 1024, newline == response.endIndex - 1 else {
                        break
                    }
                    return response
                }
            }
            throw CocoaError(.fileReadCorruptFile)
        } catch {
            discard()
            throw error
        }
    }

    // Quit is a local UI operation. Closing stdin lets the engine exit once its
    // bounded read completes. The OS also closes this pipe if the app crashes.
    func stopIfIdle() {
        guard lock.try() else { return }
        defer { lock.unlock() }
        discard()
    }
}

private struct Snapshot: Decodable, Sendable {
    struct Account: Decodable, Sendable {
        let label: String
        let provider: String
        let active: Bool
        let enabled: Bool
    }

    enum Command: String, Sendable {
        case status
        case pause
        case resume
        case quota = "quota.read"
    }

    let version: Int
    let canControl: Bool
    private enum CodingKeys: String, CodingKey {
        case version, accounts, recovery, pending, attention, accessibility
        case canControl = "can_control"
    }
    let accounts: [Account]
    let recovery: String
    let pending: Int
    let attention: Int
    let accessibility: Bool?

    var status: String {
        switch recovery {
        case "running": "Recovery running"
        case "observe_only": "Monitoring only"
        case "paused": "Recovery paused"
        case "stale": "Monitor hasn't checked in recently"
        case "stopped": "Recovery monitor stopped"
        case "unconfigured": "No accounts configured"
        default: "Recovery status unavailable"
        }
    }

    private struct Request: Encodable {
        let id: String
        let version = 1
        let command: String
        let args: [String: String] = [:]
    }

    private struct Response<Payload: Decodable>: Decodable {
        let id: String
        let version: Int
        let ok: Bool
        let data: Payload?
    }

    static func request(_ action: Command) throws -> Self {
        let result: Self = try requestPayload(action)
        guard result.version == 1 else { throw CocoaError(.fileReadCorruptFile) }
        return result
    }

    static func requestPayload<Payload: Decodable>(_ action: Command) throws -> Payload {
        let request = Request(id: UUID().uuidString, command: action.rawValue)
        var frame = try JSONEncoder().encode(request)
        frame.append(10)
        let data = try EngineConnection.shared.exchange(frame, seconds: action == .quota ? 32 : 8)
        let reply = try JSONDecoder().decode(Response<Payload>.self, from: data)
        guard reply.id == request.id, reply.version == 1, reply.ok,
              let result = reply.data else {
            throw CocoaError(.fileReadCorruptFile)
        }
        return result
    }
}

private struct QuotaSnapshot: Decodable, Sendable {
    struct Entry: Decodable, Sendable {
        let label: String
        let state: String
        let resetsAt: Date?

        var summary: String {
            switch state {
            case "ready": "Available"
            case "exhausted": resetsAt.map { "Resets \($0.formatted(date: .omitted, time: .shortened))" } ?? "At the limit"
            case "reauth": "Sign-in required"
            default: "No fresh reading"
            }
        }

        private enum CodingKeys: String, CodingKey {
            case label, state
            case resetsAt = "resets_at"
        }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            label = try values.decode(String.self, forKey: .label)
            state = try values.decode(String.self, forKey: .state)
            if let raw = try values.decodeIfPresent(String.self, forKey: .resetsAt) {
                let precise = ISO8601DateFormatter()
                precise.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
                resetsAt = precise.date(from: raw) ?? ISO8601DateFormatter().date(from: raw)
            } else {
                resetsAt = nil
            }
        }
    }

    let accounts: [Entry]
}

@main
struct SwitcherApp: App {
    init() {
        let arguments = Array(CommandLine.arguments.dropFirst())
        if !arguments.isEmpty { runProbe(arguments) }
    }

    var body: some Scene {
        MenuBarExtra("AI Subscription Switcher", systemImage: "arrow.triangle.swap") {
            SwitcherMenu()
        }
        .menuBarExtraStyle(.window)
    }
}

private struct SwitcherMenu: View {
    @State private var snapshot: Snapshot?
    @State private var loading = false
    @State private var errorMessage: String?
    @State private var quota: QuotaSnapshot?
    @State private var checkingQuota = false
    @State private var quotaFailed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("AI Subscription Switcher").font(.headline)
                Spacer()
                Button {
                    Task { await refresh() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .accessibilityLabel("Refresh status")
                .help("Refresh status")
                .disabled(loading)
            }
            Divider()
            if let errorMessage {
                Text(errorMessage).foregroundStyle(.secondary)
            }
            if let snapshot {
                Text(snapshot.status).font(.subheadline.bold())
                if snapshot.accessibility == false {
                    Text("The recovery helper needs Accessibility permission.")
                        .foregroundStyle(.secondary)
                }
                if snapshot.pending > 0 || snapshot.attention > 0 {
                    Text("\(snapshot.pending) pending · \(snapshot.attention) need attention")
                        .foregroundStyle(.secondary)
                }
                if !snapshot.accounts.isEmpty {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(Array(snapshot.accounts.enumerated()), id: \.offset) { _, account in
                                HStack {
                                    Text(account.label).lineLimit(1)
                                    Spacer()
                                    Text(account.enabled
                                        ? (account.active ? "Active" : account.provider.capitalized)
                                        : "Disabled")
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    .frame(maxHeight: 160)
                }
                if snapshot.accounts.contains(where: { $0.provider == "claude" }) {
                    Button(checkingQuota ? "Checking Claude quota…" : "Check Claude Quota") {
                        Task { await checkQuota() }
                    }
                    .disabled(checkingQuota)
                    if quotaFailed {
                        Text("Couldn’t read Claude quota. Try again.")
                            .foregroundStyle(.secondary)
                    } else if let quota {
                        ForEach(Array(quota.accounts.enumerated()), id: \.offset) { _, account in
                            HStack {
                                Text(account.label).lineLimit(1)
                                Spacer()
                                Text(account.summary).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            } else if loading {
                Text("Reading local status…").foregroundStyle(.secondary)
            }
            Divider()
            if let snapshot, snapshot.canControl {
                let paused = snapshot.recovery == "paused"
                Button(paused ? "Resume Recovery" : "Pause Recovery") {
                    Task { await refresh(paused ? .resume : .pause) }
                }
                .disabled(loading || errorMessage != nil)
            }
            Button("Quit AI Subscription Switcher") {
                EngineConnection.shared.stopIfIdle()
                NSApplication.shared.terminate(nil)
            }
            .keyboardShortcut("q")
        }
        .padding(14)
        .frame(width: 310, alignment: .leading)
        .task { await refresh() }
    }

    @MainActor
    private func checkQuota() async {
        guard !checkingQuota else { return }
        checkingQuota = true
        defer { checkingQuota = false }
        do {
            quota = try await Task.detached {
                try Snapshot.requestPayload(.quota) as QuotaSnapshot
            }.value
            quotaFailed = false
        } catch {
            quota = nil
            quotaFailed = true
        }
    }

    @MainActor
    private func refresh(_ action: Snapshot.Command = .status) async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        do {
            snapshot = try await Task.detached { try Snapshot.request(action) }.value
            errorMessage = nil
        } catch {
            errorMessage = action == .status
                ? "Couldn’t read local status. Try refreshing."
                : "Couldn’t confirm the recovery change. Refresh to check."
        }
    }
}
