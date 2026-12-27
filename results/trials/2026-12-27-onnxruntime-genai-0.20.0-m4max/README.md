# ONNX Runtime GenAI on a Mac: 0.20.0 beside 0.17.1

Mac Studio (M4 Max), 2026-12-27. A trial of releases: its launches compare with each other only, and they stand in no table of results. Each release ran with the ONNX Runtime version listed below and, on the GPU, with the WebGPU part.

The middle of three launches a side. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three:

| place | model | task | 0.17.1: prompt, reply tok/s | 0.20.0: prompt, reply tok/s | whole task, 0.17.1 | 0.20.0 | launches overlap |
|---|---|---|---|---|---|---|---|
| CPU | Qwen3 0.6B | short chat | 1,126, 231 | 1,128, 233 | 0.577 s | 0.566 s | yes |
| CPU | Qwen3 0.6B | 1K text | 902, 156 | 871, 149 | 3.183 s | 3.346 s | yes |
| CPU | Qwen3 1.7B | short chat | 490, 119 | 486, 116 | 1.111 s | 1.141 s | yes |
| CPU | Qwen3 1.7B | 1K text | 447, 91.8 | 449, 92.7 | 5.804 s | 5.772 s | yes |
| CPU | Qwen3 4B | short chat | 207, 59.8 | 208, 60.4 | 2.222 s | 2.205 s | yes |
| CPU | Qwen3 4B | 1K text | 193, 46.5 | 193, 46.0 | 12.622 s | 12.598 s | yes |
| GPU | Qwen3 0.6B | short chat | 724, 204 | 786, 215 | 0.651 s | 0.618 s | no |
| GPU | Qwen3 0.6B | 1K text | 4,227, 174 | 4,253, 180 | 1.791 s | 1.735 s | no |
| GPU | Qwen3 1.7B | short chat | 471, 138 | 505, 146 | 0.961 s | 0.909 s | no |
| GPU | Qwen3 1.7B | 1K text | 2,290, 124 | 2,318, 128 | 2.658 s | 2.579 s | no |
| GPU | Qwen3 4B | short chat | 265, 81.6 | 297, 84.8 | 1.632 s | 1.565 s | no |
| GPU | Qwen3 4B | 1K text | 1,046, 70.3 | 1,064, 72.5 | 4.929 s | 4.795 s | no |

- **GPU (WebGPU):** with 0.20.0 the whole task took 3 % less time in the 1K text and 4 to 5.5 % less in the short chat. In each row every launch of 0.20.0 was faster than every launch of 0.17.1.
- **CPU:** no difference shown. In all six comparisons the launches of the two releases overlap. The middle with 0.20.0 lies between 2 % less and 5 % more time.
- **Replies:** in each of the twelve comparisons both releases wrote the same reply, character for character. [`replies.tsv`](replies.tsv) has the checksums.
- **Order of the launches:** three of each release for one model and task, alternating as new, old, old, new, new, old or the other way round, with 5 seconds between them. [`launches.tsv`](launches.tsv) has every launch: P is 0.17.1, N is 0.20.0.
- **Settings:** the same driver, model file, prompt and context of 2,048 tokens for both releases, greedy replies of 128 tokens in the short chat and 256 in the 1K text.

What ran, from PyPI:

| | GenAI | ONNX Runtime | WebGPU part (`onnxruntime-ep-webgpu`) |
|---|---|---|---|
| old | 0.17.1 | 1.30.0 | 0.4.0 |
| new | 0.20.0 | 1.32.0 | 0.6.0 |

The files, all in 4 and 8 bits:

| | revision | CPU | GPU |
|---|---|---|---|
| `onnx-community/Qwen3-0.6B-ONNX` | `da1453100cf3ff33ef56d17983fc7a8648706db6` | `onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128` | `onnxruntime/webgpu/webgpu-int4-kld-block-32` |
| `onnx-community/Qwen3-1.7B-ONNX` | `cc6a06a21d614e9b8e92a6adfab1074d4e7d2438` | the same folder | the same folder |
| `onnx-community/Qwen3-4B-ONNX` | `98ddba15d05dede4435afb63f13280abcdbc2a48` | the same folder | the same folder |
