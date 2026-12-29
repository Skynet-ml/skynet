// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetAPI",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetAPI", targets: ["SkynetAPI"])],
    dependencies: [.package(url: "https://github.com/apple/swift-openapi-runtime", exact: "1.13.4")],
    targets: [
        .target(
            name: "SkynetAPI",
            dependencies: [.product(name: "OpenAPIRuntime", package: "swift-openapi-runtime")]
        ),
        .testTarget(name: "SkynetAPITests", dependencies: ["SkynetAPI"], resources: [.copy("Fixtures")]),
    ]
)
