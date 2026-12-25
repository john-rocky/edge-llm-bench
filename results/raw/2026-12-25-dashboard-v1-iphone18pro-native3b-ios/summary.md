| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | long-context-1024-gen256 | 49.7 | 49.8 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | native-benchmark-1024x256 | 49.8 | 49.8 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B/int8 | long-context-1024-gen256 | 50.9 | 50.8 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B/int8 | native-benchmark-1024x256 | 52.1 | 52.1 | 4 | nominal |
| llama.cpp | Qwen/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q8_0 | long-context-1024-gen256 | 117.2 | 116.9 | 4 | nominal |
| llama.cpp | Qwen/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q8_0 | native-benchmark-1024x256 | 120.0 | 122.4 | 4 | nominal |
| llama.cpp | Qwen/Qwen3-1.7B-GGUF/Qwen3-1.7B-Q8_0 | long-context-1024-gen256 | 50.2 | 50.9 | 4 | nominal |
| llama.cpp | Qwen/Qwen3-1.7B-GGUF/Qwen3-1.7B-Q8_0 | native-benchmark-1024x256 | 51.8 | 51.9 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-0.6B-MLX-8bit | long-context-1024-gen256 | 107.7 | 107.6 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-0.6B-MLX-8bit | native-benchmark-1024x256 | 114.0 | 115.1 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-1.7B-MLX-8bit | long-context-1024-gen256 | 51.0 | 51.0 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-1.7B-MLX-8bit | native-benchmark-1024x256 | 52.6 | 52.5 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 226.1 | 212.9 | 3 | nominal |
