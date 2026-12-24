# MLX on a Mac's GPU: the Swift and the Python package, their prompt steps, and two attention paths

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-23, 22:04 to 22:24 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | MLX's Swift package, its own prompt step of 512 |
| B | MLX's Swift package, prompt step 1,024 |
| C | MLX's Python package on MLX 0.32.5, its own prompt step of 2,048 |
| D | LiteRT-LM v0.21.0, one engine for all passes |
| E | the same as C on MLX 0.33.0 |
| F | the same as A with `MLX_SDPA_D512_MIN_KL=1000000`: the attention path of before MLX 0.32.3 |

**Qwen3 0.6B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 11398, 11621 | 377.9, 385.1 | 0.77, 0.75 |
| B | 10965, 11076 | 384.2, 386.3 | 0.76, 0.76 |
| C | 10625, 10569 | 445.7, 430.1 | 0.67, 0.69 |
| D | 10834, 10818 | 399.6, 401.8 | 0.74, 0.73 |
| E | 10754, 10668 | 435.7, 463.2 | 0.68, 0.65 |

**Qwen3 1.7B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 4341, 4329 | 177.5, 175.3 | 1.68, 1.70 |
| B | 4280, 4276 | 176.0, 173.4 | 1.69, 1.72 |
| C | 4255, 4166 | 191.8, 190.4 | 1.58, 1.59 |
| D | 4313, 4314 | 190.2, 189.3 | 1.58, 1.59 |

**Gemma 4 E2B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 9320, 9287 | 162.3, 165.0 | 1.69, 1.66 |
| C | 8634, 8764 | 161.3, 162.6 | 1.71, 1.69 |
| E | 8605, 8576 | 170.3, 177.8 | 1.62, 1.56 |
| F | 9330, 9341 | 181.3, 179.9 | 1.52, 1.53 |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 10035, 10192 | 370.2, 358.9 | 0.83, 0.85 |
| C | 10265, 10418 | 418.8, 415.8 | 0.74, 0.75 |
| D | 8706, 8665 | 392.9, 394.7 | 0.81, 0.81 |

**Qwen3 1.7B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 4058, 4061 | 171.1, 170.9 | 1.83, 1.83 |
| C | 4180, 4197 | 184.0, 190.1 | 1.72, 1.67 |
| D | 3648, 3631 | 186.6, 185.2 | 1.74, 1.76 |

- **A number** is the median of one launch's three counted passes. Each launch first makes one whole pass that is not counted.
- **Order:** as in `launches.tsv`, for each model and task forwards and then backwards (for example A B C E D D E C B A), 20 seconds of rest between launches. The first launch of a file is not counted.
- **The programs:** A, B, D and F are this repository's Mac tool with the versions of `environment.lock.json`. C and E are `mlx_lm benchmark` and `scripts/mlxlm_mac.py` with mlx-lm 0.32.2.
- **The Mac was not idle.** During each launch other programs used 2.3 to 3.7 of its 16 cores on average, and the load average before a launch was 8 to 36. So a difference of a few percent says nothing.
- **D's package** is LiteRT-LM's Swift package of v0.21.0 with two patches of this repository, `litert-lm-swift-engine-benchmark-public.patch` and `litert-lm-swift-benchmarkinfo-turns-v0.21.0.patch` in `ios/BenchmarkApp/patches/`.
- **D** is in this folder because it ran in the same series, in turn with the others. It is not part of what is said about MLX.
- **Models:** [mlx-community/Qwen3-0.6B-4bit](https://huggingface.co/mlx-community/Qwen3-0.6B-4bit), [Qwen/Qwen3-1.7B-MLX-8bit](https://huggingface.co/Qwen/Qwen3-1.7B-MLX-8bit), [mlx-community/gemma-4-e2b-it-4bit](https://huggingface.co/mlx-community/gemma-4-e2b-it-4bit); for D [litert-community/Qwen3-0.6B](https://huggingface.co/litert-community/Qwen3-0.6B) (`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`) and [litert-community/Qwen3-1.7B](https://huggingface.co/litert-community/Qwen3-1.7B) (`Qwen3_1.7B.litertlm`). The revisions of the MLX files stand in the logs.
- In the logs, `hub/`, `records/` and `venv-mlx-…/` stand for folders of the computer. In the records, `harnessStamp` names the version of this repository's measuring program and the settings of a launch, and `promptVersion` the version of the prompt text.
