Prebuilt `litert_lm_main` and `litert_lm_advanced_main` for Android arm64, built from [google-ai-edge/LiteRT-LM $tag]($upstream), with the tag's $library_count beside them.

For the GPU, use [android-litert-lm-$tag-pregpu]($release_url/android-litert-lm-$tag-pregpu), which loads Google's prebuilt GPU accelerator.

How to use it:

- Attached phone: unpack it into `android/bin/` and rename the unpacked directory, `$archive_root/`, to `$label/`. Then copy it to the phone with the adb lines at the end of "Side builds" in `android/README.md`, with `$label` in place of `main-b7c40ea81`. A LiteRT-LM row picks this build with `engine-build=$label`.
- Developer Device Platform phone over Device Run: unpack it anywhere, rename the unpacked directory to `$label/`, point `BENCH_ANDROID_BIN_DIR` at its parent, and add `--engine-build $label` to the `./bench matrix ... --ddp` lines in `docs/ddp-phone.md`. LiteRT-LM rows that pick no build with `engine-build=` of their own then run on this build.

`SHA256SUMS` inside the archive covers all $file_count files.

$device_note

Built on $built from the $tag tag (commit $commit) with bazelisk $bazelisk, bazel $bazel and Android NDK $ndk by `LITERTLM_TAG=$tag android/scripts/build_litert_lm_main.sh`$fix_suffix.
