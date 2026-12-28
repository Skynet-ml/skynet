// swift-tools-version: 6.0
import PackageDescription

// The command that ios/scripts/generate.d/api.sh runs. It has its own package, so the app never loads it.
// Package.resolved pins it and everything that it needs.
let package = Package(
    name: "Generator",
    platforms: [.macOS(.v15)],
    dependencies: [.package(url: "https://github.com/apple/swift-openapi-generator", exact: "1.14.4")]
)
