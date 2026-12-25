# Qwen3-1.7B GPU short-chat on DDP m1q-36 with main-16ab54914 and v0.18.0

Values only. Each row covers three runs in one DDP session on one lab unit. Pool only within that row. Rows by `r2/matrix.py` and, for the second main-16ab54914 row (session-4b77de16, results/raw/2026-10-16-ddp-buildref-m1q-36-b-android/), by `r5/matrix_b.py` (the same method): the main-16ab54914 rows from the records of `results/raw/2026-10-16-ddp-buildref-<id>-android/` through `scripts/build_summary.build_device()` in a temp tree (`results/summary/` on disk untouched); the v0.18.0 rows = the committed `results/summary/device-runs.csv` rows of `results/raw/2026-10-15-ddp-slice-<id>-android/`. Pooled = `render_leaderboard.arm_row` of each row's own runs: run 1 (firstEver) is outside the pool, and every Android run is a cold process, so the decode value is `cold_median`.

| cell | engine (label, commit) | device (id, ro.product.model, serial) | session | run 1: decode / prefill tok/s, peak MB, flags | run 2 | run 3 | pooled (arm_row): decode cold_median (n) / prefill median / peak MB median (n) / capped counted |
|---|---|---|---|---|---|---|---|
| Qwen3-1.7B GPU short-chat (wi4b32, runs=3) | main-16ab54914 (16ab5491492f21722aea7b6440ecb797c2e25031) | m1q-36, SM-S942U1, 6dadd82c4e9161266b7abdb455d7f8216ba99af577234805e61610c2c4528625 | session-0214b9f1 | 36.7 / 364.25†, 882.9, cpu-capped, cpu-capped-at-start, gpuCache not-loaded, firstEver | 37.47 / 364.19†, 1035.3, cpu-capped, cpu-capped-at-start, gpuCache loaded | 37.71 / 341.12†, 1035.1, cpu-capped, cpu-capped-at-start, gpuCache loaded | 37.59 (2) / 352.65† / 1035.2 (2) / 2 (max fall 53 %) |
| Qwen3-1.7B GPU short-chat (wi4b32, runs=3) | main-16ab54914 (16ab5491492f21722aea7b6440ecb797c2e25031) | m1q-36, SM-S942U1, e1a4fd8142848902c7b6d2d9051e8fb23523f4d0678b20dfcb550ff1598ca7aa | session-4b77de16 | 37.25 / 365.25†, 1044.8, cpu-capped, cpu-capped-at-start, gpuCache not-loaded, firstEver | 37.95 / 362.06†, 976.8, cpu-capped, cpu-capped-at-start, gpuCache loaded | 37.76 / 361.09†, 1021.5, cpu-capped, cpu-capped-at-start, gpuCache not-loaded | 37.86 (2) / 361.57† / 999.1 (2) / 2 (max fall 34 %) |
| Qwen3-1.7B GPU short-chat (wi4b32, runs=3) | v0.18.0 (tag commit b2f686e2ed4718fb84ec398a61dd59ca0f0aff27) | m1q-36, SM-S942U1, 8390dbbf87203ab9b91480144ac1184281ae9ba08afcc2280a2f5dffad77caf2 | session-9002dfea | 37.44 / 80.95, 977.3, cpu-capped, cpu-capped-at-start, gpuCache not-loaded, firstEver | 38.19 / 84.35, 1036.1, cpu-capped, cpu-capped-at-start, gpuCache loaded | 37.89 / 82.42, 1036.1, cpu-capped, cpu-capped-at-start, gpuCache loaded | 38.04 (2) / 83.38 / 1036.1 (2) / 2 (max fall 43.7 %) |

Each session used a different unit, so a difference between rows cannot be attributed to the build alone.

† The original parser kept the last prefill rate. With main-16ab54914 this is the second turn (150 tokens), with v0.18.0 the only turn (19 tokens). See turn 1 below.

## BenchmarkInfo turns per run (`ddp-out/run<i>.engine.txt`; `r2/turns.py` → `r2/turns.md`)

