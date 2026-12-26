# Does ExecuTorch's MLX recipe speed up Qwen3 on M4 Max? The 1K text took 12% less time on 0.6B and 11% less on 1.7B. Short chat was within 4%.

Mac Studio with M4 Max. Both exports used the same Qwen3 weights, 4-bit linear layers, MLX attention and cache updates, 2,048-token context, tokenizer and prompts.
- O is the benchmark export. It uses fp32 for computation and the key/value cache, groups of 128 weights and an 8-bit token table on the CPU.
- M (A on 24 December) uses bf16 for computation and the cache, groups of 64 and an unquantized bf16 token table on the GPU.
- B changes A to groups of 32, the MLX default. C also quantizes the token table to 4 bits, as in ExecuTorch's Qwen3 MLX test. [MLX settings](https://github.com/pytorch/executorch/blob/v1.5.1/docs/source/backends/mlx/mlx-quantization.md) · [Qwen3 MLX test](https://github.com/pytorch/executorch/blob/v1.5.1/.github/workflows/mlx.yml#L742-L848)

| Model and task | Median whole task in seconds (O → M) | Prompt speed ratio | Reply speed ratio |
|---|---:|---:|---:|
| 0.6B, 1K text | 1.0025 → 0.880 | 1.219× | 1.127× |
| 1.7B, 1K text | 1.608 → 1.433 | 1.183× | 1.103× |
| 0.6B, short chat | 0.324 → 0.325 | — | 0.995× |
| 1.7B, short chat | 0.511 → 0.4925 | — | 1.038× |

On 24 December the median whole times for A, B and C were 0.8725, 0.8785 and 0.895 s (0.6B) and 1.4165, 1.4715 and 1.485 s (1.7B). C cut peak resident memory by 28.4% and 25.6% from B.
On 25 December each model ran the 1K text in order OOMMOMOOM, 0.6B then 1.7B, followed by short chat in order OMMO for each. On 24 December each model ran the text in order AABCCBA, 0.6B then 1.7B.
Read each model file in full once before its first launch. Rest 8 seconds between launches. Leave out the first launch per model in each set of runs and the warm-up pass inside each launch. Whole time adds prompt and reply time.
The 40 launches gave 12 distinct texts, one per model, form and task, with M and A matching across dates. Only 1.7B with M/A on the 1K text reached the end of its thinking text. All hit the token cap. The trial gives no result for Qwen3 4B, other Macs or answer accuracy.

Build arm64 ExecuTorch v1.5.1 using the pinned MLX submodule, Xcode Metal and the Release CMake presets `mlx-release` and `llama-mlx`. Keep `mlx.metallib` beside `llama_main`. The runner SHA-256 was `4c2eac5a46ee6d81e943d79add7c40f00050609688e8ee0a415b7f69f923179d`. [Mac build script](../../../scripts/executorch/build_llama_main_mac_mlx.sh)
Export from tag v1.5.1 with `export_qwen3.py`. Use Qwen/Qwen3-0.6B at `c1899de289a04d12100db370d81485cdf75e47ca` and Qwen/Qwen3-1.7B at `70d244cc86ccca08cf5af4e1e306ecf908b1ad5e`, with model classes `qwen3_0_6b` and `qwen3_1_7b` and params `0_6b_config.json` and `1_7b_config.json` from the Qwen3 config folder. Pass each override below with `--set`. [Export script](../../../scripts/executorch/export_qwen3.py) · [Benchmark export settings](../../../scripts/executorch/recipes/)
For O, start from `qwen3_xnnpack_q8da4w.yaml`. Set `backend.xnnpack.enabled=false`, `++backend.mlx.enabled=true`, `quantization.qmode=4w` and `++quantization.group_size=128`.
For M/A, start from the LFM2 YAML. Set `++export.max_seq_length=2048`, `++export.max_context_length=2048` and `base.metadata='{"get_bos_id":151644,"get_eos_ids":[151645]}'` (quote the whole override when passing it to the shell). Set `quantization.group_size=32` for B/C and apply the linked test's 4-bit token table setting for C. [LFM2 recipe](https://github.com/pytorch/executorch/blob/v1.5.1/examples/models/lfm2/config/lfm2_mlx_4w.yaml)
Render `long-context-1024-gen256` and `short-chat` with the matching snapshot and its default chat template, with thinking enabled. The runner reported 1,355 prompt tokens and 255 generated tokens for the text, and 19 and 127 for chat. [Prompt script](../../../scripts/executorch/make_prompts.py)
Run `llama_main --model_path MODEL.pte --tokenizer_path tokenizer.json --prompt_file PROMPT --temperature 0 --max_new_tokens N --warmup` in a fresh process per launch. Use N=256 for text and N=128 for chat. Read the timed pass from `PyTorchObserver` and both peak memory counters from `/usr/bin/time -l`.
The launch table gives local times (JST), both peak memory counters in bytes and the one-minute load average before each launch (3.17 to 5.95). Cores used by other programs were unrecorded. Chat prompt rates are listed for completeness, with a millisecond clock on a 19-token prompt. [Launch table](launches.tsv)
The reply table stores the emitted text as JSON strings, including thinking text. Launch IDs pair the set number and launch number. [Reply table](replies.tsv)
