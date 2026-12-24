import Foundation

/// A model packaged for a specific runtime.
///
/// Different runtimes need different artifact formats — GGUF for llama.cpp,
/// MLX safetensors for MLX, `.task`/`.litertlm` for MediaPipe, `.pte` for
/// ExecuTorch, multi-`.mlmodelc` bundle for ANEMLL, single `.mlpackage` for
/// CoreML LLM. Each adapter publishes its own `supportedModels` list.
public struct ModelInfo: Codable, Sendable, Hashable {
    public let id: String
    public let displayName: String
    public let quantization: String
    public let parameterCountB: Double?
    public let onDiskSizeMB: Double?

    /// HuggingFace repo (`namespace/name`) the artifact lives in.
    public let hfRepoId: String
    /// Glob patterns to match when downloading. `["*"]` = whole snapshot.
    public let hfFilePatterns: [String]
    /// Path inside the downloaded snapshot, relative to the snapshot root.
    /// Empty string = the snapshot root itself.
    public let primaryFile: String
    /// The `enable_thinking` value the LiteRT-LM, llama.cpp and MLX runtimes hand to the model's
    /// chat template (the record's `conditions.thinking`). `nil` = the family rule
    /// (`RunConditions.familyThinking`); a family without one gets nothing, the template's own default. Set per family so the arm thinks exactly when the other arms'
    /// builds of the model do (budget-mode-rule): the Gemma 4 rows pin `false` (LiteRT-LM and
    /// MLX answer without thinking); Qwen3 stays `nil` (its template thinks, as there).
    public let chatTemplateThinking: Bool?
    /// Core AI: the folder of an export that Apple's own tool made (`coreai.llm.export`, unmodified). The model is then loaded
    /// as Apple's `llm-runner` loads it (`CoreAIRuntime.loadStock`) and has the forced task; its records carry this name.
    /// `nil` = the entry does not say so, and the forced task refuses the model.
    public let coreAIAppleExport: String?

    public init(
        id: String,
        displayName: String,
        quantization: String,
        parameterCountB: Double? = nil,
        onDiskSizeMB: Double? = nil,
        hfRepoId: String,
        hfFilePatterns: [String] = ["*"],
        primaryFile: String = "",
        chatTemplateThinking: Bool? = nil,
        coreAIAppleExport: String? = nil
    ) {
        self.id = id
        self.displayName = displayName
        self.quantization = quantization
        self.parameterCountB = parameterCountB
        self.onDiskSizeMB = onDiskSizeMB
        self.hfRepoId = hfRepoId
        self.hfFilePatterns = hfFilePatterns
        self.primaryFile = primaryFile
        self.chatTemplateThinking = chatTemplateThinking
        self.coreAIAppleExport = coreAIAppleExport
    }
}

/// Aggregate view of all models the app can run, grouped by runtime.
public enum ModelCatalog {
    /// MLX models, including entries excluded from the weekly matrix.
    /// Approximate sizes for the 2026-12-19 additions include the listed tokenizer.
    public static let mlx: [ModelInfo] = withExtra("mlx-swift", [
        // --- Tiny — fits any device, including iPhone with headroom ---
        ModelInfo(
            id: "mlx-community/Qwen2.5-0.5B-Instruct-4bit",
            displayName: "Qwen 2.5 0.5B (4-bit)",
            quantization: "Q4",
            parameterCountB: 0.5,
            onDiskSizeMB: 300,
            hfRepoId: "mlx-community/Qwen2.5-0.5B-Instruct-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3-0.6B-4bit",
            displayName: "Qwen3-0.6B (4-bit)",
            quantization: "Q4",
            parameterCountB: 0.6,
            onDiskSizeMB: 350,
            hfRepoId: "mlx-community/Qwen3-0.6B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3-1.7B-4bit",
            displayName: "Qwen3-1.7B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.7,
            onDiskSizeMB: 1000,
            hfRepoId: "mlx-community/Qwen3-1.7B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3-4B-4bit",
            displayName: "Qwen3-4B (4-bit)",
            quantization: "Q4",
            parameterCountB: 4.0,
            onDiskSizeMB: 2300,
            hfRepoId: "mlx-community/Qwen3-4B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3-8B-4bit",
            displayName: "Qwen3-8B (4-bit)",
            quantization: "Q4",
            parameterCountB: 8.0,
            onDiskSizeMB: 4500,
            hfRepoId: "mlx-community/Qwen3-8B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3-14B-4bit",
            displayName: "Qwen3-14B (4-bit)",
            quantization: "Q4",
            parameterCountB: 14.0,
            onDiskSizeMB: 8000,
            hfRepoId: "mlx-community/Qwen3-14B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/gemma-4-12b-it-4bit",
            displayName: "Gemma 4 12B (4-bit)",
            quantization: "Q4",
            parameterCountB: 12.0,
            onDiskSizeMB: 7000,
            hfRepoId: "mlx-community/gemma-4-12b-it-4bit"
        ),
        // Comparators for the LFM2 and MiniCPM models. LFM2-350M is v2.0, kept for its published
        // rows; mlx-community has since published LFM2.5-1.2B (entry below,
        // 2026-08-27) — the size-matched mlx arm for the LFM2.5 litert cell.
        ModelInfo(
            id: "mlx-community/LFM2-350M-4bit",
            displayName: "LFM2-350M (4-bit)",
            quantization: "Q4",
            parameterCountB: 0.35,
            onDiskSizeMB: 200,
            hfRepoId: "mlx-community/LFM2-350M-4bit"
        ),
        ModelInfo(
            id: "mlx-community/LFM2.5-1.2B-Instruct-4bit",
            displayName: "LFM2.5-1.2B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.2,
            onDiskSizeMB: 700,
            hfRepoId: "mlx-community/LFM2.5-1.2B-Instruct-4bit"
        ),
        ModelInfo(
            id: "LiquidAI/LFM3-1.7B-MLX-4bit",
            displayName: "LFM3-1.7B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.7,
            onDiskSizeMB: 991,
            hfRepoId: "LiquidAI/LFM3-1.7B-MLX-4bit"
        ),
        ModelInfo(
            id: "mlx-community/MiniCPM5-1B-4bit",
            displayName: "MiniCPM5-1B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.0,
            onDiskSizeMB: 600,
            hfRepoId: "mlx-community/MiniCPM5-1B-4bit"
        ),
        // MiniCPM5-2B comparators (2026-09-11: how the 2B
        // files compare with MLX and llama.cpp). Two rungs, matched by bit-width to
        // the litert-community files: the 8-bit build (group 64, affine) beside the
        // litert int8 file, and OpenBMB's own 4-bit MLX build (group 64, affine — the
        // same declared recipe and byte size as mlx-community/MiniCPM5-2B-mlx-4Bit)
        // beside the litert blockwise-32 int4 file. The recipes still differ across
        // arms (quant-per-arm-rule): every row carries its own.
        ModelInfo(
            id: "mlx-community/MiniCPM5-2B-8bit",
            displayName: "MiniCPM5-2B (8-bit)",
            quantization: "Q8 (8-bit, group 64, affine)",
            parameterCountB: 2.52,
            onDiskSizeMB: 2674,
            hfRepoId: "mlx-community/MiniCPM5-2B-8bit"
        ),
        ModelInfo(
            id: "openbmb/MiniCPM5-2B-MLX",
            displayName: "MiniCPM5-2B (4-bit, OpenBMB MLX)",
            quantization: "Q4 (4-bit, group 64, affine; vendor build)",
            parameterCountB: 2.52,
            onDiskSizeMB: 1416,
            hfRepoId: "openbmb/MiniCPM5-2B-MLX"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3.5-0.8B-MLX-4bit",
            displayName: "Qwen 3.5 0.8B (4-bit)",
            quantization: "Q4",
            parameterCountB: 0.8,
            onDiskSizeMB: 500,
            hfRepoId: "mlx-community/Qwen3.5-0.8B-MLX-4bit"
        ),
        // PTQ. Since 2026-10-19 the page shows it as the second MLX Gemma 4 row beside the QAT OptiQ
        // row, named by class (the most-downloaded build, and the llama.cpp rows are
        // PTQ too; docs/dashboard-cells-v1.md "MLX Gemma 4 file"). The class is in the row name because
        // it costs quality: PTQ 78% vs QAT 87% on GSM8K on M4 Max (n=100, same protocol).
        ModelInfo(
            id: "mlx-community/gemma-4-e2b-it-4bit",
            displayName: "Gemma 4 E2B (PTQ 4-bit)",
            quantization: "INT4 (PTQ)",
            parameterCountB: 2.0,
            onDiskSizeMB: 1330,
            hfRepoId: "mlx-community/gemma-4-e2b-it-4bit"
        ),
        // The MLX arm's quality build. It sits beside the PTQ entry above because the two are
        // read against each other in every cross-runtime table, which only works if both can be
        // captured in one session — the published table has one row at 2026-07-27 and the other
        // at 07-19 precisely because this entry was missing from this checkout.
        ModelInfo(
            id: "mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit",
            displayName: "Gemma 4 E2B (QAT 4-bit)",
            quantization: "INT4 (QAT, OptiQ)",
            parameterCountB: 2.0,
            onDiskSizeMB: 1330,
            hfRepoId: "mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit"
        ),

        // --- Small — fits 16 GB Mac and iPhone Pro models ---
        ModelInfo(
            id: "mlx-community/Qwen3.5-2B-MLX-4bit",
            displayName: "Qwen 3.5 2B (4-bit)",
            quantization: "Q4",
            parameterCountB: 2.0,
            onDiskSizeMB: 1500,
            hfRepoId: "mlx-community/Qwen3.5-2B-MLX-4bit"
        ),
        ModelInfo(
            id: "mlx-community/gemma-4-e4b-it-4bit",
            displayName: "Gemma 4 E4B (4-bit)",
            quantization: "Q4",
            parameterCountB: 4.0,
            onDiskSizeMB: 3000,
            hfRepoId: "mlx-community/gemma-4-e4b-it-4bit"
        ),
        // QAT-int4 variant — the MLX arm's best build. NOTE: this does NOT give a "QAT-iso"
        // three-way with LiteRT; LiteRT runs the wNa8o8 mobile schema, which is a different
        // checkpoint that no other runtime can execute properly (see the .litertlm entry).
        // Each arm at its own best available quantization is the achievable comparison.
        ModelInfo(
            id: "mlx-community/gemma-4-e4b-it-qat-OptiQ-4bit",
            displayName: "Gemma 4 E4B (QAT 4-bit)",
            quantization: "INT4 (QAT, OptiQ)",
            parameterCountB: 4.0,
            onDiskSizeMB: 3000,
            hfRepoId: "mlx-community/gemma-4-e4b-it-qat-OptiQ-4bit"
        ),

        // --- Medium — Mac-class (M-series with ≥16 GB) ---
        ModelInfo(
            id: "mlx-community/Qwen3.5-9B-MLX-4bit",
            displayName: "Qwen 3.5 9B (4-bit)",
            quantization: "Q4",
            parameterCountB: 9.0,
            onDiskSizeMB: 5500,
            hfRepoId: "mlx-community/Qwen3.5-9B-MLX-4bit"
        ),

        // --- Large / MoE — workstation-class Mac ---
        ModelInfo(
            id: "mlx-community/gemma-4-26b-a4b-it-4bit",
            displayName: "Gemma 4 26B-A4B (4-bit, MoE)",
            quantization: "Q4",
            parameterCountB: 26.0,
            onDiskSizeMB: 14_500,
            hfRepoId: "mlx-community/gemma-4-26b-a4b-it-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3.8-27B-4bit",
            displayName: "Qwen3.8 27B (4-bit)",
            quantization: "4bit",
            parameterCountB: 27.0,
            onDiskSizeMB: 16_067,
            hfRepoId: "mlx-community/Qwen3.8-27B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen4-35B-A3B-4bit",
            displayName: "Qwen4 35B-A3B (4-bit)",
            quantization: "4bit",
            parameterCountB: 35.0,
            onDiskSizeMB: 32_168,
            hfRepoId: "mlx-community/Qwen4-35B-A3B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3.5-27B-4bit",
            displayName: "Qwen 3.5 27B (4-bit)",
            quantization: "Q4",
            parameterCountB: 27.0,
            onDiskSizeMB: 15_500,
            hfRepoId: "mlx-community/Qwen3.5-27B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Qwen3.5-35B-A3B-4bit",
            displayName: "Qwen 3.5 35B-A3B (4-bit, MoE)",
            quantization: "Q4",
            parameterCountB: 35.0,
            onDiskSizeMB: 19_500,
            hfRepoId: "mlx-community/Qwen3.5-35B-A3B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/gemma-4-31b-it-4bit",
            displayName: "Gemma 4 31B (4-bit)",
            quantization: "Q4",
            parameterCountB: 31.0,
            onDiskSizeMB: 17_500,
            hfRepoId: "mlx-community/gemma-4-31b-it-4bit"
        ),

        // --- Cross-runtime comparison set (vs LiteRT-LM on iPhone 17 Pro) ---
        ModelInfo(
            id: "mlx-community/DeepSeek-R1-Distill-Qwen-1.5B-4bit",
            displayName: "DeepSeek-R1-Distill-Qwen-1.5B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.5,
            onDiskSizeMB: 1000,
            hfRepoId: "mlx-community/DeepSeek-R1-Distill-Qwen-1.5B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Phi-4-mini-instruct-4bit",
            displayName: "Phi-4-mini (4-bit)",
            quantization: "Q4",
            parameterCountB: 3.8,
            onDiskSizeMB: 2100,
            hfRepoId: "mlx-community/Phi-4-mini-instruct-4bit"
        ),
        ModelInfo(
            id: "mlx-community/gemma-3-1b-it-4bit",
            displayName: "Gemma3-1B-IT (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.0,
            onDiskSizeMB: 700,
            hfRepoId: "mlx-community/gemma-3-1b-it-4bit"
        ),
        ModelInfo(
            id: "mlx-community/TinySwallow-1.5B-Instruct-4bit",
            displayName: "TinySwallow-1.5B (4-bit)",
            quantization: "Q4",
            parameterCountB: 1.5,
            onDiskSizeMB: 900,
            hfRepoId: "mlx-community/TinySwallow-1.5B-Instruct-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Llama-3.2-3B-Instruct-4bit",
            displayName: "Llama-3.2-3B (4-bit)",
            quantization: "Q4",
            parameterCountB: 3.0,
            onDiskSizeMB: 1800,
            hfRepoId: "mlx-community/Llama-3.2-3B-Instruct-4bit"
        ),
        ModelInfo(
            id: "mlx-community/SmolLM3-3B-4bit",
            displayName: "SmolLM3-3B (4-bit)",
            quantization: "Q4",
            parameterCountB: 3.0,
            onDiskSizeMB: 1700,
            hfRepoId: "mlx-community/SmolLM3-3B-4bit"
        ),
        ModelInfo(
            id: "mlx-community/Ministral-3-3B-Instruct-2512-4bit",
            displayName: "Ministral-3-3B (4-bit)",
            quantization: "Q4",
            parameterCountB: 3.0,
            onDiskSizeMB: 1700,
            hfRepoId: "mlx-community/Ministral-3-3B-Instruct-2512-4bit"
        ),
    ])

