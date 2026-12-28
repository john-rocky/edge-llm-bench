# ExecuTorch on the CPU of an iPhone: 1.6.0 beside 1.5.0

iPhone 18 Pro, iOS 27.2 beta 3, 2026-12-28. A trial of releases: its launches compare with each other only, and they stand in no table of results.

The middle of two launches a side. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three:

| model | task | 1.5.0: prompt, reply tok/s | 1.6.0: prompt, reply tok/s | whole task, 1.5.0 | 1.6.0 | 1.6.0 takes | launches overlap |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | short chat | 264, 194 | 270, 195 | 0.733 s | 0.728 s | -0.7 % | no |
| Qwen3 0.6B | 1K text | 579, 79.6 | 660, 75.1 | 5.558 s | 5.461 s | -1.7 % | yes |
| Qwen3 1.7B | short chat | 136, 74.8 | 135, 74.2 | 1.853 s | 1.866 s | +0.7 % | yes |
| Qwen3 1.7B | 1K text | 232, 40.7 | 244, 40.3 | 12.144 s | 11.912 s | -1.9 % | yes |

- **Answer by the rule for releases** ([`fairness-rules.md`](../../../methodology/fairness-rules.md), 16.9): the middle of the whole task is at most 1 % longer in every row, so 1.6.0 is not slower and takes the place of 1.5.0.
- **What differs:** 1.6.0 reads the 1K prompt 14 % faster with 0.6B and 5 % faster with 1.7B, and the reply starts 0.29 s sooner with both. It writes that reply 6 % and 1 % more slowly. In the short chat the two are level. The last block, with 1.5.0, was slower than the first in every row, by up to 6 % of the whole task.
- **Replies:** each release wrote the same text in all its launches, and the two releases wrote different ones. Both are readable: the thinking of the model, cut at the limit. [`replies.tsv`](replies.tsv) has the checksums.
- **Order:** four blocks: 1.5.0, 1.6.0, 1.6.0, 1.5.0. Between the blocks the app was installed again. [`launches.tsv`](launches.tsv) has every launch: P is 1.5.0, N is 1.6.0.
- **Launches made twice:** in the 1K text the passes of one launch get slower one after the other. The last counted pass writes 8 to 9 % fewer tokens a second than the first with 0.6B, and 14 to 16 % fewer with 1.7B. In the first three blocks the tool therefore made these launches once more. The first launch of a row in a block counts. The second is in the list as not counted, and its whole task differs from the first one by at most 3 %.
- **Settings:** the same app source, model files, prompts and context of 2,048 tokens for both releases, temperature 0, 128 reply tokens in the short chat and 256 in the 1K text. The thread count is the engine's own. By the source of both releases that is 2 on this phone, one for each fast core.

What ran:

| | Swift package | `executorch` | `executorch_llm` | `backend_xnnpack` | `threadpool` |
|---|---|---|---|---|---|
| 1.5.0 | `56cc93a96d5f` | `3a861b6f6afd` | `7175eee236b2` | `df8de2e5fd81` | `e036395eadd5` |
| 1.6.0 | `374304c4c7c9` | `2145548f7210` | `aee720a7a0d4` | `fab4e8af45e8` | `df8087643fe7` |

The first column is the package's revision, the others are the first twelve characters of each archive's sha256.

| file | sha256 |
|---|---|
| `Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3` |
| `Qwen3-1.7B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `76b68b2c2735f3808aff9f13bde07043fda24aad2be774aa1ff3d2ea750b553d` |
