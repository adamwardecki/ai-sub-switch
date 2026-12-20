import AppKit
import Darwin
import Foundation
import ServiceManagement
import SwiftUI
#if AISUB_SPARKLE
import Sparkle
#endif

private enum RecoveryPreference {
    static let enabled = "ConductorRecoveryEnabled"
}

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
        case activate = "accounts.activate"
        case renameAccount = "accounts.rename"
        case repairAccount = "accounts.repair"
        case enrollmentPreview = "enrollment.preview"
        case enrollmentConfirm = "enrollment.confirm"
        case recoveryStatus = "recovery.status"
        case recoveryAuthorize = "recovery.authorize"
        case recoveryStart = "recovery.start"
        case handoffGet = "handoff.get"
        case handoffSet = "handoff.set"
        case standaloneStart = "recovery.standalone"
        case recoveryStop = "recovery.stop"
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
            case "login_mismatch": "Claude Code is signed in as a different account."
            case "uncertain": "Check the previous recovery or enrollment before trying again."
            case "handoff_setup_invalid": "Check the Codex subscription email, profile folder, Claude model IDs, and the models chats continue in."
            default: "Couldn’t complete the request. Check the local configuration."
            }
        }
    }

    let version: Int
    let canControl: Bool
    private enum CodingKeys: String, CodingKey {
        case version, accounts, recovery, pending, attention, accessibility
        case canControl = "can_control"
        case retryMessage = "retry_message"
    }
    let accounts: [Account]
    let recovery: String
    let pending: Int
    let attention: Int
    let accessibility: Bool?
    let retryMessage: String?

    var status: String {
        switch recovery {
        case "running": "Recovery running"
        case "observe_only": "Monitoring only"
        case "paused": "Recovery paused"
        case "stale": "Monitor hasn't checked in recently"
        case "helper_stopped": "Recovery helper stopped. Restarting it… If this persists, quit and reopen the app."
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

private struct LoginPreview: Decodable, Sendable {
    let email: String
    let organization: String
    let fingerprint: String
}

private struct QuotaSnapshot: Decodable, Sendable {
    struct Entry: Decodable, Sendable {
        let id: String
        let state: String
        /// "ok", "required" (Claude Code needs /login) or "stale" (Claude Code
        /// is signed in; only the switcher's saved copy needs repair).
        let login: String
        let fiveHour: Double?
        let sevenDay: Double?
        let resetsAt: Date?

        var summary: String {
            switch state {
            case "ready": "Available"
            case "exhausted": resetsAt.map { "Resets \($0.formatted(date: .omitted, time: .shortened))" } ?? "At the limit"
            case "reauth": "Sign-in required"
            default: login == "stale" ? "Saved login out of date" : "No fresh reading"
            }
        }

        private enum CodingKeys: String, CodingKey {
            case id, state, login
            case fiveHour = "five_hour_pct"
            case sevenDay = "seven_day_pct"
            case resetsAt = "resets_at"
        }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            id = try values.decode(String.self, forKey: .id)
            fiveHour = try values.decodeIfPresent(Double.self, forKey: .fiveHour)
            sevenDay = try values.decodeIfPresent(Double.self, forKey: .sevenDay)
            state = try values.decode(String.self, forKey: .state)
            login = try values.decode(String.self, forKey: .login)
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
        if UserDefaults.standard.bool(forKey: RecoveryPreference.enabled) {
            Task.detached {
                _ = try? Snapshot.requestPayload(
                    .recoveryStart, args: ["acknowledged": .flag(true)]
                ) as [String: Bool]
            }
        }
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

/// Makes a whole row a one-click switch target. Non-switchable rows get no hint and no tap.
private struct SwitchRow: ViewModifier {
    let enabled: Bool
    let label: String
    let busy: Bool
    let action: () -> Void

    @ViewBuilder
    func body(content: Content) -> some View {
        if enabled {
            // Buttons inside the row (Repair) take their own taps first.
            content
                .contentShape(Rectangle())
                .onTapGesture { if !busy { action() } }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Switch to \(label)")
                .accessibilityAddTraits(.isButton)
                .help("Switch to \(label)")
        } else {
            content
        }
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
    @State private var switchingId: String?
    @State private var repairing: RepairPrompt?

    private struct Activation: Decodable, Sendable {
        let activated: String
    }

    private struct RepairPrompt {
        let account: Snapshot.Account
        let login: LoginPreview
    }
    private let subscriptionRowHeight: CGFloat = 36
    private let statusColumnWidth: CGFloat = 34
    private let aliasColumnWidth: CGFloat = 98
    private let limitsColumnWidth: CGFloat = 188

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("AI Subscription Switcher").font(.headline)
                    if let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String {
                        Text("Version \(version)")
                            .font(.system(size: 10, weight: .thin))
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer()
                if let snapshot, snapshot.canControl {
                    let paused = snapshot.recovery == "paused"
                    Button {
                        Task { await refresh(paused ? .resume : .pause) }
                    } label: {
                        Image(systemName: paused ? "play.fill" : "pause.fill")
                            .frame(width: 14, height: 14)
                    }
                    .accessibilityLabel(paused ? "Resume recovery" : "Pause recovery")
                    .help(paused ? "Resume recovery" : "Pause recovery")
                    .disabled(loading || errorMessage != nil)
                }
                Button {
                    Task { await refresh(); await checkQuota() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .frame(width: 14, height: 14)
                }
                .accessibilityLabel("Refresh status")
                .help("Refresh status")
                .disabled(loading)
                Button {
                    openWindow(id: "settings")
                    NSApplication.shared.activate()
                } label: {
                    Image(systemName: "gearshape")
                        .frame(width: 14, height: 14)
                }
                .accessibilityLabel("Settings")
                .help("Settings")
            }
            Divider()
            if let errorMessage {
                Text(errorMessage).foregroundStyle(.secondary)
            }
            if let snapshot {
                if snapshot.recovery != "running" {
                    Text(snapshot.status).font(.subheadline.bold())
                }
                if let retryMessage = snapshot.retryMessage {
                    Text(retryMessage).foregroundStyle(.secondary)
                }
                if snapshot.accessibility == false {
                    Text("The recovery helper needs Accessibility permission.")
                        .foregroundStyle(.secondary)
                }
                if snapshot.pending > 0 || snapshot.attention > 0 {
                    Text("\(snapshot.pending) pending · \(snapshot.attention) need attention")
                        .foregroundStyle(.secondary)
                }
                if !snapshot.accounts.isEmpty {
                    subscriptionTable(snapshot.accounts)
                    if let repairing { repairEditor(repairing) }
                }
                if quotaFailed {
                    Text("Couldn’t read subscription limits. Refresh to try again.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } else if loading {
                Text("Reading local status…").foregroundStyle(.secondary)
            }
            #if AISUB_SPARKLE
            Button("Check for Updates…") {
                Task { await AppUpdater.shared.check() }
            }
            #endif
            Button {
                EngineConnection.shared.stopIfIdle()
                NSApplication.shared.terminate(nil)
            } label: {
                Text("Quit AI Subscription Switcher")
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut("q")
        }
        .padding(14)
        .frame(width: 510, alignment: .leading)
        .task { await refresh(); await checkQuota() }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { note in
            // The menu bar popover is an NSPanel; refresh each time it opens.
            guard note.object is NSPanel else { return }
            Task { await refresh(); await checkQuota() }
        }
    }

    private func subscriptionTable(_ accounts: [Snapshot.Account]) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 0) {
                Color.clear.frame(width: statusColumnWidth, height: 1)
                columnTitle("Alias").frame(width: aliasColumnWidth, alignment: .leading)
                subscriptionDivider(height: 14)
                columnTitle("Limits")
                    .padding(.leading, 9)
                    .frame(width: limitsColumnWidth - 1, alignment: .leading)
                columnTitle("Auth").padding(.leading, 10)
            }
            .padding(.trailing, 10)
            .padding(.vertical, 7)
            Divider()
            if accounts.count > 6 {
                ScrollView {
                    subscriptionRows(accounts)
                }
                .frame(height: subscriptionRowHeight * 6)
            } else {
                subscriptionRows(accounts)
            }
        }
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
        .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder(.quaternary) }
    }

    private func subscriptionDivider(height: CGFloat) -> some View {
        Rectangle().fill(.quaternary).frame(width: 1, height: height)
    }

    private func columnTitle(_ title: String) -> some View {
        Text(title).font(.caption).foregroundStyle(.secondary)
    }

    private func subscriptionRows(_ accounts: [Snapshot.Account]) -> some View {
        LazyVStack(spacing: 0) {
            ForEach(accounts) { account in
                let reading = quota?.accounts.first { $0.id == account.id }
                let switchable = account.provider == "claude" && account.enabled && !account.active
                HStack(spacing: 0) {
                    ZStack {
                        if switchingId == account.id {
                            ProgressView().controlSize(.mini)
                                .accessibilityLabel("Switching")
                        } else if account.active {
                            Circle().fill(.green).frame(width: 8, height: 8)
                                .accessibilityLabel("Active")
                        } else {
                            Circle().strokeBorder(.gray, lineWidth: 1).frame(width: 8, height: 8)
                                .accessibilityLabel("Inactive")
                        }
                    }
                    .frame(width: statusColumnWidth, height: subscriptionRowHeight, alignment: .center)
                    Text(account.label)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .padding(.trailing, 10)
                        .frame(width: aliasColumnWidth, alignment: .leading)
                    subscriptionDivider(height: 24)
                    HStack(spacing: 10) {
                        if reading != nil || account.provider == "claude" {
                            limit("5h", reading?.fiveHour)
                            limit("7d", reading?.sevenDay)
                        } else {
                            Text("—").foregroundStyle(.tertiary)
                                .accessibilityLabel("Limits unavailable")
                        }
                    }
                    .padding(.leading, 9)
                    .frame(width: limitsColumnWidth - 1, alignment: .leading)
                    subscriptionDivider(height: 24)
                    authCell(account, reading: reading)
                        .padding(.leading, 9)
                    Spacer(minLength: 0)
                }
                .font(.callout)
                .padding(.trailing, 10)
                .frame(height: subscriptionRowHeight)
                .background(alignment: .bottom) {
                    if account.id != accounts.last?.id { Divider() }
                }
                .modifier(SwitchRow(
                    enabled: switchable,
                    label: account.label,
                    busy: switchingId != nil || loading
                ) {
                    Task { await switchTo(account) }
                })
            }
        }
    }

    private func authLabel(_ account: Snapshot.Account, reading: QuotaSnapshot.Entry?) -> String {
        if !account.enabled { return "Disabled" }
        switch reading?.login {
        case "required": return "Sign-in required"
        case "stale": return "Signed in · Repair"
        default: return account.provider == "claude" ? "Claude subscription" : "ChatGPT subscription"
        }
    }

    @ViewBuilder
    private func authCell(_ account: Snapshot.Account, reading: QuotaSnapshot.Entry?) -> some View {
        let label = Label {
            Text(authLabel(account, reading: reading)).lineLimit(1)
        } icon: {
            ProviderLogo(provider: account.provider)
        }
        let login = reading?.login ?? "ok"
        if account.enabled && account.provider == "claude" && login != "ok" {
            Button {
                Task { await reviewRepair(account) }
            } label: {
                label.foregroundStyle(login == "required" ? Color.orange : Color.secondary)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(loading)
            .help(login == "required"
                ? "Run /login in Claude Code as this account, then click to save it again"
                : "Claude Code is signed in, but the switcher’s saved copy is out of date. Click to save it again")
            .accessibilityLabel("Repair sign-in for \(account.label)")
        } else {
            label.foregroundStyle(.secondary)
        }
    }

    private func repairEditor(_ prompt: RepairPrompt) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Save Claude Code’s current login (\(prompt.login.email)) for “\(prompt.account.label)”?")
                .fixedSize(horizontal: false, vertical: true)
            Text("If that’s not this account, run /login in Claude Code as it first.")
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack {
                Spacer()
                Button("Cancel") { repairing = nil }
                Button("Save Login") { Task { await repair(prompt) } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(loading)
            }
        }
    }

    @MainActor
    private func reviewRepair(_ account: Snapshot.Account) async {
        do {
            let login = try await Task.detached {
                try Snapshot.requestPayload(.enrollmentPreview) as LoginPreview
            }.value
            repairing = RepairPrompt(account: account, login: login)
            errorMessage = nil
        } catch let error as Snapshot.EngineError where error.code == "login_required" {
            repairing = nil
            errorMessage = "Claude Code isn’t signed in. Run /login in Claude Code as “\(account.label)”, then click again."
        } catch {
            repairing = nil
            errorMessage = "Couldn’t read the current Claude Code login. Try again."
        }
    }

    @MainActor
    private func repair(_ prompt: RepairPrompt) async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        let args: [String: Snapshot.Argument] = [
            "account_id": .text(prompt.account.id),
            "fingerprint": .text(prompt.login.fingerprint),
        ]
        do {
            snapshot = try await Task.detached {
                try Snapshot.requestPayload(.repairAccount, args: args) as Snapshot
            }.value
            repairing = nil
            errorMessage = nil
        } catch let error as Snapshot.EngineError {
            repairing = nil
            errorMessage = switch error.code {
            case "login_mismatch":
                "Claude Code is signed in as \(prompt.login.email), not “\(prompt.account.label)”. Run /login in Claude Code as that account, then click again."
            case "login_required":
                "Claude Code’s login for “\(prompt.account.label)” no longer works. Run /login in Claude Code as that account, then click again."
            case "identity_changed":
                "The Claude Code login changed. Click the account’s sign-in status again."
            default: error.detail
            }
            return
        } catch {
            repairing = nil
            errorMessage = "Couldn’t save the login. Refresh to check."
            return
        }
        await checkQuota()
    }

    private func limit(_ window: String, _ percent: Double?) -> some View {
        HStack(spacing: 4) {
            Text(window).foregroundStyle(.secondary)
            Canvas { context, _ in
                for column in 0..<10 {
                    for row in 0..<4 {
                        let filled = percent.map { Double(column * 4 + row + 1) * 2.5 <= $0 } ?? false
                        let cell = CGRect(x: column * 3, y: row * 3, width: 2, height: 2)
                        context.fill(Path(cell), with: .color(.primary.opacity(filled ? 0.85 : 0.16)))
                    }
                }
            }
            .frame(width: 29, height: 11)
            .accessibilityHidden(true)
            Text(percent.map { "\(Int($0.rounded()))%" } ?? "—")
                .monospacedDigit()
                .frame(width: 33, alignment: .trailing)
        }
        .font(.caption)
        .accessibilityElement(children: .combine)
    }

    /// One click switches the shared Claude login. Rows ignore clicks while a switch runs.
    @MainActor
    private func switchTo(_ account: Snapshot.Account) async {
        guard switchingId == nil, !loading else { return }
        switchingId = account.id
        defer { switchingId = nil }
        repairing = nil
        let args: [String: Snapshot.Argument] = ["account_id": .text(account.id), "acknowledged": .flag(true)]
        do {
            _ = try await Task.detached {
                try Snapshot.requestPayload(.activate, args: args) as Activation
            }.value
            errorMessage = nil
        } catch let error as Snapshot.EngineError {
            errorMessage = error.detail
            return
        } catch {
            errorMessage = "Couldn’t reach the local engine. Try again."
            return
        }
        // The engine records the new active account; read it back so the dot moves now.
        do {
            snapshot = try await Task.detached { try Snapshot.request(.status) }.value
        } catch {
            errorMessage = "Switched, but couldn’t read local status. Try refreshing."
        }
    }

    @MainActor
    private func checkQuota() async {
        guard !checkingQuota, snapshot?.accounts.isEmpty == false else { return }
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


private struct ProviderLogo: View {
    let provider: String

    private static let claudeSVG = """
    <svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>Claude</title><path d="m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z"/></svg>
    """
    private static let openAISVG = """
    <svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>OpenAI</title><path d="M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 .3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 .0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0-.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 1.4997-2.6067-1.4997Z"/></svg>
    """

    private static let claudeImage = image(claudeSVG)
    private static let openAIImage = image(openAISVG)

    private static func image(_ svg: String) -> NSImage? {
        let image = NSImage(data: Data(svg.utf8))
        image?.isTemplate = true
        return image
    }

    var body: some View {
        let isClaude = provider == "claude"
        if let image = isClaude ? Self.claudeImage : Self.openAIImage {
            Image(nsImage: image)
                .renderingMode(.template)
                .resizable()
                .scaledToFit()
                .foregroundStyle(isClaude ? Color(red: 0.85, green: 0.47, blue: 0.34) : Color.primary)
                .frame(width: 13, height: 13)
        }
    }
}

private struct AccountSettings: View {
    private struct Activation: Decodable, Sendable {
        let activated: String
    }

    private struct RecoveryStatus: Decodable, Sendable {
        let owned_monitor: Bool
        let owned_helper: Bool
        let helper_error: String?
    }

    private struct CatalogModel: Decodable, Sendable, Identifiable {
        let id: String
        let label: String
        let effort: String
    }

    /// One Codex model (or "*" for any other) and the Claude model it continues in.
    private struct Route: Decodable, Sendable, Identifiable {
        let source: String
        let target: String
        var id: String { source }
    }

    /// `handoff.get` fills the catalogs; `handoff.set` replies without them.
    private struct Handoff: Decodable, Sendable {
        let enabled: Bool
        let configured: Bool
        let model: String?
        let to_claude: [Route]?
        let codex_models: [CatalogModel]?
        let claude_models: [CatalogModel]?
        let default_model: String?
        let default_claude_model: String?
    }

    private struct Permission: Decodable, Sendable {
        let accessibility: Bool
    }

    @State private var state: Snapshot?
    @State private var recovery: RecoveryStatus?
    @AppStorage(RecoveryPreference.enabled) private var conductorRecoveryEnabled = false
    @State private var confirmStandalone = false
    @State private var handoff: Handoff?
    @State private var confirmHandoff = false
    @State private var showCodexSetup = false
    @State private var codexEmail = ""
    @State private var codexProfile = NSHomeDirectory() + "/.codex"
    @State private var claudeModels = ""
    @State private var codexModel = ""
    @State private var codexModels: [CatalogModel] = []
    @State private var claudeCatalog: [CatalogModel] = []
    @State private var preview: LoginPreview?
    @State private var label = ""
    @State private var storageAcknowledged = false
    @State private var operationRunning = false
    @State private var message: String?
    @State private var selected: Snapshot.Account?
    @State private var confirmActivation = false
    @State private var loginStatus = SMAppService.mainApp.status
    @State private var renamingId: String?
    @State private var renameText = ""
    @State private var renameError: String?

    /// The engine's rule: 1–100 printable characters, already trimmed.
    private static func validAlias(_ alias: String) -> Bool {
        (1...100).contains(alias.unicodeScalars.count)
            && alias.unicodeScalars.allSatisfy { scalar in
                // Same as Python's str.isprintable: no other/separator characters except a plain space.
                if scalar == " " { return true }
                switch scalar.properties.generalCategory {
                case .control, .format, .surrogate, .privateUse, .unassigned,
                     .lineSeparator, .paragraphSeparator, .spaceSeparator:
                    return false
                default:
                    return true
                }
            }
    }

    @MainActor
    private func rename(_ account: Snapshot.Account, to alias: String) async {
        guard !operationRunning else { return }
        operationRunning = true
        defer { operationRunning = false }
        let args: [String: Snapshot.Argument] = ["account_id": .text(account.id), "label": .text(alias)]
        do {
            state = try await Task.detached {
                try Snapshot.requestPayload(.renameAccount, args: args) as Snapshot
            }.value
            renamingId = nil
            renameError = nil
        } catch {
            renameError = "Couldn’t rename the subscription. Try again."
        }
    }

    var body: some View {
        Form {
            Section("Claude accounts") {
                if let state {
                    ForEach(state.accounts) { account in
                        if renamingId == account.id {
                            let alias = renameText.trimmingCharacters(in: .whitespacesAndNewlines)
                            let valid = Self.validAlias(alias)
                            HStack {
                                TextField("Alias", text: $renameText)
                                    .accessibilityLabel("New alias for \(account.label)")
                                    .onSubmit { if valid { Task { await rename(account, to: alias) } } }
                                    .onExitCommand { renamingId = nil }
                                Button("Cancel") { renamingId = nil }
                                    .keyboardShortcut(.cancelAction)
                                Button("Save") { Task { await rename(account, to: alias) } }
                                    .disabled(!valid || operationRunning)
                            }
                        } else {
                            HStack {
                                Text(account.label)
                                Button("Rename") {
                                    renameText = account.label
                                    renameError = nil
                                    renamingId = account.id
                                }
                                .accessibilityLabel("Rename \(account.label)")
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
                    if let renameError {
                        Text(renameError).foregroundStyle(.secondary)
                    }
                }
                Button("Review Current Claude Login") {
                    Task { await perform {
                        storageAcknowledged = false
                        preview = try await Task.detached {
                            try Snapshot.requestPayload(.enrollmentPreview) as LoginPreview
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
                            conductorRecoveryEnabled = false
                        } }
                    }
                }
            }
            Section("Conductor recovery") {
                if let helperError = recovery?.helper_error {
                    Text(helperError).foregroundStyle(.red)
                }
                Toggle("Hand off between Claude and Codex when one hits its limit", isOn: Binding(
                    get: { handoff?.enabled == true },
                    set: { enabled in
                        if enabled {
                            showCodexSetup = handoff?.configured == false
                            if !showCodexSetup { confirmHandoff = true }
                        } else {
                            showCodexSetup = false
                            Task { await saveHandoff(enabled: false) }
                        }
                    }
                ))
                .disabled(handoff == nil)
                if handoff?.configured == true && handoff?.enabled == true {
                    codexModelPicker
                        .onChange(of: codexModel) { _, model in
                            guard !model.isEmpty, model != handoff?.model else { return }
                            Task { await saveCodexModel(model) }
                        }
                    ForEach(handoff?.to_claude ?? []) { route in
                        Picker(route.source == "*" ? "Other Codex models continue in"
                                                   : "\(codexName(route.source)) continues in",
                               selection: Binding(
                                   get: { route.target },
                                   set: { target in
                                       guard target != route.target else { return }
                                       Task { await saveClaudeRoute(route.source, target) }
                                   }
                               )) {
                            ForEach(claudeCatalog) { model in
                                Text("\(model.label) · \(model.effort)").tag(model.id)
                            }
                        }
                        .disabled(claudeCatalog.isEmpty)
                    }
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
                if recovery?.owned_monitor == true || recovery?.owned_helper == true {
                    Button("Stop App Recovery") {
                        Task { await perform {
                            recovery = try await Task.detached {
                                try Snapshot.requestPayload(.recoveryStop) as RecoveryStatus
                            }.value
                            conductorRecoveryEnabled = false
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
                            conductorRecoveryEnabled = recovery?.owned_monitor == true
                        } }
                    }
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
            handoff = try await Task.detached {
                try Snapshot.requestPayload(.handoffGet) as Handoff
            }.value
            codexModels = handoff?.codex_models ?? []
            claudeCatalog = handoff?.claude_models ?? []
            codexModel = handoff?.model ?? handoff?.default_model ?? ""
        } }
        .sheet(isPresented: $showCodexSetup) {
            VStack(alignment: .leading, spacing: 16) {
                Text("Set Up Claude ↔ Codex Handoff").font(.headline)
                Text(handoffTranscriptConsent).fixedSize(horizontal: false, vertical: true)
                TextField("Codex subscription email", text: $codexEmail)
                TextField("Codex profile folder", text: $codexProfile)
                TextField("Claude model IDs, separated by commas", text: $claudeModels)
                codexModelPicker
                if let message {
                    Text(message).foregroundStyle(.secondary)
                }
                HStack {
                    Spacer()
                    Button("Cancel") {
                        showCodexSetup = false
                        message = nil
                    }
                    .keyboardShortcut(.cancelAction)
                    Button("Enable Handoff") {
                        Task { await saveHandoff(enabled: true) }
                    }
                    .keyboardShortcut(.defaultAction)
                    .disabled([codexEmail, codexProfile, claudeModels, codexModel].contains {
                        $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    })
                }
            }
            .padding(24)
            .frame(width: 440)
            .disabled(operationRunning)
            .interactiveDismissDisabled(operationRunning)
        }
        .confirmationDialog("Enable automatic handoffs between Claude and Codex?", isPresented: $confirmHandoff) {
            Button("Enable Handoff") {
                Task { await saveHandoff(enabled: true) }
            }
        } message: {
            Text(handoffTranscriptConsent)
        }
        .confirmationDialog("Enable automatic Claude account switching?", isPresented: $confirmStandalone) {
            Button("Enable Switching") {
                Task { await perform {
                    recovery = try await Task.detached {
                        try Snapshot.requestPayload(
                            .standaloneStart, args: ["acknowledged": .flag(true)]
                        ) as RecoveryStatus
                    }.value
                    conductorRecoveryEnabled = false
                } }
            }
        } message: {
            Text("When the active account hits its quota, the app may change the login shared with other Claude Code tools. The app cannot see active turns in every tool.")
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

    /// Codex models come from Conductor's own catalog. Effort is the model's
    /// default: the helper verifies it but cannot change it in Conductor.
    private var codexModelPicker: some View {
        Picker("Claude chats continue in", selection: $codexModel) {
            ForEach(codexModels) { model in
                Text("\(model.label) · \(model.effort)").tag(model.id)
            }
        }
        .disabled(codexModels.isEmpty)
    }

    private func saveCodexModel(_ model: String) async {
        await perform {
            do {
                handoff = try await Task.detached {
                    try Snapshot.requestPayload(
                        .handoffSet, args: ["enabled": .flag(true), "model": .text(model)]
                    ) as Handoff
                }.value
            } catch {
                // Never leave the picker on a model that wasn't saved.
                codexModel = handoff?.model ?? codexModel
                throw error
            }
        }
    }

    private func codexName(_ id: String) -> String {
        codexModels.first { $0.id == id }?.label ?? id
    }

    private func saveClaudeRoute(_ source: String, _ target: String) async {
        await perform {
            handoff = try await Task.detached {
                try Snapshot.requestPayload(
                    .handoffSet,
                    args: ["enabled": .flag(true), "source": .text(source), "target": .text(target)]
                ) as Handoff
            }.value
        }
    }

    private let handoffTranscriptConsent = "When a chat hits its limit, the switcher sends its transcript to your other subscription (Anthropic or OpenAI) and continues in a new Conductor chat."

    private func saveHandoff(enabled: Bool) async {
        let args: [String: Snapshot.Argument]
        if enabled && showCodexSetup {
            args = [
                "enabled": .flag(true), "email": .text(codexEmail),
                "profile": .text(codexProfile), "models": .text(claudeModels),
                "model": .text(codexModel),
            ]
        } else {
            args = ["enabled": .flag(enabled)]
        }
        await perform {
            do {
                handoff = try await Task.detached {
                    try Snapshot.requestPayload(.handoffSet, args: args) as Handoff
                }.value
                codexModel = handoff?.model ?? codexModel
                showCodexSetup = false
            } catch {
                let reloaded = try? await Task.detached {
                    try Snapshot.requestPayload(.handoffGet) as Handoff
                }.value
                if let reloaded {
                    handoff = reloaded
                    if let models = reloaded.codex_models, !models.isEmpty { codexModels = models }
                    if let models = reloaded.claude_models, !models.isEmpty { claudeCatalog = models }
                }
                recovery = (try? await Task.detached {
                    try Snapshot.requestPayload(.recoveryStatus) as RecoveryStatus
                }.value) ?? recovery
                throw error
            }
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
