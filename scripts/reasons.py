"""Why a cell has no number, in plain words: the one table for the reasons that a list or a run writes as one word (exclude=, exclude-on=, SKIPPED).
DASHBOARD.md, the dashboard page, LEADERBOARD.md and ./bench page read it. Stdlib only."""
import re

REASONS = {     # any other one is shown as it is written, without its hyphens
    "runtime-not-wired-on-ddp": "this runtime was not started on the cloud phone",
    "settings-not-wired-on-ddp": "this setting of the engine cannot be given on the cloud phone",
    "side-build-not-wired-on-ddp": "this build was not started on the cloud phone",
    "warm-regime-not-supported": "this row needs a second run in one process, which the runtime cannot do here",
    "model-file-not-staged": "the model file was not on the machine",
    "inputs-not-staged": "the model file was not on the machine",
    "not-measured-by-this-list": "the list leaves this row out",
    "app-killed-at-model-load-sigkill": "the system stopped the app while it loaded the model",
    "pixel8a-model-over-size-limit": "this list skips models of this size on this phone",
    "ple-bundle-needs-engine-patch": "the released Core AI runtime cannot run this model's file",
    "core-ai-bundle-not-on-the-iphone": "the iPhone is waiting for the Core AI model file",
    "gemma4-exporter-has-no-mlx-path": "ExecuTorch's exporter for Gemma 4 makes no file for MLX",
    "gemma4-runner-has-no-warm-regime": "ExecuTorch's program for Gemma 4 has no warm-up run, which this row needs",
    "pinned-mlx-swift-lm-has-no-qwen4": "the release of mlx-swift-lm that is measured here has no code for Qwen 4",
    "the-pinned-MLX-has-no-code-for-k2-horizon-which-is-the-type-of-mlx-community-K2-Horizon-7B-8bit":
        "the release of mlx-swift-lm that is measured here has no code for K2 Horizon",
    "source-download-incomplete-6947604008-of-8044982000-bytes": "the download of the model's files stopped before its end",
    "bundle-kv-2048-entries-2k-prefill-plus-256-overruns": "the model file holds 2,048 tokens, too few for 2,048 in and 256 out",
    "litertlm-static-max-num-tokens-1024-rejects-the-1024-token-prompt": "the model file holds 1,024 tokens, too few for this prompt and its reply",
    "litertlm-static-max-num-tokens-1280-text-prompt-of-1024-can-be-longer":
        "the model file holds 1,280 tokens, too few if the 1,024-token text prompt runs long",
    "no-published-genai-model-official-builder-routes-gemma4-to-moe": "no ONNX Runtime GenAI file of this model is published, and the official builder takes it for a mixture-of-experts model",
    "no-sm8850-npu-bundle-published-or-exported": "no model file for the NPU of this chip (SM8850) is published or exported",
    "s26-gpu-garbage-text-at-2k-prefill": "the reply was garbage after a prompt of 2,048 tokens on the Galaxy S26's GPU",
    "gemma4-no-swift-runner-for-text_decoder-method": "ExecuTorch has no Swift program that runs this model's file",
    "quant-method-gemma-mobile-schema-not-loadable-by-mlx-swift-lm-60bd0d7": "mlx-swift-lm cannot load files that are quantized in this way",
    "recipe-not-available-in-lalamo": "lalamo, which makes the files for uzu, cannot make this one",
    "export-deferred-size": "not exported yet, because of its size",
    "phone-measured-only-when-free": "this phone is measured only when it is free; no date",
    "not-in-this-devices-list": "not measured: the lists scheduled for this device do not hold this row",
    "in-a-list-that-starts-by-itself": "not measured yet; it is in a list that starts by itself",
    "this-row-is-in-a-list-of-its-own": "a list of its own measures this row",
    "the-list-would-take-longer-than-a-night": "with this row the list would take longer than a night",
    "another-public-file-of-this-model-runs-here": "not measured any more: another public file of this model runs here",
    "a-faster-public-file-runs-on-this-phone": "not measured any more: a faster public file of this model runs on this phone",
    "another-file-of-this-model-runs-on-this-phone": "not measured: another file of this model runs on this phone",
    # the three that version_trigger.py writes at a line of a newer release
    "no-time-in-the-week": "the week of this phone has no time left for this row of the newer release",
    "release-without-this-phones-file": "the newer release has no program for this phone",
    "new-release-not-measured-on-this-phone": "the newer release is not measured on this phone",
    "file-over-this-device-limit-models-tracked-models-json": "not measured any more: the model file is larger than the largest one that this phone loads",
}
# These leave out one file of a model.
FILE_ONLY = {"a-faster-public-file-runs-on-this-phone", "another-file-of-this-model-runs-on-this-phone", "another-public-file-of-this-model-runs-here"}

