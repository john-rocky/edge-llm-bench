| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | long-context-1024-gen256 | 65.1 | 65.1 | 4 | nominal |
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | short-chat | 67.1 | 67.2 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | long-context-1024-gen256 | 161.2 | 163.6 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | short-chat | 169.8 | 169.8 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | long-context-1024-gen256 | 86.7 | 86.4 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | short-chat | 88.5 | 88.1 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | long-context-1024-gen256 | 138.4 | 138.8 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | short-chat | 144.6 | 143.2 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | long-context-1024-gen256 | 98.7 | 98.9 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | short-chat | 103.2 | 103.4 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 220.5 | 214.3 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | long-context-1024-gen256 | 185.6 | 186.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | short-chat | 196.8 | 197.6 | 4 | nominal |
