# MLX's Swift package on an iPhone: 3.31.4 beside 3.33.0

iPhone 18 Pro, iOS 27.2 beta 3, 2026-12-28. A trial of releases: its launches compare with each other only. No page and no table of rows reads this folder.

The middle of three launches a side. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three:

| model | task | 3.33.0: prompt, reply tok/s | 3.31.4: prompt, reply tok/s | whole task, 3.33.0 | 3.31.4 | 3.31.4 takes |
|---|---|---|---|---|---|---|
| Qwen3 1.7B | 1K text | 2,485, 83.1 | 2,532, 90.5 | 3.626 s | 3.365 s | -7.2 % |
| Gemma 4 E2B | 1,024 / 256 | 4,881, 66.5 | 2,318, 68.7 | 4.061 s | 4.168 s | +2.6 % |

- **3.31.4 against 3.33.0:** the whole task took 7.2 % less time with Qwen3 1.7B and 2.6 % more with Gemma 4 E2B, and in neither row do the launches of the two releases overlap. The rows of the iPhone stay on 3.33.0, because one release runs all models. A [trial on an M4 Max](../2026-12-27-mlx-swift-lm-3.31.4-m4max-gpu/) went the same way for the whole task.
- **What differs:** the reply is 9 % faster with Qwen3 1.7B and 3 % faster with Gemma 4 E2B. The prompt of Gemma 4 E2B takes about twice the time.
- **Gemma 4 E2B** ran as each release opens it in an app: `MLXVLM.Gemma4` and a prompt of 512 + 511 + 1 tokens with 3.33.0, `MLXLLM.Gemma4Model` and 512 + 512 with 3.31.4.
- **The whole task** is the time for the prompt plus the time for the reply, each from its speed, worked out for every pass.
- **Order:** For both models, 3.33.0 ran first in all three pairs of launches. The two models changed places from one pair of blocks to the next. Two launches start about two minutes apart. [`launches.tsv`](launches.tsv) has every launch.
- **Replies:** each release wrote the same text in all 12 passes of the 1K text, and the two releases wrote different ones. The task with fixed lengths keeps no text. [`replies.tsv`](replies.tsv) has the checksums.
- **Heat:** the thermal state that iOS reports was "nominal" at the start and at the end of every pass.
- One app ran both: the bench's own, built once with each release of the package. The 1K text ran greedily with a context of 2,048 tokens, the fixed lengths with 1,056, on both sides.

What ran:

| | commit or repository |
|---|---|
| mlx-swift-lm 3.33.0 | `ca661dc6885f8603e911746838b60d312439a368` |
| mlx-swift-lm 3.31.4 | `bd4b7434e6bdb588c7ef55706ff8904cb7fd4c57` |
| Qwen3 1.7B | `Qwen/Qwen3-1.7B-MLX-4bit` |
| Gemma 4 E2B | `mlx-community/gemma-4-e2b-it-4bit` |