| row | run | prefill turns: tokens in ms = tok/s | decode: tokens = tok/s | TTFT s | Init Executor ms | printed reply: Qwen3 tokens, first words |
|---|---|---|---|---|---|---|
| m1q-36 main-16ab54914 | 1 | turn 1: 19 in 227.85 = 83.39; turn 2: 150 in 411.81 = 364.25 | 849 = 36.7 | 0.26 | 8234.51 | 147, "On-device AI é quando o computador …" |
| m1q-36 main-16ab54914 | 2 | turn 1: 19 in 228.6 = 83.12; turn 2: 150 in 411.87 = 364.19 | 849 = 37.47 | 0.26 | 6115.54 | 147, "On-device AI é quando o computador …" |
| m1q-36 main-16ab54914 | 3 | turn 1: 19 in 226.44 = 83.91; turn 2: 150 in 439.73 = 341.12 | 849 = 37.71 | 0.25 | 5958.77 | 147, "On-device AI é quando o computador …" |
| m1q-36 main-16ab54914 (round 5, e1a4fd8142848902c7b6d2d9051e8fb23523f4d0678b20dfcb550ff1598ca7aa) | 1 | turn 1: 19 in 230.92 = 82.28; turn 2: 150 in 410.68 = 365.25 | 849 = 37.25 | 0.26 | 7759.74 | 147, "On-device AI é quando o computador …" |
| m1q-36 main-16ab54914 (round 5, e1a4fd8142848902c7b6d2d9051e8fb23523f4d0678b20dfcb550ff1598ca7aa) | 2 | turn 1: 19 in 224.06 = 84.8; turn 2: 150 in 414.29 = 362.06 | 849 = 37.95 | 0.25 | 6266.81 | 147, "On-device AI é quando o computador …" |
| m1q-36 main-16ab54914 (round 5, e1a4fd8142848902c7b6d2d9051e8fb23523f4d0678b20dfcb550ff1598ca7aa) | 3 | turn 1: 19 in 232.34 = 81.78; turn 2: 150 in 415.41 = 361.09 | 849 = 37.76 | 0.26 | 7492.72 | 147, "On-device AI é quando o computador …" |
| m1q-36 v0.18.0 | 1 | turn 1: 19 in 234.71 = 80.95 | 536 = 37.44 | 0.26 | 8071.24 | 118, "On-device AI is like having a …" |
| m1q-36 v0.18.0 | 2 | turn 1: 19 in 225.24 = 84.35 | 536 = 38.19 | 0.25 | 6059.35 | 118, "On-device AI is like having a …" |
| m1q-36 v0.18.0 | 3 | turn 1: 19 in 230.52 = 82.42 | 536 = 37.89 | 0.26 | 5858.56 | 118, "On-device AI is like having a …" |

## Notes

- Turn 2 of main-16ab54914 has the printed reply’s Qwen3 token count plus three (147 + 3 = 150).
- The decode rates cover 849 tokens on main-16ab54914 and 536 on v0.18.0. The printed replies hold 147 and 118 tokens respectively.
- Both m1q-36 units running main-16ab54914 answered in Portuguese.
- Engines: v0.18.0 = tag commit b2f686e2e (2026-10-06); main-16ab54914 = 16ab5491492f (2026-10-15T22:43:05-07:00). The two have diverged: main holds 180 commits after the merge base b8a4e4c81, v0.18.0 holds 4 release-branch commits main does not (`r2/compare.txt`, GitHub compare API).
- The rows use the same Qwen3-1.7B file, short-chat prompt and GPU backend.
- m1q-36 runs carry `cpu-capped` and `cpu-capped-at-start` on both engines; litert-lm-gpu is a `CPU_CAP_EXEMPT_ARMS` arm, so they pool, counted, with the largest fall among the pooled runs (main-16ab54914 run 3: policy6 2227.2 / 4742.4 MHz; v0.18.0 run 2: policy6 2668.8 / 4742.4 MHz).
- Raw-log structure, run 1 of each row (`r2/log-lines.txt`): GPU delegate `LITERT_CL` 994/994 (prefill_128), 994/994 (prefill_1024), 936/936 (decode), 1 partition each; `RegisterAccelerator` LiteRT GPU ×3 and CpuAccelerator ×3; NPU-not-found warnings ×3; E / F lines 0; `Invalid decode` 0; the same set of log sources in both engines (only their line numbers moved).
