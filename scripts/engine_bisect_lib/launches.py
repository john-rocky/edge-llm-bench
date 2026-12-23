"""Launches measured in turns, read from their raw logs: this tool's own sessions (android/ddp/turns_unit.sh), other
folders of the same form (NN-<kind>-<build>.txt) and the bench's campaign folders (results/raw/<campaign>).

A launch keeps what its log says about the state it ran in, because two builds in two states are not a comparison of
two builds: whether the engine's caches were built in this launch or loaded, where the GPU accelerator came from, which
CPU kernels ran, how many tokens went in and came out. On 2026-11-07 a phone read one release 21 % slower than the one
before it, in turns, in one hold; the older release had compiled its GPU programs in every launch and the newer one had
loaded them from its cache, and with the state alike the two were equal.
"""
import datetime
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
import parsers  # noqa: E402

TURN_FILE = re.compile(r"^(\d+)-([A-Za-z])-(.+)\.txt$")
EPOCH = re.compile(r"\b(1[6-9]\d{8})\.\d{3,}\b")
HOLD_GAP = 1800  # seconds between two launches of the bench's own campaigns that still count as one hold
METRICS = {"prefill": "promptTokensPerSecond", "decode": "decodeTokensPerSecond"}


def state_of(text, backend):
    """The state a launch ran in, from its own log."""
    body = text.split("===ENGINE_OUTPUT===", 1)[-1].split("===OUT===", 1)[-1]
    out = {}
    if backend == "gpu":
        partitions = len(re.findall(r"with delegate \((?:LITERT_CL|LITERT_GL|LITERT_WEBGPU|LITERT_ML_DRIFT\w*)\) node", body))
        loaded = body.count("Initialized InferenceContext from serialized data")
        out["cache"] = "loaded" if loaded else "built" if partitions else "unknown"
        out["accelerator"] = parsers.litert_gpu_accelerator(body)[0]
    else:
        out["cache"] = ("built" if "XNNPack weight cache: written to" in body or "XNNPack weight cache build for" in body
                        else "loaded" if "XNNPack weight cache loaded from" in body else "unknown")
        out["kernels"] = parsers._litert_evidence(body)[2]
    return out


def passes_of(text):
    return parsers.parse_litert_iterations(text.split("===ENGINE_OUTPUT===", 1)[-1].split("===OUT===", 1)[-1])


def _start(text):
    """Seconds since 1970: the phone script's own LEG line, else the first clock time of the engine's log."""
    m = re.search(r"^LEG \d+ \S+ \S+ (1\d{9})$", text, re.M) or EPOCH.search(text)
    return int(m.group(1)) if m else None


def _exit(text):
    m = re.search(r"^EXIT(?:_CODE=| )(\d+)", text, re.M)
    return int(m.group(1)) if m else None


