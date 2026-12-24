| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | native-benchmark-1024x256 | 187.4 | 188.3 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E2B-it-litert-lm | native-benchmark-1024x256 | 83.4 | 91.0 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | native-benchmark-1024x256 | 164.9 | 166.7 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 60.6 | 60.5 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | native-benchmark-1024x256 | 143.9 | 144.5 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 221.9 | 213.0 | 3 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | native-benchmark-1024x256 | 65.6 | 65.4 | 4 | nominal |
