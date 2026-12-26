| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_dynamic_wi8_afp32 | native-benchmark-1024x256 | 118.4 | 118.6 | 4 | nominal |
| llama.cpp | ggml-org/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q8_0 | native-benchmark-1024x256 | 107.8 | 108.5 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 225.9 | 213.8 | 3 | nominal |
