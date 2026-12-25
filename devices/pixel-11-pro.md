# Pixel 11 Pro (grizzly)

Google Tensor G6, PowerVR GPU. Authorize USB debugging and keep the phone unlocked for unattended runs. Set `stay_on_while_plugged_in` to `15` to keep the screen awake while powered. The schedule sets no core mask. Use four CPU threads for llama.cpp and ExecuTorch. LiteRT-LM and ONNX Runtime choose their own thread counts. Leave the vendor OpenCL library on the search path behind the build’s own libraries. LiteRT-LM picks its own cores.

Follow [the Android setup](../android/README.md) to install the pinned files in `/data/local/tmp/llmbench`. Use the CPU or GPU route. The Qualcomm NPU route needs a different chipset.

Keep USB connected for speed runs. For a manual energy check, unplug the phone and measure the change in `batterystats` over the run (see [Android measurements](../methodology/android.md#metrics--measured-vs-absent-absent-stays-absent)). Before a split run, check the file limits in `models/tracked-models.json` and each row’s `exclude-on=` in the scheduled list. Record the Android version and security patch for each run.
