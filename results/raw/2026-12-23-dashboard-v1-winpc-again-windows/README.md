# 2026-12-23: 8 rows of the 1,024 / 256 token task on Windows, 4 of them whole

The eight rows that `2026-12-23-windows-native` and `2026-12-23-windows-native-igpu` set aside, started a second time, from
15:17 to 15:52 JST, on LiteRT-LM v0.21.0 and llama.cpp b13368. The job ran with `-Undisturbed` (`windows/run_job.ps1`): a
launch that an SSH connection fell into goes to `disturbed/` and is made again, and only a row whose three runs are all
undisturbed gets records.

Whole, with records: Gemma 4 E2B on `litert-lm-cpu` and `litert-lm-gpu-igpu`, Gemma 4 E4B on `litert-lm-cpu` and
`llama.cpp-cuda`.

## Missing: four rows without three undisturbed runs

| row | undisturbed runs | what happened to the others |
|---|---|---|
| Qwen3 1.7B `litert-lm-cpu` | 2 of 3 | run 2 had an SSH connection inside; when it was to be made again, Windows' search indexer was at work |
| Gemma 4 E4B `llama.cpp` | 2 of 3 | run 2: the decode launch was made three times, with 11, 3 and 1 SSH connections inside; the prefill launch was put off while the search indexer was at work |
| Qwen3 4B `llama.cpp` | 2 of 3 | the decode launches of runs 1 and 2 had one SSH connection inside each and were made again; run 3 did not start |
| Qwen3 4B `litert-lm-cpu` | 0 of 3 | did not start |

The cause is SSH connections to the PC while the list ran: 8 of its 33 launches had one inside, and those launches took 8
minutes of engine time. The job ended at 15:52, and what was still open was left out.

Two more tries the same afternoon made none of the four whole. Over all four lists of that afternoon,
`2026-12-23-dashboard-v1-winpc-threads-windows` included, 21 of 68 launches had an SSH connection inside. The four rows give
no number until they are taken again. The logs of their finished runs are in `host-logs/`.

On the CPU LiteRT-LM ran at its own default thread count, 4. In `host-logs/week.log` two lines name a file without its folder.
