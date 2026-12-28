# MLX on the GPU of an iPhone: files with one scale for 128 weights beside files with one for 64

iPhone 18 Pro, iOS 27.2 beta 3, 2026-12-28, MLX's Swift package 3.33.0. A trial of files, each as its maker published it: its launches compare with each other only, and they stand in no table of results.

The middle of four launches a side. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three. The whole task is the time for the prompt plus the time for the reply, each from its speed, worked out for every pass:

| model | task | 64: prompt, reply tok/s | 128: prompt, reply tok/s | whole task, 64 | 128 | 128 takes | ranges of the launches overlap |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | 1,024 / 256 | 7,256, 144 | 7,248, 147 | 1.915 s | 1.883 s | -1.7 % | no |
| Qwen3 0.6B | 1K text | 5,975, 140 | 6,005, 141 | 2.060 s | 2.044 s | -0.8 % | no |
| Qwen3 0.6B | short chat | 596, 214 | 594, 223 | 0.630 s | 0.607 s | -3.6 % | no |
| Qwen3 1.7B | short chat | 297, 100 | 301, 105 | 1.342 s | 1.278 s | -4.7 % | no |
| Qwen3 4B | short chat | 177, 44.9 | 176, 47.5 | 2.955 s | 2.805 s | -5.1 % | no |

- **Answer by the rule for a public file** ([`fairness-rules.md`](../../../methodology/fairness-rules.md), 16.8): the file with 128 takes less time in all five rows, and no launch with it is as slow as one with 64. More than 5 % less it takes in one row only, the short chat of 4B. The rule asks for that with two models, so 128 does not become this runtime's default on the phone. Which file of one model leads is decided for that model alone, by the whole task and the first token together (16.7): with 128 that sum is smaller in every row of all three models.
- **What differs:** the reply, which is 1 to 2 % faster in the two long tasks and 4, 5 and 6 % faster in the short chat of 0.6B, 1.7B and 4B. The prompt speed and the first token differ by at most 2 %.
- **Right answers** to the first 300 questions of GSM8K, 128 and 64, counted on a Mac Studio (M4 Max) ([27 December](../../school-maths/2026-12-27), and [28 December](../../school-maths/2026-12-28) for the 1.7B file with 128): 132 and 140 with 0.6B, 227 and 213 with 1.7B, 280 and 279 with 4B. The questions are asked without a thought. The chat template of the 1.7B file with 128 has no switch for that, so its prompt ends with a closed empty thought, as the templates of the other files write it.
- **Replies:** each file wrote the same text in all 16 passes of a row, and the two files wrote different ones. All are readable, and all stop at the task's limit while the model is still thinking. The task with fixed lengths keeps no text. [`replies.tsv`](replies.tsv) has the checksums.
- **Order:** four blocks: 64 first in the first and the last one, 128 first in the two between. [`launches.tsv`](launches.tsv) has every launch: P is the file with 64, N the one with 128.
- **Heat:** the thermal state that iOS reports was "nominal" at the start and at the end of every pass.
- **Settings:** the same app, prompts and space for tokens for both files, the likeliest token at every step, 128 reply tokens in the short chat and 256 in the other two tasks.

What ran, with the checksum of `model.safetensors` as the repositories serve it. The records hold another one, over all files of the folder on the phone:

| | weights that share a scale | sha256 |
|---|---|---|
| `mlx-community/Qwen3-0.6B-4bit` | 64 | `392e8d466d56100ada00eb82031fb854297fc9e389b7d303eba3af114e87bce2` |
| `Qwen/Qwen3-0.6B-MLX-4bit` | 128 | `36162e7f72fe3eca308471e55161269e4605ab87d2666ae1f33ef800749c97dd` |
| `mlx-community/Qwen3-1.7B-4bit` | 64 | `0e86d9677e519323849eac1bc272caae88567a481ff188c431f70be543d9995f` |
| `Qwen/Qwen3-1.7B-MLX-4bit` | 128 | `42e688d626b3e144bf721af7517a82f3ea7e97bb5764fef1c89942bf9165072a` |
| `mlx-community/Qwen3-4B-4bit` | 64 | `e240c0bdc0ebb0681bf0da0f98d9719fd6ebe269a3633f81542c13e81345651d` |
| `Qwen/Qwen3-4B-MLX-4bit` | 128 | `e56a94b846a2dce7d1cc154ce58b9cfc4b8d99e8ffb74bfe256a265f4cbc7fb9` |
