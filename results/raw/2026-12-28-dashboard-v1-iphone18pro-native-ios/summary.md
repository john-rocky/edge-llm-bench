| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int4_gpu_ekv2048 | native-benchmark-1024x256 | 92.7 | 93.0 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | native-benchmark-1024x256 | 186.1 | 186.7 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B | native-benchmark-1024x256 | 83.4 | 84.2 | 4 | nominal |
| litert-lm | litert-community/Qwen3-4B | native-benchmark-1024x256 | 41.6 | 41.6 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | native-benchmark-1024x256 | 167.0 | 167.6 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E2B-it-litert-lm | native-benchmark-1024x256 | 90.4 | 91.0 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E4B-it-litert-lm | native-benchmark-1024x256 | 39.4 | 40.5 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | native-benchmark-1024x256 | 87.0 | 87.2 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | native-benchmark-1024x256 | 139.5 | 140.6 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | native-benchmark-1024x256 | 165.0 | 166.5 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | native-benchmark-1024x256 | 79.0 | 79.2 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | native-benchmark-1024x256 | 37.6 | 37.7 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 60.8 | 60.7 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 31.6 | 31.6 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | native-benchmark-1024x256 | 100.2 | 100.0 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | native-benchmark-1024x256 | 144.4 | 143.7 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 224.0 | 212.8 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3-1.7B-4bit | native-benchmark-1024x256 | 84.3 | 84.1 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-4B-4bit | native-benchmark-1024x256 | 40.0 | 39.9 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | native-benchmark-1024x256 | 188.7 | 188.8 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | native-benchmark-1024x256 | 65.5 | 65.1 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit | native-benchmark-1024x256 | 51.6 | 51.5 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | native-benchmark-1024x256 | 36.7 | 36.6 | 4 | nominal |
