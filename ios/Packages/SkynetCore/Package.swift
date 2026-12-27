// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "SkynetCore",
    // macOS runs the tests that need URLSession and a local server.
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "SkynetCore", targets: ["SkynetCore"])],
    dependencies: [
        // CryptoKit does not exist on Linux. This package has the same interface there.
        .package(url: "https://github.com/apple/swift-crypto.git", exact: "5.4.0")
    ],
    targets: [
        .target(
            name: "SkynetCore",
            dependencies: [
                .product(name: "Crypto", package: "swift-crypto", condition: .when(platforms: [.linux]))
            ]
        ),
        .testTarget(
            name: "SkynetCoreTests",
            dependencies: [
                "SkynetCore",
                .product(name: "Crypto", package: "swift-crypto", condition: .when(platforms: [.linux])),
            ]
        ),
    ],
    swiftLanguageModes: [.v6]
)
