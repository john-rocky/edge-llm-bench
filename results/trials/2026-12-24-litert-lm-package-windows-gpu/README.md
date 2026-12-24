# LiteRT-LM v0.21.0 on a Windows laptop's NVIDIA GPU

Laptop with an NVIDIA GeForce RTX 5080 Laptop GPU and an Intel Core Ultra 9 386H, Windows, 2026-12-24, 13:51 to 13:57 JST. The trial compares two programs under the same settings. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| P | Google's package as it is |
| O | our build of the same tag with Microsoft's compiler |

**Gemma 4 E2B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | reply, tok/s |
|---|---|---|
| P | 14,456, 14,789, 14,252, 14,592 | 145.9, 147.0, 147.8, 147.2 |
| O | 14,084, 13,427, 13,762 | 146.0, 146.3, 147.7 |

**Qwen3 0.6B, 1,024 prompt tokens and 256 reply tokens**

| setting | prompt, tok/s | reply, tok/s |
|---|---|---|
| P | 11,398, 10,764, 10,679 | 428.3, 434.6, 434.7 |
| O | 10,966, 10,903, 11,011 | 435.3, 438.3, 431.4 |

- **The two take the same time for the whole task.** By the middle values of each side, prompt and reply together take 1.81 s in the package and 1.82 s in our build with Gemma 4 E2B, and 0.68 s in both with Qwen3 0.6B. The prompt of Gemma 4 E2B alone is 5.5 % faster in the package.
- **A number** is the median of passes 2 to 4 of one launch of five passes. `launches.tsv` has every pass, and the processor cores that other programs took in the look just before each launch (programs under 0.05 of a core are left out).
- **The launch order** was P O O P P O with Gemma 4 E2B, then the same with Qwen3 0.6B, and at the end the package once more with Gemma 4 E2B. Other programs took 0.52 of a core just before the package's second launch with Gemma 4 E2B, so it was made again. Both launches are in the table.
- The first launch of our build with each model wrote its cache files. The later ones read them. Without these two launches the middle values of our build are 13,595 and 147.0 tok/s with Gemma 4 E2B, and 10,957 and 434.8 with Qwen3 0.6B. The package keeps no weight cache here.
- **The package** was [litert-lm-api 0.21.0](https://pypi.org/project/litert-lm-api/0.21.0/), `litert_lm_api-0.21.0-py3-none-win_amd64.whl` (sha256 `61cb47b03af6fb0627dd3e426aa3d98577ef35c33ed2a82d4d212014d3c73dde`), its `litert-lm.dll` with sha256 `303336effbb8e427dd385a1b0ff1f41700138e87213d7274964d7dde569a1877`, driven by `windows/litertlm_package_windows.py`.
- **Our build** was `litert_lm_advanced_main_windows.exe`, sha256 `0fa14d02f2187c614b34e533364cdcdbbc4a9ada2e3260efad5a9288814d6a68`, made by `windows/build_litert_lm.ps1` from the tag.
- **The models** were `gemma-4-E2B-it.litertlm` of [litert-community/gemma-4-E2B-it-litert-lm](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm), `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` of [litert-community/Qwen3-0.6B](https://huggingface.co/litert-community/Qwen3-0.6B).
- The folders of the computer are shortened to `C:\models` and `C:\bench` in the logs.
