| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 45.6 | 46.0 | 3 | nominal |
| llama.cpp | unsloth/gemma-4-E2B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 59.7 | — | 1 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 29.5 | — | 1 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 217.3 | 212.6 | 3 | nominal |
