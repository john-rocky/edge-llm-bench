Prebuilt `litert_lm_main` and `litert_lm_advanced_main` for Android arm64, built from [google-ai-edge/LiteRT-LM $tag]($upstream), with the tag's $library_count and Google's prebuilt GPU accelerator beside them.

$accelerator_paragraph

It differs from [android-litert-lm-$tag]($release_url/android-litert-lm-$tag) in the GPU accelerator only. For the GPU, use this release.

How to use it:

- Attached phone: unpack it into `android/bin/` and rename the unpacked directory, `$archive_root/`, to `$label/`. Then copy it to the phone with the adb lines at the end of "Side builds" in `android/README.md`, with `$label` in place of `main-b7c40ea81`. A LiteRT-LM row picks this build with `engine-build=$label`.
- Developer Device Platform phone over Device Run: unpack it anywhere, rename the unpacked directory to `$label/`, point `BENCH_ANDROID_BIN_DIR` at its parent, and add `--engine-build $label` to the `./bench matrix ... --ddp` lines in `docs/ddp-phone.md`. LiteRT-LM rows that pick no build with `engine-build=` of their own then run on this build. The GPU rows of the dashboard matrix that `docs/ddp-phone.md` runs pick `$dashboard_gpu_build`$dashboard_build_note.

`SHA256SUMS` inside the archive covers all $file_count files.

$device_note

Built on $built from the $tag tag (commit $commit) with bazelisk $bazelisk, bazel $bazel and Android NDK $ndk$fix_suffix. The command was `LITERTLM_TAG=$tag LITERTLM_GPU_ACCELERATOR=prebuilt android/scripts/build_litert_lm_main.sh`, with `LITERTLM_GPU_ACCELERATOR_SO` set to the `$accelerator_name` above and `LITERTLM_GPU_ACCELERATOR_SOURCE` to where it came from. $license_sentence
