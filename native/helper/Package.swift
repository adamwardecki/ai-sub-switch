// swift-tools-version: 5.9
import PackageDescription
let package = Package(
    name: "RecoveryHelper", platforms: [.macOS(.v13)],
    products: [.executable(name: "RecoveryHelper", targets: ["RecoveryHelper"])],
    targets: [
        .target(name: "HelperCore", linkerSettings: [.linkedLibrary("sqlite3")]),
        .executableTarget(name: "RecoveryHelper", dependencies: ["HelperCore"]),
        .testTarget(name: "HelperCoreTests", dependencies: ["HelperCore"]),
    ]
)
