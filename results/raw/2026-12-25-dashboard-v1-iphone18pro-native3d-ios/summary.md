| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-4B | long-context-1024-gen256 | 40.6 | 40.6 | 4 | nominal |
| litert-lm | litert-community/Qwen3-4B | native-benchmark-1024x256 | 41.8 | 41.6 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | long-context-1024-gen256 | 40.3 | 40.3 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | native-benchmark-1024x256 | 40.9 | 40.9 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-4B-MLX-4bit | long-context-1024-gen256 | 40.6 | 40.5 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-4B-MLX-4bit | native-benchmark-1024x256 | 42.0 | 41.9 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 216.7 | 212.9 | 3 | nominal |
