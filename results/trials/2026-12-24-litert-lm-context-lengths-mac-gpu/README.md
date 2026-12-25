# LiteRT-LM v0.21.0 on a Mac's GPU: the reserved context

Mac Studio (M4 Max, 128 GB), macOS 27.0, 2026-12-24, 22:46 to 23:11 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

**The reserved context hardly changes the speed.** With 2,048 instead of 672 tokens reserved, the reply of a short chat differs by -1.6 to +0.6 % in five models. The largest cost that we saw is in the prompt speed of a 1,024-token prompt: Gemma 4 E2B reads it 10 % slower with 4,096 tokens than with 1,280.

Two launches for each setting, first and second. Short chat, 19 to 23 prompt tokens and 128 reply tokens:

| Model | Number | 672 reserved | 2,048 reserved | 4,096 reserved |
|---|---|---|---|---|
| Qwen3 0.6B | reply, tok/s | 441.1, 438.3 | 431.6, 434.1 | |
| | first token, ms | 31, 32 | 32, 32 | |
| Qwen3.5 0.8B | reply, tok/s | 398.3, 398.6 | 401.2, 400.1 | |
| | first token, ms | 33, 34 | 37, 33 | |
| Qwen3 1.7B | reply, tok/s | 243.6, 246.8 | 244.5, 242.9 | |
| | first token, ms | 63, 60 | 65, 63 | |
| Gemma 4 E2B | reply, tok/s | 155.4, 154.7 | 154.3, 155.1 | 153.9, 153.4 |
| | first token, ms | 38, 38 | 38, 39 | 39, 40 |
| Qwen3 4B | reply, tok/s | 141.9, 141.6 | 141.3, 140.5 | 141.1, 140.7 |
| | first token, ms | 131, 129 | 130, 130 | 132, 131 |

A prompt of 1,024 tokens and a reply of 256:

| Model | Number | 1,280 reserved | 2,048 reserved | 4,096 reserved |
|---|---|---|---|---|
| Gemma 4 E2B | reply, tok/s | 153.4, 153.7 | 153.2, 153.5 | 151.9, 152.3 |
| | prompt, tok/s | 9111, 9103 | 8731, 8880 | 8208, 8219 |
| Qwen3 4B | reply, tok/s | 137.4, 137.6 | 137.5, 137.9 | 135.6, 136.2 |
| | prompt, tok/s | 1727, 1726 | 1723, 1722 | 1695, 1694 |

- **Reserved context** is the room that LiteRT-LM keeps for the whole conversation, the prompt and the reply together. The run asks for it with `context-tokens`.
- **A number** is the middle one of passes 2 to 4 of one launch. The first pass is not counted.
- **Order:** as in `launches.tsv`. The lengths of one model and task run in turns, once forwards and once backwards, each launch a new process.
- **Memory:** 14 of the 36 launches of these tables prepared the weights for the GPU again while they loaded, and then held them once more: 5.4 instead of 3.2 GiB for the short chat of Qwen3 4B. `launches.tsv` says which ("built", in the column `weight_cache`). It does not show in their speed. Compare the memory only between launches that found the prepared weights.
- **Other programs** took 0.45 processor cores at most, on average over the counted passes of a launch (`other_programs_mean_cores`). In the records, `otherProgramsPercentOfOneCore` is the same at the start of the launch.
- **Launches 1 to 3** are the fixed rows that every set of runs on this Mac begins with. They belong to no table above.
- **Limits:** one machine, two launches for each setting, and at most 4,096 tokens. In no run is the reserved room full.
- **Program:** `CLiteRTLM_mac.xcframework` of [LiteRT-LM v0.21.0](https://github.com/google-ai-edge/LiteRT-LM/releases/tag/v0.21.0), called by this repository's own program for the Mac. The records name the sha256 of the framework and of every model file.

One row, as a line for `scripts/bench_matrix_mac.sh`:

```
mac litert-lm litert-community/Qwen3-4B short-chat context-tokens=2048
```
