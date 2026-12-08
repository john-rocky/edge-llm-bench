| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 46.1 | 46.4 | 3 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | long-context-1024-gen256 | 37.0 | 37.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | short-chat | 40.0 | 39.8 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 60.6 | 60.3 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | short-chat | 62.5 | 61.8 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 225.0 | 213.7 | 3 | nominal |
