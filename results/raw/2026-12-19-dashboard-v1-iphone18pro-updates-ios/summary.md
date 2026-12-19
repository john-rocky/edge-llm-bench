| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_ekv2048 | long-context-1024-gen256 | 60.1 | 60.1 | 4 | nominal |
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | long-context-1024-gen256 | 64.9 | 65.1 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 223.0 | 212.4 | 3 | nominal |
