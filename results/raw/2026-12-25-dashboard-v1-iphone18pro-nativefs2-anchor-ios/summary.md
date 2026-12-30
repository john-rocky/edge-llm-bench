| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/MiniCPM5-2B/int4_v0200 | native-benchmark-1024x256 | 68.5 | 68.6 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 49.4 | 49.8 | 6 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/MiniCPM5-2B/MiniCPM5-2B-Q4_0-emb-Q8_0.gguf | native-benchmark-1024x256 | 68.4 | 69.8 | 4 | nominal |
| llama.cpp | openbmb/MiniCPM5-2B-GGUF/Q4_K_M | native-benchmark-1024x256 | 64.8 | 64.8 | 4 | nominal |
| mlx-swift | mlboydaisuke/MiniCPM5-2B-MLX-w4e8 | native-benchmark-1024x256 | 64.0 | 63.9 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 218.1 | 212.8 | 9 | nominal |
| mlx-swift | openbmb/MiniCPM5-2B-MLX | native-benchmark-1024x256 | 69.9 | 69.9 | 4 | nominal |
