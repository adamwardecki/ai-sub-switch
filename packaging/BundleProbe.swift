import Darwin
import Foundation

// A command-line host for exercising the production bundle layout. This will
// be replaced by the native app when its lifecycle is implemented.
let arguments = Array(CommandLine.arguments.dropFirst())
let helpers = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers")
let child = Process()
switch arguments.first {
case "--engine":
    child.executableURL = helpers.appendingPathComponent("Engine.app/Contents/MacOS/engine")
    child.arguments = Array(arguments.dropFirst())
case "--helper-probe":
    child.executableURL = helpers.appendingPathComponent("AI Subscription Switcher Helper.app/Contents/MacOS/RecoveryHelper")
    child.arguments = ["--probe-access"]
default:
    FileHandle.standardError.write(Data("Bundle feasibility host: use --engine or --helper-probe.\n".utf8))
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
    FileHandle.standardError.write(Data("Cannot launch bundled component: \(error)\n".utf8))
    exit(1)
}
