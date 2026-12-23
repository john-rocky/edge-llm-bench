# llama.cpp b13368 on a Mac's GPU: `-ub 2048` against its own 512

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-23, 23:10 to 23:14 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

`llama-bench -p 1024 -n 256 -d 0,1024 -r 4`: 1,024 prompt tokens, and 256 reply tokens after a prompt of 1,024.

**Qwen3 1.7B, Q4_K_M**

| `-ub` | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| 512, its own | 4051, 4056 | 223.4, 218.4 | 1.40, 1.42 |
| 2048 | 4073, 4112 | 230.2, 213.2 | 1.36, 1.45 |

**Gemma 4 E2B, Q4_K_M**

| `-ub` | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| 512, its own | 7679, 8363 | 158.0, 156.5 | 1.75, 1.76 |
| 2048 | 8474, 8396 | 159.1, 152.9 | 1.73, 1.80 |

- **A number** is the median of passes 2 to 4 of one launch. The whole task is computed from the two speeds.
- **Order:** 512, 2048, 2048, 512 for each model, 10 seconds of rest between launches. Four more launches of the same series, two for each model, ran this repository's own Mac tool; they have nothing to do with `-ub` and are not in this folder.
- **The Mac was not idle.** `launches.tsv` gives its load average of the last minute before each launch, 15 to 27 on 16 cores: other programs worked beside the trial. The difference between the two settings is not larger than the one between two launches of the same setting.
- **Program:** `llama-bench` of [llama-b13368-bin-macos-arm64.tar.gz](https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-macos-arm64.tar.gz), sha256 `615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c`.
- **Models:** [Qwen3-1.7B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/blob/d7f544eead698dbd1f15126ef60b45a1e1933222/Qwen3-1.7B-Q4_K_M.gguf) and [gemma-4-E2B-it-Q4_K_M.gguf](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf).
- In the logs, `hub/` and `llama-b13368/` stand for folders of the computer.
