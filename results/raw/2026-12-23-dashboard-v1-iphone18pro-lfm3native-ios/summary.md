| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |
|---|---|---|---|---|---|---|
| litert-lm | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | native-benchmark-1024x256 | 65.4 | 65.3 | 4 | nominal |
| litert-lm-cpu | litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048 | native-benchmark-1024x256 | 46.9 | 43.3 | 4 | nominal |
| mlx-swift | mlx-community/Qwen3-0.6B-4bit | short-chat | 220.0 | 214.1 | 3 | nominal |