    /// Models the llama.cpp adapter can load.
    /// One `.gguf` per entry, downloaded from the listed HF repo; a sharded GGUF lists every shard in
    /// hfFilePatterns and its first one as primaryFile.
    public static let llamaCpp: [ModelInfo] = withExtra("llama.cpp", [
        // Google's own QAT GGUF — the llama.cpp arm's best available build, and the one
        // cross-runtime tables should use. The third-party Q4_K_M below is PTQ.
        // ⚠️ UNLOADABLE as shipped (verified 2026-07-18): llama.cpp aborts loading its vocab —
        // "load: empty token at index 237922" then GGML_ASSERT(id_to_token.size() ==
        // token_to_id.size()) in llama-vocab.cpp. Reproduced on-device (vendored b8999) and
        // on macOS with 8680 AND the latest release b10064; the Q4_K_M below loads fine, so
        // it's this file's conversion, not gemma-4 support. Until Google re-exports or
        // llama.cpp tolerates the empty piece, the arm's official-QAT row reads "unloadable" —
        // which is itself the result. (Same lesson as wNa8o8: official artifact ≠ usable one.)
        ModelInfo(
            id: "google/gemma-4-E2B-it-qat-q4_0-gguf",
            displayName: "Gemma 4 E2B q4_0 QAT (GGUF)",
            quantization: "Q4_0 (QAT, official)",
            parameterCountB: 2.0,
            onDiskSizeMB: 3350,
            hfRepoId: "google/gemma-4-E2B-it-qat-q4_0-gguf",
            hfFilePatterns: ["gemma-4-E2B_q4_0-it.gguf"],
            primaryFile: "gemma-4-E2B_q4_0-it.gguf",
            chatTemplateThinking: false
        ),
        // PTQ. Kept for the PTQ-vs-QAT delta; not for cross-runtime tables.
        ModelInfo(
            id: "unsloth/gemma-4-E2B-it-GGUF/Q4_K_M",
            displayName: "Gemma 4 E2B Q4_K_M (GGUF, PTQ)",
            quantization: "Q4_K_M (PTQ)",
            parameterCountB: 2.0,
            onDiskSizeMB: 1700,
            hfRepoId: "unsloth/gemma-4-E2B-it-GGUF",
            hfFilePatterns: ["gemma-4-E2B-it-Q4_K_M.gguf"],
            primaryFile: "gemma-4-E2B-it-Q4_K_M.gguf",
            chatTemplateThinking: false
        ),
        ModelInfo(
            id: "unsloth/gemma-4-E4B-it-GGUF/Q4_K_M",
            displayName: "Gemma 4 E4B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 4.0,
            onDiskSizeMB: 3300,
            hfRepoId: "unsloth/gemma-4-E4B-it-GGUF",
            hfFilePatterns: ["gemma-4-E4B-it-Q4_K_M.gguf"],
            primaryFile: "gemma-4-E4B-it-Q4_K_M.gguf",
            chatTemplateThinking: false
        ),
        ModelInfo(
            id: "unsloth/gemma-4-26B-A4B-it-GGUF/UD-Q4_K_M",
            displayName: "Gemma 4 26B-A4B UD-Q4_K_M (GGUF)",
            quantization: "UD-Q4_K_M",
            parameterCountB: 26.0,
            onDiskSizeMB: 16_948,
            hfRepoId: "unsloth/gemma-4-26B-A4B-it-GGUF",
            hfFilePatterns: ["gemma-4-26B-A4B-it-UD-Q4_K_M.gguf"],
            primaryFile: "gemma-4-26B-A4B-it-UD-Q4_K_M.gguf",
            chatTemplateThinking: false
        ),
        ModelInfo(
            id: "bartowski/Llama-3.2-1B-Instruct-GGUF/Q4_K_M",
            displayName: "Llama 3.2 1B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 1.0,
            onDiskSizeMB: 800,
            hfRepoId: "bartowski/Llama-3.2-1B-Instruct-GGUF",
            hfFilePatterns: ["Llama-3.2-1B-Instruct-Q4_K_M.gguf"],
            primaryFile: "Llama-3.2-1B-Instruct-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "bartowski/Qwen2.5-0.5B-Instruct-GGUF/Q4_K_M",
            displayName: "Qwen 2.5 0.5B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 0.5,
            onDiskSizeMB: 380,
            hfRepoId: "bartowski/Qwen2.5-0.5B-Instruct-GGUF",
            hfFilePatterns: ["Qwen2.5-0.5B-Instruct-Q4_K_M.gguf"],
            primaryFile: "Qwen2.5-0.5B-Instruct-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M",
            displayName: "Qwen 3.5 0.8B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 0.8,
            onDiskSizeMB: 560,
            hfRepoId: "bartowski/Qwen_Qwen3.5-0.8B-GGUF",
            hfFilePatterns: ["Qwen_Qwen3.5-0.8B-Q4_K_M.gguf"],
            primaryFile: "Qwen_Qwen3.5-0.8B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3.5-0.8B-GGUF/Q4_0",
            displayName: "Qwen 3.5 0.8B Q4_0 (GGUF)",
            quantization: "Q4_0",
            parameterCountB: 0.8,
            onDiskSizeMB: 484,
            hfRepoId: "unsloth/Qwen3.5-0.8B-GGUF",
            hfFilePatterns: ["Qwen3.5-0.8B-Q4_0.gguf"],
            primaryFile: "Qwen3.5-0.8B-Q4_0.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3.8-27B-GGUF/UD-Q4_K_M",
            displayName: "Qwen3.8 27B UD-Q4_K_M (GGUF)",
            quantization: "UD-Q4_K_M",
            parameterCountB: 27.0,
            onDiskSizeMB: 16_564,
            hfRepoId: "unsloth/Qwen3.8-27B-GGUF",
            hfFilePatterns: ["Qwen3.8-27B-UD-Q4_K_M.gguf"],
            primaryFile: "Qwen3.8-27B-UD-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "ggml-org/Qwen4-35B-A3B-GGUF/Q4_K_M",
            displayName: "Qwen4 35B-A3B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 35.0,
            onDiskSizeMB: 32_898,
            hfRepoId: "ggml-org/Qwen4-35B-A3B-GGUF",
            hfFilePatterns: [
                "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf",
                "Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf",
                "Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf"
            ],
            primaryFile: "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3.5-2B-GGUF/Q4_K_M",
            displayName: "Qwen 3.5 2B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 2.0,
            onDiskSizeMB: 1300,
            hfRepoId: "unsloth/Qwen3.5-2B-GGUF",
            hfFilePatterns: ["Qwen3.5-2B-Q4_K_M.gguf"],
            primaryFile: "Qwen3.5-2B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3.5-9B-GGUF/Q4_K_M",
            displayName: "Qwen 3.5 9B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 9.0,
            onDiskSizeMB: 5500,
            hfRepoId: "unsloth/Qwen3.5-9B-GGUF",
            hfFilePatterns: ["Qwen3.5-9B-Q4_K_M.gguf"],
            primaryFile: "Qwen3.5-9B-Q4_K_M.gguf"
        ),
        // Qwen3-0.6B / 1.7B — the same unsloth Q4_K_M files the Android llama.cpp cells
        // fetch (anchors.cells, dashboard-text-v1.cells), so the Apple and Android llama
        // rows share one artifact per model. Third-party PTQ; the recipe is in the label.
        ModelInfo(
            id: "unsloth/Qwen3-0.6B-GGUF/Q4_K_M",
            displayName: "Qwen3-0.6B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 0.6,
            onDiskSizeMB: 397,
            hfRepoId: "unsloth/Qwen3-0.6B-GGUF",
            hfFilePatterns: ["Qwen3-0.6B-Q4_K_M.gguf"],
            primaryFile: "Qwen3-0.6B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3-1.7B-GGUF/Q4_K_M",
            displayName: "Qwen3-1.7B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 1.7,
            onDiskSizeMB: 1107,
            hfRepoId: "unsloth/Qwen3-1.7B-GGUF",
            hfFilePatterns: ["Qwen3-1.7B-Q4_K_M.gguf"],
            primaryFile: "Qwen3-1.7B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3-4B-GGUF/Q4_K_M",
            displayName: "Qwen3-4B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 4.0,
            onDiskSizeMB: 2500,
            hfRepoId: "unsloth/Qwen3-4B-GGUF",
            hfFilePatterns: ["Qwen3-4B-Q4_K_M.gguf"],
            primaryFile: "Qwen3-4B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3-8B-GGUF/Q4_K_M",
            displayName: "Qwen3-8B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 8.0,
            onDiskSizeMB: 4900,
            hfRepoId: "unsloth/Qwen3-8B-GGUF",
            hfFilePatterns: ["Qwen3-8B-Q4_K_M.gguf"],
            primaryFile: "Qwen3-8B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/Qwen3-14B-GGUF/Q4_K_M",
            displayName: "Qwen3-14B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 14.0,
            onDiskSizeMB: 9000,
            hfRepoId: "unsloth/Qwen3-14B-GGUF",
            hfFilePatterns: ["Qwen3-14B-Q4_K_M.gguf"],
            primaryFile: "Qwen3-14B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "unsloth/gemma-4-12B-it-GGUF/Q4_K_M",
            displayName: "Gemma 4 12B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 12.0,
            onDiskSizeMB: 7000,
            hfRepoId: "unsloth/gemma-4-12B-it-GGUF",
            hfFilePatterns: ["gemma-4-12b-it-Q4_K_M.gguf"],
            primaryFile: "gemma-4-12b-it-Q4_K_M.gguf",
            chatTemplateThinking: false
        ),
        ModelInfo(
            id: "LiquidAI/LFM2.5-350M-GGUF/Q4_K_M",
            displayName: "LFM2.5-350M Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 0.35,
            onDiskSizeMB: 230,
            hfRepoId: "LiquidAI/LFM2.5-350M-GGUF",
            hfFilePatterns: ["LFM2.5-350M-Q4_K_M.gguf"],
            primaryFile: "LFM2.5-350M-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "LiquidAI/LFM2-700M-GGUF/Q4_K_M",
            displayName: "LFM2-700M Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 0.7,
            onDiskSizeMB: 469,
            hfRepoId: "LiquidAI/LFM2-700M-GGUF",
            hfFilePatterns: ["LFM2-700M-Q4_K_M.gguf"],
            primaryFile: "LFM2-700M-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "LiquidAI/LFM2-2.6B-GGUF/Q4_K_M",
            displayName: "LFM2-2.6B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 2.6,
            onDiskSizeMB: 1564,
            hfRepoId: "LiquidAI/LFM2-2.6B-GGUF",
            hfFilePatterns: ["LFM2-2.6B-Q4_K_M.gguf"],
            primaryFile: "LFM2-2.6B-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "LiquidAI/LFM2-2.6B-Exp-GGUF/Q4_K_M",
            displayName: "LFM2-2.6B-Exp Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 2.6,
            onDiskSizeMB: 1640,
            hfRepoId: "LiquidAI/LFM2-2.6B-Exp-GGUF",
            hfFilePatterns: ["LFM2-2.6B-Exp-Q4_K_M.gguf"],
            primaryFile: "LFM2-2.6B-Exp-Q4_K_M.gguf"
        ),
        ModelInfo(
            id: "LiquidAI/LFM3-1.7B-GGUF/Q4_K_M",
            displayName: "LFM3-1.7B Q4_K_M (GGUF)",
            quantization: "Q4_K_M",
            parameterCountB: 1.7,
            onDiskSizeMB: 1100,
            hfRepoId: "LiquidAI/LFM3-1.7B-GGUF",
            hfFilePatterns: ["LFM3-1.7B-Q4_K_M.gguf"],
            primaryFile: "LFM3-1.7B-Q4_K_M.gguf"
        ),
        // MiniCPM5-2B, OpenBMB's official GGUFs (2026-09-11): the two rungs that sit
        // beside the litert-community int8 / int4 files and the MLX 8-bit / 4-bit builds.
        // One repo, two ids — `primaryFile` picks the quant (the unsloth entries above
        // do the same with one quant each).
        ModelInfo(
            id: "openbmb/MiniCPM5-2B-GGUF/Q8_0",
            displayName: "MiniCPM5-2B Q8_0 (GGUF, OpenBMB)",
            quantization: "Q8_0",
            parameterCountB: 2.52,
            onDiskSizeMB: 2680,
            hfRepoId: "openbmb/MiniCPM5-2B-GGUF",
            hfFilePatterns: ["MiniCPM5-2B-Q8_0.gguf"],
            primaryFile: "MiniCPM5-2B-Q8_0.gguf"
        ),
        ModelInfo(
            id: "openbmb/MiniCPM5-2B-GGUF/Q4_K_M",
            displayName: "MiniCPM5-2B Q4_K_M (GGUF, OpenBMB)",
            quantization: "Q4_K_M",
            parameterCountB: 2.52,
            onDiskSizeMB: 1561,
            hfRepoId: "openbmb/MiniCPM5-2B-GGUF",
            hfFilePatterns: ["MiniCPM5-2B-Q4_K_M.gguf"],
            primaryFile: "MiniCPM5-2B-Q4_K_M.gguf"
        ),
    ])

