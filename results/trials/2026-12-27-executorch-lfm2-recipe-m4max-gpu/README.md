# ExecuTorch 1.6.0 on the GPU of an M4 Max: with the LFM2 recipe Qwen3's 1K text took 12% less time on 0.6B and 11% less on 1.7B. The short chat was level.

Mac Studio with M4 Max. Both exports hold the same Qwen3 weights in 4-bit linear layers, with a 2,048-token context and the same tokenizer and prompts.
- O computes in fp32, with groups of 128 weights and an 8-bit token table on the CPU.
- M has the settings of ExecuTorch's LFM2 recipe for MLX: bf16, groups of 64 and an unquantized bf16 token table on the GPU. [LFM2 recipe](https://github.com/pytorch/executorch/blob/v1.5.1/examples/models/lfm2/config/lfm2_mlx_4w.yaml)

| Model and task | Median whole task in seconds (O → M) | Prompt speed ratio | Reply speed ratio |
|---|---:|---:|---:|
| 0.6B, 1K text | 0.998 → 0.8755 | 1.223× | 1.127× |
| 1.7B, 1K text | 1.6205 → 1.4355 | 1.185× | 1.113× |
| 0.6B, short chat | 0.328 → 0.321 | — | 1.022× |
| 1.7B, short chat | 0.503 → 0.505 | — | 0.996× |

In the 1K text every launch of M was faster than every launch of O. In the short chat the two overlap. In the 1K text M's peak resident memory was 23% higher on 0.6B and 21% higher on 1.7B, and its peak footprint 44% and 43% lower.
The ratios agree with the [trial of 25 December](../2026-12-25-executorch-forms-m4max-gpu/README.md) on ExecuTorch 1.5.1. The Mac GPU lists now run M for Qwen3 0.6B, 1.7B and 4B. This trial gives no result for 4B, other Macs or answer accuracy.

36 launches on 27 December from 20:39 to 20:45 JST, in order OOMMOMOOM for each model and task: 0.6B text, 0.6B chat, 1.7B text, 1.7B chat. Read both files of a model in full once before its first launch. Rest 8 seconds between launches. Leave out the first launch of each model and the warm-up pass inside each launch. That leaves four launches a side for the text, and five of O and four of M for the chat. Whole time adds prompt and reply time.
The runner is `llama_main` of ExecuTorch v1.6.0 with MLX, SHA-256 `44a7428137af9349256684d40117220689894fde3d9db739a7be2295b36022ba`. [Mac build script](../../../scripts/executorch/build_llama_main_mac_mlx.sh)
Both exports were made with ExecuTorch 1.5.1. The page of 25 December gives the export settings, the prompts and the run command. M's exact export command and sha256 stand in its [recipe files](../../../scripts/executorch/recipes/).
The launch table gives local times (JST), both peak memory counters in bytes and the one-minute load average before each launch (3.75 to 14.06). Cores used by other programs were unrecorded. Chat prompt rates are listed for completeness, with a millisecond clock on a 19-token prompt. [Launch table](launches.tsv)
The reply table stores the emitted text as JSON strings, including thinking text. [Reply table](replies.tsv)
