# 2026-09-20-dashboard-longctx-v1-s26-android-gpudiag

GPU text quality check for the S26 long-context benchmark (2026-09-20, `matrices/dashboard-longctx-v1-android-s26-gpudiag.cells`, four GPU launches at allocation 2304): Qwen3-0.6B wi4b32 short-chat (readable), Gemma 4 E2B short-chat and long prompt (readable, on-task), Qwen3-1.7B wi4b32 long prompt (256 newline tokens).

Each check has 1 sample. The records under `probe-records/` include one log per launch and the decoded text of every LiteRT iteration. The benchmark summary excludes these records. For the findings and the resulting `exclude=s26-gpu-garbage-text-at-2k-prefill` rows, see `results/raw/2026-09-20-dashboard-longctx-v1-s26-android-gemmae2b/NOTES.md`.
