# 2026-12-23: five rows of the 1,024 / 256 token task on the Intel GPU, one of them set aside

The `adapter=igpu` rows of `matrices/dashboard-windows-native-v1.cells`, runs=3, from 11:22 to 11:34 JST, on LiteRT-LM
v0.21.0. The file named `*.jsonl.quarantine-busy-host` holds a row's records as they were written;
`scripts/build_summary.py` does not read it, and the row stays empty until it is taken again. The rule is the one in
`2026-12-23-windows/NOTES.md`.

| row | run 1 | run 2 | run 3 |
|---|---|---|---|
| Gemma 4 E2B `litert-lm-gpu-igpu` | 1 SSH connection | 7 SSH connections | none |

2 of the 15 runs were disturbed, both by SSH connections; the last one opened at 11:25 JST.
