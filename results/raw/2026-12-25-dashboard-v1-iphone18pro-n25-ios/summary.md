| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | native-benchmark-1024x256 | 65.5 | 65.5 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B | native-benchmark-1024x256 | 84.3 | 84.4 | 4 | nominal |
| litert-lm | litert-community/Qwen3-4B | native-benchmark-1024x256 | 41.7 | 41.7 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | native-benchmark-1024x256 | 166.9 | 167.8 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | native-benchmark-1024x256 | 86.9 | 87.1 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | native-benchmark-1024x256 | 140.7 | 140.4 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | native-benchmark-1024x256 | 79.1 | 79.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | native-benchmark-1024x256 | 37.8 | 37.7 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | native-benchmark-1024x256 | 100.3 | 100.2 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 224.7 | 214.8 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3-1.7B-4bit | native-benchmark-1024x256 | 84.4 | 84.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-4B-4bit | native-benchmark-1024x256 | 40.0 | 40.0 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit | native-benchmark-1024x256 | 51.6 | 51.6 | 4 | nominal |
