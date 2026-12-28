"""What the bench itself sets for an engine on an Android phone, including its cores, threads and launch settings.

One place for every phone and engine (methodology/android.md, "Cores and threads"). Everything else is the engine's own
default. What stands here belongs to an engine, a phone and a place of compute (cpu, gpu, npu), never to one model or one task.
"""
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")

# backend= of a row -> its place of compute (None: llama.cpp's CPU arm)
PLACES = {None: "cpu", "cpu": "cpu", "xnnpack": "cpu", "gpu": "gpu", "vulkan": "gpu", "npu": "npu", "qnn": "npu"}

# CPU threads, the number each maker names for phones. llama.cpp: its own Android app takes at most 4 and its Snapdragon scripts
# pass -t 4 from b13368 on; without a flag it takes every core. ExecuTorch: "cores / 2, or just set to 4 on mobile CPUs"
# (docs/source/using-executorch-faqs.md); without a flag it took all 8 cores of a Galaxy S26.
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


# llama.cpp on a phone's CPU: which of a release's public Android files runs, and how many prompt tokens one step takes: one line a
# phone in android/phone-settings.json, which says what each word means. The release is the pinned one (android_pins), so a new pin
# takes its own file along.
PHONES = os.path.join(ROOT, "android", "phone-settings.json")
ENGINE_PINS = os.path.join(ROOT, "android", "engine-pins.json")


def llama_cpu():
    """{ro.product.model: {"file", "ubatch"}} of PHONES."""
    with open(PHONES, encoding="utf-8") as fh:
        return json.load(fh)["llama.cpp on the CPU"]


LLAMA_CPU = llama_cpu()


ONCHIP_FROM = "b13642"


def llama_release_number(build):
    release = re.fullmatch(r"b([0-9]+)(?:-snapdragon)?", build or "")
    return int(release[1]) if release else 0


def llama_gpu():
    """{ro.product.model: {"from"}} of PHONES."""
    with open(PHONES, encoding="utf-8") as fh:
        phones = json.load(fh).get("llama.cpp on the GPU", {})
    for phone, options in phones.items():
        release = options.get("from")
        if not isinstance(release, str) or not re.fullmatch(r"b[0-9]+", release) \
                or llama_release_number(release) < llama_release_number(ONCHIP_FROM):
            raise ValueError(f"{PHONES}: {phone}'s OpenCL on-chip setting needs a 'from' release of {ONCHIP_FROM} or newer. Got {release!r}.")
    return phones


LLAMA_GPU = llama_gpu()


def llama_gpu_onchip(runtime, backend, phone, build):
    """Whether this phone asks for on-chip attention on this release's OpenCL GPU rows."""
    if (runtime, backend) != ("llama.cpp", "gpu") or phone not in LLAMA_GPU:
        return False
    return llama_release_number(build) >= llama_release_number(LLAMA_GPU[phone]["from"])


def onchip_problem(options, build=None, beside=None):
    if "onchip" in options:
        release = build or beside or llama_release()
        if llama_release_number(release) < llama_release_number(ONCHIP_FROM):
            return f"set=onchip:{options['onchip']} requires llama.cpp {ONCHIP_FROM} or newer. This row uses {release}."
    return None


def executorch_cpu():
    """{ro.product.model: {"threads"}} of PHONES: the phones where another count than THREADS won in turns."""
    with open(PHONES, encoding="utf-8") as fh:
        return json.load(fh)["ExecuTorch on the CPU"]


EXECUTORCH_CPU = executorch_cpu()


def llama_release():
    """The llama.cpp release the phones' rows run (android_pins)."""
    with open(ENGINE_PINS, encoding="utf-8") as fh:
        return json.load(fh)["android_pins"]["llama.cpp"]


def row_options(runtime, opts, phone, release=None):
    """engine-build= and ubatch= of a row as it runs on this phone: the one answer to "which build does this row run here". The runner
    asks it, and so does everything that has to agree with the runner: the step that sends the builds, the guard that takes a
    sick release out, the step that fetches a new release. opts = the row's own options; phone = ro.product.model, None where it
    is not known (then the row's words alone). A word in the row wins; ubatch= names the plain file. A version row (beside=<tag>
    engine-build=<tag>) runs the same kind of file as the phone's other rows: two versions side by side differ in the version."""
    said = {k: opts[k] for k in ("engine-build", "ubatch") if opts.get(k)}
    own = LLAMA_CPU.get(phone)
    if not own or runtime != "llama.cpp" or not on_cpu(opts.get("backend")) or "ubatch" in said \
            or said.get("engine-build") not in (None, opts.get("beside")):
        return said
    if own["file"] and not (opts.get("beside") or "").startswith("own-"):     # own-<name>: a build of ours has one file
        said["engine-build"] = (opts.get("beside") or release or llama_release()).removesuffix(f"-{own['file']}") + f"-{own['file']}"
    elif own["ubatch"]:
        said["ubatch"] = str(own["ubatch"])
    return said


def library_folder(phone):
    """The phone's own library folder that llama.cpp's Snapdragon file needs on this phone's CPU, "" = none (PHONES, libs)."""
    return (LLAMA_CPU.get(phone) or {}).get("libs") or ""


