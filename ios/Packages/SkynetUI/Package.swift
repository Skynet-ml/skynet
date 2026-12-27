// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetUI",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetUI", targets: ["SkynetUI"])],
    targets: [.target(name: "SkynetUI")]
)
