| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | native-benchmark-1024x256 | 187.7 | 187.7 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E2B-it-litert-lm | native-benchmark-1024x256 | 83.4 | 90.9 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E4B-it-litert-lm | native-benchmark-1024x256 | 37.4 | 40.4 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | native-benchmark-1024x256 | 140.4 | 141.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | native-benchmark-1024x256 | 165.6 | 167.0 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 60.8 | 60.7 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 31.5 | 31.6 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | native-benchmark-1024x256 | 143.9 | 144.2 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 222.4 | 214.6 | 3 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | native-benchmark-1024x256 | 66.0 | 65.7 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | native-benchmark-1024x256 | 36.6 | 36.7 | 4 | nominal |
