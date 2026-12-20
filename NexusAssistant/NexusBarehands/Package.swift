// swift-tools-version: 6.0

import PackageDescription

let package = Package(
    name: "NexusBarehands",
    platforms: [
        .macOS(.v14),
    ],
    dependencies: [],
    targets: [
        .executableTarget(
            name: "NexusBarehands",
            dependencies: [],
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("WebKit"),
            ]
        ),
    ]
)