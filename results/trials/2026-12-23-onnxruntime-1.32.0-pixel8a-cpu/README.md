# ONNX Runtime on the Pixel 8a's CPU: 1.32.0 against 1.30.0

Pixel 8a, 2026-12-23, 12:17 to 12:29 JST. A trial of settings: its launches compare with each other only. No page and no table of rows reads this folder.

| setting | what ran |
|---|---|
| A | ONNX Runtime 1.30.0 |
| B | ONNX Runtime 1.30.0 with `ORT_GQA_DISABLE_FLASH_ATTENTION=1` |
| C | ONNX Runtime 1.32.0 |

**Qwen3 0.6B, the 1K text, 256 tokens of reply**

| setting | prompt, tok/s | reply, tok/s | whole task, s |
|---|---|---|---|
| A | 28.1, 27.4 | 24.4, 22.3 | 58.7, 60.9 |
| B | 160.4, 161.2 | 22.6, 22.9 | 19.8, 19.6 |
| C | 195.5, 196.7 | 24.8, 24.8 | 17.2, 17.2 |

- **Order of the counted launches:** A B C C B A. Each launch is a new process. After each launch the phone rests for 60 seconds, and then the next one waits until the clock limit of every core is at 95 % of its maximum or higher.
- **Speeds** are the ones that the program prints. The whole task is computed from them (prompt tokens / prompt speed + reply tokens / reply speed), without loading. Where a log does not give the number of prompt tokens, it is 1,355 for Qwen3 and 1,123 for Gemma 4, as the stored records count this text; `-` for a short chat without it.
- **`launches.tsv`** has one line a launch with the battery's temperature before it and the lowest clock limit during it, in percent of the highest seen in this trial. In the logs, `CEIL` lines are those limits, one number for each group of cores, every half second.
- All three settings use GenAI 0.17.0 and the program `ortgenai_run` of `android/ortgenai/`, on four of the nine cores (`taskset f0`).
- Model: [onnx-community/Qwen3-0.6B-ONNX](https://huggingface.co/onnx-community/Qwen3-0.6B-ONNX/tree/da1453100cf3ff33ef56d17983fc7a8648706db6/onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128).
- Paths on the phone are shortened in these logs.
- The first launch (`look` in its name) is one of llama.cpp and is not part of the comparison. It is kept because it ran in the same series.

| public file | sha256 |
|---|---|
| https://github.com/microsoft/onnxruntime-genai/releases/download/v0.17.0/onnxruntime-genai-android-0.17.0.aar | `f8b28a9ce448d97e0d5ab9614eae018a4d994d739de84e9fc5f9ff3b6673dd50` |
| https://repo1.maven.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.30.0/onnxruntime-android-1.30.0.aar | `e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1` |
| https://repo1.maven.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.32.0/onnxruntime-android-1.32.0.aar | `8e8dbb412ed4939675a157702f0c1e3621b436a645af7f7244536ac20bfad628` |
