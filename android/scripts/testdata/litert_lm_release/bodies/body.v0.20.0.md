Prebuilt `litert_lm_main` and `litert_lm_advanced_main` for Android arm64, built from [google-ai-edge/LiteRT-LM v0.20.0](https://github.com/google-ai-edge/LiteRT-LM/releases/tag/v0.20.0), with the tag's two prebuilt `.so` files beside them.

For the GPU, use [android-litert-lm-v0.20.0-pregpu](https://github.com/john-rocky/edge-llm-bench/releases/tag/android-litert-lm-v0.20.0-pregpu), which loads Google's prebuilt GPU accelerator.

How to use it:

- Attached phone: unpack it into `android/bin/` and rename the unpacked directory, `litert-lm-v0.20.0-android-arm64/`, to `v0.20.0/`. Then copy it to the phone with the adb lines at the end of "Side builds" in `android/README.md`, with `v0.20.0` in place of `main-b7c40ea81`. A LiteRT-LM row picks this build with `engine-build=v0.20.0`.
- Developer Device Platform phone over Device Run: unpack it anywhere, rename the unpacked directory to `v0.20.0/`, point `BENCH_ANDROID_BIN_DIR` at its parent, and add `--engine-build v0.20.0` to the `./bench matrix ... --ddp` lines in `docs/ddp-phone.md`. LiteRT-LM rows that pick no build with `engine-build=` of their own then run on this build.

`SHA256SUMS` inside the archive covers all four files.

Checked on 2026-12-05 on the CPU of a Pixel 8a (Android 16) with `litert-community/Qwen3-0.6B` (`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`): `litert_lm_main` answered Paris to "What is the capital of France? Answer in one word. /no_think", and `litert_lm_advanced_main` prefilled 1,024 tokens and decoded 256.

Built on 2026-11-30 from the v0.20.0 tag (commit 95df4c2a932b4917ace66fcfef6c154e8d2a6699) with bazelisk 1.29.0, bazel 7.6.1 and Android NDK 29.0.13113456 by `LITERTLM_TAG=v0.20.0 android/scripts/build_litert_lm_main.sh`.
