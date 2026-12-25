| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-1.7B | long-context-1024-gen256 | 80.4 | 81.1 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B | native-benchmark-1024x256 | 83.9 | 84.4 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf | long-context-1024-gen256 | 83.4 | 83.5 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf | native-benchmark-1024x256 | 85.6 | 85.7 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-1.7B-MLX-4bit | long-context-1024-gen256 | 83.4 | 83.4 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-1.7B-MLX-4bit | native-benchmark-1024x256 | 87.5 | 87.8 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 220.2 | 214.2 | 3 | nominal |
