// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetUI",
    // macOS runs the tests of the logic, which has no view.
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetUI", targets: ["SkynetUI"])],
    dependencies: [
        .package(url: "https://github.com/swiftlang/swift-cmark", exact: "0.9.0"),
    ],
    targets: [
        .target(
            name: "SkynetUI",
            dependencies: [
                .product(name: "cmark-gfm", package: "swift-cmark"),
                .product(name: "cmark-gfm-extensions", package: "swift-cmark"),
            ]
        ),
        .testTarget(name: "SkynetUITests", dependencies: ["SkynetUI"]),
    ]
)
