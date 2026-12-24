"""Why a cell has no number, in plain words: the one table for the reasons that a list or a run writes as one word (exclude=, exclude-on=, SKIPPED).
DASHBOARD.md, the dashboard page, LEADERBOARD.md and ./bench page read it. Stdlib only."""
import re

REASONS = {     # any other one is shown as it is written, without its hyphens
    "runtime-not-wired-on-ddp": "this runtime was not started on the cloud phone",
    "side-build-not-wired-on-ddp": "this build was not started on the cloud phone",
    "warm-regime-not-supported": "this row needs a second run in one process, which the runtime cannot do here",
    "model-file-not-staged": "the model file was not on the machine",
    "inputs-not-staged": "the model file was not on the machine",
    "not-measured-by-this-list": "the list leaves this row out",
    "app-killed-at-model-load-sigkill": "the system stopped the app while it loaded the model",
    "pixel8a-8gb-4b-class-does-not-fit-swap-thrash": "not measured on this phone since 7 October 2026, when its memory was full with a model of this size",
    "ple-bundle-needs-engine-patch": "the released Core AI runtime cannot run this model's file",
    "gemma4-exporter-has-no-mlx-path": "ExecuTorch's exporter for Gemma 4 makes no file for MLX",
    "gemma4-runner-has-no-warm-regime": "ExecuTorch's program for Gemma 4 has no warm-up run, which this row needs",
    "pinned-mlx-swift-lm-has-no-qwen4": "the release of mlx-swift-lm that is measured here has no code for Qwen 4",
    "the-pinned-MLX-has-no-code-for-k2-horizon-which-is-the-type-of-mlx-community-K2-Horizon-7B-8bit":
        "the release of mlx-swift-lm that is measured here has no code for K2 Horizon",
    "source-download-incomplete-6947604008-of-8044982000-bytes": "the download of the model's files stopped before its end",
    "bundle-kv-2048-entries-2k-prefill-plus-256-overruns": "the model file holds 2,048 tokens, too few for 2,048 in and 256 out",
    "litertlm-static-max-num-tokens-1024-rejects-the-1024-token-prompt": "the model file holds 1,024 tokens, too few for this prompt and its reply",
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
    # the three that version_trigger.py writes at a line of a newer release
    "no-time-in-the-week": "the week of this phone has no time left for this row of the newer release",
    "release-without-this-phones-file": "the newer release has no program for this phone",
    "new-release-not-measured-on-this-phone": "the newer release is not measured on this phone",
    "file-over-this-device-limit-models-tracked-models-json": "not measured any more: the model file is larger than the largest one that this phone loads",
}
# Reasons that say what a list runs and nothing of the device: they are no remark beside a number that the row has from before.
LIST_ONLY = {"not-measured-by-this-list", "this-row-is-in-a-list-of-its-own", "the-list-would-take-longer-than-a-night"}


def reason_text(reason):
    reason = re.sub(r"\s*\(.*\)$", "", reason.strip())
    return REASONS.get(reason) or (reason.replace("-", " ").replace("_", " ") if " " not in reason else reason)
