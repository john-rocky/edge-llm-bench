# MLX's Swift package on a Mac: 3.31.4 beside 3.33.0

Mac Studio (M4 Max), 2026-12-27. A trial of releases: its launches compare with each other only. No page and no table of rows reads this folder.

Middle of the counted passes of each launch, then the mean of three launches a side:

| model | task | 3.33.0: prompt, reply tok/s | 3.31.4: prompt, reply tok/s | whole task, 3.33.0 | 3.31.4 |
|---|---|---|---|---|---|
| Qwen3 0.6B | 1,024 / 256 | 11,770, 383.1 | 9,869, 469.4 | 0.756 s | 0.649 s |
| Qwen3 0.6B | 1K text | 10,241, 365.5 | 9,943, 443.0 | 0.833 s | 0.714 s |
| Qwen3 0.6B | short chat | 1,294, 515.1 | 1,342, 567.9 | 0.262 s | 0.239 s |
| Qwen3 1.7B | 1,024 / 256 | 4,435, 254.7 | 3,824, 288.9 | 1.236 s | 1.154 s |
| Qwen3 1.7B | 1K text | 4,072, 247.1 | 3,930, 283.7 | 1.369 s | 1.247 s |
| Qwen3 1.7B | short chat | 881, 309.1 | 873, 327.2 | 0.436 s | 0.413 s |
| Qwen3 4B | 1,024 / 256 | 1,713, 139.4 | 1,583, 148.4 | 2.434 s | 2.372 s |
| Qwen3 4B | 1K text | 1,597, 136.2 | 1,578, 146.2 | 2.729 s | 2.611 s |
| Qwen3 4B | short chat | 525, 159.3 | 453, 163.4 | 0.840 s | 0.825 s |
| Gemma 4 E2B | 1,024 / 256 | 9,434, 183.3 | 3,824, 180.8 | 1.505 s | 1.684 s |
| Gemma 4 E2B | 1K text | 8,767, 183.4 | 6,717, 180.8 | 1.524 s | 1.586 s |
| Gemma 4 E2B | short chat | 748, 195.0 | 592, 195.9 | 0.684 s | 0.687 s |

- **3.31.4 against 3.33.0:** the whole task took 9 to 14 % less time with Qwen3 0.6B, 5 to 9 % less with 1.7B and 2 to 4 % less with 4B. With Gemma 4 E2B it took 0.5 to 12 % more. The rows of the Mac stay on 3.33.0, because one release runs all models.
- **Order of the launches**, for each model and task: 3.33.0, 3.31.4, 3.31.4, 3.33.0, 3.33.0, 3.31.4, with about 20 seconds between them. Every launch makes one pass that does not count and then three that do. The first launch of each release with a new model does not count either. [`launches.tsv`](launches.tsv) has every pass.
- **Gemma 4 E2B** ran 3.33.0 with `MLX_SDPA_D512_MIN_KL=1000000`, as the rows of the Mac do.
- **What ran beside it:** a service of macOS used about one core from 14:11 or earlier until 14:24 or later, Tokyo time. Launches of both releases ran in that time.
- One program ran both: the bench's own, built once with each release of the package.

What ran:

| | commit or revision |
|---|---|
| mlx-swift-lm 3.33.0 | `ca661dc6885f8603e911746838b60d312439a368` |
| mlx-swift-lm 3.31.4 | `bd4b7434e6bdb588c7ef55706ff8904cb7fd4c57` |
| `mlx-community/Qwen3-0.6B-4bit` | `73e3e38d981303bc594367cd910ea6eb48349da8` |
| `mlx-community/Qwen3-1.7B-4bit` | `3b1b1768f8f8cf8351c712464f906e86c2b8269e` |
| `mlx-community/Qwen3-4B-4bit` | `4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25` |
| `mlx-community/gemma-4-e2b-it-4bit` | `238767527555cb75a05732a84dff5d6ba0dd6809` |
