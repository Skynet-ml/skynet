// swift-tools-version: 6.0
import PackageDescription

// The views build only for iPhone. The Linux tests must not download the icons.
#if os(Linux)
let packages: [Package.Dependency] = []
let icons: [Target.Dependency] = []
#else
let packages: [Package.Dependency] = [
    .package(url: "https://github.com/phosphor-icons/swift", exact: "2.1.0"),
]
let icons: [Target.Dependency] = [
    .product(name: "PhosphorSwift", package: "swift", condition: .when(platforms: [.iOS])),
]
#endif

let package = Package(
    name: "SkynetUI",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetUI", targets: ["SkynetUI"])],
    dependencies: packages,
    targets: [
        .target(name: "SkynetUI", dependencies: icons),
        .testTarget(name: "SkynetUITests", dependencies: ["SkynetUI"]),
    ]
)
