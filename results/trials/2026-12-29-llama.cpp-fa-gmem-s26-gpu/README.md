# llama.cpp b13642 on the Galaxy S26's GPU: with and without `GGML_OPENCL_FA_GMEM=1`, 4 models and 4 tasks

Galaxy S26 (SM-S942Q), 2026-12-27 (1K text) and 2026-12-29 (the other tasks). A trial of one setting: its launches compare with each other only. No page and no table of rows reads this folder.

The setting keeps the data of the attention in the GPU's on-chip memory. llama.cpp's [page on OpenCL](https://github.com/ggml-org/llama.cpp/blob/b13642/docs/backend/OPENCL.md) names it, and it is off by default.

Whole task, how many times as fast with the setting, and the answer of §16.8 of the [rules](../../../methodology/fairness-rules.md) (middle of the launches of each side):

| model | short chat | 1K text | 1,024 / 256 | 8,192-token text |
|---|---|---|---|---|
| Qwen3 0.6B | not slower, 1.12 times | not slower, 1.84 times | not slower, 1.94 times | - |
| Qwen3 1.7B | not slower, 1.10 times | not slower, 1.46 times | not slower, 2.00 times | not slower, 2.30 times |
| Gemma 4 E2B | not slower, 1.00 times | not slower, 1.06 times | not slower, 1.17 times | - |
| Qwen3 4B | not slower, 1.03 times | not slower, 1.04 times | not slower, 1.05 times | - |

- **Result:** by §16.8 no model and no task is slower with the setting, and for three of the four models (Qwen3 0.6B, Qwen3 1.7B, Gemma 4 E2B) at least one task took more than 5 % less time. So the GPU rows of this phone run with it from b13642 on ([`android/phone-settings.json`](../../../android/phone-settings.json)).
- **First token** (llama-server's own time for the prompt): it comes more than 5 % later with the setting for Qwen3 1.7B in the 8,192-token text (7,753 to 8,479 ms); Gemma 4 E2B in the short chat (64 to 70 ms, launches overlap) and in the 1K text (802 to 1,018 ms, launches overlap).
- **Order of the launches** for each model and task: without, with, with, without, without, with. The phone rests for 45 seconds after each launch, and up to 4 minutes longer while its clock limits are low. Then the next launch starts anyway. After each launch of the 8,192-token text the phone also rested until its battery was at 36 °C or less, for 10 minutes at most.
- **Two stopped runs:** one launch of Qwen3 4B at 1,024 / 256 warms the phone by 4 to 6 °C. The first two runs of this pair on 29 December were stopped when the phone got too hot, so their five launches do not count. They took 17.4 and 15.4 s without the setting and 17.7, 18.3 and 16.2 s with it. The battery had 40.7 and 36.1 °C at their start without it and 42.4, 43.0 and 39.1 °C with it. The last launch of the first run began at Android's severe thermal status (3). Taken alone, each of the two runs would say that the setting is slower. In the third run the phone cooled to 37 °C after each launch, and its six launches count. This choice was made before the numbers of this pair were read. Their battery began at 37.4, 36.6 and 36.5 °C without the setting and 36.6, 36.3 and 36.4 °C with it.
- **The long text:** §16.8 also asks for the longest prompt that a tested model has in the long-context report. On this phone's GPU only Qwen3 1.7B of these four has one with llama.cpp, a text of 8,192 tokens. That report runs it with a Q4_0 file, so this pair does too. The other tasks of Qwen3 1.7B ran the Q4_K_M file.
- **What a launch is:** in the short chat (19 to 27 tokens in, 128 out), the 1K text (1,130 to 1,355 in, 256 out) and the 8,192-token text (7,843 in, 256 out) a new `llama-server` answers the same request twice, 5 seconds apart, and the second pass counts. At 1,024 / 256 two runs of `llama-bench`, one after the other, time the prompt (one sample) and the reply (the second of two samples). Together they are one launch here, and it has no time to the first token. The whole task is the time for the prompt plus the time for the reply.
- **Clocks and heat:** the battery had 28 to 43 °C at the start of the launches that count. [`launches.tsv`](launches.tsv) has it for every launch, with the lowest clock limits (GHz) that Android set for the two groups of CPU cores while the counted pass ran, at 1,024 / 256 during the whole launch. In nine of the thirteen pairs these limits were lower without the setting and in four the same (median of the three launches), so a part of those gains can come from the clocks. The gap was widest for Qwen3 1.7B at 1,024 / 256: 2.0 and 2.0 GHz without it, 3.4 and 3.8 GHz with it. There the slowest launch with the setting took 7.1 s and the fastest without it 9.8 s. On 29 December Android reported a moderate thermal status (2) at the start of 7 of the launches that count, 3 without the setting and 4 with it, and never a severe one. On 27 December the status was not read.
- **Proof in the logs:** every launch with the setting names the program `kernel_flash_attn_gmem`, and no launch without it does.
- **Replies:** in the short chat Qwen3 1.7B, Qwen3 4B and Gemma 4 E2B write the same 128 tokens with and without the setting. The 128 tokens of Qwen3 0.6B and the 256 tokens of all four models in the 1K text differ. The 256 tokens of the long text differ as well, and with the setting one of its three launches goes on in other words than the other two after the first 54 words.
- **Answers:** on 27 December the phone answered the same questions of GSM8K's test set both ways. Right without and with it: Qwen3 0.6B 22 and 22 of 40, Qwen3 1.7B 34 and 33 of 40, Gemma 4 E2B 16 and 16 of 20, Qwen3 4B 20 and 19 of 20. So two models answered one question fewer with the setting and two the same number. That is too few questions to show a small difference.

All counted launches:

| model, task | setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|---|
| Qwen3 0.6B, short chat | without | 634.4, 587.2, 614.3 | 82.9, 83.0, 82.7 | 1.56, 1.56, 1.57 |
| Qwen3 0.6B, short chat | with the setting | 646.8, 655.7, 521.3 | 94.2, 93.3, 92.8 | 1.38, 1.39, 1.41 |
| Qwen3 0.6B, 1K text | without | 2501.2, 2531.3, 2482.6 | 40.3, 40.2, 40.4 | 6.88, 6.88, 6.86 |
| Qwen3 0.6B, 1K text | with the setting | 2628.3, 2626.4, 2620.0 | 79.2, 79.0, 79.9 | 3.73, 3.74, 3.71 |
| Qwen3 0.6B, 1,024 / 256 | without | 2848.4, 2805.0, 2807.0 | 42.8, 41.2, 41.3 | 6.34, 6.58, 6.56 |
| Qwen3 0.6B, 1,024 / 256 | with the setting | 2866.7, 2805.4, 2835.6 | 84.7, 84.4, 85.8 | 3.38, 3.40, 3.35 |
| Qwen3 1.7B, short chat | without | 407.8, 347.3, 346.8 | 40.9, 40.8, 40.8 | 3.15, 3.17, 3.17 |
| Qwen3 1.7B, short chat | with the setting | 365.2, 348.1, 392.2 | 44.7, 44.8, 44.6 | 2.89, 2.89, 2.90 |
| Qwen3 1.7B, 1K text | without | 1196.0, 1110.4, 1038.7 | 27.2, 26.2, 25.5 | 10.5, 11.0, 11.3 |
| Qwen3 1.7B, 1K text | with the setting | 1223.9, 1219.3, 1058.2 | 39.9, 40.0, 38.9 | 7.49, 7.49, 7.83 |
| Qwen3 1.7B, 1,024 / 256 | without | 1264.5, 1251.6, 1252.7 | 19.6, 28.5, 17.8 | 13.9, 9.79, 15.2 |
| Qwen3 1.7B, 1,024 / 256 | with the setting | 1277.1, 1267.8, 1268.6 | 42.1, 41.7, 40.9 | 6.88, 6.95, 7.06 |
| Qwen3 1.7B, 8,192-token text | without | 1010.3, 1015.6, 1011.6 | 8.1, 7.9, 8.0 | 39.3, 40.2, 39.5 |
| Qwen3 1.7B, 8,192-token text | with the setting | 925.0, 929.3, 924.4 | 29.4, 29.2, 29.3 | 17.2, 17.2, 17.2 |
| Gemma 4 E2B, short chat | without | 414.3, 487.0, 424.2 | 27.2, 29.9, 30.4 | 4.73, 4.30, 4.24 |
| Gemma 4 E2B, short chat | with the setting | 387.7, 386.3, 480.1 | 29.3, 29.9, 29.8 | 4.41, 4.31, 4.31 |
| Gemma 4 E2B, 1K text | without | 984.9, 1432.0, 1409.0 | 19.1, 22.9, 22.8 | 14.5, 11.9, 12.0 |
| Gemma 4 E2B, 1K text | with the setting | 1109.3, 1109.9, 1558.3 | 23.4, 24.7, 27.3 | 11.9, 11.3, 10.1 |
| Gemma 4 E2B, 1,024 / 256 | without | 1978.1, 1798.1, 1724.5 | 26.1, 22.4, 22.2 | 10.3, 12.0, 12.1 |
| Gemma 4 E2B, 1,024 / 256 | with the setting | 2145.3, 2142.9, 1851.1 | 29.6, 26.2, 25.2 | 9.14, 10.2, 10.7 |
| Qwen3 4B, short chat | without | 199.6, 137.5, 135.4 | 17.8, 17.5, 17.5 | 7.22, 7.41, 7.39 |
| Qwen3 4B, short chat | with the setting | 136.5, 137.8, 202.2 | 17.9, 18.1, 17.9 | 7.23, 7.16, 7.19 |
| Qwen3 4B, 1K text | without | 313.6, 282.0, 287.6 | 14.1, 13.5, 13.6 | 22.4, 23.6, 23.5 |
| Qwen3 4B, 1K text | with the setting | 284.2, 293.1, 285.9 | 14.4, 14.3, 14.4 | 22.5, 22.4, 22.5 |
| Qwen3 4B, 1,024 / 256 | without | 500.3, 501.7, 502.5 | 18.3, 18.6, 18.7 | 16.0, 15.8, 15.8 |
| Qwen3 4B, 1,024 / 256 | with the setting | 500.5, 503.9, 503.8 | 19.6, 19.7, 19.6 | 15.1, 15.0, 15.1 |

What ran:

| public file | sha256 |
|---|---|
| https://github.com/ggml-org/llama.cpp/releases/download/b13642/llama-b13642-bin-android-arm64-snapdragon.tar.gz | `a8ce5aa9a213bf1d891486eac721333fd9bf29dacb6532d2a88bd9ca0f72a51d` |
| https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/blob/f2d6f9ca53a254cc379437c49e4b2eb447f779df/Qwen3-0.6B-Q4_K_M.gguf | `ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a` |
| https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/blob/bd59ef4c1c7af8b7ade0d473f3ab0d48b9f1d338/Qwen3-1.7B-Q4_K_M.gguf | `b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897` |
| https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/gemma-4-E2B-it-Q4_K_M.gguf | `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8` |
| https://huggingface.co/unsloth/Qwen3-4B-GGUF/blob/9b5c4f3506ac99d74e59ecd9aa9abb05537b7f59/Qwen3-4B-Q4_K_M.gguf | `f6f851777709861056efcdad3af01da38b31223a3ba26e61a4f8bf3a2195813a` |
| https://huggingface.co/mlboydaisuke/edge-llm-bench-files/blob/e833a3b8198577dead18c9dbefcdf3028f5f2c14/Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf | `a713fb11a774da7302a23e15373cdcb15c973bd0dbb1eb7863cc4f1a91da5470` |
