# A pause between two replies on the M5 Max GPU

Mac Studio (Mac17,14), macOS 27.3.1, 2 January 2027. Does a pause of 0.2 seconds between two replies change the speed of the next one?
Each launch gave one model the same question five times. The [launches](launches.tsv) that started from 00:31 to 01:16 had no pause, those from 05:00 to 05:46 had 0.2 seconds before each reply but the first.
Releases, 4 bit files and questions were the same: LiteRT-LM 0.21.0 and MLX 0.32.5 (Python packages), llama.cpp b13368 (`llama-server`), ONNX Runtime GenAI 0.20.0 (WebGPU).

Decode in tok/s, without the pause → with it. Each number is the median of three launches, and each launch is the median of its replies 2 to 5.

| Model, question | LiteRT-LM | llama.cpp | MLX | ONNX Runtime GenAI |
|---|---|---|---|---|
| Qwen3 0.6B, short | 514 → 514 | 497 → 397 | 658 → 599 | 257 → 214 |
| Qwen3 0.6B, long | 474 → 474 | 432 → 359 | 521 → 515 | |
| Qwen3.5 0.8B, short | 492 → 488 | 380 → 305 | | |
| Qwen3.5 0.8B, long | 488 → 484 | 375 → 310 | | |
| Qwen3 1.7B, short | 277 → 276 | 315 → 274 | 395 → 392 | |
| Qwen3 1.7B, long | 259 → 257 | 288 → 270 | 342 → 341 | |
| Qwen3 4B, short | 160 → 160 | 173 → 166 | 196 → 199 | |
| Qwen3 4B, long | 155 → 155 | 161 → 161 | 179 → 179 | |

- LiteRT-LM's Decode changed by less than 1%. The largest drops of the others: 20% for llama.cpp, 17% for ONNX Runtime GenAI, 9% for MLX.
- The first reply of a launch has no pause before it. Its Decode was the same in both groups within 3%, for every runtime.
- One order turns with the pause: with Qwen3 1.7B and the short question llama.cpp is 13% ahead of LiteRT-LM without it, and 1% behind after it.
- The first text came later after the pause, for every runtime. With Qwen3 0.6B and the short question: LiteRT-LM 23 → 37 ms, llama.cpp 10 → 24 ms, MLX 8 → 30 ms, ONNX Runtime GenAI 16 → 29 ms.

The two groups were hours apart and did not take turns. From 05:00 on LiteRT-LM also read the files that it had built in an earlier start (`kept_files`).
This is one machine. The trial does not show why replies after the pause are slower.
