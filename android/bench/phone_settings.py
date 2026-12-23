"""What the bench itself sets for an engine on an Android phone: its cores, its threads and the start of a launch.

One place for every phone and engine (methodology/android.md, "Cores and threads"). Everything else is the engine's own
default. What stands here belongs to an engine, a phone and a place of compute (cpu, gpu, npu), never to one model or one task.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")

# backend= of a row -> its place of compute (None: llama.cpp's CPU arm)
PLACES = {None: "cpu", "cpu": "cpu", "xnnpack": "cpu", "gpu": "gpu", "vulkan": "gpu", "npu": "npu", "qnn": "npu"}

# CPU threads, the number each maker names for phones. llama.cpp: its own Android app takes at most 4 and its Snapdragon scripts
# pass -t 4; without a flag it takes every core. ExecuTorch: "cores / 2, or just set to 4 on mobile CPUs"
# (docs/source/using-executorch-faqs.md); without a flag it took all 9 cores of a Pixel 8a and all 8 of a Galaxy S26.
# LiteRT-LM (4 by default) and ONNX Runtime (half the cores) get no flag.
THREADS = {"llama.cpp": 4, "executorch": 4}

# The phones (ro.product.model) on which LiteRT-LM sets its own cores as it makes its engine, on every backend and in every
# release since 0.16.0: runtime/engine/cpu_affinity_utils.cc has a table of Google's Tensor chips, G3 to G6. No mask goes in front
# of it there. Every other engine leaves its cores to Android, so a phone's mask is the same for all of them.
LITERT_SETS_ITS_CORES = ("Pixel 8a", "Pixel 11 Pro")

# A CPU launch waits until the clock ceiling of every group of cores is back at this share of its maximum, for so many seconds at
# most; then it runs all the same and its record says so. An order between two numbers asks for the same share
# (scripts/render_leaderboard.py START_DROP).
CLOCK_BACK = 0.95
CLOCK_WAIT = 1200
# A row that only checks the phone's state (anchor=1) waits less: a sitting's anchor phase, with three such launches of two passes,
# is stopped after 45 minutes (scripts/dashboard_job.py), and a stop there ends the sitting.
ANCHOR_CLOCK_WAIT = 240


def on_cpu(backend):
    return PLACES.get(backend) == "cpu"


def threads(runtime, backend):
    """The thread count the bench passes to this engine, None where the engine takes its own."""
    return THREADS.get(runtime) if on_cpu(backend) else None


def cpu_mask(runtime, phone, mask):
    """The launch mask of one engine: the phone's own (BENCH_CPU_MASK, "" = none), and none for an engine that sets its cores
    itself. phone = ro.product.model, None where a plan does not know it."""
    return "" if runtime.startswith("litert-lm") and phone in LITERT_SETS_ITS_CORES else mask


def phone_of(serial):
    """ro.product.model of the phone with this serial, from the schedule, for a plan that asks no phone; None = not known."""
    if not serial:
        return None
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import device_ids
    finally:
        sys.path.pop(0)
    with open(SCHEDULE, encoding="utf-8") as fh:
        devices = device_ids.merge(json.load(fh).get("devices", {}))
    return next((dev.get("identifier") for dev in devices.values() if dev.get("serial") == serial), None)
