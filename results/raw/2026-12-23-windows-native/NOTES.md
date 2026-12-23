# 2026-12-23: 25 rows of the 1,024 / 256 token task on Windows, 7 of them set aside

The rows of `matrices/dashboard-windows-native-v1.cells` that do not use the Intel GPU, runs=3, from 09:54 to 11:21 JST, on
LiteRT-LM v0.21.0 and llama.cpp b13368. The files named `*.jsonl.quarantine-busy-host` hold a row's records as they were
written; `scripts/build_summary.py` does not read them. These rows have no earlier figure, so they stay empty until they
are taken again. The rule is the one in `2026-12-23-windows/NOTES.md`: a row is set aside when two or more of its three
runs had an SSH connection open between their start and their end, or Windows' search indexer busy beside them. It never
looks at the speed. A llama.cpp run is two launches here, and a connection in either counts.

On the CPU each engine ran at its own default thread count: LiteRT-LM 4, llama.cpp 16.

| row | run 1 | run 2 | run 3 |
|---|---|---|---|
| Gemma 4 E2B `litert-lm-cpu` | 8 SSH connections | 2 SSH connections | none |
| Qwen3 1.7B `litert-lm-cpu` | none | 12 SSH connections | 9 SSH connections |
| Qwen3 4B `litert-lm-cpu` | 7 SSH connections | none | 1 SSH connection |
| Qwen3 4B `llama.cpp` | 22 SSH connections | 3 SSH connections | 1 SSH connection |
| Gemma 4 E4B `litert-lm-cpu` | 1 SSH connection | 1 SSH connection | none |
| Gemma 4 E4B `llama.cpp` | 1 SSH connection | none | 16 SSH connections |
| Gemma 4 E4B `llama.cpp-cuda` | 4 SSH connections | 3 SSH connections | none |

20 of the 75 runs were disturbed, all by SSH connections; the last one inside a run opened at 11:16 JST.
