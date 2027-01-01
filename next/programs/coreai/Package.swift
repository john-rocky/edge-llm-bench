// swift-tools-version: 6.1
// The products are those of yardstick in ios/BenchmarkApp/project.yml:282-283,297-298.
import PackageDescription

let package = Package(
    name: "replies",
    platforms: [.macOS("MACOS_VERSION")],
    dependencies: [
        .package(url: "https://github.com/apple/coreai-models", revision: "ENGINE_COMMIT"),
        .package(url: "https://github.com/huggingface/swift-transformers", exact: "TOKENIZER_VERSION"),
    ],
    targets: [
        .executableTarget(
            name: "replies",
            dependencies: [
                .product(name: "CoreAILM", package: "coreai-models"),
                .product(name: "Transformers", package: "swift-transformers"),
            ],
            path: "Sources")
    ]
)