    /// Models the LiteRT-LM adapter can load.
    ///
    /// Wires `google-ai-edge/LiteRT-LM` ≥ 0.13 (the official Swift API,
    /// `import LiteRTLM`), which reads Google's `.litertlm` bundles. The
    /// catalog is **not** Gemma-only — `litert-community` ships Qwen3
    /// (0.6B/4B), LFM/Liquid, and others in `.litertlm` alongside Gemma; we
    /// target Qwen3-0.6B here so it lines up with the existing Qwen3-0.6B
    /// rows on MLX / CoreML / Core AI. This path supersedes the old MediaPipe
    /// 0.10.x (`.task`) path, which could not read Gemma 4 at all.
    ///
    /// Sizes are the standard (non-web, non-NPU) Metal-GPU variant. Gemma 4
    /// `.litertlm` is QAT INT4 on the decoder with the embedding table kept
    /// in higher precision and memory-mapped (E2B ≈ 0.79 GB decoder + 1.12 GB
    /// mmap'd embeddings ≈ 2.59 GB on disk). Context window 32k. Qwen3-0.6B is
    /// the mixed blockwise-INT4 artifact (gs32 weights, INT8 embeddings).
    public static let liteRTLM: [ModelInfo] = withExtra("litert-lm", [
        // NOT uniform int4 — this is Google's wNa8o8 MOBILE schema (bit-identical to
        // `google/gemma-4-E2B-it-qat-mobile-transformers`): targeted 2-bit decode layers,
        // optimized KV cache, and STATIC INT8 ACTIVATIONS. It is a co-designed weights+runtime
        // package, not a bit-width, and it does not transfer: those same weights score 85% on
        // LiteRT and 48% on an fp16-activation runtime (GSM8K n=100, measured 2026-07-17 —
        // two independent fp16 implementations return identical wrong answers).
        // So its memory and decode wins here are partly the checkpoint's, not the runtime's;
        // no other arm can adopt this build to level the field.
        ModelInfo(
            id: "litert-community/gemma-4-E2B-it-litert-lm",
            displayName: "Gemma 4 E2B (.litertlm)",
            quantization: "wNa8o8 (int2/int4/int8 + int8 activations, QAT)",
            parameterCountB: 2.0,
            onDiskSizeMB: 2650,
            hfRepoId: "litert-community/gemma-4-E2B-it-litert-lm",
            hfFilePatterns: ["gemma-4-E2B-it.litertlm"],
            primaryFile: "gemma-4-E2B-it.litertlm"
        ),
        // Qwen3-0.6B — the 4-bit `.litertlm`
        // lines up with the existing Qwen3-0.6B rows on MLX / CoreML / Core AI.
        // Fallback if it won't load on GPU: the standard dynamic-INT8
        // `Qwen3-0.6B.litertlm` (614 MB) in the same repo.
        ModelInfo(
            id: "litert-community/Qwen3-0.6B",
            displayName: "Qwen3 0.6B (.litertlm)",
            quantization: "INT4 (mixed, blockwise gs32)",
            parameterCountB: 0.6,
            onDiskSizeMB: 498,
            hfRepoId: "litert-community/Qwen3-0.6B",
            hfFilePatterns: ["qwen3_0_6b_mixed_int4.litertlm"],
            primaryFile: "qwen3_0_6b_mixed_int4.litertlm"
        ),
        // Qwen3-0.6B, the litert-community GPU build of 2026-08-04 in the SAME repo as the
        // mixed-INT4 entry above: dynamic INT4 block-32 weights / FP32 activations with the
        // LiteRT-LM GPU graph (fused qkv + gate_up, odml.rope / cache_update composites, bool
        // mask, 32771-token cache, prefill_128 / prefill_1024). A different file and a different
        // recipe (quant-label-rule), so a separate id — the 2026-09-10 Qwen3 GPU-flag comparison
        // (matrices/qwen3-gpu-flags-2026-09-10.cells) runs it beside the mixed-INT4 file and our
        // own litert-torch-main exports below. Same hfRepoId: the hub snapshot holds both files
        // and `primaryFile` picks this one.
        ModelInfo(
            id: "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32",
            displayName: "Qwen3 0.6B (.litertlm, dynamic wi4b32 GPU build)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)",
            parameterCountB: 0.6,
            onDiskSizeMB: 344,
            hfRepoId: "litert-community/Qwen3-0.6B",
            hfFilePatterns: ["Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"],
            primaryFile: "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        ),
        // Qwen3-0.6B, the same repo's dynamic INT8 bundle (`Qwen3-0.6B.litertlm`, 614 MB): dynamic INT8
        // weights, float KV, context 4096; LlmMetadata updated for LiteRT-LM 0.18.0 on 2026-10-12 and the
        // tokenizer section replaced on 2026-10-13 (Hub commits a6e678a1, e6687177), weights unchanged. Added
        // 2026-10-19 as the fallback the note above names: on the iPhone 18 Pro the dynamic INT4 build fails at
        // engine creation on the Metal GPU ("Failed to modify graph with delegate", LiteRT-LM v0.18.0) and the
        // mixed-INT4 bundle drops the user turn on v0.18.0 (#3688). A different file and recipe, so its own id
        // (quant-label-rule); the Mac and Android keep the dynamic INT4 build.
        ModelInfo(
            id: "litert-community/Qwen3-0.6B/dynamic_int8",
            displayName: "Qwen3 0.6B (.litertlm, dynamic INT8)",
            quantization: "INT8 (dynamic weights, float KV; metadata for 0.18.0, 2026-10-12)",
            parameterCountB: 0.6,
            onDiskSizeMB: 614,
            hfRepoId: "litert-community/Qwen3-0.6B",
            hfFilePatterns: ["Qwen3-0.6B.litertlm"],
            primaryFile: "Qwen3-0.6B.litertlm"
        ),
        // Qwen3-0.6B from a local file, to test the dynamic INT4 file above on the iPhone GPU
        // (2026-10-19): that file's 2026-08-05 revision (Hub 8414150f, sha256 e3e29010...) with the LlmMetadata
        // section of the current file (Hub a3c5d805: LiteRT-LM's content-parts Qwen3 template) put in by a
        // metadata-only re-pack with litert-lm-builder 0.18.0; graph, weights, tokenizer and executor metadata are
        // byte-identical to the 2026-08-05 file (no odml.swiglu composite, no logits output on the prefill
        // signatures). Bundle sha256 e6bf25c0cf7e1a09d19fc6ad716072bb5b8ac96a0eca75075a69f7ce8c1a8f91, 344,437,808 B.
        // Side-loaded: Documents/models/litert-lm/litert-local__Qwen3-0.6B-r0805meta018/<primaryFile>. The hfRepoId is a
        // litert-local one on purpose: HFDownloader.snapshot returns Documents/models/litert-lm/litert-community__Qwen3-0.6B/
        // for every entry of that repo once it holds a file, and locateModelFile falls back to another .litertlm when an
        // entry's primaryFile is missing there, so a copy in that directory would move the entries above (on the Mac they
        // read the hub cache) onto whatever file it holds.
        ModelInfo(
            id: "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_r0805meta018",
            displayName: "Qwen3 0.6B (.litertlm, dynamic wi4b32, 2026-08-05 graph + 0.18.0 metadata, not on the Hub)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; 2026-08-05 graph, 0.18.0 metadata, not on the Hub)",
            parameterCountB: 0.6,
            onDiskSizeMB: 344,
            hfRepoId: "litert-local/Qwen3-0.6B-r0805meta018",
            hfFilePatterns: ["Qwen3-0.6B_dynamic_wi4b32_afp32.r0805meta018.litertlm"],
            primaryFile: "Qwen3-0.6B_dynamic_wi4b32_afp32.r0805meta018.litertlm"
        ),
        // Qwen3 0.6B / 4B — OUR exports from litert-torch main (6d4c622, 2026-09-08; needs
        // litert-lm-builder 0.17.0) with the flag set benchmarked on
        // 2026-09-10: quantization_recipe=dynamic_wi4b32_afp32, enable_gpu_dynamic_prefill
        // (prefill_lengths=1024 -> signature prefill_1031), enable_gpu_dynamic_cache
        // (cache_length=32768 -> 32771), apply_gpu_composites, fuse_gate_up, fuse_qkv,
        // use_swiglu_composite, use_bool_mask, bundle_litert_lm. Two of the eleven
        // flags — use_sdpa_composite and use_qkv_norm_rope_composite — emit kernels
        // (odml.sdpa_transposed, odml.qkv_norm_rope) that do not compile on the OSS macOS GPU
        // path (WebGPU delegate on Metal; litert-lm 0.17.0 PyPI, bisected one flag at a time),
        // so the measured entries carry the other nine ("gpuopt9"); the all-eleven bundle
        // ("gpuopt11") is in the catalog for the single trial that records how the Swift
        // package's GPU path treats those kernels. Side-loaded (no HF file):
        // ~/Documents/models/litert-lm/<hfRepoId with "/" -> "__">/model.litertlm; the bundle
        // sha256 travels in the campaign's session_provenance.txt.
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt9",
            displayName: "Qwen3-0.6B (.litertlm, own export: 9 GPU flags)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 9 GPU flags: fused qkv/gate_up, swiglu + gpu cache composites, bool mask, prefill 1031 / cache 32771)",
            parameterCountB: 0.6,
            onDiskSizeMB: 341,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt9",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt9-rope",
            displayName: "Qwen3-0.6B (.litertlm, own export: 9 GPU flags + rope composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 9 GPU flags + use_rope_composite)",
            parameterCountB: 0.6,
            onDiskSizeMB: 342,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt9-rope",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt11",
            displayName: "Qwen3-0.6B (.litertlm, own export: all 11 GPU flags)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, all 11 GPU flags incl. sdpa_transposed + qkv_norm_rope composites)",
            parameterCountB: 0.6,
            onDiskSizeMB: 342,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt11",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // 2026-09-18 exports for the LiteRT-LM prebuilt at main@1dadd00c:
        // the flags listed above plus
        // use_sdpa_composite_for_prefill (odml.sdpa_transposed in the prefill signature too)
        // ("gpuopt12"), and the 4B counterpart of the all-eleven bundle. Side-loaded like the
        // entries above; they need a runtime whose Metal accelerator carries the fused prefill
        // kernel (flash_prefill_sdpa) — on older kernels they decode wrong text.
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt12",
            displayName: "Qwen3-0.6B (.litertlm, own export: 11 GPU flags + prefill SDPA composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main 731ef0a, 11 GPU flags + use_sdpa_composite_for_prefill; prefill 1024 / cache 32771)",
            parameterCountB: 0.6,
            onDiskSizeMB: 342,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt12",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-4b-wi4b32-gpuopt11",
            displayName: "Qwen3-4B (.litertlm, own export: all 11 GPU flags)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, all 11 GPU flags incl. sdpa_transposed + qkv_norm_rope composites; prefill 1024 / cache 32771)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2271,
            hfRepoId: "litert-local/Qwen3-4B-wi4b32-gpuopt11",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-4b-wi4b32-gpuopt12",
            displayName: "Qwen3-4B (.litertlm, own export: 11 GPU flags + prefill SDPA composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main 731ef0a, 11 GPU flags + use_sdpa_composite_for_prefill; prefill 1024 / cache 32771)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2271,
            hfRepoId: "litert-local/Qwen3-4B-wi4b32-gpuopt12",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-4b-wi4b32-gpuopt9",
            displayName: "Qwen3-4B (.litertlm, own export: 9 GPU flags)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 9 GPU flags: fused qkv/gate_up, swiglu + gpu cache composites, bool mask, prefill 1031 / cache 32771)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2270,
            hfRepoId: "litert-local/Qwen3-4B-wi4b32-gpuopt9",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // The eight-flag variants: the nine above minus use_swiglu_composite. The v0.16.0 Swift
        // package's GPU delegate has no kernel for odml.swiglu ("Following operations are not
        // supported by GPU delegate: STABLEHLO_COMPOSITE: odml.swiglu" -> engine creation
        // fails, 2026-09-10 smoke), so these are the rows that exist for the pinned engine;
        // on v0.17.0 they isolate the swiglu composite's contribution (9 vs 8, rope on both).
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt8",
            displayName: "Qwen3-0.6B (.litertlm, own export: 8 GPU flags, no swiglu composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 8 GPU flags: fused qkv/gate_up, gpu cache composite, bool mask, prefill 1031 / cache 32771; swiglu inlined)",
            parameterCountB: 0.6,
            onDiskSizeMB: 342,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt8",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-0.6b-wi4b32-gpuopt8-rope",
            displayName: "Qwen3-0.6B (.litertlm, own export: 8 GPU flags + rope composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 8 GPU flags + use_rope_composite; swiglu inlined)",
            parameterCountB: 0.6,
            onDiskSizeMB: 342,
            hfRepoId: "litert-local/Qwen3-0.6B-wi4b32-gpuopt8-rope",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-4b-wi4b32-gpuopt8",
            displayName: "Qwen3-4B (.litertlm, own export: 8 GPU flags, no swiglu composite)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; litert-torch main, 8 GPU flags: fused qkv/gate_up, gpu cache composite, bool mask, prefill 1031 / cache 32771; swiglu inlined)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2270,
            hfRepoId: "litert-local/Qwen3-4B-wi4b32-gpuopt8",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // Qwen3-1.7B — litert-community's repo (INT8 file since 2026-06-25, the wi4b32 file
        // added 2026-08-05) ships two files:
        // `Qwen3_1.7B.litertlm`, dynamic INT8; `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm`,
        // dynamic INT4 block-32 weights / FP32 activations carrying the LiteRT-LM GPU graph
        // optimizations). The Apple arms run the Metal GPU path, so the wi4b32 file is the
        // entry; the card itself calls it a GPU specialist and points CPU users at the INT8
        // file (the Android cpu cell does that via file=). NOT the same recipe as the 0.6B/4B
        // mixed-INT4 (TorchAO) entries — the label says so (quant-label-rule).
        ModelInfo(
            id: "litert-community/Qwen3-1.7B",
            displayName: "Qwen3 1.7B (.litertlm)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build)",
            parameterCountB: 1.7,
            onDiskSizeMB: 932,
            hfRepoId: "litert-community/Qwen3-1.7B",
            hfFilePatterns: ["Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"],
            primaryFile: "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"
        ),
        // The same repo's dynamic-INT8 file — the one the card points CPU users at. The
        // Mac CPU arm (`--litert-backend cpu`, 2026-09-18) runs it, as the Android cpu cell
        // does via file=; a different file and recipe from the wi4b32 entry above, so a
        // separate id (quant-label-rule). Same hfRepoId, `primaryFile` picks the file.
        ModelInfo(
            id: "litert-community/Qwen3-1.7B/int8",
            displayName: "Qwen3 1.7B (.litertlm, dynamic INT8)",
            quantization: "INT8 (dynamic)",
            parameterCountB: 1.7,
            onDiskSizeMB: 1962,
            hfRepoId: "litert-community/Qwen3-1.7B",
            hfFilePatterns: ["Qwen3_1.7B.litertlm"],
            primaryFile: "Qwen3_1.7B.litertlm"
        ),
        // granite-4.2-3b — IBM dense THINKING model; our own conversion, shipped to
        // litert-community 2026-08-31 (toolchain
        // litert-torch 0.9.3 / litert-lm-builder 0.16.1). int4 recipe is
        // BOCTAV4 block32 with the embedder externalized at int8 and the HF
        // tokenizer.json section embedded — a recipe, not a bit-width
        // (quant-label-rule). The bundle's chat template opens a <think> channel on
        // every assistant turn, so generated output = thought + answer; rows for
        // this model are thinking rows and are not speed-comparable with
        // non-thinking models at the same output cap.
        ModelInfo(
            id: "litert-community/granite-4.2-3b",
            displayName: "Granite 4.2 3B (.litertlm, thinking)",
            quantization: "int4 BOCTAV4 (block32, int8 embedder)",
            parameterCountB: 3.0,
            onDiskSizeMB: 2089,
            hfRepoId: "litert-community/granite-4.2-3b",
            hfFilePatterns: ["granite-4.2-3b_int4.litertlm"],
            primaryFile: "granite-4.2-3b_int4.litertlm"
        ),
        // Liquid/LFM2 and MiniCPM — NOT on litert-community, so these are
        // OUR own .litertlm conversions, side-loaded (no HF download; hfRepoId is a local marker).
        // See MODEL_AVAILABILITY.md / MODEL_MATRIX.md.
        ModelInfo(
            id: "litert-local/lfm2.5-350m",
            displayName: "LFM2.5-350M (.litertlm, local)",
            quantization: "INT4 (ekv1024)",
            parameterCountB: 0.35,
            onDiskSizeMB: 178,
            hfRepoId: "litert-local/LFM2.5-350M",
            hfFilePatterns: ["LFM2.5-350M_int4_ekv1024.litertlm"],
            primaryFile: "LFM2.5-350M_int4_ekv1024.litertlm"
        ),
        // MiniCPM/LFM went PUBLIC on litert-community in 2026-08 (the "not on
        // litert-community" note above predates that) — prefer the published
        // artifacts; the local conversions stay only where no public equivalent
        // exists (LFM2.5-350M chat).
        ModelInfo(
            id: "litert-community/MiniCPM5-1B",
            displayName: "MiniCPM5-1B (.litertlm)",
            quantization: "wi4b32_wi8_afp32 (gpu-opt)",
            parameterCountB: 1.0,
            onDiskSizeMB: 793,
            hfRepoId: "litert-community/MiniCPM5-1B",
            hfFilePatterns: ["minicpm_wi4b32_wi8_afp32_gpu_opt.litertlm"],
            primaryFile: "minicpm_wi4b32_wi8_afp32_gpu_opt.litertlm"
        ),
        // MiniCPM5-2B — two files of litert-community.
        // The same repo also holds OpenBMB's two weight-only files, which
        // the card marks CPU-only; they are not catalogued. One repo, two ids —
        // `primaryFile` picks the file; the labels are the manifest's own recipe text
        // (quant-label-rule). Recipes per litertlm_manifest.json in the repo.
        ModelInfo(
            id: "litert-community/MiniCPM5-2B",
            displayName: "MiniCPM5-2B (.litertlm, int8)",
            quantization: "INT8 (dynamic, linears + embedding; fp32 GPU activations declared)",
            parameterCountB: 2.52,
            onDiskSizeMB: 2603,
            hfRepoId: "litert-community/MiniCPM5-2B",
            hfFilePatterns: ["MiniCPM5-2B_int8.litertlm"],
            primaryFile: "MiniCPM5-2B_int8.litertlm"
        ),
        ModelInfo(
            id: "litert-community/MiniCPM5-2B/int4",
            displayName: "MiniCPM5-2B (.litertlm, int4)",
            quantization: "INT4 (blockwise-32 + OCTAV linears, int8 embedding; GPU activations fp16 default)",
            parameterCountB: 2.52,
            onDiskSizeMB: 1554,
            hfRepoId: "litert-community/MiniCPM5-2B",
            hfFilePatterns: ["MiniCPM5-2B_int4.litertlm"],
            primaryFile: "MiniCPM5-2B_int4.litertlm"
        ),
        // The same weights on the graphs with a 1,024-token prefill (LiteRT-LM 0.19.0 or newer).
        ModelInfo(
            id: "litert-community/MiniCPM5-2B/int8_v0200",
            displayName: "MiniCPM5-2B (.litertlm, int8, 1,024-token prefill)",
            quantization: "INT8 (dynamic channelwise, linears + embedding + lm_head)",
            parameterCountB: 2.52,
            onDiskSizeMB: 2564,
            hfRepoId: "litert-community/MiniCPM5-2B",
            hfFilePatterns: ["MiniCPM5-2B_int8_v0200.litertlm"],
            primaryFile: "MiniCPM5-2B_int8_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/MiniCPM5-2B/int4_v0200",
            displayName: "MiniCPM5-2B (.litertlm, int4, 1,024-token prefill)",
            quantization: "INT4 (blockwise-32 + OCTAV linears, int8 embedding)",
            parameterCountB: 2.52,
            onDiskSizeMB: 1547,
            hfRepoId: "litert-community/MiniCPM5-2B",
            hfFilePatterns: ["MiniCPM5-2B_int4_v0200.litertlm"],
            primaryFile: "MiniCPM5-2B_int4_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2.5-1.2B-Instruct",
            displayName: "LFM2.5-1.2B-Instruct (.litertlm)",
            quantization: "int4_gpu (litert-community descriptor)",
            parameterCountB: 1.2,
            onDiskSizeMB: 736,
            hfRepoId: "litert-community/LFM2.5-1.2B-Instruct",
            hfFilePatterns: ["LFM2.5-1.2B-Instruct_int4_gpu.litertlm"],
            primaryFile: "LFM2.5-1.2B-Instruct_int4_gpu.litertlm"
        ),
        // Qwen3-1.7B, OUR own conversions — made before the catalog carried the
        // litert-community 1.7B (that repo has shipped an INT8 file since 2026-06-25 and the
        // wi4b32 GPU build since 2026-08-05; it is the `litert-community/Qwen3-1.7B` entry
        // above). These stay as the disclosed own-recipe rows
        // (scripts/export_coreai_qwen3.sh has the Core AI side).
        // Two LiteRT rows:
        //   • int8 (safe baseline, `dynamic_wi8_afp32`)
        //   • int4 mixed (`MIXED4`: int4 body + int8 tied-embedding/lm_head). The earlier
        //     "PTQ int4 collapses sub-2B" was specifically the EMBEDDING at int4 — keep it
        //     int8 and the int4 body is coherent (7/8 Mac, +28% decode vs int8). Both
        //     disclosed vs the official 0.6B/4B int4-QAT rows.
        // Side-loaded (no HF download); the 1.7B is the iPhone-ceiling probe between the
        // 0.6B that invokes and the 4B that invoke-fails on iOS.
        ModelInfo(
            id: "litert-local/qwen3-1.7b",
            displayName: "Qwen3-1.7B (.litertlm, local int8)",
            quantization: "INT8 (dynamic, ekv1024)",
            parameterCountB: 1.7,
            onDiskSizeMB: 1663,
            hfRepoId: "litert-local/Qwen3-1.7B",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/qwen3-1.7b-int4",
            displayName: "Qwen3-1.7B (.litertlm, local int4 mixed)",
            quantization: "INT4 (mixed, int8 embed)",
            parameterCountB: 1.7,
            onDiskSizeMB: 1438,
            hfRepoId: "litert-local/Qwen3-1.7B-int4",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // 2026-06-26 supplementary: byte-matched int4 of the litert-community q8 DeepSeek, to measure the
        // int8-vs-delegate split (keep the official q8 row; this is the "LiteRT-could-do-int4" companion).
        ModelInfo(
            id: "own/DeepSeek-R1-1.5B-int4-BOCTAV4",
            displayName: "DeepSeek-R1-1.5B (.litertlm, own int4 BOCTAV4)",
            quantization: "INT4 (BOCTAV4 blockwise-32 OCTAV, int8 embed)",
            parameterCountB: 1.5,
            onDiskSizeMB: 1024,
            hfRepoId: "own/DeepSeek-R1-1.5B-int4-BOCTAV4",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // int4 companions for the two remaining int8-shipped litert-community models
        // (all-int4 apple-to-apple comparison, 2026-07-14). Same BOCTAV4 recipe as DeepSeek.
        ModelInfo(
            id: "own/TinySwallow-1.5B-int4-BOCTAV4",
            displayName: "TinySwallow-1.5B (.litertlm, own int4 BOCTAV4)",
            quantization: "INT4 (BOCTAV4 blockwise-32 OCTAV, int8 embed)",
            parameterCountB: 1.5,
            onDiskSizeMB: 1024,
            hfRepoId: "own/TinySwallow-1.5B-int4-BOCTAV4",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "own/VibeThinker-1.5B-int4-BOCTAV4",
            displayName: "VibeThinker-1.5B (.litertlm, own int4 BOCTAV4)",
            quantization: "INT4 (BOCTAV4 blockwise-32 OCTAV, int8 embed)",
            parameterCountB: 1.5,
            onDiskSizeMB: 1024,
            hfRepoId: "own/VibeThinker-1.5B-int4-BOCTAV4",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "own/Phi-4-mini-int4-BOCTAV4-128",
            displayName: "Phi-4-mini (.litertlm, own int4 BOCTAV4-128)",
            quantization: "INT4 (BOCTAV4 blockwise-128 OCTAV, int8 embed, static-rope)",
            parameterCountB: 3.8,
            onDiskSizeMB: 2200,
            hfRepoId: "own/Phi-4-mini-int4-BOCTAV4-128",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        // Qwen3 4B / 8B — same mixed-INT4 .litertlm line as 0.6B, for a size-scaling
        // curve (0.6B → 4B → 8B). 8B (~4.4 GB) is desktop/Mac-tier; on phones it can
        // exceed the per-app memory ceiling (gemma-3n-style jetsam), so it stays Mac-only.
        ModelInfo(
            id: "litert-community/Qwen3-4B",
            displayName: "Qwen3 4B (.litertlm)",
            quantization: "INT4 (mixed, blockwise gs32)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2300,
            hfRepoId: "litert-community/Qwen3-4B",
            hfFilePatterns: ["qwen3_4b_mixed_int4.litertlm"],
            primaryFile: "qwen3_4b_mixed_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen3-8B",
            displayName: "Qwen3 8B (.litertlm)",
            quantization: "INT4 (mixed, blockwise gs32)",
            parameterCountB: 8.0,
            onDiskSizeMB: 4400,
            hfRepoId: "litert-community/Qwen3-8B",
            hfFilePatterns: ["qwen3_8b_mixed_int4.litertlm"],
            primaryFile: "qwen3_8b_mixed_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen3-14B",
            displayName: "Qwen3 14B (.litertlm)",
            quantization: "INT4 (mixed, blockwise gs32)",
            parameterCountB: 14.0,
            onDiskSizeMB: 8000,
            hfRepoId: "litert-community/Qwen3-14B",
            hfFilePatterns: ["qwen3_14b_mixed_int4.litertlm"],
            primaryFile: "qwen3_14b_mixed_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/gemma-4-12B-it-litert-lm",
            displayName: "Gemma 4 12B (.litertlm)",
            quantization: "INT4 (QAT)",
            parameterCountB: 12.0,
            onDiskSizeMB: 7000,
            hfRepoId: "litert-community/gemma-4-12B-it-litert-lm",
            hfFilePatterns: ["gemma-4-12B-it.litertlm"],
            primaryFile: "gemma-4-12B-it.litertlm"
        ),
        ModelInfo(
            id: "litert-community/gemma-4-E4B-it-litert-lm",
            displayName: "Gemma 4 E4B (.litertlm)",
            quantization: "INT4 (QAT)",
            parameterCountB: 4.0,
            onDiskSizeMB: 3750,
            hfRepoId: "litert-community/gemma-4-E4B-it-litert-lm",
            hfFilePatterns: ["gemma-4-E4B-it.litertlm"],
            primaryFile: "gemma-4-E4B-it.litertlm"
        ),
        ModelInfo(
            id: "google/gemma-3n-E2B-it-litert-lm",
            displayName: "Gemma 3n E2B (.litertlm)",
            quantization: "INT4 (QAT)",
            parameterCountB: 2.0,
            onDiskSizeMB: 3100,
            hfRepoId: "google/gemma-3n-E2B-it-litert-lm",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: ""
        ),

        // --- Cross-runtime comparison set (vs MLX on iPhone 17 Pro) ---
        // litert-community DOWNLOAD entries (fetched on-device).
        ModelInfo(
            id: "litert-community/Gemma3-1B-IT",
            displayName: "Gemma3-1B (.litertlm, official int4)",
            quantization: "INT4",
            parameterCountB: 1.0,
            onDiskSizeMB: 700,
            hfRepoId: "litert-community/Gemma3-1B-IT",
            hfFilePatterns: ["gemma3-1b-it-int4.litertlm"],
            primaryFile: "gemma3-1b-it-int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Phi-4-mini-instruct",
            displayName: "Phi-4-mini (.litertlm)",
            quantization: "INT8",
            parameterCountB: 3.8,
            onDiskSizeMB: 3600,
            hfRepoId: "litert-community/Phi-4-mini-instruct",
            hfFilePatterns: ["Phi-4-mini-instruct_multi-prefill-seq_q8_ekv4096.litertlm"],
            primaryFile: "Phi-4-mini-instruct_multi-prefill-seq_q8_ekv4096.litertlm"
        ),
        ModelInfo(
            id: "litert-community/DeepSeek-R1-Distill-Qwen-1.5B",
            displayName: "DeepSeek-R1-Distill-Qwen-1.5B (.litertlm)",
            quantization: "INT8",
            parameterCountB: 1.5,
            onDiskSizeMB: 1700,
            hfRepoId: "litert-community/DeepSeek-R1-Distill-Qwen-1.5B",
            hfFilePatterns: ["DeepSeek-R1-Distill-Qwen-1.5B_multi-prefill-seq_q8_ekv4096.litertlm"],
            primaryFile: "DeepSeek-R1-Distill-Qwen-1.5B_multi-prefill-seq_q8_ekv4096.litertlm"
        ),
        ModelInfo(
            id: "litert-community/TinySwallow-1.5B-Instruct",
            displayName: "TinySwallow-1.5B (.litertlm)",
            quantization: "INT8",
            parameterCountB: 1.5,
            onDiskSizeMB: 1700,
            hfRepoId: "litert-community/TinySwallow-1.5B-Instruct",
            hfFilePatterns: ["TinySwallow-1.5B-Instruct.litertlm"],
            primaryFile: "TinySwallow-1.5B-Instruct.litertlm"
        ),
        ModelInfo(
            id: "litert-community/VibeThinker-1.5B",
            displayName: "VibeThinker-1.5B (.litertlm)",
            quantization: "INT8",
            parameterCountB: 1.5,
            onDiskSizeMB: 1700,
            hfRepoId: "litert-community/VibeThinker-1.5B",
            hfFilePatterns: ["VibeThinker-1.5B.litertlm"],
            primaryFile: "VibeThinker-1.5B.litertlm"
        ),
        // litert-local SIDE-LOAD entries (placed on device at
        // Documents/models/litert-lm/<hfRepoId "/"→"__">/model.litertlm).
        ModelInfo(
            id: "litert-local/olmo2-1b",
            displayName: "OLMo-2-1B (.litertlm, local int4)",
            quantization: "INT4",
            parameterCountB: 1.0,
            onDiskSizeMB: 888,
            hfRepoId: "litert-local/OLMo-2-1B",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/llama32-3b",
            displayName: "Llama-3.2-3B (.litertlm, local int4)",
            quantization: "INT4",
            parameterCountB: 3.0,
            onDiskSizeMB: 2100,
            hfRepoId: "litert-local/Llama-3.2-3B",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/smollm3-3b",
            displayName: "SmolLM3-3B (.litertlm, local int4)",
            quantization: "INT4",
            parameterCountB: 3.0,
            onDiskSizeMB: 1900,
            hfRepoId: "litert-local/SmolLM3-3B",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),
        ModelInfo(
            id: "litert-local/ministral3-3b",
            displayName: "Ministral-3-3B (.litertlm, local int4)",
            quantization: "INT4",
            parameterCountB: 3.0,
            onDiskSizeMB: 2200,
            hfRepoId: "litert-local/Ministral-3-3B",
            hfFilePatterns: ["*.litertlm"],
            primaryFile: "model.litertlm"
        ),

        // --- Artificial Analysis mobile set (2026-10-15) ---
        // The litert-community repos of the models on Artificial Analysis's mobile benchmark
        // that the catalog did not carry yet (matrices/dashboard-aa-v1-ios.cells; the other five
        // of the 23 — Gemma 4 E2B / E4B / 12B, LFM2.5-1.2B-Instruct, MiniCPM5-1B — are the
        // entries above, unchanged). One file per repo: the int4 file where the repo has one
        // (nearest to the Q4_K_M GGUF that Artificial Analysis runs), else the repo's own file,
        // the GPU variant where the card names one for the GPU. Labels are the card's recipe
        // words (quant-label-rule); sizes are the Hub byte sizes of 2026-10-15; parameterCountB
        // follows the model's name. Gemma 3 270M and Llama 3.2 3B are gated repos: the app has
        // no Hub token, so their file is side-loaded into
        // Documents/models/litert-lm/<hfRepoId "/" -> "__">/ (HFDownloader uses that folder).
        ModelInfo(
            id: "litert-community/LFM2.5-350M",
            displayName: "LFM2.5-350M (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
            parameterCountB: 0.35,
            onDiskSizeMB: 248,
            hfRepoId: "litert-community/LFM2.5-350M",
            hfFilePatterns: ["LFM2.5-350M_int4.litertlm"],
            primaryFile: "LFM2.5-350M_int4.litertlm"
        ),
        // GPU-composite export for LiteRT-LM 0.19.x.
        ModelInfo(
            id: "litert-community/LFM2.5-350M/int4_gpu_composite_v0190",
            displayName: "LFM2.5-350M (.litertlm, int4, GPU composites for LiteRT-LM 0.19)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, GPU composites",
            parameterCountB: 0.35,
            onDiskSizeMB: 249,
            hfRepoId: "litert-community/LFM2.5-350M",
            hfFilePatterns: ["LFM2.5-350M_int4_gpu_composite_v0190.litertlm"],
            primaryFile: "LFM2.5-350M_int4_gpu_composite_v0190.litertlm"
        ),
        // Export for LiteRT-LM 0.20.x (GPU composites, ShortConv state channels-last).
        ModelInfo(
            id: "litert-community/LFM2.5-350M/int4_v0200",
            displayName: "LFM2.5-350M (.litertlm, int4, GPU composites for LiteRT-LM 0.20)",
            quantization: "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
            parameterCountB: 0.35,
            onDiskSizeMB: 249,
            hfRepoId: "litert-community/LFM2.5-350M",
            hfFilePatterns: ["LFM2.5-350M_int4_v0200.litertlm"],
            primaryFile: "LFM2.5-350M_int4_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2-700M",
            displayName: "LFM2-700M (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float",
            parameterCountB: 0.7,
            onDiskSizeMB: 481,
            hfRepoId: "litert-community/LFM2-700M",
            hfFilePatterns: ["LFM2-700M_int4.litertlm"],
            primaryFile: "LFM2-700M_int4.litertlm"
        ),
        // GPU-composite export for LiteRT-LM 0.19.x.
        ModelInfo(
            id: "litert-community/LFM2-700M/int4_gpu_composite_v0190",
            displayName: "LFM2-700M (.litertlm, int4, GPU composites for LiteRT-LM 0.19)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float, GPU composites",
            parameterCountB: 0.7,
            onDiskSizeMB: 482,
            hfRepoId: "litert-community/LFM2-700M",
            hfFilePatterns: ["LFM2-700M_int4_gpu_composite_v0190.litertlm"],
            primaryFile: "LFM2-700M_int4_gpu_composite_v0190.litertlm"
        ),
        // Export for LiteRT-LM 0.20.x (GPU composites, ShortConv state channels-last).
        ModelInfo(
            id: "litert-community/LFM2-700M/int4_v0200",
            displayName: "LFM2-700M (.litertlm, int4, GPU composites for LiteRT-LM 0.20)",
            quantization: "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float)",
            parameterCountB: 0.7,
            onDiskSizeMB: 482,
            hfRepoId: "litert-community/LFM2-700M",
            hfFilePatterns: ["LFM2-700M_int4_v0200.litertlm"],
            primaryFile: "LFM2-700M_int4_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2-2.6B",
            displayName: "LFM2 2.6B (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
            parameterCountB: 2.6,
            onDiskSizeMB: 1530,
            hfRepoId: "litert-community/LFM2-2.6B",
            hfFilePatterns: ["LFM2-2.6B_int4.litertlm"],
            primaryFile: "LFM2-2.6B_int4.litertlm"
        ),
        // GPU-composite export for LiteRT-LM 0.19.x.
        ModelInfo(
            id: "litert-community/LFM2-2.6B/int4_gpu_composite_v0190",
            displayName: "LFM2 2.6B (.litertlm, int4, GPU composites for LiteRT-LM 0.19)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, GPU composites",
            parameterCountB: 2.6,
            onDiskSizeMB: 1532,
            hfRepoId: "litert-community/LFM2-2.6B",
            hfFilePatterns: ["LFM2-2.6B_int4_gpu_composite_v0190.litertlm"],
            primaryFile: "LFM2-2.6B_int4_gpu_composite_v0190.litertlm"
        ),
        // Export for LiteRT-LM 0.20.x (GPU composites, ShortConv state channels-last).
        ModelInfo(
            id: "litert-community/LFM2-2.6B/int4_v0200",
            displayName: "LFM2 2.6B (.litertlm, int4, GPU composites for LiteRT-LM 0.20)",
            quantization: "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
            parameterCountB: 2.6,
            onDiskSizeMB: 1532,
            hfRepoId: "litert-community/LFM2-2.6B",
            hfFilePatterns: ["LFM2-2.6B_int4_v0200.litertlm"],
            primaryFile: "LFM2-2.6B_int4_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2-2.6B-Exp",
            displayName: "LFM2-2.6B-Exp (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
            parameterCountB: 2.6,
            onDiskSizeMB: 1530,
            hfRepoId: "litert-community/LFM2-2.6B-Exp",
            hfFilePatterns: ["LFM2-2.6B-Exp_int4.litertlm"],
            primaryFile: "LFM2-2.6B-Exp_int4.litertlm"
        ),
        // GPU-composite export for LiteRT-LM 0.19.x.
        ModelInfo(
            id: "litert-community/LFM2-2.6B-Exp/int4_gpu_composite_v0190",
            displayName: "LFM2-2.6B-Exp (.litertlm, int4, GPU composites for LiteRT-LM 0.19)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, GPU composites",
            parameterCountB: 2.6,
            onDiskSizeMB: 1532,
            hfRepoId: "litert-community/LFM2-2.6B-Exp",
            hfFilePatterns: ["LFM2-2.6B-Exp_int4_gpu_composite_v0190.litertlm"],
            primaryFile: "LFM2-2.6B-Exp_int4_gpu_composite_v0190.litertlm"
        ),
        // Export for LiteRT-LM 0.20.x (GPU composites, ShortConv state channels-last).
        ModelInfo(
            id: "litert-community/LFM2-2.6B-Exp/int4_v0200",
            displayName: "LFM2-2.6B-Exp (.litertlm, int4, GPU composites for LiteRT-LM 0.20)",
            quantization: "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
            parameterCountB: 2.6,
            onDiskSizeMB: 1532,
            hfRepoId: "litert-community/LFM2-2.6B-Exp",
            hfFilePatterns: ["LFM2-2.6B-Exp_int4_v0200.litertlm"],
            primaryFile: "LFM2-2.6B-Exp_int4_v0200.litertlm"
        ),
        ModelInfo(
            id: "litert-community/G9v3-3B",
            displayName: "G9v3-3B (.litertlm, int4)",
            quantization: "GPTQ int4 (group 128) as blockwise-128 int4 on linears, int8 lm_head + embedding; GPU activations fp16",
            parameterCountB: 3.0,
            onDiskSizeMB: 1834,
            hfRepoId: "litert-community/G9v3-3B",
            hfFilePatterns: ["G9v3-3B_int4.litertlm"],
            primaryFile: "G9v3-3B_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/granite-4.0-micro",
            displayName: "Granite 4.0 Micro (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 embedding",
            parameterCountB: 3.0,
            onDiskSizeMB: 2198,
            hfRepoId: "litert-community/granite-4.0-micro",
            hfFilePatterns: ["granite-4.0-micro_int4.litertlm"],
            primaryFile: "granite-4.0-micro_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/gemma-3-270m-it",
            displayName: "Gemma 3 270M (.litertlm, q8)",
            quantization: "q8 (file name gemma3-270m-it-q8)",
            parameterCountB: 0.27,
            onDiskSizeMB: 304,
            hfRepoId: "litert-community/gemma-3-270m-it",
            hfFilePatterns: ["gemma3-270m-it-q8.litertlm"],
            primaryFile: "gemma3-270m-it-q8.litertlm"
        ),
        ModelInfo(
            id: "litert-community/granite-4.0-350m-litert-lm",
            displayName: "Granite 4.0 350M (.litertlm, q8)",
            quantization: "int8 dynamic weights, fp32 activations (dynamic_wi8_afp32)",
            parameterCountB: 0.35,
            onDiskSizeMB: 468,
            hfRepoId: "litert-community/granite-4.0-350m-litert-lm",
            hfFilePatterns: ["granite-4.0-350m_q8_ekv1280.litertlm"],
            primaryFile: "granite-4.0-350m_q8_ekv1280.litertlm"
        ),
        ModelInfo(
            id: "litert-community/granite-4.0-h-350m",
            displayName: "Granite 4.0 H 350M (.litertlm, int8 GPU file)",
            quantization: "int8 dynamic weight-only (linears + embedding), rank-4 selective scan, fp32 activations declared",
            parameterCountB: 0.35,
            onDiskSizeMB: 481,
            hfRepoId: "litert-community/granite-4.0-h-350m",
            hfFilePatterns: ["granite-4.0-h-350m_int8_gpu.litertlm"],
            primaryFile: "granite-4.0-h-350m_int8_gpu.litertlm"
        ),
        ModelInfo(
            id: "litert-community/granite-4.0-h-1b",
            displayName: "Granite 4.0 H 1B (.litertlm, int8)",
            quantization: "int8 dynamic on linears + embedding (convs and the selective scan float)",
            parameterCountB: 1.0,
            onDiskSizeMB: 1683,
            hfRepoId: "litert-community/granite-4.0-h-1b",
            hfFilePatterns: ["granite-4.0-h-1b_int8.litertlm"],
            primaryFile: "granite-4.0-h-1b_int8.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2.5-230M",
            displayName: "LFM2.5-230M (.litertlm, int4)",
            quantization: "int4 blockwise-32 + OCTAV on linears, int8 embedding",
            parameterCountB: 0.23,
            onDiskSizeMB: 177,
            hfRepoId: "litert-community/LFM2.5-230M",
            hfFilePatterns: ["LFM2.5-230M_int4.litertlm"],
            primaryFile: "LFM2.5-230M_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM2.5-2.6B",
            displayName: "LFM2.5-2.6B (.litertlm, int4, thinking)",
            quantization: "int4 blockwise-32 + OCTAV linears, int8 embedding, convs float",
            parameterCountB: 2.6,
            onDiskSizeMB: 1668,
            hfRepoId: "litert-community/LFM2.5-2.6B",
            hfFilePatterns: ["LFM2.5-2.6B_int4.litertlm"],
            primaryFile: "LFM2.5-2.6B_int4.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Llama-3.2-3B",
            displayName: "Llama 3.2 3B (.litertlm, mixed int4 GPU)",
            quantization: "TorchAO mixed INT4 (blockwise-32 linears, int8 embedding), float KV",
            parameterCountB: 3.2,
            onDiskSizeMB: 2208,
            hfRepoId: "litert-community/Llama-3.2-3B",
            hfFilePatterns: ["llama3_2_3b_mixed_int4_gpu.litertlm"],
            primaryFile: "llama3_2_3b_mixed_int4_gpu.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Ministral-3-3B-Instruct-2512",
            displayName: "Ministral 3 3B (.litertlm, int4)",
            quantization: "int4 blockwise-32, symmetric, OCTAV; tied embedding/lm_head int8",
            parameterCountB: 3.0,
            onDiskSizeMB: 2343,
            hfRepoId: "litert-community/Ministral-3-3B-Instruct-2512",
            hfFilePatterns: ["Ministral-3-3B-Instruct-2512_q4_block32_ekv4096.litertlm"],
            primaryFile: "Ministral-3-3B-Instruct-2512_q4_block32_ekv4096.litertlm"
        ),
        // Nanbeige4.2-3B: both files carry the same int4 weights; the card names
        // model_fp32act.litertlm as the one that runs on the GPU (model.litertlm emits <unk>).
        ModelInfo(
            id: "litert-community/Nanbeige4.2-3B",
            displayName: "Nanbeige4.2-3B (.litertlm, int4, fp32 activations, thinking)",
            quantization: "int4 blockwise-32 + OCTAV, int8 embedding; fp32 activations declared",
            parameterCountB: 3.0,
            onDiskSizeMB: 2579,
            hfRepoId: "litert-community/Nanbeige4.2-3B",
            hfFilePatterns: ["model_fp32act.litertlm"],
            primaryFile: "model_fp32act.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen3.5-0.8B",
            displayName: "Qwen3.5 0.8B (.litertlm, int8)",
            quantization: "int8 dynamic on linears + embedding (convs, delta rule, GatedDeltaNet decay/gate projections float)",
            parameterCountB: 0.8,
            onDiskSizeMB: 965,
            hfRepoId: "litert-community/Qwen3.5-0.8B",
            hfFilePatterns: ["Qwen3.5-0.8B_int8.litertlm"],
            primaryFile: "Qwen3.5-0.8B_int8.litertlm"
        ),
        // Qwen3.5-0.8B, the same repo's GPU-composite export (`Qwen3.5-0.8B_int8_gpu_composite_v0190.litertlm`, on the
        // Hub since 2026-11-05): the model card's file for the GPU on LiteRT-LM 0.19.x, where the int8 file above stays
        // the CPU one. Builds that carry LiteRT #11565 refuse it on the GPU (the card's 2026-11-13 entry).
        ModelInfo(
            id: "litert-community/Qwen3.5-0.8B/int8_gpu_composite_v0190",
            displayName: "Qwen3.5 0.8B (.litertlm, int8, GPU composites for LiteRT-LM 0.19)",
            quantization: "int8 dynamic on every fully connected weight (GatedDeltaNet decay/gate projections included), GPU composites",
            parameterCountB: 0.8,
            onDiskSizeMB: 888,
            hfRepoId: "litert-community/Qwen3.5-0.8B",
            hfFilePatterns: ["Qwen3.5-0.8B_int8_gpu_composite_v0190.litertlm"],
            primaryFile: "Qwen3.5-0.8B_int8_gpu_composite_v0190.litertlm"
        ),
        // Qwen3.5-0.8B, the same repo's mixed 4/8-bit file (`Qwen3.5-0.8B_mixed48_h1024.litertlm`, Hub commit 544ffe2c of
        // 2026-11-20): litert-torch's qwen3_5_mixed48_h1024 recipe with a dynamic_wi8_afp32 second pass; the weight types
        // below are read from the file. Its metadata asks for LiteRT-LM 0.20.0, which the weekly rows' v0.21.0 meets
        // (matrices/dashboard-text-v1.cells; before 2026-12-19 only Android rows ran it, on the LiteRT-LM main build main-5dcf06020).
        ModelInfo(
            id: "litert-community/Qwen3.5-0.8B/mixed48_h1024",
            displayName: "Qwen3.5 0.8B (.litertlm, mixed int4 / int8, Hadamard 1024; asks for LiteRT-LM 0.20)",
            quantization: "mixed int4 / int8, Hadamard 1024 (qwen3_5_mixed48_h1024 + dynamic_wi8_afp32): int4 channelwise on the embedding / lm_head, in_proj, gate_up and qkv weights; int8 channelwise on down_proj, out_proj, o_proj and the 1024 x 1024 Hadamard matrices",
            parameterCountB: 0.8,
            onDiskSizeMB: 487,
            hfRepoId: "litert-community/Qwen3.5-0.8B",
            hfFilePatterns: ["Qwen3.5-0.8B_mixed48_h1024.litertlm"],
            primaryFile: "Qwen3.5-0.8B_mixed48_h1024.litertlm",
            // The file's own template thinks unless told otherwise, while the Hub template that
            // MLX and llama.cpp render does not: hand it the same setting (budget-mode-rule).
            chatTemplateThinking: false
        ),
        // Qwen3.8-27B, `Qwen3.8-27B_wi4b32_32k.litertlm` in litert-community/Qwen3.8-27B (Hub commit 392f105a of 2026-11-20):
        // the weight types below are read from the file. Its metadata asks for LiteRT-LM 0.20.0; the weekly Mac rows run it
        // on v0.21.0 (matrices/dashboard-text-v1.cells). The file is larger than any iPhone's RAM here.
        ModelInfo(
            id: "litert-community/Qwen3.8-27B/wi4b32_32k",
            displayName: "Qwen3.8 27B (.litertlm, int4 block-32, context up to 32k; asks for LiteRT-LM 0.20)",
            quantization: "INT4 (block-32 weights with FP16 scales, activations FP32, FP16 on a GPU) on every fully connected weight, the embedding and lm_head included; norms, the GatedDeltaNet short-conv weights and the gated-delta constants FP32",
            parameterCountB: 27.0,
            onDiskSizeMB: 15169,
            hfRepoId: "litert-community/Qwen3.8-27B",
            hfFilePatterns: ["Qwen3.8-27B_wi4b32_32k.litertlm"],
            primaryFile: "Qwen3.8-27B_wi4b32_32k.litertlm"
        ),
        ModelInfo(
            id: "litert-community/gemma-4-26B-A4B-it-litert-lm",
            displayName: "Gemma 4 26B-A4B (.litertlm)",
            quantization: "QAT INT4 (blockwise weights, model card)",
            parameterCountB: 26.0,
            onDiskSizeMB: 16_907,
            hfRepoId: "litert-community/gemma-4-26B-A4B-it-litert-lm",
            hfFilePatterns: ["gemma-4-26B-A4B-it.litertlm"],
            primaryFile: "gemma-4-26B-A4B-it.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen4-35B-A3B",
            displayName: "Qwen4 35B-A3B (.litertlm)",
            quantization: "Q4 (model card: about 4.1 bits per weight on average; dense layers 8-bit, MoE experts lower)",
            parameterCountB: 35.0,
            onDiskSizeMB: 29_402,
            hfRepoId: "litert-community/Qwen4-35B-A3B",
            hfFilePatterns: ["qwen4-35b-a3b.litertlm"],
            primaryFile: "qwen4-35b-a3b.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048",
            displayName: "LFM3-1.7B (.litertlm, mixed INT4 GPU, EKV 2048)",
            quantization: "mixed: MLP gate/up INT4 block-32, other fully connected and embedding weights INT8 per channel",
            parameterCountB: 1.7,
            onDiskSizeMB: 1444,
            hfRepoId: "litert-community/LFM3-1.7B-LiteRT",
            hfFilePatterns: ["LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm"],
            primaryFile: "LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm"
        ),
        ModelInfo(
            id: "litert-community/LFM3-1.7B-LiteRT/mixed_int4_ekv2048",
            displayName: "LFM3-1.7B (.litertlm, mixed INT4, EKV 2048)",
            quantization: "mixed: MLP gate/up INT4 block-32, other fully connected and embedding weights INT8 per channel",
            parameterCountB: 1.7,
            onDiskSizeMB: 1442,
            hfRepoId: "litert-community/LFM3-1.7B-LiteRT",
            hfFilePatterns: ["LFM3-1.7B_mixed_int4_ekv2048.litertlm"],
            primaryFile: "LFM3-1.7B_mixed_int4_ekv2048.litertlm"
        ),
        ModelInfo(
            // Not on the Hub yet: a side-loaded own export (litert-torch, Qwen3.5 gated-delta composites
            // with explicit valid_len), staged at ~/Documents/models/litert-lm/litert-local__Qwen3.5-0.8B-wi4b32-afp32-gpu-cpu/.
            id: "litert-local/qwen3.5-0.8b-wi4b32-afp32-gpu-cpu",
            displayName: "Qwen3.5 0.8B (.litertlm, own export: dynamic wi4b32 GPU+CPU build)",
            quantization: "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; 8-bit embedding, GPU+CPU composites, cache 32768)",
            parameterCountB: 0.8,
            onDiskSizeMB: 418,
            hfRepoId: "litert-local/Qwen3.5-0.8B-wi4b32-afp32-gpu-cpu",
            hfFilePatterns: ["Qwen3.5-0.8B_wi4b32_afp32_gpu_cpu.litertlm"],
            primaryFile: "Qwen3.5-0.8B_wi4b32_afp32_gpu_cpu.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen3.5-2B",
            displayName: "Qwen3.5 2B (.litertlm, int8)",
            quantization: "int8 dynamic on linears + embedding (convs, delta rule, GatedDeltaNet decay/gate projections float), fp32 activations declared",
            parameterCountB: 2.0,
            onDiskSizeMB: 2120,
            hfRepoId: "litert-community/Qwen3.5-2B",
            hfFilePatterns: ["Qwen3.5-2B_int8.litertlm"],
            primaryFile: "Qwen3.5-2B_int8.litertlm"
        ),
        ModelInfo(
            id: "litert-community/Qwen3.5-4B",
            displayName: "Qwen3.5 4B (.litertlm, mixed int4)",
            quantization: "Mixed INT4: int4 blockwise-32 on linears, int8 embedding + lm_head, fp32 activations declared",
            parameterCountB: 4.0,
            onDiskSizeMB: 2754,
            hfRepoId: "litert-community/Qwen3.5-4B",
            hfFilePatterns: ["Qwen3.5-4B_mixed_int4.litertlm"],
            primaryFile: "Qwen3.5-4B_mixed_int4.litertlm"
        ),
    ])

    /// Back-compat alias. The adapter and earlier call sites refer to this
    /// runtime's catalog as `mediaPipe`; LiteRT-LM is the current name.
    public static let mediaPipe: [ModelInfo] = liteRTLM

    /// Models the ExecuTorch adapter can load: a `.pte` plus the tokenizer its
    /// `ExecuTorchModelSpec` names (ExecuTorchRuntime.swift).
    public static let executorch: [ModelInfo] = withExtra("executorch", [
        // Own exports (docs/executorch-arm-v1.md): ExecuTorch 1.5.1's own exporter with the
        // tree's qwen3_xnnpack_q8da4w.yaml, run by us, not published artifacts. No Hub repo
        // behind the id: the .pte and tokenizer.json are side-loaded into
        // Documents/models/executorch/<id with "/" as "__">/.
        ModelInfo(
            id: "own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            displayName: "Qwen3 0.6B (own export, ET 1.5.1 XNNPACK 8da4w)",
            quantization: "8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1",
            parameterCountB: 0.6,
            onDiskSizeMB: 469,
            hfRepoId: "own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            hfFilePatterns: ["*.pte", "tokenizer.json"],
            primaryFile: "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
        ),
        ModelInfo(
            id: "own-export/Qwen3-1.7B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            displayName: "Qwen3 1.7B (own export, ET 1.5.1 XNNPACK 8da4w)",
            quantization: "8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1",
            parameterCountB: 1.7,
            onDiskSizeMB: 1204,
            hfRepoId: "own-export/Qwen3-1.7B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            hfFilePatterns: ["*.pte", "tokenizer.json"],
            primaryFile: "Qwen3-1.7B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
        ),
        ModelInfo(
            id: "own-export/Qwen3-4B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            displayName: "Qwen3 4B (own export, ET 1.5.1 XNNPACK 8da4w)",
            quantization: "8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1",
            parameterCountB: 4.0,
            onDiskSizeMB: 2469,
            hfRepoId: "own-export/Qwen3-4B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            hfFilePatterns: ["*.pte", "tokenizer.json"],
            primaryFile: "Qwen3-4B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
        ),
        ModelInfo(
            id: "own-export/Qwen3.5-0.8B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            displayName: "Qwen3.5 0.8B (own export, ET XNNPACK 8da4w)",
            quantization: "8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row (embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1",
            parameterCountB: 0.8,
            onDiskSizeMB: 617,
            hfRepoId: "own-export/Qwen3.5-0.8B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048",
            hfFilePatterns: ["*.pte", "tokenizer.json"],
            primaryFile: "Qwen3.5-0.8B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
        ),
        ModelInfo(
            id: "own-export/Qwen3.5-0.8B-ET1.5.1-mlx-4w-emb8-ctx2048",
            displayName: "Qwen3.5 0.8B (own export, ET MLX 4w)",
            quantization: "4w: int4 symmetric weight-only, group 128, HQQ scale-only (every Linear incl. lm_head), fp32 activations; embedding int8 per-row (embedding_byte, outside the delegate); fp32 compute and KV cache; MLX delegate; own export, ExecuTorch 1.5.1",
            parameterCountB: 0.8,
            onDiskSizeMB: 627,
            hfRepoId: "own-export/Qwen3.5-0.8B-ET1.5.1-mlx-4w-emb8-ctx2048",
            hfFilePatterns: ["*.pte", "tokenizer.json"],
            primaryFile: "Qwen3.5-0.8B-ET1.5.1-mlx-4w-emb8-ctx2048.pte"
        ),
        ModelInfo(
            id: "executorch-community/Llama-3.2-1B-Instruct-SpinQuant_INT4_EO8-ET",
            displayName: "Llama 3.2 1B SpinQuant INT4 (.pte)",
            quantization: "INT4 (SpinQuant)",
            parameterCountB: 1.0,
            onDiskSizeMB: 1140,
            hfRepoId: "executorch-community/Llama-3.2-1B-Instruct-SpinQuant_INT4_EO8-ET",
            hfFilePatterns: ["*.pte", "tokenizer.model"],
            primaryFile: "Llama-3.2-1B-Instruct-SpinQuant_INT4_EO8.pte"
        ),
    ])

    /// Models the ANEMLL adapter can load.
    /// Each repo ships a multi-file bundle (embeddings + FFN chunks + lm_head + meta.yaml + tokenizer files).
    public static let anemll: [ModelInfo] = [
        ModelInfo(
            id: "anemll/anemll-google-gemma-3-1b-it-ctx4096_0.3.5",
            displayName: "Gemma 3 1B IT (ANEMLL ANE)",
            quantization: "Q4 (ANE-tuned)",
            parameterCountB: 1.0,
            onDiskSizeMB: 1400,
            hfRepoId: "anemll/anemll-google-gemma-3-1b-it-ctx4096_0.3.5"
        ),
        ModelInfo(
            id: "anemll/anemll-meta-llama-Llama-3.2-1B-Instruct-ctx1024_0.3.5",
            displayName: "Llama 3.2 1B Instruct (ANEMLL ANE)",
            quantization: "Q4 (ANE-tuned)",
            parameterCountB: 1.0,
            onDiskSizeMB: 1500,
            hfRepoId: "anemll/anemll-meta-llama-Llama-3.2-1B-Instruct-ctx1024_0.3.5"
        ),
        ModelInfo(
            id: "anemll/anemll-google-gemma-3-270m-it-ctx4096_0.3.5",
            displayName: "Gemma 3 270M IT (ANEMLL ANE)",
            quantization: "Q4 (ANE-tuned)",
            parameterCountB: 0.27,
            onDiskSizeMB: 400,
            hfRepoId: "anemll/anemll-google-gemma-3-270m-it-ctx4096_0.3.5"
        ),
    ]

    /// Models the CoreML LLM adapter (john-rocky/CoreML-LLM) can load.
    /// Each id maps to a registered `CoreMLLLM.ModelDownloader.ModelInfo`
    /// that downloads and ANE-compiles a chunked `.mlmodelc` bundle from
    /// the `mlboydaisuke/*-coreml` HF namespace on first use.
    public static let coreML: [ModelInfo] = [
        ModelInfo(
            id: "coreml-llm/gemma4-e2b",
            displayName: "Gemma 4 E2B (CoreML, ANE)",
            quantization: "INT4 palettized",
            parameterCountB: 2.0,
            onDiskSizeMB: 5400,
            hfRepoId: "mlboydaisuke/gemma-4-E2B-coreml"
        ),
        ModelInfo(
            id: "coreml-llm/gemma4-e4b",
            displayName: "Gemma 4 E4B (CoreML, ANE)",
            quantization: "INT4 palettized",
            parameterCountB: 4.0,
            onDiskSizeMB: 5500,
            hfRepoId: "mlboydaisuke/gemma-4-E4B-coreml"
        ),
        ModelInfo(
            id: "coreml-llm/qwen3.5-0.8b",
            displayName: "Qwen 3.5 0.8B (CoreML, ANE)",
            quantization: "INT8",
            parameterCountB: 0.8,
            onDiskSizeMB: 1200,
            hfRepoId: "mlboydaisuke/qwen3.5-0.8B-CoreML"
        ),
        ModelInfo(
            id: "coreml-llm/qwen3.5-2b",
            displayName: "Qwen 3.5 2B (CoreML, ANE)",
            quantization: "INT8",
            parameterCountB: 2.0,
            onDiskSizeMB: 2800,
            hfRepoId: "mlboydaisuke/qwen3.5-2B-CoreML"
        ),
        ModelInfo(
            id: "coreml-llm/lfm2.5-350m",
            displayName: "LFM 2.5 350M (CoreML, ANE)",
            quantization: "INT8",
            parameterCountB: 0.35,
            onDiskSizeMB: 810,
            hfRepoId: "mlboydaisuke/lfm2.5-350m-coreml"
        ),
        ModelInfo(
            id: "coreml-llm/qwen2.5-0.5b",
            displayName: "Qwen 2.5 0.5B (CoreML, text)",
            quantization: "FP16",
            parameterCountB: 0.5,
            onDiskSizeMB: 309,
            hfRepoId: "mlboydaisuke/qwen2.5-0.5b-coreml"
        ),
        ModelInfo(
            id: "coreml-llm/qwen3-0.6b",
            displayName: "Qwen3-0.6B (CoreML, ANE)",
            quantization: "INT8 palettized",
            parameterCountB: 0.6,
            onDiskSizeMB: 900,
            hfRepoId: "mlboydaisuke/qwen3-0.6b-coreml"
        ),
    ]

    /// Models the Apple Foundation Models adapter can run.
    ///
    /// Apple FM is a single, pre-installed on-device model — no HF download,
    /// no model picking. The catalog still carries one entry so the harness
    /// can attach a stable id / display name to the runs. Size / quant are
    /// best-guess (Apple has not published a parameter count for the GA
    /// model; community estimates put it at ~3B params with 2-bit / 4-bit
    /// adapters).
    public static let appleFM: [ModelInfo] = [
        ModelInfo(
            id: "apple-fm/default",
            displayName: "Apple Foundation Model (default, on-device)",
            quantization: "Apple-quant (~2-4 bit, adapters)",
            parameterCountB: 3.0,
            onDiskSizeMB: nil,
            hfRepoId: ""
        ),
    ]

    /// Models the Apple **Core AI** adapter can run — the same Qwen3-0.6B
    /// `.aimodel` bundle exported by the official `coreai.llm.export` pipeline,
    /// exposed twice so the harness can benchmark both compute paths:
    /// the Neural Engine (`static-shape`) and the GPU (`coreai-pipelined`).
    ///
    /// The bundle is side-loaded into `Documents/CoreAIModels/qwen3_0_6b_ios/`
    /// (the `.aimodel` is ~434 MB and not published to HF), so `hfRepoId` is
    /// empty. Requires iOS 27 + the `coreai-models` Swift package.
    public static let coreAI: [ModelInfo] = [
        ModelInfo(
            id: "core-ai/qwen3-0.6b-ane",
            displayName: "Qwen3-0.6B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 0.6,
            onDiskSizeMB: 389,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-0.6b-ane-june",
            displayName: "Qwen3-0.6B (Core AI, ANE, June mixed-4/8 lineage)",
            quantization: "mixed 4/8-bit (June static export)",
            parameterCountB: 0.6,
            onDiskSizeMB: 732,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-1.7b-gpu-june",
            displayName: "Qwen3-1.7B (Core AI, GPU, June lineage)",
            quantization: "INT4 (dynamic, June export)",
            parameterCountB: 1.7,
            onDiskSizeMB: 940,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-0.6b-gpu",
            displayName: "Qwen3-0.6B (Core AI, GPU)",
            // macOS-26-era official export (native quantized-Linear lowering) — the
            // 27-beta re-export of the same recipe is ~2.2x slower per the card;
            // the era is part of the recipe here.
            // ⚠ 2026-09-08: on the 0.2.0 engine this export DECODES GARBAGE — every run's
            // outputSample is "[nodeelehandlinghandling…" (phone 2026-08-26, Mac 2026-09-08),
            // so its 148 tok/s (phone) / 1127 tok/s (Mac) are the speed of degenerate
            // generation, not a measurement. The dashboard uses the 27-era re-export below;
            // this entry stays so the 2026-08-26 rows keep their identity.
            quantization: "INT4 (dynamic, macOS-26-era export)",
            parameterCountB: 0.6,
            onDiskSizeMB: 327,
            hfRepoId: ""
        ),
        // The macOS-27-era re-export of the same 4-bit dynamic recipe
        // (mlboydaisuke/qwen3-0.6b-CoreAI-official `macos/qwen3_0_6b_4bit_dynamic.aimodel`,
        // main.hash 9752caf7…, compiled 2026-06-11 era toolchain, 335,678,144-byte main.mlirb).
        // Decodes coherent text on the 0.2.0 engine at about half the garbage rate of the
        // entry above — the card's "2.2x slower" was the price of correctness. Side-loaded as
        // qwen3_0_6b_4bit_gpu/ (Mac: h16c AOT; phone: an h18p compile of the same .aimodel).
        ModelInfo(
            id: "core-ai/qwen3-0.6b-4bit-gpu",
            displayName: "Qwen3-0.6B (Core AI, GPU, 4bit dynamic)",
            quantization: "INT4 (dynamic, 4bit; macOS-27-era export)",
            parameterCountB: 0.6,
            onDiskSizeMB: 320,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-1.7b-ane",
            displayName: "Qwen3-1.7B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 1.7,
            onDiskSizeMB: 1400,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-1.7b-gpu",
            displayName: "Qwen3-1.7B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.7,
            onDiskSizeMB: 940,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/deepseek-r1-1.5b-ane",
            displayName: "DeepSeek-R1-1.5B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 1.5, onDiskSizeMB: 1300, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/deepseek-r1-1.5b-gpu",
            displayName: "DeepSeek-R1-1.5B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.5, onDiskSizeMB: 900, hfRepoId: ""
        ),
        // 2026-08-26: b2-refreshed canonical bundles (mlboydaisuke, 08-25) compiled
        // h18p/GPU for the cross-runtime demo pairs.
        ModelInfo(
            id: "core-ai/lfm2.5-1.2b-gpu",
            displayName: "LFM2.5-1.2B (Core AI, GPU)",
            quantization: "int8hu block32 sym (untied head)",
            parameterCountB: 1.2, onDiskSizeMB: 1624, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/minicpm5-1b-gpu",
            displayName: "MiniCPM5-1B (Core AI, GPU)",
            quantization: "INT8 (sym, dynamic)",
            parameterCountB: 1.0, onDiskSizeMB: 1042, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/tinyswallow-1.5b-ane",
            displayName: "TinySwallow-1.5B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 1.5, onDiskSizeMB: 1300, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/tinyswallow-1.5b-gpu",
            displayName: "TinySwallow-1.5B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.5, onDiskSizeMB: 900, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/vibethinker-1.5b-ane",
            displayName: "VibeThinker-1.5B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 1.5, onDiskSizeMB: 1300, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/vibethinker-1.5b-gpu",
            displayName: "VibeThinker-1.5B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.5, onDiskSizeMB: 900, hfRepoId: ""
        ),
        // 2026-06-25 export pass — GPU for all 6; ANE only llama/olmo2/smollm3 (ministral/gemma3/phi ANE pending)
        ModelInfo(
            id: "core-ai/ministral-3b-gpu",
            displayName: "Ministral-3-3B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 3.0, onDiskSizeMB: 1800, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/gemma3-1b-gpu",
            displayName: "Gemma3-1B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.0, onDiskSizeMB: 574, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/phi-4-mini-gpu",
            displayName: "Phi-4-mini (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 3.8, onDiskSizeMB: 2000, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/llama-3.2-3b-ane",
            displayName: "Llama-3.2-3B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 3.0, onDiskSizeMB: 2300, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/llama-3.2-3b-gpu",
            displayName: "Llama-3.2-3B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 3.0, onDiskSizeMB: 1700, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/olmo2-1b-ane",
            displayName: "OLMo-2-1B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 1.0, onDiskSizeMB: 1100, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/olmo2-1b-gpu",
            displayName: "OLMo-2-1B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 1.0, onDiskSizeMB: 806, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/smollm3-3b-ane",
            displayName: "SmolLM3-3B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 3.0, onDiskSizeMB: 2300, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/smollm3-3b-gpu",
            displayName: "SmolLM3-3B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 3.0, onDiskSizeMB: 1600, hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-4b-ane",
            displayName: "Qwen3-4B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2954,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-4b-gpu",
            displayName: "Qwen3-4B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2159,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-8b-ane",
            displayName: "Qwen3-8B (Core AI, ANE)",
            quantization: "4-bit palettized (uniform g32)",
            parameterCountB: 8.0,
            onDiskSizeMB: 5317,
            hfRepoId: ""
        ),
        ModelInfo(
            id: "core-ai/qwen3-8b-gpu",
            displayName: "Qwen3-8B (Core AI, GPU)",
            quantization: "INT4 (dynamic)",
            parameterCountB: 8.0,
            onDiskSizeMB: 4396,
            hfRepoId: ""
        ),
        // 2026-06-26 static-GPU experiment: static-shape palettized bundle placed on GPU (0 ANE regions).
        // 3-way with *_ane (static/ANE) + *_gpu (dynamic/GPU). Side-load to Documents/CoreAIModels/<name>_static_gpu/.
        ModelInfo(id: "core-ai/deepseek-r1-1.5b-static-gpu", displayName: "DeepSeek-R1-1.5B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 1.5, onDiskSizeMB: 992, hfRepoId: ""),
        ModelInfo(id: "core-ai/tinyswallow-1.5b-static-gpu", displayName: "TinySwallow-1.5B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 1.5, onDiskSizeMB: 881, hfRepoId: ""),
        ModelInfo(id: "core-ai/vibethinker-1.5b-static-gpu", displayName: "VibeThinker-1.5B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 1.5, onDiskSizeMB: 881, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-0.6b-static-gpu", displayName: "Qwen3-0.6B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 0.6, onDiskSizeMB: 393, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-1.7b-static-gpu", displayName: "Qwen3-1.7B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 1.7, onDiskSizeMB: 1000, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-4b-static-gpu", displayName: "Qwen3-4B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 4.0, onDiskSizeMB: 2100, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-8b-static-gpu", displayName: "Qwen3-8B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 8.0, onDiskSizeMB: 4200, hfRepoId: ""),
        ModelInfo(id: "core-ai/olmo2-1b-static-gpu", displayName: "OLMo-2-1B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 1.0, onDiskSizeMB: 828, hfRepoId: ""),
        ModelInfo(id: "core-ai/smollm3-3b-static-gpu", displayName: "SmolLM3-3B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 3.0, onDiskSizeMB: 1600, hfRepoId: ""),
        ModelInfo(id: "core-ai/llama-3.2-3b-static-gpu", displayName: "Llama-3.2-3B (Core AI, static-GPU)", quantization: "4-bit palettized (uniform g32, static→GPU)", parameterCountB: 3.0, onDiskSizeMB: 1700, hfRepoId: ""),
        // Gemma-4 E4B (Per-Layer-Embeddings): `_tbl` GPU-pipelined decode + mmap'd PLE table (in-graph gather).
        ModelInfo(id: "core-ai/gemma4-e4b-gpu", displayName: "Gemma 4 E4B (Core AI, GPU)", quantization: "int4 q4_0 (QAT)", parameterCountB: 4.0, onDiskSizeMB: 5300, hfRepoId: "mlboydaisuke/gemma-4-E4B-CoreAI"),
        // Gemma-4 E2B, same PLE structure (own export from google's -qat-q4_0-unquantized; Apple
        // ships no Gemma-4 bundle). PLE arm ⇒ needs the patched engine (COREAI_STATIC_INPUTS) —
        // a stock build reports it unsupported; any published number must be labelled
        // "patched engine (reference)". See methodology/core-ai-arm-provenance.md.
        ModelInfo(id: "core-ai/gemma4-e2b-gpu", displayName: "Gemma 4 E2B (Core AI, GPU)", quantization: "int4 q4_0 (QAT, own export)", parameterCountB: 2.0, onDiskSizeMB: 2048, hfRepoId: "mlboydaisuke/gemma-4-E2B-CoreAI"),
        // Apple's own exports (apple/coreai-models main, unmodified; static-shape ladder,
        // Neural Engine), run on CoreAIRuntime's stock path: Gemma 4 from
        // models/gemma4/export.py, Qwen3 from `coreai.llm.export <preset> --platform iOS`.
        // Side-loaded to Documents/CoreAIModels/<folder>/ (Mac: BENCH_COREAI_MODELS_DIR); the
        // folder is the export's inner bundle dir (metadata.json, .aimodel, tokenizer/, and for
        // Gemma 4 the _ple.safetensors sidecar). ctx2048 = `--max-context-length 2048` (rungs:
        // Gemma 4 1024/2048, 7 functions; Qwen3 256/512/1024/2048 x query 8/16/64, 28 functions);
        // ctxdefault = the Gemma 4 export default 131072 (rungs
        // 1024/8192/32768/131072). The quantization label is the metadata's `compression` plus
        // the recipe yaml the export applied (Gemma 4: 4bit_palettized.yaml and its README for
        // the int8 tables; Qwen3: the registry's iOS preset yaml and the README's compression
        // table, the int8 embedding being the iOS LoadEmbeddings default). parameterCountB
        // matches the other rows of each model (Apple's Gemma 4 README lists 5.0B / 8.0B with
        // the per-layer embeddings). Sizes are the exported bundles' bytes / 2^20; nil = not
        // exported at the pinned commit yet.
        ModelInfo(id: "core-ai/gemma4-e2b-stock-ctx2048", displayName: "Gemma 4 E2B (Core AI stock export, ctx 2048)", quantization: "4bit_palettized (4bit_palettized.yaml: 4-bit k-means g32; PLE gate/proj 8-bit; per-layer model projection uncompressed; embedding + PLE tables int8)", parameterCountB: 2.0, onDiskSizeMB: 3585, hfRepoId: ""),
        ModelInfo(id: "core-ai/gemma4-e4b-stock-ctx2048", displayName: "Gemma 4 E4B (Core AI stock export, ctx 2048)", quantization: "4bit_palettized (4bit_palettized.yaml: 4-bit k-means g32; PLE gate/proj 8-bit; per-layer model projection uncompressed; embedding + PLE tables int8)", parameterCountB: 4.0, onDiskSizeMB: 5323, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-0.6b-stock-ctx2048", displayName: "Qwen3-0.6B (Core AI stock export, ctx 2048)", quantization: "mixed 4-bit/8-bit palettized (qwen3_0_6b_mixed_4bit_8bit.yaml; embedding int8)", parameterCountB: 0.6, onDiskSizeMB: 428, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-1.7b-stock-ctx2048", displayName: "Qwen3-1.7B (Core AI stock export, ctx 2048)", quantization: "6-bit palettized (qwen3_1_7b_6bit.yaml; embedding int8)", parameterCountB: 1.7, onDiskSizeMB: 1337, hfRepoId: ""),
        ModelInfo(id: "core-ai/qwen3-4b-stock-ctx2048", displayName: "Qwen3-4B (Core AI stock export, ctx 2048)", quantization: "mixed 4-bit/8-bit palettized (qwen3_4b_mixed_4bit_8bit.yaml; embedding int8)", parameterCountB: 4.0, onDiskSizeMB: 2377, hfRepoId: ""),
        // Gemma 4 forms of the 2026-10-06 comparison only (export default context;
        // `--compression none`).
        ModelInfo(id: "core-ai/gemma4-e2b-stock-ctxdefault", displayName: "Gemma 4 E2B (Core AI stock export, ctx 131072)", quantization: "4bit_palettized (4bit_palettized.yaml: 4-bit k-means g32; PLE gate/proj 8-bit; per-layer model projection uncompressed; embedding + PLE tables int8)", parameterCountB: 2.0, onDiskSizeMB: nil, hfRepoId: ""),
        ModelInfo(id: "core-ai/gemma4-e4b-stock-ctxdefault", displayName: "Gemma 4 E4B (Core AI stock export, ctx 131072)", quantization: "4bit_palettized (4bit_palettized.yaml: 4-bit k-means g32; PLE gate/proj 8-bit; per-layer model projection uncompressed; embedding + PLE tables int8)", parameterCountB: 4.0, onDiskSizeMB: nil, hfRepoId: ""),
        ModelInfo(id: "core-ai/gemma4-e2b-stock-ctx2048-fp16", displayName: "Gemma 4 E2B (Core AI stock export, ctx 2048, no palettization)", quantization: "none (`--compression none`: fp16 weights; embedding + PLE tables int8)", parameterCountB: 2.0, onDiskSizeMB: nil, hfRepoId: ""),
        // Exports of the same tool for the Mac that anybody can download: `coreai.llm.export <preset> --platform macOS`, i.e. its
        // "4bit" preset (int4 in blocks of 32, the embedding too), any length, on the GPU (coreai-pipelined). The folder holds what
        // the repository has in `macos/` (at 8045ec242) and in `macOS/qwen3_1_7b_4bit_dynamic/` (at b43e26504).
        // One line an entry: scripts/bench_matrix_mac.sh reads the folder's name here.
        ModelInfo(id: "core-ai/qwen3-0.6b-macos-4bit", displayName: "Qwen3-0.6B (Core AI, Apple's 4-bit preset for the Mac)", quantization: "4bit (coreai.llm.export preset: int4 block 32, embedding int4)", parameterCountB: 0.6, onDiskSizeMB: 335, hfRepoId: "mlboydaisuke/qwen3-0.6b-CoreAI-official", hfFilePatterns: ["macos/*"], coreAIAppleExport: "qwen3_0_6b_4bit_dynamic"),
        ModelInfo(id: "core-ai/qwen3-1.7b-macos-4bit", displayName: "Qwen3-1.7B (Core AI, Apple's 4-bit preset for the Mac)", quantization: "4bit (coreai.llm.export preset: int4 block 32, embedding int4)", parameterCountB: 1.7, onDiskSizeMB: 935, hfRepoId: "SoreGus/Qwen3-1.7B-CoreAI", hfFilePatterns: ["macOS/qwen3_1_7b_4bit_dynamic/*"], coreAIAppleExport: "qwen3_1_7b_4bit_dynamic"),
    ]

    /// Cactus (`cactus-compute/cactus`) — CQ bundles from `huggingface.co/Cactus-Compute`.
    /// Each bundle is a zip of a directory (graph + manifest + `config.txt`); the CLI's
    /// default fetch for `google/gemma-4-E2B-it` is the **CQ4** bundle, so that is the
    /// deployable-default row. The zips are not per-file downloadable through the HF
    /// snapshot API in a useful way, so provisioning is sideload-first: unzip the bundle
    /// and push the directory to `Documents/models/cactus/<repo>/<bundle-dir>/`
    /// (`HFDownloader.snapshot` short-circuits on a non-empty dir).
    public static let cactus: [ModelInfo] = [
        // The bundle their own `cactus benchmark`/`cactus run` downloads by default
        // (bits=4). Since 2026-07-09 this file is the "locally-built calibrated CQ4
        // (GPTQ language, FP16 towers)" (their commit title); 07-17 added a
        // cloud-handoff probe (probe-only change vs those graphs). CQ = Hadamard
        // rotation + per-group codebook PTQ.
        ModelInfo(
            id: "Cactus-Compute/gemma-4-E2B-it-cq4",
            displayName: "Gemma 4 E2B (Cactus CQ4)",
            quantization: "CQ4 (rotation+codebook PTQ, calibrated)",
            parameterCountB: 2.0,
            onDiskSizeMB: 3800,
            hfRepoId: "Cactus-Compute/gemma-4-E2B-it",
            hfFilePatterns: ["config.json"],
            primaryFile: "gemma-4-e2b-it-cq4"
        ),
        // The pre-2026-07-09 CQ4 bundle (renamed `-uncalibrated` when the "calibrated"
        // build replaced it as the default). Same repo, same engine, same format —
        // but it RETAINS multi-step reasoning where the shipped default does not
        // (GSM8K n=100 one-harness: uncalibrated 87.0% vs calibrated-default 3.0%,
        // measured 2026-07-20). Not CLI-fetchable (`-cq<bits>$` filename rule), so
        // provisioning is manual download + sideload; loads via plain `cactus_init`.
        ModelInfo(
            id: "Cactus-Compute/gemma-4-E2B-it-cq4-uncalibrated",
            displayName: "Gemma 4 E2B (Cactus CQ4, uncalibrated)",
            quantization: "CQ4 (rotation+codebook PTQ, uncalibrated pre-07-09 build)",
            parameterCountB: 2.0,
            onDiskSizeMB: 3800,
            hfRepoId: "Cactus-Compute/gemma-4-E2B-it",
            hfFilePatterns: ["config.json"],
            primaryFile: "gemma-4-e2b-it-cq4-uncalibrated"
        ),
    ]

    /// ONNX Runtime GenAI (the release XCFramework, CPU EP; docs/ortgenai-arm-v1.md): the
    /// published GenAI CPU folders of `onnx-community/Qwen3-<size>-ONNX`. The id is the repo id,
    /// as in matrices/dashboard-ortgenai-v1.cells; only the folder is fetched (`hfFilePatterns`),
    /// at the commit in `onnxRuntimeGenAIRevisions`, and `primaryFile` is its genai_config.json.
    /// `quantization` is the folder's label in models/ortgenai-recipes.json, read from its
    /// model.onnx by scripts/ortgenai_recipe.py — never typed by hand ("int4" alone would be
    /// wrong: about half of the MatMulNBits are int8). Sizes are the folders' bytes / 1e6.
    public static let onnxRuntimeGenAI: [ModelInfo] = [
        ModelInfo(
            id: "onnx-community/Qwen3-0.6B-ONNX",
            displayName: "Qwen3-0.6B (ORT GenAI CPU)",
            quantization: "int4 + int8 mixed MatMulNBits (92 int4 / 105 int8 of 197; per-layer int8 overrides as published), block 128, asymmetric uint8 zero points, fp32 scales, accuracy_level 4; int8 block-128 GatherBlockQuantized embedding; fp32 activations and KV (onnx-community cpu-int4-kld-block-128, Olive 0.11.0.dev0 + ORT GenAI model builder, PR #3 2026-04-20)",
            parameterCountB: 0.6,
            onDiskSizeMB: 536,
            hfRepoId: "onnx-community/Qwen3-0.6B-ONNX",
            hfFilePatterns: ["onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/*"],
            primaryFile: "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/genai_config.json"
        ),
        ModelInfo(
            id: "onnx-community/Qwen3-1.7B-ONNX",
            displayName: "Qwen3-1.7B (ORT GenAI CPU)",
            quantization: "int4 + int8 mixed MatMulNBits (96 int4 / 101 int8 of 197; per-layer int8 overrides as published), block 128, asymmetric uint8 zero points, fp32 scales, accuracy_level 4; int8 block-128 GatherBlockQuantized embedding; fp32 activations and KV (onnx-community cpu-int4-kld-block-128, Olive 0.11.0.dev0 + ORT GenAI model builder, PR #3 2026-04-20)",
            parameterCountB: 1.7,
            onDiskSizeMB: 1420,
            hfRepoId: "onnx-community/Qwen3-1.7B-ONNX",
            hfFilePatterns: ["onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/*"],
            primaryFile: "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/genai_config.json"
        ),
        ModelInfo(
            id: "onnx-community/Qwen3-4B-ONNX",
            displayName: "Qwen3-4B (ORT GenAI CPU)",
            quantization: "int4 + int8 mixed MatMulNBits (143 int4 / 110 int8 of 253; per-layer int8 overrides as published), block 128, asymmetric uint8 zero points, fp32 scales, accuracy_level 4; int8 block-128 GatherBlockQuantized embedding; fp32 activations and KV (onnx-community cpu-int4-kld-block-128, Olive 0.11.0.dev0 + ORT GenAI model builder, PR #3 2026-04-20)",
            parameterCountB: 4.0,
            onDiskSizeMB: 2897,
            hfRepoId: "onnx-community/Qwen3-4B-ONNX",
            hfFilePatterns: ["onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/*"],
            primaryFile: "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128/genai_config.json"
        ),
    ]

    /// The HF commit each `onnxRuntimeGenAI` entry is fetched at: the cells file's `revision=`
    /// and environment.lock.json's model pins (each repo's "Add optimized models for ORT GenAI
    /// (#3)", 2026-04-20). Not "main": main moved on 2026-10-07 (a repo-root
    /// tokenizer_config.json edit; the folders are unchanged), and a row names the commit its
    /// files came from.
    public static let onnxRuntimeGenAIRevisions: [String: String] = [
        "onnx-community/Qwen3-0.6B-ONNX": "da1453100cf3ff33ef56d17983fc7a8648706db6",
        "onnx-community/Qwen3-1.7B-ONNX": "cc6a06a21d614e9b8e92a6adfab1074d4e7d2438",
        "onnx-community/Qwen3-4B-ONNX": "98ddba15d05dede4435afb63f13280abcdbc2a48",
    ]

    /// Default model picked when the app first launches.
    public static let defaultModel: ModelInfo = mlx[0]

    // MARK: - Extra catalog (BENCH_EXTRA_CATALOG)

    /// Entries another harness adds to `mlx`, `llamaCpp`, `liteRTLM` (and so `mediaPipe`) and
    /// `executorch` at load, so its side-loaded models stay out of this file (as BENCH_EXTRA_PINS
    /// keeps its builds out of android/engine-pins.json). JSON `{"<runtime>": [<entry>, ...]}`,
    /// keyed by the cells runtime word (`mlx-swift`, `llama.cpp`, `litert-lm`, `executorch`);
    /// an entry has ModelInfo's Codable fields (id, displayName, quantization, hfRepoId,
    /// hfFilePatterns, primaryFile required; parameterCountB, onDiskSizeMB, chatTemplateThinking
    /// optional). Unknown keys are ignored: `files` (what the drivers push / stage together) and
    /// top-level `_`-keys such as `_doc`. The file is the one env BENCH_EXTRA_CATALOG names (the
    /// Mac yardstick), else `<Documents>/models/extra-catalog.json` when present (the iOS DDP lab
    /// app, where ios/ddp/run_ddp_ios_lm.py --extra-catalog pushes it; on a Mac, ~/Documents/models/).
    ///
    /// Add-only: an id already in the compiled list is skipped with a message on stderr and the
    /// compiled entry wins. (The Python drivers refuse such a file instead, as load_pins does; a
    /// static initializer has no clean way to stop the app, so here it is skipped.) A file that
    /// cannot be read or parsed is reported on stderr and ignored.
    static let extraCatalog: [String: [ModelInfo]] = loadExtraCatalog()

    static func loadExtraCatalog() -> [String: [ModelInfo]] {
        let fm = FileManager.default
        var url: URL? = nil
        if let path = ProcessInfo.processInfo.environment["BENCH_EXTRA_CATALOG"], !path.isEmpty {
            url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
        } else if let docs = fm.urls(for: .documentDirectory, in: .userDomainMask).first {
            let candidate = docs.appendingPathComponent("models").appendingPathComponent("extra-catalog.json")
            if fm.fileExists(atPath: candidate.path) {
                url = candidate
            }
        }
        guard let source = url else { return [:] }
        do {
            let data = try Data(contentsOf: source)
            guard let top = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                throw CocoaError(.coderReadCorrupt)
            }
            var out: [String: [ModelInfo]] = [:]
            for (runtime, value) in top where !runtime.hasPrefix("_") {
                // an array only: data(withJSONObject:) raises (not throws) on a bare string or number
                guard let list = value as? [Any], JSONSerialization.isValidJSONObject(list) else {
                    throw CocoaError(.coderReadCorrupt)
                }
                let entries = try JSONSerialization.data(withJSONObject: list)
                out[runtime] = try JSONDecoder().decode([ModelInfo].self, from: entries)
            }
            return out
        } catch {
            extraCatalogNote("\(source.path): ignored, not a {runtime: [ModelInfo]} file (\(error))")
            return [:]
        }
    }

    /// `compiled` plus the extra catalog's entries for `runtime` whose ids it does not hold.
    static func withExtra(_ runtime: String, _ compiled: [ModelInfo]) -> [ModelInfo] {
        guard let extra = extraCatalog[runtime], !extra.isEmpty else { return compiled }
        var ids = Set(compiled.map { $0.id })
        var out = compiled
        for model in extra {
            if ids.contains(model.id) {
                extraCatalogNote("\(runtime) \(model.id) is already in the catalog; skipped (the compiled entry stays)")
                continue
            }
            ids.insert(model.id)
            out.append(model)
        }
        return out
    }

    private static func extraCatalogNote(_ message: String) {
        FileHandle.standardError.write(Data("BENCH_EXTRA_CATALOG: \(message)\n".utf8))
    }
}