def _ceilings(text):
    """The highest clock ceiling of the CPU before and after a launch, MHz (None: not in the log)."""
    rows = [re.search(rf"^{key} ([\d ]+)$", text, re.M) for key in ("CEIL0", "CEIL1")]
    return [max(map(int, m.group(1).split())) // 1000 if m and m.group(1).strip() else None for m in rows]


def _launch(text, arm, kind, source, backend, **more):
    return {"arm": arm, "kind": kind, "source": source, "start": _start(text), "exit": _exit(text),
            "passes": passes_of(text), "state": {**state_of(text, backend), "ceiling": _ceilings(text)}, **more}


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _arm_names(folder):
    """{letter: build label} of the nearest arms.json above a folder of launches (a cloud session lies eleven folders deep)."""
    for _ in range(14):
        path = os.path.join(folder, "arms.json")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return {k: (v.get("label") or v.get("folder") or k) if isinstance(v, dict) else v
                        for k, v in json.load(fh).items()}
        folder = os.path.dirname(folder)
    return {}


def turn_sessions(folder, backend):
    """The sessions below a folder that hold NN-<kind>-<build>.txt files: one session per directory. Kind w = a launch
    that writes the build's caches, k = a launch under a profiler; both are kept and never counted. Any other letter is
    a measured launch."""
    by_dir = {}
    for path in glob.glob(os.path.join(folder, "**", "*.txt"), recursive=True):
        m = TURN_FILE.match(os.path.basename(path))
        if m:
            by_dir.setdefault(os.path.dirname(path), []).append((int(m.group(1)), m.group(2), m.group(3), path))
    out = []
    for d, files in sorted(by_dir.items()):
        names, facts = _arm_names(d), {}
        unit = os.path.join(d, "unit.txt")
        if os.path.isfile(unit):
            facts = dict(re.findall(r"^(model|device|fingerprint|model_sha256): (.+)$", _read(unit), re.M))
        launches = []
        for n, kind, arm, path in sorted(files):
            text = _read(path)
            if "BenchmarkInfo" not in text and not re.search(r"^EXIT", text, re.M):
                continue  # not a launch, or one the session ended in
            launches.append(_launch(text, names.get(arm, arm), kind if kind in "wk" else "m", path, backend, n=n,
                                    modelSha=facts.get("model_sha256")))
        if launches:
            out.append({"id": os.path.relpath(d, os.path.dirname(os.path.abspath(folder))), "folder": d,
                        "device": facts.get("device") or facts.get("model"), "launches": launches})
    return out


def campaign_sessions(folders, backend, model_id=None, task=None):
    """The bench's own records of several campaign folders as sessions: launches of one phone, in time order, none more
    than HOLD_GAP after the one before it. A launch that wrote its caches (firstEver) counts as kind w."""
    found = []
    for folder in folders:
        for path in glob.glob(os.path.join(folder, "**", "*.json"), recursive=True):
            m = re.search(r"_run\d+(_iter1)?\.json$", path)
            if not m:
                continue
            with open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
            log = os.path.join(os.path.dirname(path), (rec.get("provenance") or {}).get("rawLog")
                               or os.path.basename(path)[:-len(m.group(0))])
            if (rec.get("runtime") != f"litert-lm-{backend}" or (model_id and (rec.get("model") or {}).get("id") != model_id)
                    or (task and rec.get("task") != task) or not os.path.isfile(log)):
                continue
            cond, dev = rec.get("conditions") or {}, rec.get("device") or {}
            launch = _launch(_read(log), cond.get("engineBuild") or rec.get("engineVersion"),
                             "w" if (rec.get("metrics") or {}).get("firstEver") else "m", log, backend,
                             modelSha=(rec.get("model") or {}).get("sha256"))
            launch["stamp"] = rec.get("timestamp") or ""
            if not launch["start"] and launch["stamp"]:  # a log without a clock of its own
                launch["start"] = int(datetime.datetime.fromisoformat(launch["stamp"].replace("Z", "+00:00")).timestamp())
            found.append(((dev.get("modelIdentifier"), dev.get("systemVersion"), dev.get("serialSha256") or dev.get("serial")), launch))
    out = []
    for dev in sorted({d for d, _ in found}, key=str):
        last = None
        for launch in sorted((x for d, x in found if d == dev), key=lambda x: (x["stamp"], x["start"] or 0)):
            if last is None or not launch["start"] or launch["start"] - last > HOLD_GAP:
                out.append({"id": f"{dev[0]} {launch['stamp']}", "folder": os.path.dirname(launch["source"]),
                            "device": dev[0], "launches": []})
            last = launch["start"] or last
            launch["n"] = len(out[-1]["launches"]) + 1
            out[-1]["launches"].append(launch)
    return out


def value(launch, metric, nth):
    """The number of one pass of a launch, or None (a crash, a pass that is not there)."""
    if launch["exit"] not in (0, None) or len(launch["passes"]) < nth:
        return None
    return launch["passes"][nth - 1].get(METRICS[metric])


def tokens(launch, nth):
    p = launch["passes"][nth - 1] if len(launch["passes"]) >= nth else {}
    return p.get("promptTokenCount"), p.get("generatedTokenCount")


def measured(session, arms=None):
    return [x for x in session["launches"] if x["kind"] == "m" and (arms is None or x["arm"] in arms)]


def unlike(session, arms, nth, metric):
    """What makes these builds' launches no comparison of builds -> [(kind, words)]. kind "cache": the engine's caches
    were built in some launches and loaded in others; "work": other token counts; "file": other model files;
    "accelerator": the GPU accelerator is another kind of build (ours, not the version's)."""
    by = {a: [x for x in measured(session, [a]) if value(x, metric, nth) is not None] for a in arms}
    out = []

    def seen(read):
        return {a: sorted({str(read(x)) for x in xs}) for a, xs in by.items() if xs}

    def said(table):
        return "; ".join(f"{a}: {' and '.join(v)}" for a, v in table.items())
    cache = seen(lambda x: x["state"].get("cache"))
    if len({v for vs in cache.values() for v in vs}) > 1:
        out.append(("cache", f"caches of the engine, built or loaded in the launch: {said(cache)}"))
    work = seen(lambda x: tokens(x, nth)[0])
    if len({v for vs in work.values() for v in vs}) > 1:
        out.append(("work", f"prompt tokens: {said(work)}"))
    files = seen(lambda x: (x.get("modelSha") or "")[:12])
    if len({v for vs in files.values() for v in vs if v}) > 1:
        out.append(("file", f"model file: {said(files)}"))
    acc = seen(lambda x: x["state"].get("accelerator"))
    if len({v for vs in acc.values() for v in vs}) > 1:
        out.append(("accelerator", f"GPU accelerator: {said(acc)}"))
    return out


def remarks(session, arms, nth):
    """Differences the builds themselves bring, worth a line in the result: other CPU kernels, other reply lengths."""
    out = []
    kernels = {a: sorted({x["state"].get("kernels") for x in measured(session, [a])} - {None, "unknown"}) for a in arms}
    if len({tuple(v) for v in kernels.values() if v}) > 1:
        out.append("the builds ran on other CPU kernels: " + "; ".join(f"{a}: {', '.join(v)}" for a, v in kernels.items()))
    clock = {a: sorted(c[0] for x in measured(session, [a]) for c in [x["state"].get("ceiling") or [None]] if c[0]) for a in arms}
    middle = {a: v[len(v) // 2] for a, v in clock.items() if v}
    if middle and max(middle.values()) > 1.05 * min(middle.values()):
        out.append("the CPU clock ceiling at the start differed, MHz: " + "; ".join(f"{a}: {', '.join(map(str, clock[a]))}" for a in middle))
    gen = {a: sorted({tokens(x, nth)[1] for x in measured(session, [a])} - {None}) for a in arms}
    flat = [v for vs in gen.values() for v in vs]
    if flat and max(flat) > 1.25 * min(flat):
        out.append("reply lengths differ: " + "; ".join(f"{a}: {', '.join(map(str, v))}" for a, v in gen.items()))
    return out
