| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-0.6B/dynamic_int8 | short-chat | 46.3 | 46.5 | 3 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | long-context-1024-gen256 | 156.7 | 156.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | short-chat | 200.8 | 195.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | long-context-1024-gen256 | 76.9 | 76.9 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | short-chat | 87.4 | 86.3 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 31.6 | 31.6 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | short-chat | 32.4 | 32.1 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 227.2 | 214.2 | 3 | nominal |
