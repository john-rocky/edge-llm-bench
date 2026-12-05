| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 46.4 | 46.6 | 3 | nominal |
| litert-lm | litert-community/gemma-4-E2B-it-litert-lm | native-benchmark-1024x256 | 85.4 | 93.0 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E4B-it-litert-lm | native-benchmark-1024x256 | 37.5 | 40.4 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 60.7 | 60.6 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 31.7 | 31.7 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 226.0 | 214.3 | 3 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | native-benchmark-1024x256 | 65.6 | 65.4 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | native-benchmark-1024x256 | 36.7 | 36.7 | 4 | nominal |
