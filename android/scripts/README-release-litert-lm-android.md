# Release LiteRT-LM Android binaries

From the bench root, set `TAG` to the LiteRT-LM tag and choose a build work directory outside the bench checkout. The builder uses Bazelisk, the Android NDK and Git LFS. It builds the CPU and Maven-backed pregpu labels, stages their pins, and prepares archives and bodies with `<CHECKED>` placeholders.

```sh
python3 android/scripts/release_litert_lm_android.py "$TAG" --work-dir "$BUILD_WORK"
```

## Third-party notices

Each archive carries three files beside the binaries, and each release attaches them: `LICENSE-LiteRT-LM.txt`, `LICENSE-Dawn.txt` and `THIRD_PARTY_LICENSES.txt`. The first two are in `android/scripts/release_licenses/`. The third lists what is linked into the tag's binaries. The command above writes it itself, from the same build, into `$BUILD_WORK/build/android/bin/$TAG/`; a file committed as `release_licenses/$TAG/THIRD_PARTY_LICENSES.txt` is taken instead.

Building and preparing never wait for it. If the build's file covers the binaries and the source notices are settled, `--publish` compares it with the newest committed file of an earlier tag. It proceeds automatically if there are no new components, licence kinds or copyright holders and no changes to existing terms.

An existing component's terms change if its declaration changes or a text names a licence kind absent from both its earlier declaration and its earlier texts. A text the script cannot identify also counts if it adds a line absent from all the component's earlier texts. In any text, a line about terms counts if none of the component's earlier texts has it, however it was wrapped. Each further version of a crate is compared with the crate's earlier entry. This check ignores blank lines, copyright lines and source locations in `Notices in its source files`.

Exit 6 means that all of it is plain, and leaves `THIRD_PARTY_LICENSES.diff` beside the build's file. No licence kind may be new to the file. Each new component's declaration and licence texts must use only Apache-2.0, MIT, BSD-2-Clause or BSD-3-Clause. Existing components may gain holders under any unchanged terms. Once the difference has been read, `--publish --notices-read SHA256` with the SHA-256 of that notices file publishes it.

Exit 4 means that a person reads the file and commits it at the path above. Both are written to `~/.cache/edge-llm-bench/release-notices.log`. `./bench night-report` lists them and calls for a person after exit 4 alone. `third_party_licenses.py diff OLD NEW` lists the whole difference.

To write it by hand, for a tag that is already built:

```sh
AAR_VERSION=2.5.0  # the version in the gpu_accelerator_file line of the -pregpu BUILD_INFO
curl -fsSLO "https://dl.google.com/android/maven2/com/google/ai/edge/litert/litert-gpu/$AAR_VERSION/litert-gpu-$AAR_VERSION.aar"
python3 android/scripts/third_party_licenses.py write "$TAG" \
  --workspace "$BUILD_WORK/LiteRT-LM-$TAG" --ndk "$ANDROID_NDK_HOME" \
  --output-base "$BUILD_WORK/cache/bazel_$TAG.noindex" \
  --output-user-root "$BUILD_WORK/cache/bazel_root.noindex" \
  --aar "litert-gpu-$AAR_VERSION.aar" --aar-version "$AAR_VERSION"
```

Then commit it at `release_licenses/$TAG/` and rerun the release command with `--from-built "$BUILD_WORK/build/android/bin"` and a fresh `--work-dir`.

Licence files are not all of it: some notices stand only inside source files. `write` reads the headers of the files the build compiled and adds, to each library's entry, the copyright lines that no text of the entry names (not for Apache-2.0 or MPL-2.0 alone, which ask for none in a binary) and every comment that states terms of its own. It also names the files of LiteRT-LM that say they are a port of, or taken from, other code, in `THIRD_PARTY_LICENSES.unsettled.txt` beside the file: settle each one, with an entry under `release_licenses/extra/` if it needs a notice, and list it in `release_licenses/provenance.json`; publishing waits for that. An entry under `extra/` can be kept to the builds it is true of ("when": tags, a compiled file, the Rust version, a prebuilt library). The crates inside the Rust standard library are prebuilt: the check reads their names and versions from the binaries and wants each one named.

One limit: another `libwebgpu_dawn.so` goes out without being read (the file then says "not known" for the parts whose version was read from the earlier one), and a library that is new inside it is seen only when `release_licenses/names.json` has its name.

`write` stops on a linked repository that has no licence file, and writes "not read" for a version its rule does not give. Both are settled in `release_licenses/overrides.json`. Libraries that come prebuilt (Dawn and what is inside it) are components under `release_licenses/extra/`: their commits are the ones the tag's Dawn pins, so look at them again when LiteRT moves its Dawn.

Before publishing, the release script reads every binary: a library whose name stands in a binary and has no entry, an entry without a licence text, or a file made for another `litert-gpu` version holds the publication. The same check by hand:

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
