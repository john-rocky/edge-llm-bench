# Pixel 8a (akita)

Google Tensor G3, Mali GPU. Authorize USB debugging with the screen unlocked. The schedule uses `f0` to keep workers on cores 4–7, except for LiteRT-LM, which sets its own affinity. Use four CPU threads for llama.cpp and ExecuTorch. LiteRT-LM and ONNX Runtime choose their own thread counts.

The dashboard job reboots only when the schedule sets `reboot_before` and uptime exceeds its limit.

Follow [the Android setup](../android/README.md) to install the pinned files in `/data/local/tmp/llmbench`. Use the CPU or GPU route. The Qualcomm NPU route needs a different chipset.

Keep USB connected for speed runs with the screen on or off. For the Snapdragon binary put `/vendor/lib64` last in `LD_LIBRARY_PATH`. For a manual energy check, unplug the phone and measure the change in `batterystats` over the run (see [Android measurements](../methodology/android.md#metrics--measured-vs-absent-absent-stays-absent)). Before a split run, check the file limits in `models/tracked-models.json` and each row’s `exclude-on=` in the scheduled list. Record the Android version and security patch for each run.