# Reasons that say what a list runs and nothing of the device: they are no remark beside a number that the row has from before.
LIST_ONLY = {"not-measured-by-this-list", "this-row-is-in-a-list-of-its-own", "the-list-would-take-longer-than-a-night",
             "core-ai-bundle-not-on-the-iphone"}


# A longer explanation for someone asking about one row. The tables keep their short notes.
DETAILS = {
    "a-gpu-run-with-a-context-of-32771-tokens-restarted-this-phone-on-2026-09-11":
        "a GPU run with room for 32,771 tokens restarted this phone on 11 September 2026",
    "its-file-is-over-the-size-this-run-takes": "the model file exceeds the size limit for this run",
    "memory-on-the-cpu-not-measured-yet": "memory use on the CPU has not been measured yet",
    "needs-more-memory-than-an-app-gets-on-this-phone": "the model needs more memory than an app gets on this phone",
    "no-file-with-the-same-bits-is-in-the-model-list": "the model list has no file with the same number of bits",
    "the-answer-check-of-its-file-with-the-same-bits-has-not-run-yet": "the file with the same number of bits still needs an answer check",
    "aot-cache-length-1024": "the model can keep only 1,024 tokens in memory",
    "invoke-fail-bd71203": "Core AI failed when it tried to run this model",
    "invoke-fail-staticshape-logitsinference": "Core AI failed when it tried to predict the next token",
    "partial-rotary-unsupported": "Core AI cannot handle how this model encodes token positions",
    "s26-ram-e4b-cpu-8192-mac-rss-over-60pct": "on the Mac this run used more than 60% of the Galaxy S26's memory",
    "short-chat-engine-fails-on-gpu-graph-not-fully-delegated-so-the-4-benchmark-runs-have-no-task-record-to-import-with":
        "the GPU could not run the whole model, so the short question failed and the four runs have no matching record",
    "short-chat-engine-fails-on-gpu-metal-shader-compile-error-so-the-4-benchmark-runs-have-no-task-record-to-import-with":
        "Metal could not compile the GPU program, so the short question failed and the four runs have no matching record",
    "this-row-is-in-the-list-beside-qwen06": "another list runs this row alongside Qwen3 0.6B",
    "this-row-is-in-the-list-native-gpu-2": "the second GPU list runs this row",
    "the-first-night-needs-its-minutes-it-ran-in-list-a": "another list already ran this row, and the first night's list has no time left for it",
    "not-tried-on-this-phone-yet-4k-and-8k-come-first": "this phone will try 4,096 and 8,192 tokens first",
    "pixel8a-model-over-size-limit;pixel11pro-daytime-slot-on-version-change":
        "this exceeds the Pixel 8a file limit and the Pixel 11 Pro runs this only when the version changes",
}


def reason_text(reason, *, explain=False):
    reason = re.sub(r"\s*\(.*\)$", "", reason.strip())
    if explain:
        if reason.startswith(("xnnpack-peak-memory-", "ynnpack-peak-memory-")):
            return "the estimated memory use is too high for this phone"
        if reason in DETAILS:
            return DETAILS[reason]
    return REASONS.get(reason) or (reason.replace("-", " ").replace("_", " ") if " " not in reason else reason)
