# Number of threads on a Windows laptop's CPU: LiteRT-LM v0.21.0 and llama.cpp b13368

Laptop with an Intel Core Ultra 9 386H (4 fast and 12 slower cores), Windows, 2026-12-23, 20:45 to 21:48 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

1,024 prompt tokens and 256 reply tokens, five passes a launch, two rounds, the second one backwards. A number is the median of the passes, first round and second round.

**LiteRT-LM (one number of threads for prompt and reply; its own is 4)**

| threads | Qwen3 0.6B prompt | Qwen3 0.6B reply | Gemma 4 E2B prompt | Gemma 4 E2B reply |
|---|---|---|---|---|
| its own | 176.8, 178.2 | 29.5, 29.8 | 388.9, 388.2 | 34.8, 34.9 |
| 6 | 217.7, 217.7 | 34.2, 33.7 | 487.0, 486.2 | 28.8, 28.3 |
| 8 | 259.3, 259.4 | 30.2, 30.0 | 573.5, 572.3 | 23.6, 23.4 |
| 12 | 306.9, 305.5 | 26.9, 26.4 | 664.2, 673.2 | 17.5, 18.3 |

**llama.cpp, prompt (its own number is 16)**

| threads | Qwen3 0.6B prompt | Gemma 4 E2B prompt |
|---|---|---|
| its own | 1212.9, 1224.0 | 1107.8, 1079.5 |
| 8 | 893.6, 883.1 | 823.0, 818.6 |
| 12 | 1047.7, 1042.0 | 972.4, 961.4 |

**llama.cpp, reply (its own number is 16)**

| threads | Qwen3 0.6B reply | Gemma 4 E2B reply |
|---|---|---|
| its own | 79.3, 76.8 | 35.9, 35.2 |
| 6 | 68.8, 68.1 | 30.6, 30.6 |
| 8 | 75.1, 75.3 | 33.9, 34.0 |

- **Not all launches ran in turn.** Seven of the 40 were disturbed at their place in the order and ran at the end, from 21:38 to 21:48; `launches.tsv` marks them. For Gemma 4 E2B with LiteRT-LM both launches with its own 4 threads are among them.
- A launch counts only when no login, no copy over the network and no other program with half a core or more ran beside it. 19 others did not meet that and were made again; they are not in this folder.
- LiteRT-LM is our build from the release tag with Microsoft's compiler, because the maker releases no benchmark program for Windows. It has no YNNPACK; the maker's Python package has it and was not part of this trial.
- llama.cpp is the release file [llama-b13368-bin-win-cpu-x64.zip](https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-win-cpu-x64.zip), sha256 `6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f`.
- Models: `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` of [litert-community/Qwen3-0.6B](https://huggingface.co/litert-community/Qwen3-0.6B), `gemma-4-E2B-it.litertlm` of [litert-community/gemma-4-E2B-it-litert-lm](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm), [Qwen3-0.6B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/50968a4468ef4233ed78cd7c3de230dd1d61a56b/Qwen3-0.6B-Q4_K_M.gguf) and [gemma-4-E2B-it-Q4_K_M.gguf](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf).
- The folders of the computer are shortened to `C:\models` and `C:\bench` in the logs.
