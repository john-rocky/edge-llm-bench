# Iteration 2 vs iteration 1 of the Android 1K launches (stored records, 2026-10-20)

## What a launch is

The dashboard's Android LiteRT-LM CPU and GPU rows of the 1K text task (`long-context-1024-gen256`)
run one `litert_lm_advanced_main` process per launch, with the task's prompt file and these flags
(`android/bench/run_cell.py` lines 686-694, `docs/dashboard-cells-v1.md` lines 598-605; the zero
token counts keep the real prompt):

```
./litert_lm_advanced_main --backend=<cpu|gpu> --model_path=<model> --input_prompt_file=<prompt>
  --max_num_tokens=2048 --max_output_tokens=256 --num_iterations=2 --async=false --benchmark
  --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 --use_session=false
```

One launch writes two records: iteration 1 is the first Conversation of the fresh process (`coldRun`
true), iteration 2 a fresh Conversation on the engine that process has already loaded (`coldRun`
false) (`run_cell.py` line 1562, `docs/dashboard-cells-v1.md` lines 624-626). The first launch per
model and backend on a phone builds the engine caches and is marked `firstEver` (`run_cell.py` lines
1439-1440); every later launch starts with the model file and the caches already on the phone. The
two iterations run back to back: the binary has no flag for a pause between them, and its iteration
loop inserts none (`results/raw/2026-10-09-ddp-s25ultra-gemma3-1b-warm/NOTES.md` lines 22-24).
Thermal state and the CPU clock-ceiling flag are read per launch, so both records of a launch carry
the same values (`run_cell.py` lines 1553-1561).

## How the pairs were formed

`tools/iteration_pairs.pl` reads `results/summary/device-runs.csv`, keeps the Android
`litert-lm-cpu` and `litert-lm-gpu` records of the 1K text task, and pairs the two records of each
launch by their shared timestamp. It drops cache builds, pairs missing prefill speeds and prompts shorter
than 1,000 tokens. The table shows the Galaxy S26 runs that the summary held on 2026-10-20 at 02:37 JST.
To update it from the current summary, run

```
perl tools/iteration_pairs.pl results/summary/device-runs.csv
```

Each row is one device, arm, model and LiteRT-LM version; the token columns read iteration 1 /
iteration 2, and `cpu_capped` lists the values found among the row's launches: `true` when a CPU
the engine ran on sat below its hardware clock maximum at some read during the launch, `false`
when the ceilings were read and none did, `-` when they were not read (Android records before
2026-10-07; `scripts/build_summary.py` lines 185-189, `methodology/fairness-rules.md` §13). It does
not show how far a ceiling fell.

## The table

