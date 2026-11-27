import AppKit
import Darwin
import Foundation
import ServiceManagement
import SwiftUI
#if AISUB_SPARKLE
import Sparkle
#endif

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

    func exchange(_ frame: Data, seconds: Int, waitForConnection: Bool = true) throws -> Data {
        if waitForConnection { lock.lock() }
        else if !lock.try() { throw CocoaError(.fileLocking) }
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
    struct Account: Decodable, Sendable, Identifiable {
        let id: String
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
        case importAccounts = "accounts.import"
        case activate = "accounts.activate"
        case enrollmentPreview = "enrollment.preview"
        case enrollmentConfirm = "enrollment.confirm"
        case recoveryStatus = "recovery.status"
        case recoveryAuthorize = "recovery.authorize"
        case recoveryStart = "recovery.start"
        case standaloneStart = "recovery.standalone"
        case recoveryStop = "recovery.stop"
        case legacyInspect = "legacy.inspect"
        case legacyMigrate = "legacy.migrate"
        case maintenanceBegin = "maintenance.begin"
        case maintenanceEnd = "maintenance.end"
    }

    enum Argument: Encodable, Sendable {
        case text(String)
        case flag(Bool)

        func encode(to encoder: Encoder) throws {
            var value = encoder.singleValueContainer()
            switch self {
            case .text(let text): try value.encode(text)
            case .flag(let flag): try value.encode(flag)
            }
        }
    }

    struct EngineError: Error {
        let code: String

        var detail: String {
            switch code {
            case "busy": "Stop the existing recovery monitor before changing accounts."
            case "login_required": "Sign in to Claude Code, then try again."
            case "identity_changed": "The active Claude login changed. Review it again."
            case "uncertain": "Check the previous recovery or enrollment before trying again."
            default: "Couldn’t complete the request. Check the local configuration."
            }
        }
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
        let args: [String: Argument]
    }

    private struct Response<Payload: Decodable>: Decodable {
        let id: String
        let version: Int
        let ok: Bool
        let data: Payload?
        let error: Failure?
    }

    private struct Failure: Decodable {
        let code: String
    }

    static func request(_ action: Command) throws -> Self {
        let result: Self = try requestPayload(action)
        guard result.version == 1 else { throw CocoaError(.fileReadCorruptFile) }
        return result
    }

    static func requestPayload<Payload: Decodable>(
        _ action: Command, args: [String: Argument] = [:], waitForConnection: Bool = true
    ) throws -> Payload {
        let request = Request(id: UUID().uuidString, command: action.rawValue, args: args)
        var frame = try JSONEncoder().encode(request)
        frame.append(10)
        let seconds = [.status, .pause, .resume, .enrollmentPreview, .recoveryStatus].contains(action) ? 8 : 32
        let data = try EngineConnection.shared.exchange(
            frame, seconds: waitForConnection ? seconds : 2, waitForConnection: waitForConnection
        )
        let reply = try JSONDecoder().decode(Response<Payload>.self, from: data)
        guard reply.id == request.id, reply.version == 1 else {
            throw CocoaError(.fileReadCorruptFile)
        }
        guard reply.ok, let result = reply.data else {
            throw EngineError(code: reply.error?.code ?? "backend_failed")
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
    #if AISUB_SPARKLE
    @NSApplicationDelegateAdaptor(UpdateAppDelegate.self) private var updateAppDelegate
    #endif

    init() {
        let arguments = Array(CommandLine.arguments.dropFirst())
        if !arguments.isEmpty { runProbe(arguments) }
    }

    var body: some Scene {
        MenuBarExtra("AI Subscription Switcher", systemImage: "arrow.triangle.swap") {
            SwitcherMenu()
        }
        .menuBarExtraStyle(.window)

        Window("AI Subscription Switcher Settings", id: "settings") {
            AccountSettings()
        }
        .defaultSize(width: 460, height: 500)
        .defaultLaunchBehavior(.suppressed)
    }
}

private struct SwitcherMenu: View {
    @Environment(\.openWindow) private var openWindow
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
            #if AISUB_SPARKLE
            Button("Check for Updates…") {
                Task { await AppUpdater.shared.check() }
            }
            #endif
            Button("Settings…") {
                openWindow(id: "settings")
                NSApplication.shared.activate()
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


private struct AccountSettings: View {
    private struct Preview: Decodable, Sendable {
        let email: String
        let organization: String
        let fingerprint: String
    }

    private struct Activation: Decodable, Sendable {
        let activated: String
    }

    private struct RecoveryStatus: Decodable, Sendable {
        let owned_monitor: Bool
        let owned_helper: Bool
    }

    private struct LegacyJobs: Decodable, Sendable {
        let jobs: [String]
    }

    private struct Permission: Decodable, Sendable {
        let accessibility: Bool
    }

    @State private var state: Snapshot?
    @State private var recovery: RecoveryStatus?
    @State private var defaultProfile = false
    @State private var confirmStandalone = false
    @State private var legacyJobs: [String] = []
    @State private var confirmMigration = false
    @State private var preview: Preview?
    @State private var label = ""
    @State private var storageAcknowledged = false
    @State private var operationRunning = false
    @State private var message: String?
    @State private var selected: Snapshot.Account?
    @State private var confirmActivation = false
    @State private var loginStatus = SMAppService.mainApp.status

    var body: some View {
        Form {
            Section("Claude accounts") {
                if let state {
                    ForEach(state.accounts) { account in
                        HStack {
                            Text(account.label)
                            Spacer()
                            if account.provider == "claude" && account.enabled {
                                if account.active {
                                    Text("Active").foregroundStyle(.secondary)
                                } else {
                                    Button("Switch…") {
                                        selected = account
                                        confirmActivation = true
                                    }
                                }
                            }
                        }
                    }
                }
                Button("Import Existing Accounts") {
                    Task { await perform {
                        state = try await Task.detached { try Snapshot.request(.importAccounts) }.value
                    } }
                }
                Button("Review Current Claude Login") {
                    Task { await perform {
                        storageAcknowledged = false
                        preview = try await Task.detached {
                            try Snapshot.requestPayload(.enrollmentPreview) as Preview
                        }.value
                    } }
                }
                if let preview {
                    LabeledContent("Login", value: preview.email)
                    if !preview.organization.isEmpty {
                        LabeledContent("Organization", value: preview.organization)
                    }
                    TextField("Account label", text: $label)
                    Toggle("I understand the credential storage options", isOn: $storageAcknowledged)
                    Text("Claude Swap uses macOS Keychain when available. Its fallback stores a local base64 credential backup without encryption.")
                        .foregroundStyle(.secondary)
                    Button("Save Reviewed Login") {
                        let args: [String: Snapshot.Argument] = [
                            "fingerprint": .text(preview.fingerprint),
                            "label": .text(label),
                            "acknowledged": .flag(storageAcknowledged),
                        ]
                        Task { await perform {
                            state = try await Task.detached {
                                try Snapshot.requestPayload(.enrollmentConfirm, args: args) as Snapshot
                            }.value
                            self.preview = nil
                            label = ""
                        } }
                    }
                    .disabled(!storageAcknowledged || label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            Section("Standalone switching") {
                if recovery?.owned_monitor != true {
                    Button("Enable Automatic Account Switching…") { confirmStandalone = true }
                } else {
                    Button("Stop Automatic Recovery or Switching") {
                        Task { await perform {
                            recovery = try await Task.detached {
                                try Snapshot.requestPayload(.recoveryStop) as RecoveryStatus
                            }.value
                        } }
                    }
                }
            }
            Section("Conductor recovery") {
                Toggle("Conductor uses the default Claude profile", isOn: $defaultProfile)
                if !legacyJobs.isEmpty {
                    Button("Migrate Legacy Recovery…") { confirmMigration = true }
                        .disabled(!defaultProfile)
                }
                Button("Request Accessibility Access") {
                    Task { await perform {
                        let permission = try await Task.detached {
                            try Snapshot.requestPayload(.recoveryAuthorize) as Permission
                        }.value
                        message = permission.accessibility
                            ? "Accessibility is enabled."
                            : "Enable the bundled helper in System Settings → Accessibility."
                    } }
                }
                .disabled(!defaultProfile)
                if recovery?.owned_monitor == true || recovery?.owned_helper == true {
                    Button("Stop App Recovery") {
                        Task { await perform {
                            recovery = try await Task.detached {
                                try Snapshot.requestPayload(.recoveryStop) as RecoveryStatus
                            }.value
                        } }
                    }
                }
                if recovery?.owned_monitor != true {
                    Button("Start App Recovery") {
                        Task { await perform {
                            recovery = try await Task.detached {
                                try Snapshot.requestPayload(
                                    .recoveryStart, args: ["acknowledged": .flag(true)]
                                ) as RecoveryStatus
                            }.value
                        } }
                    }
                    .disabled(!defaultProfile)
                }
            }
            #if AISUB_SPARKLE
            Section("Updates") {
                Toggle("Check for updates automatically", isOn: Binding(
                    get: { AppUpdater.shared.automaticChecks },
                    set: { AppUpdater.shared.automaticChecks = $0 }
                ))
            }
            #endif
            Section("Startup") {
                Toggle("Open at login", isOn: Binding(
                    get: { loginStatus == .enabled || loginStatus == .requiresApproval },
                    set: { enabled in
                        do {
                            if enabled { try SMAppService.mainApp.register() }
                            else { try SMAppService.mainApp.unregister() }
                            message = nil
                        } catch {
                            message = "Couldn’t change the login setting. Check System Settings → Login Items."
                        }
                        loginStatus = SMAppService.mainApp.status
                    }
                ))
                if loginStatus == .requiresApproval {
                    Text("Approve AI Subscription Switcher in System Settings → Login Items.")
                        .foregroundStyle(.secondary)
                }
            }
            if let message { Text(message).foregroundStyle(.secondary) }
        }
        .formStyle(.grouped)
        .disabled(operationRunning)
        .task { await perform {
            state = try await Task.detached { try Snapshot.request(.status) }.value
            recovery = try await Task.detached {
                try Snapshot.requestPayload(.recoveryStatus) as RecoveryStatus
            }.value
            let previous = try await Task.detached {
                try Snapshot.requestPayload(.legacyInspect) as LegacyJobs
            }.value
            legacyJobs = previous.jobs
        } }
        .confirmationDialog("Enable automatic Claude account switching?", isPresented: $confirmStandalone) {
            Button("Enable Switching") {
                Task { await perform {
                    recovery = try await Task.detached {
                        try Snapshot.requestPayload(
                            .standaloneStart, args: ["acknowledged": .flag(true)]
                        ) as RecoveryStatus
                    }.value
                } }
            }
        } message: {
            Text("When the active account hits its quota, the app may change the login shared with other Claude Code tools. The app cannot see active turns in every tool.")
        }
        .confirmationDialog("Migrate the legacy recovery services?", isPresented: $confirmMigration) {
            Button("Migrate and Stop Legacy Services") {
                Task { await perform {
                    _ = try await Task.detached {
                        try Snapshot.requestPayload(
                            .legacyMigrate, args: ["acknowledged": .flag(true)]
                        ) as LegacyJobs
                    }.value
                    legacyJobs = []
                    message = "Migration finished. Grant Accessibility before starting app recovery."
                } }
            }
        } message: {
            Text("This stops the old monitor and helper and backs up their LaunchAgent definitions. Recovery resumes after you start it in this app.")
        }
        .confirmationDialog(
            "Switch the shared Claude login?",
            isPresented: $confirmActivation,
            presenting: selected
        ) { account in
            Button("Switch to \(account.label)") {
                let args: [String: Snapshot.Argument] = ["account_id": .text(account.id), "acknowledged": .flag(true)]
                Task { await perform {
                    _ = try await Task.detached {
                        try Snapshot.requestPayload(.activate, args: args) as Activation
                    }.value
                    message = "Claude login switched to \(account.label)."
                } }
            }
        } message: { _ in
            Text("Finish active Claude Code turns before switching. This changes the login shared with other Claude Code tools.")
        }
    }

    private func perform(_ action: () async throws -> Void) async {
        guard !operationRunning else { return }
        operationRunning = true
        message = nil
        defer { operationRunning = false }
        do { try await action() }
        catch let error as Snapshot.EngineError { message = error.detail }
        catch { message = "Couldn’t reach the local engine. Try again." }
    }
}


#if AISUB_SPARKLE
@MainActor
private final class UpdateAppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        _ = AppUpdater.shared.automaticChecks
    }
}

@MainActor
private final class AppUpdater: NSObject, SPUUpdaterDelegate {
    static let shared = AppUpdater()

    private struct Lease: Decodable, Sendable { let lease: String }
    private struct Release: Decodable, Sendable { let released: Bool }
    private var lease: String?
    private var checking = false
    private var retainUntilExit = false
    private lazy var controller = SPUStandardUpdaterController(
        startingUpdater: true, updaterDelegate: self, userDriverDelegate: nil
    )

    var automaticChecks: Bool {
        get { controller.updater.automaticallyChecksForUpdates }
        set { controller.updater.automaticallyChecksForUpdates = newValue }
    }

    func check() async {
        guard !checking, lease == nil else { return }
        checking = true
        defer { checking = false }
        do {
            let granted = try await Task.detached {
                try Snapshot.requestPayload(.maintenanceBegin) as Lease
            }.value
            lease = granted.lease
            retainUntilExit = false
            if controller.updater.canCheckForUpdates {
                controller.updater.checkForUpdates()
            } else {
                release()
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "Updates are unavailable while recovery is active"
            alert.informativeText = "Stop recovery and resolve any unconfirmed submission before checking for updates."
            alert.runModal()
        }
    }

    func updater(_ updater: SPUUpdater, mayPerform updateCheck: SPUUpdateCheck) throws {
        if lease == nil && !checking && updater.automaticallyChecksForUpdates {
            let granted: Lease? = try? Snapshot.requestPayload(
                .maintenanceBegin, waitForConnection: false
            )
            lease = granted?.lease
            retainUntilExit = false
        }
        guard lease != nil else {
            throw NSError(domain: "com.ai-sub-switch.app", code: 1, userInfo: [
                NSLocalizedDescriptionKey: "Recovery has not granted an update lease.",
            ])
        }
    }

    func updater(_ updater: SPUUpdater, userDidMake choice: SPUUserUpdateChoice,
                 forUpdate updateItem: SUAppcastItem, state: SPUUserUpdateState) {
        retainUntilExit = state.stage == .installing
    }

    func updater(_ updater: SPUUpdater, willInstallUpdate item: SUAppcastItem) {
        retainUntilExit = true
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck,
                 error: (any Error)?) {
        if !retainUntilExit { release() }
    }

    private func release() {
        guard let token = lease else { return }
        Task {
            do {
                _ = try await Task.detached {
                    try Snapshot.requestPayload(.maintenanceEnd, args: ["lease": .text(token)]) as Release
                }.value
                lease = nil
            } catch {
                // Keep updates disabled until the app or its engine is restarted.
            }
        }
    }
}
#endif
