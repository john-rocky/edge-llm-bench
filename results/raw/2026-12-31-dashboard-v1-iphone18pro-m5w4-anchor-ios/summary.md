| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/MiniCPM5-2B/MiniCPM5-2B_int4_gptq_v0200 | native-benchmark-1024x256 | 71.8 | 71.7 | 8 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 49.6 | 49.7 | 9 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/MiniCPM5-2B/MiniCPM5-2B-Q4_0-emb-Q8_0.gguf | native-benchmark-1024x256 | 69.6 | 69.8 | 8 | nominal |
| mlx-swift | mlboydaisuke/MiniCPM5-2B-MLX-w4e8 | native-benchmark-1024x256 | 63.9 | 63.8 | 8 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 215.3 | 214.0 | 15 | nominal |
| mlx-swift | openbmb/MiniCPM5-2B-MLX | native-benchmark-1024x256 | 69.9 | 69.8 | 8 | nominal |
