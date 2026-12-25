| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | long-context-1024-gen256 | 171.2 | 172.0 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | native-benchmark-1024x256 | 185.7 | 186.0 | 4 | nominal |
| llama.cpp | ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0 | long-context-1024-gen256 | 167.6 | 167.8 | 4 | nominal |
| llama.cpp | ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0 | native-benchmark-1024x256 | 174.9 | 179.4 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-0.6B-MLX-4bit | long-context-1024-gen256 | 141.6 | 141.3 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-0.6B-MLX-4bit | native-benchmark-1024x256 | 145.8 | 148.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | long-context-1024-gen256 | 139.0 | 139.5 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 216.7 | 212.7 | 3 | nominal |
