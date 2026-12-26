# MLX with Gemma 4 E4B and 12B on a Mac's GPU: one variable for heads of 512

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-26, 17:56 to 18:08 JST. A trial of a setting: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | MLX's Swift package (mlx-swift-lm 3.33.0 on mlx-swift 0.33.0), its own prompt step |
| F | the same with `MLX_SDPA_D512_MIN_KL=1000000`: the attention path of before MLX 0.32.3 |

**Whole task, s, and reply, tok/s**

| model | setting | 1,024 / 256: whole | reply | 1K text: whole | reply |
|---|---|---|---|---|---|
| Gemma 4 E4B | A | 2.682, 2.668 | 111.7, 112.4 | 2.721, 2.733 | 112.2, 111.7 |
| | F | 2.675, 2.667 | 112.0, 112.4 | 2.722, 2.741 | 112.2, 111.4 |
| Gemma 4 12B | A | 6.482, 6.483 | 54.2, 54.2 | 6.722, 6.728 | 54.2, 54.1 |
| | F | 6.468, 6.465 | 54.4, 54.4 | 6.732, 6.724 | 54.1, 54.2 |

- No gain from the variable was seen here: the means of the two settings lie within 0.3 % for the whole task and within 0.4 % for the reply. So the rows of these two models run without it. Gemma 4 E2B and 26B A4B gain 5 % and more from it and run with it ([23 December](../2026-12-23-mlx-forms-m4max-gpu/), [25 December](../2026-12-25-mlx-forms-m4max-gpu/)).
- Two launches a setting in the order A F F A, 20 seconds of rest between them. A launch makes one whole pass that is not counted, then three; a number is the middle one of the three. `launches.tsv` has every launch; numbers 1 and 10 only brought a file into memory.
- The load average before a launch was 2.4 to 5.6.
- Models: [gemma-4-e4b-it-4bit](https://huggingface.co/mlx-community/gemma-4-e4b-it-4bit), [gemma-4-12B-it-4bit](https://huggingface.co/mlx-community/gemma-4-12B-it-4bit).
