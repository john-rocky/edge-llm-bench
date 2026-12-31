| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-4B | native-benchmark-1024x256 | 41.7 | 41.7 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | native-benchmark-1024x256 | 40.9 | 41.0 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-4B-MLX-4bit | native-benchmark-1024x256 | 41.9 | 41.9 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 230.4 | 214.3 | 3 | nominal |
