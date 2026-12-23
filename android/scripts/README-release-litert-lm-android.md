# Release LiteRT-LM Android binaries

From the bench root, set `TAG` to the LiteRT-LM tag and choose a build work directory outside the bench checkout. The builder uses Bazelisk, the Android NDK and Git LFS. It builds the CPU and Maven-backed pregpu labels, stages their pins, and prepares archives and bodies with `<CHECKED>` placeholders.

```sh
python3 android/scripts/release_litert_lm_android.py "$TAG" --work-dir "$BUILD_WORK"
```

## Third-party notices

Each archive carries three files beside the binaries, and each release attaches them: `LICENSE-LiteRT-LM.txt`, `LICENSE-Dawn.txt` and `THIRD_PARTY_LICENSES.txt`. The first two are in `android/scripts/release_licenses/`. The third lists what is linked into the tag's binaries, so it is made per tag from the finished build and committed as `release_licenses/$TAG/THIRD_PARTY_LICENSES.txt`. On a new tag the command above builds, stops at this step and names the missing file.

```sh
AAR_VERSION=2.5.0  # the version in the gpu_accelerator_file line of the -pregpu BUILD_INFO
curl -fsSLO "https://dl.google.com/android/maven2/com/google/ai/edge/litert/litert-gpu/$AAR_VERSION/litert-gpu-$AAR_VERSION.aar"
python3 android/scripts/third_party_licenses.py write "$TAG" \
  --workspace "$BUILD_WORK/LiteRT-LM-$TAG" --ndk "$ANDROID_NDK_HOME" \
  --output-base "$BUILD_WORK/cache/bazel_$TAG.noindex" \
  --output-user-root "$BUILD_WORK/cache/bazel_root.noindex" \
  --aar "litert-gpu-$AAR_VERSION.aar" --aar-version "$AAR_VERSION"
```

Then rerun the release command with `--from-built "$BUILD_WORK/build/android/bin"` and a fresh `--work-dir`.

`write` stops on a linked repository that has no licence file and on one whose version it cannot read. Both are settled in `release_licenses/overrides.json`. Libraries that come prebuilt (Dawn and what is inside it) are components under `release_licenses/extra/`: their commits are the ones the tag's Dawn pins, so look at them again when LiteRT moves its Dawn.

The release script reads every binary before it packs: a library whose name stands in a binary and has no entry, an entry without a licence text, or a file made for another `litert-gpu` version stops it. The same check by hand:

```sh
python3 android/scripts/third_party_licenses.py check \
  "android/scripts/release_licenses/$TAG/THIRD_PARTY_LICENSES.txt" "$BUILD_WORK/build/android/bin/$TAG"/litert_lm_* \
  "$BUILD_WORK/build/android/bin/$TAG"/*.so
```

A library that leaves no name in a binary is not seen by this check; `write` takes the list from the build graph.

## Phone check and publishing

Check the CPU and pregpu builds on a phone. Record each check in its own Markdown file, `$NOTE_DIR/$TAG.md` and `$NOTE_DIR/$TAG-pregpu.md`.

Copy the two `litert-lm` entries from `$BUILD_WORK/engine-pins.json` to `android/engine-pins.json`, commit and push them to main, then run `--publish`.

Choose a fresh `RELEASE_WORK` outside the bench checkout for the final bodies and release readbacks.

```sh
python3 android/scripts/release_litert_lm_android.py "$TAG" --work-dir "$RELEASE_WORK" \
  --from-built "$BUILD_WORK/build/android/bin" --device-note-dir "$NOTE_DIR" --publish
```

The script checks the pins in the working tree and at HEAD, requires HEAD to be an ancestor of local `origin/main`, and uses that commit as the release target. It creates the pregpu release first, verifies its archive, notes and asset names against GitHub, and then does the same for the CPU release. Use `--not-latest` when publishing an older tag.

A rerun verifies all existing releases before creating any missing releases. If a readback differs, fix or delete the public release before rerunning in the same `RELEASE_WORK`.
