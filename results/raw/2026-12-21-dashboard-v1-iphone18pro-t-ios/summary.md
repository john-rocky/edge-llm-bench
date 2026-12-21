| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | long-context-1024-gen256 | 64.9 | 65.1 | 4 | nominal |
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | short-chat | 67.1 | 67.3 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | long-context-1024-gen256 | 160.5 | 163.5 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | short-chat | 167.6 | 170.1 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | long-context-1024-gen256 | 86.8 | 86.6 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | short-chat | 88.6 | 88.1 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | long-context-1024-gen256 | 136.8 | 137.3 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | short-chat | 143.5 | 141.5 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | long-context-1024-gen256 | 98.6 | 98.7 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | short-chat | 103.2 | 103.4 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 231.2 | 213.4 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | long-context-1024-gen256 | 184.9 | 185.8 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | short-chat | 195.8 | 196.8 | 4 | nominal |
