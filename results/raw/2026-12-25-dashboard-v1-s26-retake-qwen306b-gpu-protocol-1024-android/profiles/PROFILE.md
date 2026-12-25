# Where the time goes

One page a row. The speed is the control run's; a run with a profiler on is never a speed result.

| row | decode tok/s | where decode time goes | page |
|---|---|---|---|
| litert-lm-gpu_litert-community_Qwen3-0.6B_Qwen3-0.6B_dynamic_wi4b32_afp32_native-benchmark-1024x256_ctx2048 | 105.6 | 57 % of decode time, by the engine's own timers, is spent multiplying with the model's weights. | [litert-lm-gpu_litert-community_Qwen3-0.6B_Qwen3-0.6B_dynamic_wi4b32_afp32_native-benchmark-1024x256_ctx2048/profile.html](litert-lm-gpu_litert-community_Qwen3-0.6B_Qwen3-0.6B_dynamic_wi4b32_afp32_native-benchmark-1024x256_ctx2048/profile.html) |
