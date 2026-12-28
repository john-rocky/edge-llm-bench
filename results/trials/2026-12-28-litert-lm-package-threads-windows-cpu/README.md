# Number of threads on a Windows laptop's CPU: Google's Python package for LiteRT-LM v0.21.0

Laptop with an Intel Core Ultra 9 386H (4 fast and 12 slower cores), Windows, 2026-12-28, 09:01 to 09:37 JST. A trial of a setting: its launches compare with each other only, and they stand in no table of results.

The middle of three launches a row. Each launch makes one pass that does not count and then three that do, and its value is the middle of those three:

| model | task | threads | prompt, tok/s | reply, tok/s | first token | whole task | against the default |
|---|---|---|---|---|---|---|---|
| Qwen3 0.6B | short chat | default (4) | 37.8 | 89.0 | 514 ms | 1.950 s | |
| Qwen3 0.6B | short chat | 6 | 46.4 | 89.4 | 421 ms | 1.849 s | -5.2 % |
| Qwen3 0.6B | short chat | 8 | 55.9 | 84.7 | 352 ms | 1.855 s | -4.9 % |
| Qwen3 0.6B | 1,024 / 256 | default (4) | 225.6 | 63.5 | 4,554 ms | 8.561 s | |
| Qwen3 0.6B | 1,024 / 256 | 6 | 287.2 | 66.6 | 3,581 ms | 7.407 s | -13.5 % |
| Qwen3 0.6B | 1,024 / 256 | 8 | 343.3 | 65.5 | 2,998 ms | 6.882 s | -19.6 % |
| Gemma 4 E2B | short chat | default (4) | 98.6 | 33.0 | 233 ms | 4.079 s | |
| Gemma 4 E2B | short chat | 6 | 106.5 | 28.5 | 223 ms | 4.681 s | +14.8 % |
| Gemma 4 E2B | short chat | 8 | 100.1 | 23.3 | 243 ms | 5.693 s | +39.6 % |
| Gemma 4 E2B | 1,024 / 256 | default (4) | 593.1 | 33.2 | 1,757 ms | 9.439 s | |
| Gemma 4 E2B | 1,024 / 256 | 6 | 719.6 | 28.6 | 1,458 ms | 10.387 s | +10.0 % |
| Gemma 4 E2B | 1,024 / 256 | 8 | 747.9 | 23.6 | 1,411 ms | 12.237 s | +29.6 % |

- **Answer by the rule for settings** ([`fairness-rules.md`](../../../methodology/fairness-rules.md), 16.8): 6 and 8 threads are both slower for Gemma 4 E2B in both tasks, so the rows keep the package's default of 4.
- **The two models differ:** with Qwen3 0.6B every launch with 6 or 8 threads was shorter than every one with the default. With Gemma 4 E2B every one was longer: the prompt of 1,024 tokens is read up to 26 % faster, and the reply is up to 29 % slower. In the package Qwen3 0.6B ran with YNNPACK and XNNPACK, Gemma 4 E2B with XNNPACK.
- **What the counts did:** cores more than 30 % busy during a launch: 4 with the default, 6 to 8 with 6 threads and 8 or 9 with 8 for Qwen3 0.6B. For Gemma 4 E2B it was 4 or 5 with 6 threads and 4 to 7 with 8.
- **Replies:** in the short chat each model wrote the same text with every count.
- **Order of the launches:** three rounds a row group: default, 6, 8; then default, 8, 6; then 8, default, 6. About 30 seconds lie between two launches. The first launch of each model wrote the package's weight cache and does not count. [`launches.tsv`](launches.tsv) has every launch.
- **Settings:** context 2,048 tokens. The count is the package's own option `thread_count`; the default launches pass none.

What ran:

| file | sha256 |
|---|---|
| `litert_lm_api-0.21.0-py3-none-win_amd64.whl` | `61cb47b03af6fb0627dd3e426aa3d98577ef35c33ed2a82d4d212014d3c73dde` |
| `gemma-4-E2B-it.litertlm` | `3bbd6af6e175fec302cf1a0ebbbf13a0dd15a446215e20abec980042d9f27415` |
| `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` | `bf1aba9ce8d963124407353c6aa4cbf72eba78db21ae133de983eac672ce83e0` |
