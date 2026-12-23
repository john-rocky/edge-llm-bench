# 2026-12-23: 25 short-chat rows on Windows, 10 of them set aside

The rows of `matrices/dashboard-windows-v1.cells` that use neither the Intel GPU nor the NPU, runs=3, from 08:27 to 09:34
JST, on LiteRT-LM v0.21.0 and llama.cpp b13368. The files named `*.jsonl.quarantine-*` hold a row's records as they were
written; `scripts/build_summary.py` does not read them, so those rows keep their earlier figure until they are taken again (`2026-12-23-windows-repeat`).

On the CPU each engine ran at its own default thread count: LiteRT-LM 4, llama.cpp 16. llama.cpp's CPU logs print no count
on this task; 16 is what its GPU rows here and its CPU rows in `2026-12-23-windows-native` print.

## Set aside: something else ran beside the row (`.quarantine-busy-host`)

A run counts as disturbed when an SSH connection opened between its start and its end (`conditions.sshConnections`), or
when Windows' search indexer used CPU in the one-second sample taken before or after it (`SearchIndexer` in
`hostBefore.topProcesses` or `hostAfter.topProcesses`; the seconds are the CPU time in each sample). A row with two or more
disturbed runs of its three is set aside. The rule reads what ran beside a run and never its speed. The last
connection inside a run opened at 09:30:38 JST.

| row | run 1 | run 2 | run 3 |
|---|---|---|---|
| Qwen3 0.6B `litert-lm-cpu` | 1 SSH connection, SearchIndexer 0.14 s and 0.11 s | SearchIndexer 0.09 s and 0.19 s | SearchIndexer 0.05 s and 0.22 s |
| Qwen3 0.6B `litert-lm-gpu` | SearchIndexer 0.16 s and 0.11 s | SearchIndexer 0.11 s and 0.22 s | 1 SSH connection, SearchIndexer 0.06 s |
| Qwen3 0.6B `llama.cpp` | SearchIndexer 0.08 s and 0.14 s | SearchIndexer 0.12 s and 0.16 s | 1 SSH connection, SearchIndexer 0.19 s and 1.2 s |
| Qwen3 0.6B `llama.cpp-gpu` | 4 SSH connections, SearchIndexer 0.11 s and 0.25 s | SearchIndexer 0.16 s and 0.16 s | SearchIndexer 0.22 s and 0.11 s |
| Qwen3 0.6B `llama.cpp-cuda` | SearchIndexer 0.25 s and 0.12 s | SearchIndexer 0.23 s | SearchIndexer 0.16 s |
| Qwen3 1.7B `litert-lm-cpu` | 1 SSH connection | none | 6 SSH connections |
| Gemma 4 E2B `litert-lm-gpu` | 1 SSH connection | 1 SSH connection | none |
| Qwen3 4B `litert-lm-cpu` | 15 SSH connections | 4 SSH connections | 4 SSH connections |
| Gemma 4 E4B `litert-lm-gpu` | none | SearchIndexer 0.12 s | 1 SSH connection |
| Gemma 4 E4B `llama.cpp-gpu` | SearchIndexer 0.12 s | 2 SSH connections | none |

34 of the 75 runs were disturbed. By the same rule 3 of the 93 runs of `2026-11-10-windows-qos-*` were, and none of its 31
rows had two.

## Counted again: the prompt speed of llama.cpp's Vulkan build

Qwen3 1.7B, Qwen3 4B and Gemma 4 E2B on `llama.cpp-gpu` were first set aside because the prompt speed of a new process had
fallen: 108 to 136 tok/s, against 390 to 1035 tok/s in November on b11721. The figures are right, and these rows count. The
cause was looked for with Qwen3 0.6B's row (19 prompt tokens, the same flags), four builds in turn on this machine at 11:48
JST:

| build | prompt, second and third process | decode |
|---|---|---|
| b11721 | 11.9 and 16.0 ms | 476 to 488 tok/s |
| b13264 | 12.6 and 14.1 ms | 472 to 475 tok/s |
| b13265 | 130.2 and 159.1 ms | 452 to 492 tok/s |
| b13368 | 134.0 and 135.1 ms | 478 to 489 tok/s |

The step lies between b13264 and b13265, which are one commit apart: ggml-org/llama.cpp d6d4bb970 (#33639), "vulkan: compile
shaders on demand with shaderc". Since then a process compiles its shaders when it first needs them. It is a cost of a new
process's first prompt only: five prompts in one process read about 5000 to 6400 tok/s from the second or third on, on all
four builds. Only Qwen3 0.6B was run on the four builds; the other models show the same fall between b11721 and b13368.

The logs of these runs are in [`vulkan-first-prompt/`](vulkan-first-prompt/), and `job.log` there has each command. v00 to
v11 are the four builds in turn, three processes each; v12 and v13 leave out llama-cli's warm-up (b13368 and b13264); v14 to
v17 are the five prompts in one process.
