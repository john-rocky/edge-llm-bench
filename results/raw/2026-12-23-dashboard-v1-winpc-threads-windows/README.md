# 2026-12-23: Qwen3 0.6B on LiteRT-LM's CPU at 4, 8 and 16 threads on Windows

The 1,024 / 256 token task on LiteRT-LM v0.21.0, three runs per count, from 16:17 to 16:26 JST. The row at 4 threads passes no
thread flag: 4 is the engine's own default. The other two pass `--num_cpu_threads=8` and `--num_cpu_threads=16`, and their
records carry the names `litert-lm-cpu-threads8` and `litert-lm-cpu-threads16`. Each log states the count it ran with
(`number_of_threads`).

The three rows are one set of runs and compare with each other only. They ran one after the other, 4, then 8, then 16, not
in turn.

The first launch had an SSH connection and 18.5 MB of network traffic inside. It is in `disturbed/` and was made again, so
all nine recorded runs are undisturbed. In `host-logs/week.log` two lines name a file without its folder.
