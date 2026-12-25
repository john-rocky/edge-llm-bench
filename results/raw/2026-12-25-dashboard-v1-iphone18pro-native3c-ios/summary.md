| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int8_ekv2048 | long-context-1024-gen256 | 52.8 | 53.0 | 4 | nominal |
| litert-lm | litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int8_ekv2048 | native-benchmark-1024x256 | 53.0 | 53.0 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_dynamic_wi8_afp32 | long-context-1024-gen256 | 116.2 | 117.2 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_dynamic_wi8_afp32 | native-benchmark-1024x256 | 118.3 | 118.5 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0 | long-context-1024-gen256 | 54.1 | 54.9 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-Q8_0 | native-benchmark-1024x256 | 55.1 | 55.0 | 4 | nominal |
| llama.cpp | ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0 | long-context-1024-gen256 | 107.1 | 107.0 | 4 | nominal |
| llama.cpp | ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0 | native-benchmark-1024x256 | 106.9 | 108.1 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-8bit | long-context-1024-gen256 | 55.9 | 55.9 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-8bit | native-benchmark-1024x256 | 56.2 | 56.2 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 224.9 | 213.1 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-8bit | long-context-1024-gen256 | 113.0 | 113.1 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-8bit | native-benchmark-1024x256 | 114.4 | 114.2 | 4 | nominal |
