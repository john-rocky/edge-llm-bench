# MLX with Gemma 4 on a Mac's GPU: one variable for heads of 512, and MLX 0.33.0

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-25, 05:31 to 05:55 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | MLX's Swift package (mlx-swift-lm 3.33.0 on mlx-swift 0.33.0), its own prompt step |
| F | the same with `MLX_SDPA_D512_MIN_KL=1000000`: the attention path of before MLX 0.32.3 |
| C | MLX's Python package (mlx-lm 0.32.2 on MLX 0.32.5) |
| G | the same with `MLX_SDPA_D512_MIN_KL=1000000` |
| E | mlx-lm 0.32.2 on MLX 0.33.0 |

**Whole task, s, and reply, tok/s**

| model | setting | 1,024 / 256: whole | reply | 1K text: whole | reply |
|---|---|---|---|---|---|
| Gemma 4 26B A4B | A | 2.958, 2.974 | 109.1, 108.3 | 3.079, 3.079 | 108.4, 108.5 |
| | F | 2.799, 2.813 | 116.9, 116.2 | 2.907, 2.908 | 116.8, 116.7 |
| | G | 2.734, 2.729 | 119.6, 119.9 | 2.814, 2.819 | 119.5, 119.2 |
| | E | 2.660, 2.679 | 124.5, 123.5 | 2.745, 2.744 | 124.2, 124.3 |
| Gemma 4 E2B | F | 1.500, 1.502 | 184.0, 184.0 | 1.517, 1.516 | 184.4, 184.7 |
| | G | 1.510, 1.511 | 183.6, 183.5 | 1.529, 1.531 | 183.1, 182.9 |
| | E | 1.499, 1.498 | 185.2, 185.4 | 1.517, 1.511 | 185.2, 185.9 |
| Qwen3 1.7B | C | 1.097, 1.094 | 298.6, 299.3 | 1.206, 1.202 | 289.1, 291.3 |
| | E | 1.095, 1.098 | 298.6, 298.4 | 1.203, 1.204 | 290.3, 290.7 |
| Qwen3 4B | C | 2.290, 2.285 | 151.1, 151.5 | 2.526, 2.521 | 149.0, 149.3 |
| | E | 2.287, 2.291 | 151.3, 151.1 | 2.526, 2.527 | 148.8, 149.0 |

- With the variable the Swift package does the whole task of Gemma 4 26B A4B in 5 and 6 % less time, and no reply is slower. So its rows on this Mac run with it, as those of Gemma 4 E2B do.
- MLX 0.33.0 takes 2 and 3 % less time than 0.32.5 with the variable on Gemma 4 26B A4B, and is within 1.1 % on the other three models.
- Two launches a setting, forwards and then backwards, 20 seconds of rest between them. A launch makes one whole pass that is not counted, then three; a number is the middle one of the three. `launches.tsv` has every launch; numbers 31 and 40 only brought a file into memory and left no record.
- The load average before a launch was 2.0 to 5.6.
- Models: [gemma-4-26b-a4b-it-4bit](https://huggingface.co/mlx-community/gemma-4-26b-a4b-it-4bit), [gemma-4-e2b-it-4bit](https://huggingface.co/mlx-community/gemma-4-e2b-it-4bit), [Qwen3-1.7B-4bit](https://huggingface.co/mlx-community/Qwen3-1.7B-4bit), [Qwen3-4B-4bit](https://huggingface.co/mlx-community/Qwen3-4B-4bit), all from `mlx-community`.
