# Is the ExecuTorch 1.6.0 package faster on M4 Max? The 1K text took 4.79 → 4.96 s on CPU and 1.005 → 0.999 s on GPU.

Mac Studio with M4 Max, 25 December 2026. A is `llama_main` built from tag v1.6.0 with the pinned submodules and the maker's Release presets. Use `llm-release` and `llama-release` for XNNPACK. Use `mlx-release` and `llama-mlx` for MLX and keep `mlx.metallib` beside the runner. [CPU build](../../../scripts/executorch/build_llama_main_mac.sh) · [MLX build](../../../scripts/executorch/build_llama_main_mac_mlx.sh)
B is the arm64 macOS wheel from PyPI, `python3.14 -m pip install executorch==1.6.0 torch==2.15.0`. Use its `TextLLMRunner` with the same model, tokenizer and prompt. Both forms use the same C++ runner class. [ExecuTorch 1.6.0](https://pypi.org/project/executorch/1.6.0/)

Both forms use the same Qwen3 0.6B file within each set of runs. The exports are from ExecuTorch v1.5.1, with 4-bit weights, an 8-bit token table and a 2,048-token context.
- CPU (XNNPACK) uses `Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` (468,633,472 bytes, SHA-256 `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3`).
- GPU (MLX) uses `Qwen3-0.6B-ET1.5.1-mlx-4w-emb8-ctx2048.pte` (473,321,344 bytes, SHA-256 `4d1777e5954e46fd129d7374db11797499b43395ede79dba83325d3f7930bd03`).
- Use `tokenizer.json` and the chat-formatted `long-context-1024-gen256` prompt. Every timed pass counted 1,355 prompt tokens and 255 reply tokens.

Set 1 compared the v1.5.1 build (A) with the v1.6.0 build (B) on CPU. Set 2 ran the package comparison on CPU, then on GPU. Each group ran ABBA ABBA, one fresh process per start.
Read the model file in full before each group. Rest 18 seconds between starts in set 1 and 10 in set 2. Use temperature zero and a 256-token reply limit. Warm up once, reset the runner and time the next pass.
For the source build, pass `--model_path MODEL.pte --tokenizer_path tokenizer.json --prompt_file PROMPT --temperature 0 --max_new_tokens 256 --warmup`. For the package, use `GenerationConfig` with the same settings and `warming=True` on the first pass.

| Package trial | Prompt tokens/s (A → B) | Reply tokens/s (A → B) | First token, ms (A → B) | Peak resident memory, MiB (A → B) |
|---|---:|---:|---:|---:|
| CPU | 1,620 → 1,525 | 64.4 → 62.6 | 836.5 → 888.5 | 1,202 → 1,544 |
| GPU | 9,155 → 9,218 | 297.6 → 299.7 | 148 → 147 | 605 → 934.5 |

The CPU package read the prompt 6% slower overall. It was 7.9% slower in the first block and 2.4% faster in the second. Neither prompt nor reply speed differed by more than 3% in the same direction in both blocks, on CPU or GPU.
A directory listing overlapped starts 7 to 16 of set 2. All starts counted.
The full process took 10.14 → 11.96 s on CPU and 2.39 → 4.12 s on GPU, including loading and warm-up. The package used 342 MiB more peak resident memory on CPU (28%) and about 330 MiB more on GPU (54%). It runs inside Python and imports PyTorch. The records give one peak for the whole process.
On CPU, the v1.6.0 build read the prompt 6.5% faster overall than v1.5.1 and about 7% faster in each block. Reply speed was within 1%. The two versions wrote different texts. The package and the v1.6.0 build wrote the same text within each backend.

The launch table gives local start times (JST), memory from the process peak and threads seen 2.5 s after launch. A dash means the thread count was missed. Whole time covers the timed inference pass. The text fingerprint includes the echoed prompt. [Launch table](launches.tsv)
The trial covers one model on one Mac. It gives no result for other models, phones or right answers.
