# ExecuTorch 1.5.1 on the Galaxy S26's CPU: 4, 6 or 8 threads

Galaxy S26 (SM-S942Q), 2026-12-24 (Qwen3 0.6B) and 2026-12-27 (Gemma 4 E2B). A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

The 1K text, up to 256 tokens of reply, the second pass of each launch. The whole task is the time for the prompt and the time for the reply together:

| model | threads | prompt, s | reply, tok/s | whole task, s |
|---|---|---|---|---|
| Qwen3 0.6B | 4 | 2.80, 2.69 | 26.5, 22.6 | 12.4, 14.0 |
| Qwen3 0.6B | 6 | 2.17, 2.19 | 24.1, 23.8 | 12.7, 12.9 |
| Qwen3 0.6B | 8 | 1.96, 1.92 | 31.3, 31.0 | 10.1, 10.1 |
| Gemma 4 E2B | 4 | 5.73, 5.76 | 5.3, 4.6 | 54.3, 61.7 |
| Gemma 4 E2B | 8 | 4.27, 4.27 | 4.9, 5.0 | 56.1, 55.4 |

- **8 against 4 threads**, middle of the two launches: the whole task took 23 % less time with Qwen3 0.6B and 4 % less with Gemma 4 E2B. For Gemma 4 E2B that is less than the difference between its two launches with 4 threads; its prompt was read about 1.35 times as fast. So the rows of this phone run with 8 threads ([`android/phone-settings.json`](../../../android/phone-settings.json)).
- **Order of the launches:** 4, 8, 6, 6, 8, 4 threads and 4, 8, 8, 4 threads. Each launch loads the model once and makes two passes on it, 120 seconds apart. The phone rests for 120 seconds after each launch.
- **Clock limits:** with 8 threads the lowest limit that Android set in a pass was 2.0 to 2.2 GHz, in every pass. With 4 threads it was higher in the first launch of each model, and in the last one as low as with 8. [`launches.tsv`](launches.tsv) has the lowest limit of both groups of cores in every pass, and the battery's temperature before the launch.
- All launches of a model wrote the same reply.

What ran (sha256):

| file | sha256 |
|---|---|
| `et_llama_passes`, as in [`android/engine-pins.json`](../../../android/engine-pins.json) | `8864e5cb30db1874b597754a894644366d90bb5cd0bbc96eea757d1af8dcc051` |
| `et_gemma4_passes`, as in the same file | `63fcc9a31a7ee3e25f7cd65e74b6f3f7fb928fc493d394c56d6225d0c1ee87c0` |
| `Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3` |
| `gemma-4-E2B-it-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte` | `f1db0147579216e39dad7c747ebc9331fb44b9165330805ee2bb12a1a213f384` |

Options: `--temperature=0 --max_new_tokens=256 --passes=2 --rest=120`, and `--cpu_threads=4`, `6` or `8`. For Qwen3 0.6B the launches with 8 threads had no such option: v1.5.1 takes 8 threads on this phone by itself, and its log says so.
