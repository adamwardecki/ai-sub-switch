import AppKit
import ApplicationServices
import Darwin
import HelperCore
import OSLog
import Security

// Packaging probe: report the real process's trust without opening its
// socket, accessing production state, prompting for permission, or clicking.
if CommandLine.arguments.dropFirst().elementsEqual(["--probe-access"]) {
    let result: [String: Any] = [
        "accessibility_trusted": AXIsProcessTrusted(),
        "app_path": Bundle.main.bundlePath,
    ]
    let data = try JSONSerialization.data(withJSONObject: result)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([10]))
    exit(0)
}

guard CommandLine.arguments.dropFirst().elementsEqual(["--owned"]) else {
    fputs("Usage: RecoveryHelper --owned | --probe-access\n", stderr)
    exit(2)
}

DispatchQueue.global(qos: .utility).async {
    var byte: UInt8 = 0
    while read(STDIN_FILENO, &byte, 1) > 0 {}
    exit(0)
}

umask(0o077)
let directory = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/ai-sub-switch")
let socketPath = directory.appendingPathComponent("helper.sock").path

func privateDirectory() throws {
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    var info = stat()
    guard lstat(directory.path, &info) == 0, info.st_uid == getuid(), info.st_mode & S_IFMT == S_IFDIR,
          info.st_mode & 0o077 == 0 else { throw HelperError.refused("Helper directory must be private and owned by this user") }
}

func response(_ request: Request, ledger: IntentLedger) throws -> [String: Any] {
    if request.command == "request-access" {
        _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
    }
    if request.command == "status" || request.command == "request-access" {
        let app = onMainThread { NSWorkspace.shared.frontmostApplication }
        let verified = app.map { (try? verifyConductor($0)) != nil } ?? false
        return ["version":1, "ok":true, "accessibility_trusted":AXIsProcessTrusted(),
                "session_state":sessionState(), "front_conductor":verified,
                "pid":getpid(), "app_path":Bundle.main.bundlePath, "continuation_protocol":2]
    }
    switch request.command {
    case "prepare-retry": try prepareRetry(request)
    case "restart-retry":
        do {
            try restartRetry(request)
        } catch let reason as HelperError {
            Logger(subsystem: "com.ai-sub-switch.helper", category: "restart")
                .error("Claude restart held: \(reason.description, privacy: .public)")
            throw reason
        }
    default: try submitRetry(request, ledger: ledger)
    }
    return ["version":1, "ok":true]
}

