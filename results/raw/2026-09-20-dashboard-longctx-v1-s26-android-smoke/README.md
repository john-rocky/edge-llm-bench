# 2026-09-20-dashboard-longctx-v1-s26-android-smoke

Initial test of the S26 long-context benchmark setup (2026-09-20, `matrices/dashboard-longctx-v1-android-s26-smoke.cells`, one round, seven launches): a reference benchmark, Qwen3-0.6B `dynamic_wi4b32` on LiteRT-LM cpu / gpu at allocations 2304 and 8192, llama.cpp at 2304 and 8192. The `litert_lm_advanced_main` logs confirmed the allocated context size and 1,986 prompt tokens, with two iterations per launch. They also showed a GPU text failure: all four GPU records decode to `]` / `]].` repeated.

Each check has 1 sample. The records under `probe-records/` include one log per launch and the decoded text of every LiteRT iteration. The benchmark summary excludes these records. For the findings and the resulting `exclude=s26-gpu-garbage-text-at-2k-prefill` rows, see `results/raw/2026-09-20-dashboard-longctx-v1-s26-android-gemmae2b/NOTES.md`.