| device | arm | model | engine version | pairs | prefill it1 median | prefill it2 median | prefill it2/it1 median [min-max] | decode it2/it1 median | prompt / gen tokens | cpu_capped |
|---|---|---|---|---:|---:|---:|---|---:|---|---|
| SM-S942Q | litert-lm-cpu | litert-community/Qwen3-0.6B | v0.16.0 | 2 | 247.8 | 214.2 | 0.86 [0.86-0.87] | 0.85 | 1339/1339 / 256/256 | - |
| SM-S942Q | litert-lm-cpu | litert-community/Qwen3-0.6B | v0.18.0 | 2 | 326.4 | 214.5 | 0.66 [0.65-0.66] | 0.80 | 1338/1338 / 256/256 | true |
| SM-S942Q | litert-lm-cpu | litert-community/Qwen3-1.7B | v0.16.0 | 2 | 258.8 | 217.1 | 0.84 [0.81-0.87] | 0.98 | 1338/1338 / 256/256 | - |
| SM-S942Q | litert-lm-cpu | litert-community/Qwen3-4B | v0.16.0 | 4 | 43.1 | 39.0 | 0.85 [0.76-0.99] | 1.00 | 1339/1339 / 256/256 | -;true |
| SM-S942Q | litert-lm-cpu | litert-community/gemma-4-E2B-it-litert-lm | v0.16.0 | 2 | 400.3 | 302.2 | 0.75 [0.71-0.80] | 0.81 | 1106/1106 / 256/256 | - |
| SM-S942Q | litert-lm-cpu | litert-community/gemma-4-E2B-it-litert-lm | v0.18.0 | 2 | 422.4 | 268.5 | 0.64 [0.63-0.64] | 0.73 | 1106/1106 / 256/256 | true |
| SM-S942Q | litert-lm-cpu | litert-community/gemma-4-E4B-it-litert-lm | v0.16.0 | 6 | 125.0 | 94.9 | 0.75 [0.68-0.80] | 1.06 | 1106/1106 / 106/106 | -;true |
| SM-S942Q | litert-lm-gpu | litert-community/Qwen3-0.6B | v0.16.0 | 2 | 1631.2 | 1639.9 | 1.01 [1.00-1.01] | 0.96 | 1339/1339 / 256/256 | - |
| SM-S942Q | litert-lm-gpu | litert-community/Qwen3-0.6B | v0.18.0 | 5 | 1888.8 | 1913.2 | 1.01 [1.01-1.02] | 1.06 | 1338/1338 / 256/256 | true |
| SM-S942Q | litert-lm-gpu | litert-community/Qwen3-1.7B | v0.16.0 | 2 | 975.3 | 983.1 | 1.01 [1.00-1.02] | 1.01 | 1338/1338 / 116/256 | - |
| SM-S942Q | litert-lm-gpu | litert-community/Qwen3-4B | v0.16.0 | 4 | 324.0 | 319.9 | 0.99 [0.58-0.99] | 0.96 | 1339/1339 / 256/256 | -;true |
| SM-S942Q | litert-lm-gpu | litert-community/gemma-4-E2B-it-litert-lm | v0.16.0 | 2 | 2570.4 | 3353.3 | 1.43 [1.01-1.85] | 0.93 | 1106/1106 / 256/256 | - |
| SM-S942Q | litert-lm-gpu | litert-community/gemma-4-E2B-it-litert-lm | v0.18.0 | 2 | 3400.5 | 3357.8 | 0.99 [0.98-1.00] | 1.04 | 1106/1106 / 256/256 | true |
| SM-S942Q | litert-lm-gpu | litert-community/gemma-4-E4B-it-litert-lm | v0.16.0 | 6 | 1025.4 | 1231.6 | 1.16 [0.90-1.37] | 0.97 | 1106/1106 / 256/256 | -;true |
| SM-S942U1 (DDP m1q-36) | litert-lm-cpu | litert-community/Qwen3-1.7B | v0.18.0 | 6 | 276.0 | 276.9 | 1.01 [0.76-1.09] | 0.98 | 1338/1338 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-cpu | litert-community/Qwen3-4B | v0.18.0 | 4 | 52.5 | 47.2 | 0.92 [0.88-0.94] | 0.99 | 1338/1338 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-cpu | litert-community/gemma-4-E2B-it-litert-lm | v0.18.0 | 4 | 364.1 | 382.3 | 1.05 [1.04-1.08] | 0.99 | 1106/1106 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-cpu | litert-community/gemma-4-E4B-it-litert-lm | v0.18.0 | 4 | 134.7 | 97.1 | 0.72 [0.71-0.73] | 0.94 | 1106/1106 / 106/106 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-gpu | litert-community/Qwen3-1.7B | v0.18.0 | 6 | 808.7 | 826.2 | 1.02 [1.00-1.03] | 1.05 | 1338/1338 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-gpu | litert-community/Qwen3-4B | v0.18.0 | 4 | 278.2 | 279.1 | 1.00 [0.99-1.01] | 1.03 | 1338/1338 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-gpu | litert-community/gemma-4-E2B-it-litert-lm | v0.18.0 | 4 | 2703.1 | 2825.2 | 1.05 [1.01-1.11] | 1.04 | 1106/1106 / 256/256 | true |
| SM-S942U1 (DDP m1q-36) | litert-lm-gpu | litert-community/gemma-4-E4B-it-litert-lm | v0.18.0 | 4 | 1020.9 | 1042.8 | 1.02 [1.00-1.05] | 1.03 | 1106/1106 / 256/256 | true |

The 22 rows above cover 79 pairs. Running the command on a later summary can change the count.

## Reading

For the seven attached Galaxy S26 CPU rows the median prefill ratios range from 0.64 to 0.86. The two v0.18.0 rows read 0.64 and 0.66. Keep the first and second passes separate.

## The clock ceiling during each iteration

Each stored launch log (`results/raw/<campaign>/app-path-android/*_run1.log`) holds, before the
line `===ENGINE_OUTPUT===`, the on-device sampler's `CPUMAX` lines: every cpufreq policy's
`scaling_max_freq` at launch and again whenever a value changed, between the `VmRSS` reads taken
every 0.5 s (`android/bench/run_cell.py` lines 909-952). The engine's timestamped log follows the
marker, with a `BenchmarkInfo` block per iteration giving its prefill and decode durations; the
record keeps only each policy's lowest read of the launch (`conditions.cpuMaxFreqMHz`), the log the
whole sequence. `tools/iteration_cap_timeline.pl` puts the two on one clock: sampler read k at
t0 + 1 s + k × period (t0 = the engine's first timestamped line, period = (engine lifetime − 1 s) /
number of reads, 0.50-0.52 s here), and iteration i's prefill window ending at its `BenchmarkInfo`
time minus its decode duration. `tools/iteration_cap_table.pl` prints the table below from that
output, the cache-build launches included (`first_ever` in the summary; the pairs table above drops
them). This table covers the attached Galaxy S26 as of 2026-10-20. The command below reads the matching tracked non-DDP `run1` logs in your checkout.

