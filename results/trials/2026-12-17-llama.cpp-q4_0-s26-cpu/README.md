# llama.cpp b13132 on the Galaxy S26's CPU: a Q4_0 file against the Q4_K_M file

Galaxy S26 (SM-S942Q), 2026-12-17, 19:13 JST to 2026-12-18, 07:40 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

**We made all five Q4_0 files, and anybody can get the same ones:** Gemma 4 E2B's is public in [mlboydaisuke/edge-llm-bench-files](https://huggingface.co/mlboydaisuke/edge-llm-bench-files), and the other four are made from public files with one command, which is below. A Q4_0 file of somebody else can keep other types in some layers.

| model | prompt, tok/s: Q4_0, Q4_K_M | gain | reply, tok/s: Q4_0, Q4_K_M | gain | whole task, gain |
|---|---|---|---|---|---|
| Gemma 4 E2B | 441.4, 311.0 | 1.42 | 32.6, 27.3 | 1.20 | 1.25 |
| LFM3 1.7B | 295.5, 193.7 | 1.53 | 52.0, 43.5 | 1.20 | 1.33 |
| LFM2.5 1.2B Instruct | 414.2, 270.5 | 1.53 | 75.4, 63.4 | 1.19 | 1.33 |
| MiniCPM5 2B | 195.4, 126.9 | 1.54 | 30.0, 27.2 | 1.10 | 1.27 |
| Qwen3.5 4B | 106.4, 61.7 | 1.72 | 19.2, 12.2 | 1.58 | 1.64 |

- **A number** is the median of three launches. The prompt (`llama-bench -p 1024 -n 0`) and the reply (`-p 0 -n 256 -d 1024`) are launches of their own; the whole task is computed from the two.
- **Order:** Q4_0 first, Q4_K_M first, Q4_0 first, 300 seconds of rest after each launch. Other launches ran in between.
- **The engine** is the maker's Android file for Snapdragon chips, kept on the CPU: `-ngl 0 --device none`, 4 threads.
- The phone lowered its clock during these launches. The Q4_0 files are also smaller, so the gain is that of the form and the size together. How well the Q4_0 files answer is not part of this trial.
- **The Q4_0 files** were made with `llama-quantize --pure --token-embedding-type q4_0 --output-tensor-type q4_0 <source> <out> Q4_0`: Gemma 4 E2B from [google/gemma-4-E2B-it](https://huggingface.co/google/gemma-4-E2B-it) by way of BF16, the others from the source that the table names. The program is in `llama-<release>-bin-ubuntu-x64.tar.gz` of [llama.cpp's releases](https://github.com/ggml-org/llama.cpp/releases); the table names the release too.

| model | file | sha256 |
|---|---|---|
| Gemma 4 E2B | [gemma-4-E2B-it-Q4_K_M.gguf](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf) | `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8` |
| Gemma 4 E2B | [gemma-4-E2B-it-Q4_0-pure.gguf](https://huggingface.co/mlboydaisuke/edge-llm-bench-files/blob/f7718c1d5b3662babdb934177db3fa30dca1264b/gemma-4-E2B-it/gemma-4-E2B-it-Q4_0-pure.gguf) | `f4d2b76fa34b202e7dadc44409d20b82b1cc1c8f38fddff9b8ed7a6a8164633c` |
| LFM3 1.7B | [LFM3-1.7B-Q4_K_M.gguf](https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/blob/cd0c74c575b5c416f3011b5b4c298077f26ca8c2/LFM3-1.7B-Q4_K_M.gguf) | `3793e1e6e2266919d6e015287221b41100175a98eddaba92e111aed3b05c93c4` |
| LFM3 1.7B | LFM3-1.7B-Q4_0-pure-embq4.gguf, 982,031,648 bytes, made with b13132 from [LFM3-1.7B-F16.gguf](https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/blob/cd0c74c575b5c416f3011b5b4c298077f26ca8c2/LFM3-1.7B-F16.gguf) | `27d1e9a25b065108543fc5578cf55ad43bc9f8daf30f895a88c14eb3435e481a` |
| LFM2.5 1.2B Instruct | [LFM2.5-1.2B-Instruct-Q4_K_M.gguf](https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct-GGUF/blob/8ed288026e23958ad9dfa92d53ed773a8eee7125/LFM2.5-1.2B-Instruct-Q4_K_M.gguf) | `b1b3de114215d9507409a662a501a631095a479a419584e8a2ded6304b19b4f5` |
| LFM2.5 1.2B Instruct | LFM2.5-1.2B-Instruct-Q4_0.gguf, 661,148,480 bytes, made with b12986 from [LFM2.5-1.2B-Instruct-F16.gguf](https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct-GGUF/blob/8ed288026e23958ad9dfa92d53ed773a8eee7125/LFM2.5-1.2B-Instruct-F16.gguf) | `7ca3d13ce3a4e66c48ae73d10474446629ea67e4d768e83279f4d4b53da95fa6` |
| MiniCPM5 2B | [MiniCPM5-2B-Q4_K_M.gguf](https://huggingface.co/openbmb/MiniCPM5-2B-GGUF/blob/8ad02b786ab81e33d465e1c80562640c55ab2877/MiniCPM5-2B-Q4_K_M.gguf) | `ec2d5801640099e97d8d7e8003ad4d81f336e757811f03a26173dddf386602fd` |
| MiniCPM5 2B | MiniCPM5-2B-Q4_0.gguf, 1,421,419,488 bytes, made with b12986 from [MiniCPM5-2B-F16.gguf](https://huggingface.co/openbmb/MiniCPM5-2B-GGUF/blob/8ad02b786ab81e33d465e1c80562640c55ab2877/MiniCPM5-2B-F16.gguf) | `81db91ec5c7cea74b8bb30aa4c34e9125b80802843ce71875953ccb9e46f7140` |
| Qwen3.5 4B | [Qwen3.5-4B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/blob/e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_K_M.gguf) | `00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4` |
| Qwen3.5 4B | Qwen3.5-4B-Q4_0.gguf, 2,380,008,352 bytes, made with b12986 from [Qwen3.5-4B-BF16.gguf](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/blob/e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-BF16.gguf) | `d79cee36c056fbca909645abe564efc306a29a33932e0a60b2960796a38b06b5` |
