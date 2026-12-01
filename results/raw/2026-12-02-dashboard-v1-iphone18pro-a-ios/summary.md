| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| core-ai | core-ai/qwen3-0.6b-4bit-gpu | short-chat | 236.2 | 238.8 | 4 | nominal |
| core-ai | core-ai/qwen3-1.7b-gpu | short-chat | 98.3 | 98.3 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | long-context-1024-gen256 | 149.2 | 149.7 | 4 | nominal |
| litert-lm | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | short-chat | 210.0 | 210.2 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B | long-context-1024-gen256 | 72.6 | 72.3 | 4 | nominal |
| litert-lm | litert-community/Qwen3-1.7B | short-chat | 82.1 | 81.9 | 4 | nominal |
| litert-lm | litert-community/gemma-4-E4B-it-litert-lm | long-context-1024-gen256 | 39.4 | 21.5 | 4 | fair,nominal |
| litert-lm | litert-community/gemma-4-E4B-it-litert-lm | short-chat | 40.8 | 35.4 | 4 | fair,nominal |
| litert-lm-cpu | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | long-context-1024-gen256 | 52.0 | 49.7 | 4 | fair,nominal,serious |
| litert-lm-cpu | litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32 | short-chat | 87.8 | 88.8 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | long-context-1024-gen256 | 142.1 | 146.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-0.6B-GGUF/Q4_K_M | short-chat | 189.1 | 185.1 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | long-context-1024-gen256 | 63.6 | 63.7 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-1.7B-GGUF/Q4_K_M | short-chat | 83.2 | 71.5 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | long-context-1024-gen256 | 29.0 | 29.1 | 4 | nominal |
| llama.cpp | unsloth/gemma-4-E4B-it-GGUF/Q4_K_M | short-chat | 29.4 | 29.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | long-context-1024-gen256 | 173.7 | 175.0 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 234.9 | 222.0 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3-1.7B-4bit | long-context-1024-gen256 | 86.2 | 86.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-1.7B-4bit | short-chat | 100.8 | 101.1 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | long-context-1024-gen256 | 36.5 | 36.8 | 4 | nominal |
| mlx-swift | mlx-community/gemma-4-e4b-it-4bit | short-chat | 38.2 | 38.1 | 4 | nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-0.6B-ONNX | long-context-1024-gen256 | 64.7 | 60.5 | 4 | nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-0.6B-ONNX | short-chat | 139.0 | 132.7 | 4 | nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-1.7B-ONNX | long-context-1024-gen256 | 32.6 | 26.8 | 4 | fair,nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-1.7B-ONNX | short-chat | 52.3 | 47.4 | 4 | nominal |
