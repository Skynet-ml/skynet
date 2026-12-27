// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetCore",
    // macOS runs the tests that need URLSession and a local server.
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetCore", targets: ["SkynetCore"])],
    targets: [
        .target(name: "SkynetCore"),
        .testTarget(name: "SkynetCoreTests", dependencies: ["SkynetCore"]),
    ]
)
