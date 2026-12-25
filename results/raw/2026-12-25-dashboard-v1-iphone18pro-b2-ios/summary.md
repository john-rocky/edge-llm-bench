| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-4B | long-context-1024-gen256 | 40.5 | 40.3 | 4 | nominal |
| litert-lm | litert-community/Qwen3-4B | short-chat | 44.9 | 44.8 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | long-context-1024-gen256 | 37.2 | 37.0 | 4 | nominal |
| llama.cpp | unsloth/Qwen3-4B-GGUF/Q4_K_M | short-chat | 40.0 | 39.8 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 216.0 | 213.5 | 3 | nominal |
| mlx-swift | mlx-community/Qwen3-4B-4bit | long-context-1024-gen256 | 38.7 | 38.7 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-4B-4bit | short-chat | 45.0 | 45.0 | 4 | nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-4B-ONNX | long-context-1024-gen256 | 14.8 | 8.6 | 4 | fair,nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-4B-ONNX | short-chat | 24.7 | 21.1 | 4 | nominal |
