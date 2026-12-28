# ONNX Runtime on the CPU of an iPhone: GenAI 0.20.0 beside 0.17.0

iPhone 18 Pro, iOS 27.2 beta 3, 2026-12-28. A trial of releases: its launches compare with each other only, and they stand in no table of results.

The middle of two launches a side. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three:

| model | task | 0.17.0: prompt, reply tok/s | 0.20.0: prompt, reply tok/s | whole task, 0.17.0 | 0.20.0 | 0.20.0 takes | launches overlap |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | short chat | 344, 132 | 347, 130 | 1.030 s | 1.038 s | +0.8 % | yes |
| Qwen3 0.6B | 1K text | 262, 60.6 | 258, 58.8 | 9.391 s | 9.606 s | +2.3 % | yes |
| Qwen3 1.7B | short chat | 130, 47.7 | 133, 47.2 | 2.829 s | 2.856 s | +1.0 % | yes |
| Qwen3 1.7B | 1K text | 114, 27.4 | 114, 27.3 | 21.192 s | 21.239 s | +0.2 % | yes |

- **Answer by the rule for releases** ([`fairness-rules.md`](../../../methodology/fairness-rules.md), 16.9): in three of the four rows the middle of the whole task is at most 1 % longer, so 0.20.0 is not slower there. In the 1K text of 0.6B it is 2.3 % longer, which is more than the 2 % that the rule allows, and the launches of the two overlap, so that row stays open. No row gains, and the rows of this phone keep 0.17.0.
- **What differs:** 0.20.0 writes the reply more slowly in all four rows, by 0.5 to 3.1 %. The prompt speeds differ by -2 to +2 %, the first token by at most 2 %.
- **Replies:** each release wrote the same text in all its launches. In the short chat of 1.7B the two releases wrote the same text too, in the other rows different ones. All are readable: the thinking of the model, cut at the limit. [`replies.tsv`](replies.tsv) has the checksums.
- **Order:** four blocks: 0.17.0, 0.20.0, 0.20.0, 0.17.0. Between the blocks the app was installed again. [`launches.tsv`](launches.tsv) has every launch: P is 0.17.0, N is 0.20.0.
- **Heat:** iOS reported a normal temperature ("nominal") at the start of every launch but two short chats, one of each release, which ran warm ("fair") from start to end. In the 1K text the phone got warm in the last one or two passes of every launch of 1.7B and of one of 0.6B. With 1.7B the last pass writes 12 to 18 % fewer tokens a second than the second one.
- **Settings:** the same app source, model folders, prompts and context of 2,048 tokens for both releases, temperature 0, 128 reply tokens in the short chat and 256 in the 1K text. The thread count is the engine's own: 3 on this phone, as every record says.

What ran:

| | archive of the release for iOS | sha256 | ONNX Runtime inside |
|---|---|---|---|
| 0.17.0 | `onnxruntime-genai-ios-0.17.0.zip` | `699697a1cf0699978083478a028857c188814f027a41b100dad1116cf45ce6cb` | 1.26.0 |
| 0.20.0 | `onnxruntime-genai-ios-0.20.0.zip` | `dd3c1235e9cecff1606a9d70fb067a9e08b58489671a8e0ba8a78203a23c09a6` | 1.32.0 |

The models are `onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128` of `onnx-community/Qwen3-0.6B-ONNX` and `onnx-community/Qwen3-1.7B-ONNX`.
