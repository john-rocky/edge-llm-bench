# LiteRT-LM v0.21.0 on a Linux CPU: the reserved context, with and without YNNPACK

AMD Ryzen 7 5800X 8-Core Processor (16 threads), Ubuntu 24.04.5 LTS, 2026-12-24, 07:14 to 07:18 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

**Without YNNPACK a larger reserved context makes the reply slower, although the conversation is equally short:** 48.8, 33.3 and 17.8 tok/s with 1,024, 2,048 and 4,096 tokens reserved (the middle of the four counted passes). With YNNPACK the three lie within 2.1 %.

Qwen3 0.6B, 128 prompt tokens and 128 reply tokens, 4 threads. Two launches for each setting, first and second:

| | 1,024 reserved | 2,048 reserved | 4,096 reserved |
|---|---|---|---|
| reply without YNNPACK, tok/s | 48.2, 48.9 | 33.4, 33.3 | 17.9, 17.8 |
| reply with YNNPACK, tok/s | 75.6, 76.4 | 78.6, 76.1 | 75.2, 76.2 |
| prompt without YNNPACK, tok/s | 277, 278 | 213, 213 | 139, 139 |
| prompt with YNNPACK, tok/s | 347, 345 | 345, 344 | 347, 343 |

- **Reserved context** is `max_num_tokens`, the room that LiteRT-LM keeps for the whole conversation. 256 of these tokens are in use at the end of each pass.
- **YNNPACK** is a newer library for the CPU inside LiteRT-LM, which turns it on by default for this file. “Without” means `enable_ynnpack=False`. Then XNNPACK handles 1,711 of the 1,946 nodes in the graph that writes the reply. The log counts the graph twice; this is the count after its composite operations are opened. Each of the six logs with YNNPACK had 339 error lines saying `allow_blockwise was not true`. All six launches still produced the numbers above.
- **A number** is the mean of passes 2 and 3 of one launch. The first pass is not counted. Two launches of one setting differ by at most 3.2 % in the reply.
- **Order:** as in `launches.tsv`, once forwards and once backwards. Each launch is a new process, with 3 seconds between them.
- **Other programs:** the load average falls from 9.4 to 3.1 during the trial, because it still counts the minutes before. In the first minute other programs took
  about 5 and 10 processor seconds beside launches 1 and 3, a quarter and a third of one core. The same settings ran again as launches 12 and 10, and the reply differs by 1.5 and 0.4 %. After the first minute there is no such reading.
- **Limits:** one model, one machine, two launches for each setting. Other models were not measured.
- **Program:** Google's Python package [litert-lm-api 0.21.0](https://pypi.org/project/litert-lm-api/0.21.0/) for Linux, sha256 `abd1741a9236016f6d43d0ee64a5bc9e40752181021a314eaac48e2879656709`, Python 3.12.3.
- **Model:** `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` of [litert-community/Qwen3-0.6B](https://huggingface.co/litert-community/Qwen3-0.6B), sha256 `bf1aba9ce8d963124407353c6aa4cbf72eba78db21ae133de983eac672ce83e0`.
- **Files:** `passes.jsonl` has every pass as LiteRT-LM printed it, `log-lines.tsv` the lines of the twelve logs that this page cites and how often each stands there.

One launch, here with 2,048 tokens and without YNNPACK:

```python
import litert_lm

with litert_lm.Benchmark("Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", backend=litert_lm.interfaces.CPU(thread_count=4), max_num_tokens=2048,
                         cache_dir=":nocache", prefill_tokens=128, decode_tokens=128, enable_ynnpack=False) as engine:
    for _ in range(3):
        print(engine.run())
```
