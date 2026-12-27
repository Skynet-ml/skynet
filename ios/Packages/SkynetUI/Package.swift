// swift-tools-version: 6.0
import PackageDescription

let cmark: [Package.Dependency] = [
    .package(url: "https://github.com/swiftlang/swift-cmark", exact: "0.9.0"),
]
let markdown: [Target.Dependency] = [
    .product(name: "cmark-gfm", package: "swift-cmark"),
    .product(name: "cmark-gfm-extensions", package: "swift-cmark"),
]

// The views build only for iPhone. The Linux tests must not download the icons.
#if os(Linux)
let packages = cmark
let libraries = markdown
#else
let packages = cmark + [
    .package(url: "https://github.com/phosphor-icons/swift", exact: "2.1.0"),
]
let libraries = markdown + [
    .product(name: "PhosphorSwift", package: "swift", condition: .when(platforms: [.iOS])),
]
#endif

let package = Package(
    name: "SkynetUI",
    // macOS runs the tests of the logic, which has no view.
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetUI", targets: ["SkynetUI"])],
    dependencies: packages,
    targets: [
        .target(name: "SkynetUI", dependencies: libraries),
        .testTarget(name: "SkynetUITests", dependencies: ["SkynetUI"]),
    ]
)