```
git ls-files 'results/raw/*/app-path-android/litert-lm-cpu_*_long-context-1024-gen256_*_run1.log' \
  | grep -v -- -ddp- | xargs perl tools/iteration_cap_timeline.pl | perl tools/iteration_cap_table.pl
```

| phone | model | engine | launch (UTC) | prefill it1 | prefill it2 | it2 / it1 | ceiling at it1 prefill start | lowest in it1 prefill | ceiling at it2 prefill start | lowest in it2 prefill | it2 prefill window |
|---|---|---|---|---:|---:|---:|---|---|---|---|---|
| Galaxy S26 | Qwen3-0.6B | v0.16.0 | 2026-10-06 06:12 | 256 | 234 | 0.91 | - | - | - | - | 50-56 s (no ceiling samples) |
| Galaxy S26 | Qwen3-0.6B | v0.16.0 | 2026-10-06 06:21 | 249 | 216 | 0.87 | - | - | - | - | 50-56 s (no ceiling samples) |
| Galaxy S26 | Qwen3-0.6B | v0.16.0 | 2026-10-06 06:38 | 247 | 213 | 0.86 | - | - | - | - | 49-56 s (no ceiling samples) |
| Galaxy S26 | Qwen3-0.6B | v0.18.0 | 2026-10-18 23:58 | 309 | 229 | 0.74 | 3628/4742* | 3513/4185 | 2496/2438 | 2227/2227 | 14-19 s |
| Galaxy S26 | Qwen3-0.6B | v0.18.0 | 2026-10-19 00:12 | 327 | 216 | 0.66 | 3628/4742* | 3628/3974 | 2496/2438 | 1996/1977 | 13-20 s |
| Galaxy S26 | Qwen3-0.6B | v0.18.0 | 2026-10-19 00:26 | 326 | 213 | 0.65 | 3628/4742* | 3513/4070 | 2227/2227 | 1996/1977 | 13-20 s |
| Galaxy S26 | Qwen3-1.7B | v0.16.0 | 2026-10-06 06:50 | 264 | 224 | 0.85 | - | - | - | - | 30-36 s (no ceiling samples) |
| Galaxy S26 | Qwen3-1.7B | v0.16.0 | 2026-10-06 07:04 | 259 | 209 | 0.81 | - | - | - | - | 31-38 s (no ceiling samples) |
| Galaxy S26 | Qwen3-1.7B | v0.16.0 | 2026-10-06 07:15 | 259 | 225 | 0.87 | - | - | - | - | 30-36 s (no ceiling samples) |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-06 08:21 | 44 | 38 | 0.87 | - | - | - | - | 124-160 s (no ceiling samples) |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-06 08:45 | 40 | 37 | 0.91 | - | - | - | - | 132-169 s (no ceiling samples) |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-06 08:59 | 55 | 42 | 0.76 | - | - | - | - | 108-140 s (no ceiling samples) |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-10 20:54 | 43 | 33 | 0.77 | 3628/4742 | 2227/2227 | 2227/2227 | 2227/2227 | 126-167 s |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-10 21:37 | 45 | 35 | 0.79 | 3628/4742 | 2227/2227 | 2227/2227 | 2227/2227 | 123-161 s |
| Galaxy S26 | Qwen3-4B | v0.16.0 | 2026-10-10 22:18 | 42 | 41 | 0.99 | 3628/4742 | 2227/2227 | 2227/2227 | 2227/2227 | 131-163 s |
| Galaxy S26 | gemma-4-E2B | v0.16.0 | 2026-10-06 07:34 | 356 | 276 | 0.78 | - | - | - | - | 11-15 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E2B | v0.16.0 | 2026-10-06 07:48 | 386 | 273 | 0.71 | - | - | - | - | 10-14 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E2B | v0.16.0 | 2026-10-06 07:59 | 415 | 331 | 0.80 | - | - | - | - | 10-13 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E2B | v0.18.0 | 2026-10-15 10:31 | 361 | 276 | 0.76 | 3628/4742* | 3628/4339 | 2899/2880 | 2227/2227 | 10-14 s |
| Galaxy S26 | gemma-4-E2B | v0.18.0 | 2026-10-15 10:37 | 423 | 269 | 0.64 | 3628/4742 | 3628/4185 | 2496/2438 | 2227/2227 | 12-16 s |
| Galaxy S26 | gemma-4-E2B | v0.18.0 | 2026-10-15 10:42 | 422 | 268 | 0.63 | 3628/4742 | 3628/4185 | 2496/2438 | 2227/2227 | 12-16 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-06 09:16 | 130 | 94 | 0.73 | - | - | - | - | 25-36 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-06 09:32 | 124 | 95 | 0.76 | - | - | - | - | 18-29 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-06 09:44 | 127 | 96 | 0.75 | - | - | - | - | 17-28 s (no ceiling samples) |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-10 23:04 | 129 | 104 | 0.80 | 3628/4742* | 3628/3859 | 2745/2668 | 2227/2227 | 16-26 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-10 23:40 | 132 | 98 | 0.74 | 3628/4742* | 3513/3974 | 2496/2438 | 2227/2227 | 16-27 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-11 00:15 | 119 | 95 | 0.80 | 3628/4742* | 2899/2880 | 2227/2227 | 2227/2227 | 17-29 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-13 22:43 | 119 | 95 | 0.79 | 3628/4742* | 2745/2668 | 2227/2227 | 2112/2112 | 17-29 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-13 23:19 | 126 | 85 | 0.68 | 3628/4742* | 2899/2880 | 2112/2112 | 1996/1977 | 16-29 s |
| Galaxy S26 | gemma-4-E4B | v0.16.0 | 2026-10-13 23:54 | 121 | 86 | 0.70 | 3628/4742 | 2496/2438 | 1996/1977 | 1996/1977 | 22-35 s |


