// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetAPI",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetAPI", targets: ["SkynetAPI"])],
    targets: [.target(name: "SkynetAPI")]
)
