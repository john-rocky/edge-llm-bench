# LiteRT-LM v0.21.0 on a Windows laptop's CPU: Google's own package against our build

Laptop with an Intel Core Ultra 9 386H (4 fast and 12 slower cores), Windows, 2026-12-24, 01:48 to 02:15 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| P | Google's package as it is |
| X | the same package with YNNPACK switched off |
| O | our build of the same tag with Microsoft's compiler |

**Qwen3 0.6B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | first word, ms | reply, tok/s |
|---|---|---|---|
| P | 230.9, 226.4 | 4,451, 4,538 | 62.6, 62.9 |
| X | 191.6, 191.6 | 5,371, 5,370 | 37.7, 37.6 |
| O | 174.1, 172.5 | 5,920, 5,970 | 29.8, 29.5 |

**Qwen3 0.6B, the short chat (19 prompt tokens, 128 reply tokens)**

| setting | first word, ms | reply, tok/s |
|---|---|---|
| P | 515, 516 | 90.7, 89.6 |
| X | 726, 726 | 38.6, 37.2 |
| O | 820 | 29.7 |

**Qwen3 4B, the short chat (19 prompt tokens, 128 reply tokens)**

| setting | first word, ms | reply, tok/s |
|---|---|---|
| P | 4,003, 3,809 | 18.4, 18.7 |
| O | 4,060, 4,030 | 11.7, 11.7 |

- **A number** is the median of passes 2 to 4 of one launch of five passes. `launches.tsv` has every pass. The logs of our build end with a summary, the program's own median of its five passes. The short chat has no prompt speed here: 19 tokens are too few for one.
- **Order of the launches:** P X O at 1,024 / 256, P X O X P in the short chat, O X P at 1,024 / 256 for Qwen3 0.6B; P O O P for Qwen3 4B. Our build has one launch in the short chat of Qwen3 0.6B, all others two.
- A launch counts only when no login, no copy over the network and no other program with half a core or more ran beside it. Those that did not meet that were made again or left out; they are not in this folder.
- **What the two builds differ in.** The package has YNNPACK, a newer CPU library, and uses it for these two models: its logs say `YNNPackDelegate`. Our build has only XNNPACK, because the build file of the tag leaves YNNPACK out on Windows (`.bazelrc`: a part of it does not compile with Microsoft's compiler). With YNNPACK switched off the package still replies 1.27 times as fast as our build at 1,024 / 256; two things differ there, the program around the library and the way the library was built, and this trial does not separate them.
- **Threads:** our build prints 4. The package was given no number; 4 is the default in the source of the tag.
- **The package:** [litert-lm-api 0.21.0](https://pypi.org/project/litert-lm-api/0.21.0/), `litert_lm_api-0.21.0-py3-none-win_amd64.whl` (sha256 `61cb47b03af6fb0627dd3e426aa3d98577ef35c33ed2a82d4d212014d3c73dde`), its `litert-lm.dll` with sha256 `303336effbb8e427dd385a1b0ff1f41700138e87213d7274964d7dde569a1877`. A small script calls the package's own benchmark (1,024 / 256) or a conversation (short chat) five times on one engine.
- **Our build:** `litert_lm_advanced_main_windows.exe`, sha256 `0fa14d02f2187c614b34e533364cdcdbbc4a9ada2e3260efad5a9288814d6a68`, made by `windows/build_litert_lm.ps1` from the tag.
- **Models:** `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` of [litert-community/Qwen3-0.6B](https://huggingface.co/litert-community/Qwen3-0.6B), `qwen3_4b_mixed_int4.litertlm` of [litert-community/Qwen3-4B](https://huggingface.co/litert-community/Qwen3-4B).
- The folders of the computer are shortened to `C:\models` and `C:\bench` in the logs.
