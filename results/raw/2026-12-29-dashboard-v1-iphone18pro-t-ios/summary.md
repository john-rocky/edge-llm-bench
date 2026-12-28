| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int4_gpu_ekv2048 | long-context-1024-gen256 | 91.4 | 91.3 | 4 | nominal |
| litert-lm | litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int4_gpu_ekv2048 | short-chat | 94.7 | 95.5 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | long-context-1024-gen256 | 164.7 | 165.2 | 4 | nominal |
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | short-chat | 172.4 | 174.2 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | long-context-1024-gen256 | 87.0 | 86.4 | 4 | nominal |
| llama.cpp | LiquidAI/LFM3-1.7B-GGUF/Q4_K_M | short-chat | 88.6 | 88.0 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | long-context-1024-gen256 | 137.0 | 137.1 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | short-chat | 143.5 | 140.8 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | long-context-1024-gen256 | 98.2 | 98.5 | 4 | nominal |
| mlx-swift | LiquidAI/LFM3-1.7B-MLX-4bit | short-chat | 103.2 | 103.2 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 226.6 | 213.2 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | long-context-1024-gen256 | 185.1 | 184.9 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3.5-0.8B-MLX-4bit | short-chat | 196.8 | 197.5 | 4 | nominal |