func requireBundledEngine(_ connection: Int32) throws {
    var pid: pid_t = 0
    var length = socklen_t(MemoryLayout<pid_t>.size)
    var own: SecCode?
    var ownStatic: SecStaticCode?
    var information: CFDictionary?
    var peer: SecCode?
    var peerStatic: SecStaticCode?
    var peerPath: CFURL?
    var requirement: SecRequirement?
    guard getsockopt(connection, 0, LOCAL_PEERPID, &pid, &length) == 0, pid > 0,
          SecCodeCopySelf([], &own) == errSecSuccess, let own,
          SecCodeCopyStaticCode(own, [], &ownStatic) == errSecSuccess, let ownStatic,
          SecCodeCopySigningInformation(ownStatic, SecCSFlags(rawValue: kSecCSSigningInformation), &information) == errSecSuccess,
          let team = (information as? [String: Any])?[kSecCodeInfoTeamIdentifier as String] as? String,
          team.range(of: #"\A[A-Z0-9]{10}\z"#, options: .regularExpression) != nil,
          SecCodeCopyGuestWithAttributes(nil, [kSecGuestAttributePid as String: pid] as CFDictionary, [], &peer) == errSecSuccess,
          let peer
    else { throw HelperError.refused("Recovery requires the signed bundled engine") }
    let rule = "identifier \"com.ai-sub-switch.engine\" and anchor apple generic and certificate leaf[subject.OU] = \"\(team)\""
    let engine = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("Engine.app")
    guard SecRequirementCreateWithString(rule as CFString, [], &requirement) == errSecSuccess,
          SecCodeCheckValidity(peer, [], requirement) == errSecSuccess,
          SecCodeCopyStaticCode(peer, [], &peerStatic) == errSecSuccess, let peerStatic,
          SecCodeCopyPath(peerStatic, [], &peerPath) == errSecSuccess, let peerPath,
          [engine, engine.appendingPathComponent("Contents/MacOS/engine")]
            .map({ $0.resolvingSymlinksInPath().path }).contains((peerPath as URL).resolvingSymlinksInPath().path),
          let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String,
          Bundle(url: engine)?.object(forInfoDictionaryKey: "CFBundleVersion") as? String == build
    else { throw HelperError.refused("Recovery engine signature could not be verified") }
}

func continuationResponse(_ request: ContinuationRequest, ledger: IntentLedger) throws -> [String: Any] {
    switch request.phase {
    case "prepare":
        return ["version":2, "ok":true, "destination":try prepareContinuation(request, ledger: ledger)]
    case "send":
        try sendContinuation(request, ledger: ledger)
        return ["version":2, "ok":true]
    default:
        throw HelperError.refused("Unknown continuation action")
    }
}

func serve(_ connection: Int32, ledger: IntentLedger) {
    defer { close(connection) }
    var uid: uid_t = 0
    var gid: gid_t = 0
    guard getpeereid(connection, &uid, &gid) == 0, uid == getuid() else { return }
    var timeout = timeval(tv_sec: 2, tv_usec: 0)
    setsockopt(connection, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout.size(ofValue: timeout)))
    setsockopt(connection, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout.size(ofValue: timeout)))
    var noSignal: Int32 = 1
    setsockopt(connection, SOL_SOCKET, SO_NOSIGPIPE, &noSignal, socklen_t(MemoryLayout.size(ofValue: noSignal)))
    var bytes = Data()
    var result: [String: Any]
    var protocolVersion = 1
    do {
        let deadline = Date().addingTimeInterval(3)
        while !bytes.contains(10) {
            var block = [UInt8](repeating: 0, count: 1024)
            let count = read(connection, &block, block.count)
            guard count > 0, bytes.count + count <= 16385, Date() < deadline else { throw HelperError.refused("Invalid or incomplete helper request") }
            bytes.append(contentsOf: block.prefix(count))
        }
        guard bytes.last == 10, bytes.dropLast().contains(10) == false else { throw HelperError.refused("One request per connection is required") }
        let data = Data(bytes.dropLast())
        let body = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        if body?["version"] as? Int == 2 {
            protocolVersion = 2
            try requireBundledEngine(connection)
            if body?["command"] as? String == "conductor.reconcile" {
                result = ["version": 2, "ok": true,
                          "ledger": try ledger.lookupContinuation(ContinuationLookup(data: data))]
            } else {
                result = try continuationResponse(ContinuationRequest(data: data), ledger: ledger)
            }
        } else {
            let request = try Request(data: data)
            if request.command != "status" && request.command != "request-access" {
                try requireBundledEngine(connection)
            }
            result = try response(request, ledger: ledger)
        }
    } catch { result = ["version":protocolVersion,"ok":false,"error":String(describing:error)] }
    guard var output = try? JSONSerialization.data(withJSONObject: result) else { return }
    output.append(10)
    output.withUnsafeBytes { buffer in
        var offset = 0
        while offset < buffer.count {
            let written = write(connection, buffer.baseAddress!.advanced(by: offset), buffer.count - offset)
            if written <= 0 { break }
            offset += written
        }
    }
}

func listen() throws {
    try privateDirectory()
    // Separate singleton lock prevents a second helper unlinking a live socket.
    let lock = open(directory.appendingPathComponent("helper.lock").path, O_CREAT | O_RDWR | O_NOFOLLOW, 0o600)
    guard lock >= 0, flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw HelperError.refused("A helper is already running") }
    defer { close(lock) }
    let ledger = try IntentLedger(path: directory.appendingPathComponent("helper-intents.sqlite").path)
    let listener = socket(AF_UNIX, SOCK_STREAM, 0)
    guard listener >= 0 else { throw HelperError.refused("Cannot create helper socket") }
    defer { close(listener); unlink(socketPath) }
    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    let pathBytes = Array(socketPath.utf8) + [0]
    guard pathBytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { throw HelperError.refused("Helper socket path is too long") }
    withUnsafeMutableBytes(of: &address.sun_path) { buffer in buffer.copyBytes(from: pathBytes) }
    address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    var existing = stat()
    if lstat(socketPath, &existing) == 0 {
        guard existing.st_uid == getuid(), existing.st_mode & S_IFMT == S_IFSOCK else { throw HelperError.refused("Unexpected file at helper socket path") }
        unlink(socketPath)
    }
    let bound = withUnsafePointer(to: &address) { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(listener, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
    guard bound == 0, chmod(socketPath, 0o600) == 0, Darwin.listen(listener, 4) == 0 else { throw HelperError.refused("Cannot bind private helper socket") }
    while true {
        let connection = accept(listener, nil, nil)
        if connection >= 0 { autoreleasepool { serve(connection, ledger: ledger) } }
        else if errno != EINTR { throw HelperError.refused("Helper listener failed") }
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
_ = NSWorkspace.shared
DispatchQueue.global(qos: .utility).async {
    do { try listen() }
    catch {
        fputs("Recovery helper: \(error)\n", stderr)
        exit(1)
    }
}
application.run()
