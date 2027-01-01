# A pause between two replies on the M4 Max GPU

Mac Studio (Mac16,9), 128 GB, macOS 27.0, 2 January 2027. Does a pause between two replies change the speed of the next one?
Each launch gave one model the same question four times, with 0, 0.2 or 2 seconds between two replies. The pause lies outside every clock.

- LiteRT-LM 0.21.0 (Python package) with [Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm](https://huggingface.co/litert-community/Qwen3-0.6B/blob/8d42ab5f1db14cad987fac57aeb17d070f9e180d/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm)
- llama.cpp b13368 (`llama-server`) with [Qwen3-0.6B-Q4_0.gguf](https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/blob/afe8ad3577aa22500b3cd1c880f153b3b0e1cae8/Qwen3-0.6B-Q4_0.gguf)
- MLX 0.32.5 (Python packages) with [mlx-community/Qwen3-0.6B-4bit](https://huggingface.co/mlx-community/Qwen3-0.6B-4bit/tree/73e3e38d981303bc594367cd910ea6eb48349da8)

The [launches](launches.tsv) of the three runtimes took turns; within a turn the pauses went 0, 0.2, 2. Replies 2 to 4 count. Each number below is the median of the launches, and each launch is the median of its three replies.
Prompt speed is the prompt's tokens divided by the time to the first visible text. Each cell gives prompt tok/s, first text in ms, decode tok/s.
The column `prompt_tok_s` of the list is another number: each program's own, until its first token.

| Task | Pause, s | LiteRT-LM | llama.cpp | MLX | Launches of each |
|---|---:|---:|---:|---:|---|
| Short question, 19 tokens | 0 | 718, 26.5, 433 | 1,901, 10.0, 446 | 1,601, 11.9, 569 | 3 |
| | 0.2 | 601, 31.6, 436 | 1,174, 16.2, 447 | 1,080, 17.6, 558 | 3 |
| | 2 | 549, 34.6, 438 | 1,063, 17.9, 448 | 727, 26.1, 568 | 3 |
| Long text, 1,355 tokens | 0 | 8,366, 162.0, 399 | 9,936, 136.4, 382 | 10,869, 124.7, 459 | 2 |
| | 0.2 | 8,069, 167.9, 398 | 9,594, 141.2, 384 | 10,381, 130.5, 461 | 2 |
| | 2 | 7,776, 174.3, 396 | 9,331, 145.2, 384 | 9,098, 148.9, 463 | 2, LiteRT-LM 1 |

With a pause of 0.2 seconds the first text of the short question came 5 to 6 ms later for each of the three. In prompt speed that is 16% less for LiteRT-LM,
38% less for llama.cpp and 33% less for MLX, because the other two need less time for the prompt. On the long text it is 3 to 5% less for each.
The order is the same with 0 and 0.2 seconds. With 2 seconds llama.cpp passes MLX on the long text. Decode moved by 2% or less.

The list also holds LiteRT-LM launches that kept the files which it builds on disk (`kept_files`). The first of them for each task only filled the folder and does not count.
This is one machine and one small model.