def on_phone(rows, phone, release=None):
    """The rows of a list as they run on this phone: each with row_options in its options (run_campaign.parse_cells and
    render_dashboard.load_cells rows alike). An endurance row stays: its driver runs the flat build."""
    return [row if row["task"].startswith("endurance-") else
            {**row, "opts": {**row["opts"], **row_options(row["runtime"], row["opts"], phone, release)}} for row in rows]


def on_cpu(backend):
    return PLACES.get(backend) == "cpu"


def threads(runtime, backend, phone=None):
    """The thread count the bench passes to this engine, None where the engine takes its own. phone = ro.product.model, None where a
    plan does not know it (and in the lab, android/ddp, which takes no count of a single phone)."""
    if not on_cpu(backend):
        return None
    own = EXECUTORCH_CPU.get(phone) if runtime == "executorch" else None
    return own["threads"] if own else THREADS.get(runtime)


def phone_mask(phone):
    """The mask this bench sets on a phone (cpu_mask in SCHEDULE), "" = none. A phone that is not in there gets none: another
    phone's mask can cost most of the speed (devices/galaxy-s26.md: 15.0 tok/s under f0, 105.6 without a mask)."""
    with open(SCHEDULE, encoding="utf-8") as fh:
        devices = json.load(fh).get("devices", {}).values()
    return next((d.get("cpu_mask") or "" for d in devices if d.get("platform") == "android" and d.get("identifier") == phone), "")


def cpu_mask(runtime, phone, mask=None):
    """The launch mask of one engine, "" = none: `mask` (BENCH_CPU_MASK), the phone's own where nobody set that (None), and none
    for an engine that sets its cores itself. phone = ro.product.model, None where a plan does not know it."""
    if runtime.startswith("litert-lm") and phone in LITERT_SETS_ITS_CORES:
        return ""
    return phone_mask(phone) if mask is None else mask


def mask_words(runtime, phone):
    """The line a launch prints when nobody set BENCH_CPU_MASK: which cores the engine gets, and why."""
    if runtime.startswith("litert-lm") and phone in LITERT_SETS_ITS_CORES:
        return f"cores for {runtime} on {phone}: no mask, LiteRT-LM sets its own cores on this phone"
    with open(SCHEDULE, encoding="utf-8") as fh:
        known = any(d.get("platform") == "android" and d.get("identifier") == phone for d in json.load(fh).get("devices", {}).values())
    mask = phone_mask(phone)
    return (f"cores for {runtime} on {phone}: {'taskset ' + mask if mask else 'no mask'}, "
            + ("as this bench measures this phone" if known else "because this bench has not measured this phone") + " (BENCH_CPU_MASK=<hex> sets a mask)")


LOCAL_PATHS = os.path.join(ROOT, "ops", "local-paths.json")
LARGE_KEYS = ("phone", "engine", "place", "name", "bytes", "sha256", "day_only")
DAY = (8, 20)       # day_only: from 8:00 to 20:00 on this host's clock


def large_files():
    """The lines of this host's table of model files that a phone loads although they are above its limit in
    models/tracked-models.json: a JSON file {"files": [{...LARGE_KEYS}]} that BENCH_PHONE_LARGE_FILES names, else
    "phone_large_files" in ops/local-paths.json (untracked). No table = none. One that cannot be read, or has a line that is not
    whole, lets no file through and says so."""
    path = os.environ.get("BENCH_PHONE_LARGE_FILES", "")
    if not path:
        try:
            with open(LOCAL_PATHS, encoding="utf-8") as fh:
                path = json.load(fh).get("phone_large_files") or ""
        except (OSError, ValueError, AttributeError):
            return []
    if not path:
        return []
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            lines = json.load(fh)["files"]
        if all(line.get(k) not in (None, "") for line in lines for k in LARGE_KEYS):
            return lines
        why = "a line is not whole"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        why = f"{type(e).__name__}: {e}"
    print(f"{path}: {why}: no file above a phone's limit is let through", file=sys.stderr)
    return []


def let_through(phone, engine, place, name, size, sha256, night=False):
    """Whether that table lets this phone load this file with this engine on this processor -> (yes or no, words for a no).
    `name`: the file's name on the phone. The bytes and the sha256 have to be the table's, so another content under the same
    name stays out, and so does a file whose sha256 this host cannot tell. `night`: asked for a run at night, not for now."""
    line = next((line for line in large_files() if (line["phone"], line["engine"], line["place"], line["name"], line["bytes"], line["sha256"])
                 == (phone, engine, place, name, size, sha256)), None)
    if line is None:
        return False, ""
    if line["day_only"] and (night or not DAY[0] <= datetime.datetime.now().hour < DAY[1]):
        return False, f"; it is let through by day only, from {DAY[0]}:00 to {DAY[1]}:00"
    return True, ""


def devices_here():
    """{name: device} of the schedule, with the serials this host has for them."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import device_ids
    finally:
        sys.path.pop(0)
    with open(SCHEDULE, encoding="utf-8") as fh:
        return device_ids.merge(json.load(fh).get("devices", {}))


def key_of(serial):
    """The schedule's name of the phone with this serial; None = not known."""
    return next((key for key, dev in devices_here().items() if dev.get("serial") == serial), None) if serial else None


def phone_of(serial):
    """ro.product.model of the phone with this serial, from the schedule, for a plan that asks no phone; None = not known."""
    return next((dev.get("identifier") for dev in devices_here().values() if dev.get("serial") == serial), None) if serial else None
