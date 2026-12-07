Prebuilt `litert_lm_main` and `litert_lm_advanced_main` for Android arm64, built from [google-ai-edge/LiteRT-LM v0.20.1](https://github.com/google-ai-edge/LiteRT-LM/releases/tag/v0.20.1), with the tag's two prebuilt `.so` files beside them.

For the GPU, use [android-litert-lm-v0.20.1-pregpu](https://github.com/john-rocky/edge-llm-bench/releases/tag/android-litert-lm-v0.20.1-pregpu), which loads Google's prebuilt GPU accelerator.

How to use it:

- Attached phone: unpack it into `android/bin/` and rename the unpacked directory, `litert-lm-v0.20.1-android-arm64/`, to `v0.20.1/`. Then copy it to the phone with the adb lines at the end of "Side builds" in `android/README.md`, with `v0.20.1` in place of `main-b7c40ea81`. A LiteRT-LM row picks this build with `engine-build=v0.20.1`.
- Developer Device Platform phone over Device Run: unpack it anywhere, rename the unpacked directory to `v0.20.1/`, point `BENCH_ANDROID_BIN_DIR` at its parent, and add `--engine-build v0.20.1` to the `./bench matrix ... --ddp` lines in `docs/ddp-phone.md`. LiteRT-LM rows that pick no build with `engine-build=` of their own then run on this build.

`SHA256SUMS` inside the archive covers all four files.

Checked on 2026-12-05 on the CPU of a Pixel 8a (Android 16) with `litert-community/Qwen3-0.6B` (`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`): `litert_lm_main` answered Paris to "What is the capital of France? Answer in one word. /no_think", and `litert_lm_advanced_main` prefilled 1,024 tokens and decoded 256.

Built on 2026-12-04 from the v0.20.1 tag (commit 12e5b6543934ee7a8707dbf8b8093dd232ce52d9) with bazelisk 1.29.0, bazel 7.6.1 and Android NDK 29.0.13113456 by `LITERTLM_TAG=v0.20.1 android/scripts/build_litert_lm_main.sh`, after the one-line change to the tag's `WORKSPACE` below.

To build it yourself, clone the tag into a folder, point `LITERTLM_SRC` at that folder, and make the change there before running the script:

```diff
--- a/WORKSPACE
+++ b/WORKSPACE
@@ -542,6 +542,7 @@
     # "@//ml_drift_delegate/...", which only resolves when LiteRT is the main
     # repository; point it at @litert instead.
     patch_cmds = [
+        "perl -pi -e 's|-I [.]|-I . -I external/ml_drift|' ml_drift/gl/BUILD",
         "sed -i -e 's|\"@//ml_drift_delegate/|\"@litert//ml_drift_delegate/|g' ml_drift/common/task/BUILD ml_drift/common/kernels/BUILD",
     ],
     repo_mapping = {
```
