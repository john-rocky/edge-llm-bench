// swift-tools-version: 6.1
// make.py copies this folder, puts the two versions of the release in and builds it.
import PackageDescription

let package = Package(
    name: "replies",
    platforms: [.macOS("MACOS_VERSION")],
    dependencies: [
        .package(url: "https://github.com/ml-explore/mlx-swift", revision: "ENGINE_COMMIT"),
        .package(url: "https://github.com/ml-explore/mlx-swift-lm", revision: "LM_COMMIT"),
        .package(url: "https://github.com/huggingface/swift-transformers", exact: "1.4.0"),
    ],
    targets: [
        .executableTarget(
            name: "replies",
            dependencies: [
                .product(name: "MLX", package: "mlx-swift"),
                .product(name: "MLXLLM", package: "mlx-swift-lm"),
                .product(name: "MLXLMCommon", package: "mlx-swift-lm"),
                .product(name: "Tokenizers", package: "swift-transformers"),
            ],
            path: "Sources")
    ]
)
