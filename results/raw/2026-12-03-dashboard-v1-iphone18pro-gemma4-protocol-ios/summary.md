| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 45.3 | 45.8 | 3 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 59.7 | — | 1 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 59.1 | 59.7 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 31.3 | — | 1 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | native-benchmark-1024x256 | 30.1 | 30.0 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 225.0 | 212.1 | 3 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | long-context-1024-gen256 | 65.6 | — | 1 | nominal |
| mlx-swift | mlx-community/gemma-4-e2b-it-4bit | native-benchmark-1024x256 | 66.2 | 65.8 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | long-context-1024-gen256 | 36.6 | — | 1 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | native-benchmark-1024x256 | 36.7 | 36.6 | 4 | nominal |
