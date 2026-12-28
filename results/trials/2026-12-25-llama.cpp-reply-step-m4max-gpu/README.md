# Choosing the next token on the M4 Max GPU

Mac Studio (Mac16,9), 128 GB, macOS 27.0, 25 December 2026. Both programs ran llama.cpp b13368 with 1,024 prompt tokens and 256 reply tokens.
Unsloth files on the Hub were [Qwen3 1.7B Q4_K_M](https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/blob/d7f544eead698dbd1f15126ef60b45a1e1933222/Qwen3-1.7B-Q4_K_M.gguf) and [Gemma 4 E2B Q4_K_M](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf).

- P runs the app's greedy loop in `yardstick` with `--llama-native-benchmark 1024x256 --context-tokens 2048 --llama-swa-full off --runs 4`. The prompt gives the first token. The reply times 255 steps. Passes 2 to 4 count.
- B runs `llama-bench -p 1024 -n 256 -d 0,1024 -r 4 -o jsonl` with the default microbatch of 512. It feeds random tokens for 256 steps. Pair prompt repetitions 1 to 3 at depth zero with reply repetitions 2 to 4 at depth 1,024.
- All layers are on the GPU. P has 8 CPU threads and B 12, each program's own number.

[Launches](launches.tsv) ran P B B P P B B P for each model with 10 seconds of rest. Whole seconds per pass are 1,024 / prompt rate + 256 / reply rate.
Each launch gives the median of three passes for each column. Each cell gives the median of four launches (least to most).

| Model | Program | Prompt, tok/s | Reply, tok/s | Whole task, s |
|---|---|---:|---:|---:|
| Qwen3 1.7B | P | 4,070 (4,068–4,073) | 234.3 (232.5–236.6) | 1.344 (1.334–1.352) |
| Qwen3 1.7B | B | 4,074 (4,065–4,076) | 237.9 (235.8–240.4) | 1.327 (1.317–1.337) |
| Gemma 4 E2B | P | 8,418 (8,399–8,426) | 160.2 (158.5–162.0) | 1.720 (1.702–1.737) |
| Gemma 4 E2B | B | 8,429 (8,319–8,452) | 162.2 (160.9–164.8) | 1.702 (1.675–1.712) |

B's median reply rate was 1.5 % higher for Qwen3 and 1.3 % higher for Gemma 4. A separate probe ran both kinds of step by turns.
Timing the choice alone gave 0.071 ms per step for Qwen3 and 0.122 ms for Gemma 4 (medians of three passes after warm-up).
