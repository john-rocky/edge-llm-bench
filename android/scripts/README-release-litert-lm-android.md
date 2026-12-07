# Release LiteRT-LM Android binaries

From the bench root, set `TAG` to the LiteRT-LM tag and choose a build work directory outside the bench checkout. The builder uses Bazelisk, the Android NDK and Git LFS. It builds the CPU and Maven-backed pregpu labels, stages their pins, and prepares archives and bodies with `<CHECKED>` placeholders.

```sh
python3 android/scripts/release_litert_lm_android.py "$TAG" --work-dir "$BUILD_WORK"
```

Check the CPU and pregpu builds on a phone. Record each check in its own Markdown file, `$NOTE_DIR/$TAG.md` and `$NOTE_DIR/$TAG-pregpu.md`.

Copy the two `litert-lm` entries from `$BUILD_WORK/engine-pins.json` to `android/engine-pins.json`, commit and push them to main, then run `--publish`.

Choose a fresh `RELEASE_WORK` outside the bench checkout for the final bodies and release readbacks.

```sh
python3 android/scripts/release_litert_lm_android.py "$TAG" --work-dir "$RELEASE_WORK" \
  --from-built "$BUILD_WORK/build/android/bin" --device-note-dir "$NOTE_DIR" --publish
```

The script checks the pins in the working tree and at HEAD, requires HEAD to be an ancestor of local `origin/main`, and uses that commit as the release target. It creates the pregpu release first, verifies its archive, notes and asset names against GitHub, and then does the same for the CPU release. Use `--not-latest` when publishing an older tag.

A rerun verifies all existing releases before creating any missing releases. If a readback differs, fix or delete the public release before rerunning in the same `RELEASE_WORK`.
