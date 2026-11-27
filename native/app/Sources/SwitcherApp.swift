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

private struct Snapshot: Decodable, Sendable {
    struct Account: Decodable, Sendable {
        let label: String
        let provider: String
        let active: Bool
        let enabled: Bool
    }

    enum Command: String, Sendable {
        case status = "menu-status"
        case pause = "menu-pause"
        case resume = "menu-resume"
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

    static func request(_ action: Command) throws -> Self {
        let command = Process()
        command.executableURL = engineURL
        command.arguments = [action.rawValue]
        command.environment = [
            "HOME": NSHomeDirectory(),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "en_US.UTF-8",
        ]
        let output = Pipe()
        command.standardOutput = output
        command.standardError = FileHandle.nullDevice
        command.standardInput = FileHandle.nullDevice
        try command.run()

        let timeout = DispatchSource.makeTimerSource()
        timeout.schedule(deadline: .now() + .seconds(8))
        timeout.setEventHandler {
            if command.isRunning { kill(command.processIdentifier, SIGKILL) }
        }
        timeout.resume()
        defer { timeout.cancel() }

        let data = output.fileHandleForReading.readDataToEndOfFile()
        command.waitUntilExit()
        guard command.terminationStatus == 0, data.count <= 128 * 1024 else {
            throw CocoaError(.fileReadUnknown)
        }
        let result = try JSONDecoder().decode(Self.self, from: data)
        guard result.version == 1 else { throw CocoaError(.fileReadCorruptFile) }
        return result
    }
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
                NSApplication.shared.terminate(nil)
            }
            .keyboardShortcut("q")
        }
        .padding(14)
        .frame(width: 310, alignment: .leading)
        .task { await refresh() }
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