\* = the prefill began before the sampler's first read at 1 s; the first read's value is shown. "no ceiling samples" = launches of 2026-10-06, before the sampler read the ceilings (runner commit e081d700, 2026-10-07).

- Galaxy S26, v0.18.0 (Gemma 4 E2B on 2026-10-15 and Qwen3-0.6B on 2026-10-18/19, three launches
  each): iteration 1's prefill began at the maximum, 3628/4742, and its lowest big-core read was
  3974-4339; iteration 2's began at 2227-2899 / 2227-2880 and bottomed at 1996-2227 / 1977-2227.
  Iteration 2 / iteration 1: 0.63-0.76 (0.74 and 0.76 are the two cache-build launches).
- Galaxy S26, v0.16.0 with ceiling lines (Qwen3-4B, three launches on 2026-10-10; Gemma 4 E4B, six
  on 2026-10-10/11 and 2026-10-13): Qwen3-4B's ceiling was down to 2227/2227 before iteration 1's
  prefill ended, and iteration 2's prefill ran at 2227/2227 throughout: 0.77, 0.79, 0.99, with
  iteration 2 at 33, 35 and 41 tok/s under the same ceiling. E4B's iteration 2 began at 1996-2745 /
  1977-2668: 0.68-0.80.
- Limits: the sampler reads `scaling_max_freq`, the ceiling the system sets, not the clock the cores
  ran at; Android's thermal status is read only at the start and end of a run; read placement is good
  to about one read (0.5 s), and less exact for v0.16.0, which prints `BenchmarkInfo` without a
  timestamp (the last timestamped line before it stands in); nothing here measures a pause between
  the two iterations (the binary has no flag for one).

## Related

- Galaxy S25 Ultra pool, 2026-10-09: three CPU sessions of Gemma 3 1B int4 through the LiteRT CLI,
  forced 1024-token prefill and 256-token decode, `--num-iterations 2`. In the process that starts
  with the caches present, iteration 1 prefilled at 332.3 tok/s (median of 3, 323.6-350.0) and
  iteration 2 at 310.5 (229.5-322.7) ([table-aligned.md](https://github.com/john-rocky/edge-llm-bench/blob/main/results/raw/2026-10-09-ddp-s25ultra-gemma3-1b-warm/table-aligned.md),
  first table, rows "measured (caches present)").
- Galaxy S25 Ultra pool, 2026-10-08: the Gemma 4 E2B sessions ran `--num-iterations 1 --warmup-runs 0
  --max-num-tokens 4096`. The CLI's first process builds the caches and the measured process runs
  one iteration with them present, so their prefill is the first prefill of a fresh process
  (`results/raw/2026-10-07-ddp-s25ultra-lm-v1/NOTES.md` line 219).
- In this snapshot the forced-1024 LiteRT-LM rows (`native-benchmark-1024x256`) used the default of one iteration. For a current launch check `--num_iterations` in the recorded command. The warm path in `run_cell.engine_command` sets it explicitly.
- For the current dashboard rule, see `headline_regime` in `scripts/render_leaderboard.py`.
  Compare the same regime for both sessions, including for prefill and time to first token.
