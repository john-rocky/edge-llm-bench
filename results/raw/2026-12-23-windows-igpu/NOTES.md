# 2026-12-23: six short-chat rows on the Intel GPU and the NPU, one of them set aside

The `adapter=igpu` rows and the NPU row of `matrices/dashboard-windows-v1.cells`, runs=3, from 09:36 to 09:53 JST, on
LiteRT-LM v0.21.0. The file named `*.jsonl.quarantine-busy-host` holds a row's records as they were written;
`scripts/build_summary.py` does not read it, so that row keeps its earlier figure until it is taken again. The rule is the
one in `2026-12-23-windows/NOTES.md`: a row is set aside when two or more of its three runs had an SSH connection open
between their start and their end, or Windows' search indexer busy beside them.

| row | run 1 | run 2 | run 3 |
|---|---|---|---|
| Qwen3 4B `litert-lm-gpu-igpu` | none | 7 SSH connections | 1 SSH connection |

6 of the 18 runs were disturbed, all by SSH connections; the last one inside a run opened at 09:53:12 JST.
