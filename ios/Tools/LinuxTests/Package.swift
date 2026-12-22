// swift-tools-version:5.9
// Runs the platform-independent part of the iOS app and its XCTests on Linux
// (see ../linux-test.sh). Sources/ and Tests/ are copied in by that script
// from ios/Chitra and ios/ChitraTests; nothing here is a second copy to edit.
import PackageDescription

let package = Package(
    name: "ChitraLinuxTests",
    dependencies: [
        .package(url: "https://github.com/apple/swift-crypto.git", "3.0.0"..<"4.0.0"),
    ],
    targets: [
        // CryptoKit is Apple-only; swift-crypto is its API-compatible port.
        .target(name: "CryptoKit", dependencies: [.product(name: "Crypto", package: "swift-crypto")],
                path: "Shim/CryptoKit"),
        .target(name: "Chitra", dependencies: ["CryptoKit"], path: "Sources/Chitra"),
        .testTarget(name: "ChitraTests", dependencies: ["Chitra"], path: "Tests/ChitraTests"),
    ]
)
