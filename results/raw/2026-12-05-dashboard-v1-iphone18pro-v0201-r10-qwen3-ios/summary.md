| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 46.3 | 46.6 | 3 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | native-benchmark-1024x256 | 189.6 | 189.8 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | native-benchmark-1024x256 | 164.3 | 167.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | native-benchmark-1024x256 | 145.0 | 144.4 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 228.4 | 216.3 | 3 | nominal |
