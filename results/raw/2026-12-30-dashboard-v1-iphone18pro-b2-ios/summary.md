| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/Qwen3-4B | long-context-1024-gen256 | 40.6 | 40.6 | 4 | nominal |
| litert-lm | litert-community/Qwen3-4B | short-chat | 45.0 | 45.0 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | long-context-1024-gen256 | 40.2 | 40.1 | 4 | nominal |
| llama.cpp | mlboydaisuke/edge-llm-bench-files/Qwen3-4B/Qwen3-4B-Q4_0-pure.gguf | short-chat | 43.6 | 43.3 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-4B-MLX-4bit | long-context-1024-gen256 | 40.6 | 40.5 | 4 | nominal |
| mlx-swift | Qwen/Qwen3-4B-MLX-4bit | short-chat | 47.4 | 47.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 218.2 | 212.5 | 3 | nominal |
| onnxruntime-genai-cpu | onnx-community/Qwen3-4B-ONNX | long-context-1024-gen256 | 14.5 | 9.1 | 4 | fair,nominal,serious |
| onnxruntime-genai-cpu | onnx-community/Qwen3-4B-ONNX | short-chat | 23.9 | 20.6 | 4 | nominal |
