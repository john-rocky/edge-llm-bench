# Other work beside a launch on an M4 Max: two and eight busy processes, one on the CPU

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-24, 16:23 to 16:34 JST. A trial: its passes compare with each other only. No page and no table of rows reads this folder.

Every pass has 1,024 prompt tokens and 256 reply tokens, with 2,048 tokens of context. Inside one launch the passes ran in turns beside no added work and beside two or eight busy processes (one or eight on the CPU), so each engine is compared with itself in the same process.

The speeds are medians over the passes. "Slower" is how much faster the median without added work is; "at most" is the slowest single pass against the median without added work of its own launch.

**On the GPU**

| Model | Engine | Added processes | Passes | Prompt, tok/s | Slower, % (at most) | Reply, tok/s | Slower, % (at most) |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | LiteRT-LM | none | 12 | 10,892 |  | 406 |  |
| Qwen3 0.6B | LiteRT-LM | 2 | 12 | 10,717 | 1.6 (2.0) | 373 | 8.9 (10.0) |
| Qwen3 0.6B | LiteRT-LM | 8 | 12 | 10,495 | 3.8 (6.0) | 323 | 25.6 (27.7) |
| Qwen3 0.6B | MLX | none | 12 | 11,773 |  | 382 |  |
| Qwen3 0.6B | MLX | 2 | 12 | 11,522 | 2.2 (3.4) | 357 | 7.1 (10.1) |
| Qwen3 0.6B | MLX | 8 | 12 | 11,174 | 5.4 (22.0) | 303 | 26.2 (39.5) |
| Qwen3 0.6B | llama.cpp | none | 12 | 10,242 |  | 370 |  |
| Qwen3 0.6B | llama.cpp | 2 | 12 | 10,056 | 1.8 (2.0) | 351 | 5.5 (6.6) |
| Qwen3 0.6B | llama.cpp | 8 | 12 | 9,795 | 4.6 (6.8) | 305 | 21.4 (29.7) |
| Gemma 4 12B | LiteRT-LM | none | 4 | 581 |  | 49.3 |  |
| Gemma 4 12B | LiteRT-LM | 2 | 4 | 573 | 1.3 (1.8) | 44.8 | 10.0 (10.5) |
| Gemma 4 12B | LiteRT-LM | 8 | 4 | 559 | 4.0 (4.1) | 37.9 | 29.9 (30.9) |
| Gemma 4 12B | MLX | none | 4 | 582 |  | 54.9 |  |
| Gemma 4 12B | MLX | 2 | 4 | 577 | 0.7 (0.8) | 49.9 | 10.0 (10.5) |
| Gemma 4 12B | MLX | 8 | 4 | 572 | 1.6 (1.7) | 41.2 | 33.0 (33.5) |

**On the CPU** (one launch each)

| Model | Engine | Added processes | Passes | Prompt, tok/s | Slower, % (at most) | Reply, tok/s | Slower, % (at most) |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | LiteRT-LM | none | 2 | 907 |  | 71.0 |  |
| Qwen3 0.6B | LiteRT-LM | 1 | 2 | 900 | 0.7 (0.8) | 70.9 | 0.2 (0.2) |
| Qwen3 0.6B | LiteRT-LM | 8 | 2 | 759 | 19.4 (22.0) | 45.8 | 55.1 (62.1) |
| Qwen3 0.6B | llama.cpp | none | 2 | 86.6 |  | 52.0 |  |
| Qwen3 0.6B | llama.cpp | 1 | 2 | 86.2 | 0.5 (0.7) | 51.7 | 0.5 (0.9) |
| Qwen3 0.6B | llama.cpp | 8 | 2 | 44.0 | 96.7 (99.4) | 20.1 | 158.7 (166.0) |

- **What it shows.** On the GPU the added work slowed the reply more than the prompt in every pass. Two processes made single replies 4.8 to 10.5 % slower, eight 18 to 39 %. The medians lost 5.5 to 8.9 % and 21 to 26 % with Qwen3 0.6B, 10.0 % and 30 to 33 % with Gemma 4 12B.
- **The added work.** Python processes of `added_work.py`. Every second one copied a block of 32 MB from one place in memory to another without a pause; the others only multiplied whole numbers. Two processes are one of each kind, eight are four of each. The one process on the CPU only multiplied. The trial does not tell which kind cost what. What other programs cost beside launches of this repository stands in `methodology/fairness-rules.md`, under "A real gap".
- **The Mac was not idle.** In the 8 seconds of rest before each launch, other programs kept about 1.9 (median of 83 readings, 1.0 to 4.6) of the 16 cores busy. How much they took during a pass is not known: the log has the whole Mac only. So no launch here counts as quiet, and the trial is no line of `devices/beside-cost.tsv`.
- **Order of the passes.** The first pass of a launch does not count. Then the number of added processes was 0 8 8 2 2 0 (A) or 0 2 2 8 8 0 (B). Launches 2 to 7 ran A B A, 18 passes; launches 9 and 10 ran A, 11 and 12 B; launches 14 and 15 ran 0 8 8 1 1 0. Launches 1, 8 and 13 only built LiteRT-LM's weight cache.
- **Files.** `passes.tsv` has every counted pass with its number of added processes. `records/` has what the program wrote, first passes included. `whole-mac.tsv` has the busy cores of the whole Mac about once a second, with the engine and the added work in them.
- **Programs.** LiteRT-LM v0.21.0 (`CLiteRTLM_mac.xcframework.zip`, sha256 `66eaa42dd57674203788a013d002fc6ac16da82a2608b84ebe25f98ac5da224e`), llama.cpp b13368 (`llama-b13368-xcframework.zip`; 8 threads on the CPU), MLX's Swift package 3.33.0 (`ca661dc6885f`), all called by this repository's command-line program.
- **Models.** [Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm](https://huggingface.co/litert-community/Qwen3-0.6B/blob/8d42ab5f1db14cad987fac57aeb17d070f9e180d/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm), [gemma-4-12B-it.litertlm](https://huggingface.co/litert-community/gemma-4-12B-it-litert-lm/blob/605165c0f60f56592983fdf2a4a46af608ff37a0/gemma-4-12B-it.litertlm), [mlx-community/Qwen3-0.6B-4bit](https://huggingface.co/mlx-community/Qwen3-0.6B-4bit/tree/73e3e38d981303bc594367cd910ea6eb48349da8), [mlx-community/gemma-4-12B-it-4bit](https://huggingface.co/mlx-community/gemma-4-12B-it-4bit/tree/73bcf09092aa277861d5a191b989b666f7f32e8f), [Qwen3-0.6B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf).
