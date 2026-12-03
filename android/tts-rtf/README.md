# Android real-time factor (RTF) harness for tts-rtf-v1 (docs/tts-rtf-v1.md "Android leg")

The Android benchmark measures the Qwen3-TTS sample's **own app**
(`john-rocky/litert-samples` `compiled_model_api/text_to_speech_lm/kotlin_cpu/android`,
branch `qwen3-tts-sample`, commit `a1f5edf3948e9575824bf6ea568fc90ad6a8fef0`) through
an instrumentation test that calls the sample's engine exactly as MainActivity does.
This directory keeps the two things added beside the sample so the build can be
reproduced; the sample's `src/main` is not modified.

- `TtsRtfBench.kt` — goes to
  `app/src/androidTest/java/com/google/ai/edge/examples/text_to_speech_lm/TtsRtfBench.kt`.
- `build.gradle.kts.patch` — `testInstrumentationRunner`, the androidx.test /
  junit test dependencies, and the LiteRT AAR pin raised from the sample's 2.1.5 to
  2.1.6 (the runtime version used for the Mac benchmark; `provenance.litertAar` carries the AAR sha256).

Set `LITERT_SAMPLES` to the absolute path to your sample repository clone, `BENCH` to the absolute path to your clone of this repository, and `WORKTREE_ROOT` to an existing local directory where Git can create the two worktrees.

```bash
git -C "$LITERT_SAMPLES" worktree add --detach "$WORKTREE_ROOT/litert-samples-qwen3tts-a1f5edf-wt" a1f5edf3948e9575824bf6ea568fc90ad6a8fef0
cd "$WORKTREE_ROOT/litert-samples-qwen3tts-a1f5edf-wt/compiled_model_api/text_to_speech_lm/kotlin_cpu/android"
git apply "$BENCH/android/tts-rtf/build.gradle.kts.patch"
mkdir -p app/src/androidTest/java/com/google/ai/edge/examples/text_to_speech_lm
cp "$BENCH/android/tts-rtf/TtsRtfBench.kt" app/src/androidTest/java/com/google/ai/edge/examples/text_to_speech_lm/
echo "sdk.dir=$HOME/Library/Android/sdk" > local.properties
JAVA_HOME=$(/usr/libexec/java_home -v 17) ./gradlew --no-daemon :app:assembleDebug :app:assembleDebugAndroidTest
adb -s <serial> install -r -t app/build/outputs/apk/debug/app-debug.apk
adb -s <serial> install -r -t app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
./install_to_device.sh   # the sample's own model push (Hub -> the app's filesDir); the driver verifies every file's hash on the phone
cd "$BENCH" && scripts/tts_rtf_android.py matrices/tts-rtf-v1.cells --campaign <campaign> --serial <serial> --recipes default   # this build has no fast path
```

The harness writes `<name>.json` (timings, stage clocks, tokenizer self-test, VmHWM,
and which graphs the launch ran: the graph files in filesDir, the engine's selection
flags, the graph files the process mapped) and `<name>_24k.wav` under
`/sdcard/Android/data/com.google.ai.edge.examples.text_to_speech_lm/files/tts-rtf/`;
`scripts/tts_rtf_android.py` pulls them, runs the ASR round trip on the Mac and writes
the records.

## Fast-graph recipe row (`recipe=mtp-folded-int8-codec-split`, docs/tts-rtf-v1.md)

Repeat the build steps on `a1f5edf` with the sample's fast-path commit `50fb1674`. The commit comes from
a local clone with the `qwen3-tts-fast-path` branch. Set `FAST_SOURCE` to the absolute path to that clone.
The cherry-pick stays local. Push the three fast graphs to the device next to the
default set, following that branch's `install_to_device.sh`
(`mtp_folded_int8.tflite` goes to filesDir as `mtp_folded.tflite`). The same build runs
both Android configurations. The driver moves the fast files aside for the default configuration.

```bash
git -C "$LITERT_SAMPLES" fetch "$FAST_SOURCE" qwen3-tts-fast-path
git -C "$LITERT_SAMPLES" worktree add --detach "$WORKTREE_ROOT/litert-samples-qwen3tts-fast-wt" a1f5edf3948e9575824bf6ea568fc90ad6a8fef0
cd "$WORKTREE_ROOT/litert-samples-qwen3tts-fast-wt" && git -c user.name=john-rocky -c user.email=rockyshikoku@gmail.com cherry-pick 50fb167438ab3bb1ff1d6f55d2708aa5cdd5c1b3
cd compiled_model_api/text_to_speech_lm/kotlin_cpu/android   # then the patch / harness copy / build / install lines above
M="$BENCH/.build/tts-models/Qwen3-TTS-12Hz-0.6B-Base"
HF_HUB_DISABLE_XET=1 hf download litert-community/Qwen3-TTS-12Hz-0.6B-Base codec_partA.tflite mtp_folded_int8.tflite codec_partB.tflite --revision 528cca7d2ddf6f5c1e1127f24a7f8786f80fa6e8 --local-dir "$M"
for p in "mtp_folded_int8.tflite mtp_folded.tflite" "codec_partA.tflite codec_partA.tflite" "codec_partB.tflite codec_partB.tflite"; do
  adb -s <serial> push "$M/${p%% *}" /data/local/tmp/${p##* }; adb -s <serial> shell chmod 644 /data/local/tmp/${p##* }
  adb -s <serial> shell run-as com.google.ai.edge.examples.text_to_speech_lm cp /data/local/tmp/${p##* } files/${p##* }
  adb -s <serial> shell rm /data/local/tmp/${p##* }; done
cd "$BENCH" && TTS_ANDROID_APP_DIR="$WORKTREE_ROOT/litert-samples-qwen3tts-fast-wt/compiled_model_api/text_to_speech_lm/kotlin_cpu/android" \
  scripts/tts_rtf_android.py matrices/tts-rtf-v1.cells --campaign <campaign> --serial <serial> --pause 120 --interleave --wait-uncapped --warmup-rounds 1
```
