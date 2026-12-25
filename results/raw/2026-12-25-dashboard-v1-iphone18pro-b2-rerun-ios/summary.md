| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3.5-0.8B/mixed48_h1024 | native-benchmark-1024x256 | 167.4 | 168.7 | 4 | nominal |
| llama.cpp | bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M | native-benchmark-1024x256 | 138.5 | 141.1 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 216.1 | 214.0 | 3 | nominal |
