Prebuilt `litert_lm_main` and `litert_lm_advanced_main` for Android arm64, built from [google-ai-edge/LiteRT-LM v0.20.1](https://github.com/google-ai-edge/LiteRT-LM/releases/tag/v0.20.1), with the tag's two prebuilt `.so` files and Google's prebuilt GPU accelerator beside them.

The tag's `prebuilt/android_arm64` folder has no GPU accelerator library, so this build takes `jni/arm64-v8a/libLiteRtClGlAccelerator.so` from `com.google.ai.edge.litert:litert-gpu:2.4.1` on Google Maven, the version that `com.google.ai.edge.litertlm:litertlm-android:0.20.1` depends on.

It differs from [android-litert-lm-v0.20.1](https://github.com/john-rocky/edge-llm-bench/releases/tag/android-litert-lm-v0.20.1) in the GPU accelerator only. For the GPU, use this release.

How to use it:

- Attached phone: unpack it into `android/bin/` and rename the unpacked directory, `litert-lm-v0.20.1-pregpu-android-arm64/`, to `v0.20.1-pregpu/`. Then copy it to the phone with the adb lines at the end of "Side builds" in `android/README.md`, with `v0.20.1-pregpu` in place of `main-b7c40ea81`. A LiteRT-LM row picks this build with `engine-build=v0.20.1-pregpu`.
- Developer Device Platform phone over Device Run: unpack it anywhere, rename the unpacked directory to `v0.20.1-pregpu/`, point `BENCH_ANDROID_BIN_DIR` at its parent, and add `--engine-build v0.20.1-pregpu` to the `./bench matrix ... --ddp` lines in `docs/ddp-phone.md`. LiteRT-LM rows that pick no build with `engine-build=` of their own then run on this build. The GPU rows of the dashboard matrix that `docs/ddp-phone.md` runs pick `v0.19.0-pregpu`, so they do not run on it.

`SHA256SUMS` inside the archive covers all five files.

Checked on 2026-12-05 on a Pixel 8a (Android 16) with `litert-community/Qwen3-0.6B` (`Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`). On the GPU, `litert_lm_main` answered Paris to "What is the capital of France? Answer in one word. /no_think", `litert_lm_advanced_main` prefilled 1,024 tokens and decoded 256, and both logged `Dynamically loaded GPU accelerator(libLiteRtClGlAccelerator.so) registered.` On the CPU, `litert_lm_advanced_main` ran the same 1,024/256 benchmark.

Built on 2026-12-04 from the v0.20.1 tag (commit 12e5b6543934ee7a8707dbf8b8093dd232ce52d9) with bazelisk 1.29.0, bazel 7.6.1 and Android NDK 29.0.13113456, after the one-line change to the tag's `WORKSPACE` below. The command was `LITERTLM_TAG=v0.20.1 LITERTLM_GPU_ACCELERATOR=prebuilt android/scripts/build_litert_lm_main.sh`, with `LITERTLM_GPU_ACCELERATOR_SO` set to the `libLiteRtClGlAccelerator.so` above and `LITERTLM_GPU_ACCELERATOR_SOURCE` to where it came from. The GPU accelerator is Apache-2.0, per its Maven POM.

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
