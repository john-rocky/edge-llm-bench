#!/usr/bin/env python3
"""Which library did the arithmetic of a LiteRT-LM run on the CPU: XNNPACK or its successor YNNPACK.

LiteRT-LM hands the operations of a model to one of the two, or to both: YNNPACK first, XNNPACK what is left. Up to v0.20.2 it took XNNPACK
unless it was asked for YNNPACK. Since v0.21.0 it chooses by the model, so a number can rest on another library than the number of
the version before, with nothing in the command that says so.

The value (the column `cpu_library` of results/summary/device-runs.csv) comes from the run's log, else from the source of the very version
that ran, never from a likeness:

  xnnpack 2108/2343        XNNPACK alone; it took 2,108 of the 2,343 operations of the graph that writes the answer
  ynnpack 2034/2091        YNNPACK alone
  both 1921/2091 113/312   YNNPACK took 1,921 of 2,091 operations, XNNPACK 113 of the 312 nodes that this left
  ynnpack-on               YNNPACK was on; the log does not say how much it took
  not recorded             neither the log nor the source says it
  (empty)                  no run of LiteRT-LM on the CPU

The counts stand where the log has them. `words` turns a value into the words of a page and HEAD is the line for the head of its column.
"""
import collections
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
from parsers import RE_YNNPACK_OP  # noqa: E402

XNNPACK, YNNPACK, BOTH, ON, UNKNOWN = "xnnpack", "ynnpack", "both", "ynnpack-on", "not recorded"
HEAD = "which library did the arithmetic on the CPU: XNNPACK or its successor YNNPACK; LiteRT-LM chooses by model since v0.21.0"

# "VERBOSE: Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 partitions for subgraph 2 (decode)."
# The engine prints it at its most talkative level only: always on Android, not in a release build on another system.
TOOK = re.compile(r"^(?:VERBOSE: |INFO: )?Replacing ([1-9]\d*) out of (\d+) node\(s\) with delegate \((TfLiteXNNPackDelegate|YNNPackDelegate)\) node, "
                  r"yielding \d+ partitions?(?: for subgraph \d+(?: \(([^()]*)\))?)?", re.M)
# the graphs that read the prompt and write the answer; not the operations inside them (odml.rope.impl_3), nor a table that is looked up
# on the side (decode_embedder, or the graph "main" of 4 operations, of which XNNPACK takes one)
OWN_GRAPH = re.compile(r"(?:prefill|decode)(?:_\d+)?")
SETTING = re.compile(r"^enable_ynnpack: (\w+)", re.M)
REGISTERED = re.compile(r"([XY]NNPACK) CPU accelerator registered\.")

# What the engine does when nobody asks for a library, read in its source at the tag (github.com/google-ai-edge/LiteRT-LM).
# runtime/executor/llm_executor_settings.h, struct CpuConfig, `bool enable_ynnpack = false;`: line 140 in v0.15.0 to v0.18.0, 142 in v0.19.0;
# `YnnpackMode enable_ynnpack = YnnpackMode::kOff;`, line 151, in v0.20.0 to v0.20.2.
# The Swift, Kotlin and C interfaces set it only when they are asked to.
XNNPACK_UNLESS_ASKED = {"v0.15.0", "v0.16.0", "v0.17.0", "v0.18.0", "v0.19.0", "v0.20.0", "v0.20.1", "v0.20.2"}
# The same file, line 184 in v0.21.0: `YnnpackMode enable_ynnpack = YnnpackMode::kAuto;`. What `auto` does, runtime/executor/llm_executor_settings_utils.cc:
#   lines 94-95    an iPhone or iPad: off
#   lines 357-367  a build without YNNPACK (Windows, .bazelrc lines 275-278), and a Gemma model: off (also runtime/engine/engine_settings.cc, lines 659-667)
#   lines 364-366  else on when the model has a scaled dot-product attention operation and none that updates its cache in the same step
# So on Android, a Mac and Linux, which all have YNNPACK in the build (.bazelrc lines 283-286), the answer hangs on the model file alone. A log of
# the same file answers for a run that kept none, also a log from another of these three systems.
BY_MODEL = {"v0.21.0"}
NEVER_BY_ITSELF = {("v0.21.0", "ios"), ("v0.21.0", "windows")}
FILE_DECIDES_ON = {"android", "mac", "linux"}


def of_log(text):
    """The value that an engine's output shows, None where it shows none."""
    found = [(int(took), int(total), YNNPACK if name == "YNNPackDelegate" else XNNPACK, graph or "")
             for took, total, name, graph in TOOK.findall(text.split("===ENGINE_OUTPUT===", 1)[-1])]
    own = [x for x in found if OWN_GRAPH.fullmatch(x[3])] or found
    libraries = {x[2] for x in own}
    if libraries:
        # XNNPACK alone is logged twice for one graph, before and after its composite operations are opened: the larger count is the whole graph
        largest = {name: max((x[1], x[0]) for x in own if x[2] == name and x[3] == "decode") for name in libraries
                   if any(x[2] == name and x[3] == "decode" for x in own)}
        counts = [f"{largest[name][1]}/{largest[name][0]}" for name in (YNNPACK, XNNPACK) if name in largest]
        if len(libraries) == 2:
            return " ".join([BOTH, *counts]) if YNNPACK in largest else BOTH
        return " ".join([*libraries, *counts])
    if any(RE_YNNPACK_OP.match(line) for line in text.splitlines()):
        return ON       # its messages about single operations, which it prints while it takes a graph
    return _of_settings(text)


def _of_settings(text):
    """What the settings and the registrations at the start of the output leave open to one library."""
    said, registered = SETTING.findall(text), set(REGISTERED.findall(text))
    if said and said[-1] in ("0", "false") or registered == {"XNNPACK"}:
        return XNNPACK      # switched off, or not in this build
    return ON if said and said[-1] in ("1", "true") else None


def is_asked(runtime):
    """Is this an arm of LiteRT-LM on the CPU?"""
    return runtime == "litert-lm-cpu" or (runtime or "").startswith("litert-lm-cpu-")


def of_record(path, record, engine=None):
    """The value of one record stored at `path`; "" for a run of another engine or processor. engine: the version when the record's own
    stamp is known to be wrong (bench_common.corrected_engine)."""
    runtime = record.get("runtime") or ""
    if not is_asked(runtime):
        return ""
    conditions = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    if conditions.get("cpuLibrary"):
        return conditions["cpuLibrary"]     # read from the log when the run ended (scripts/litertlm_cpu_mac.py)
    lines = conditions.get("backendRegistered")
    excerpt = "\n".join(map(str, lines)) if isinstance(lines, list) else ""
    log = _log_of(path, record.get("provenance"))
    return ((of_log(log) if log else None) or (of_log(excerpt) if excerpt else None)
            or (ON if ((conditions.get("ynnpackLines") or {}).get("ops") or 0) > 0 else None)
            or _by_source(runtime, _platform(record), engine or record.get("engineVersion") or "", conditions) or UNKNOWN)


def _log_of(path, provenance):
    """The engine's output that a record names and that lies in this checkout, else ""."""
    for key in ("rawLog", "stderrLog", "consoleLog"):
        name = provenance.get(key) if isinstance(provenance, dict) else None
        if not isinstance(name, str) or name.endswith((".json", ".jsonl")):
            continue
        for file in (os.path.join(os.path.dirname(path), name), os.path.join(ROOT, name)):
            try:
                with open(file, encoding="utf-8", errors="replace") as fh:
                    return fh.read()
            except OSError:
                continue
    return ""


def _platform(record):
    device = record.get("device") or {}
    system, model = (device.get("systemName") or "").lower(), device.get("modelIdentifier") or ""
    if system.startswith("ipad") or model.startswith(("iPhone", "iPad")):
        return "ios"
    return next((name for name in ("ios", "mac", "android", "windows", "linux") if system.startswith(name)), "mac" if model.startswith("Mac") else "")


def _release(engine):
    """'litertlm-android:0.17.0' -> 'v0.17.0'; a build under any other name is no release, and no rule is known for it."""
    match = re.fullmatch(r"(?:v|litertlm-android:)(\d+\.\d+\.\d+)", engine)
    return f"v{match.group(1)}" if match else ""


def _asked_for(runtime, conditions):
    """Did the run ask for a library? By the name of its arm, or by what its runner wrote."""
    return bool(re.search(r"-[xy]nnpack\b", runtime)) or conditions.get("ynnpackRequested") in ("on", "off")


def _by_source(runtime, platform, engine, conditions):
    release = _release(engine)
    if _asked_for(runtime, conditions):
        return None
    return XNNPACK if release in XNNPACK_UNLESS_ASKED or (release, platform) in NEVER_BY_ITSELF else None


def fill(rows):
    """Give the runs without an answer the one of another run with the same version and the same file, where that version decides by the
    file. Changed in place. rows: rows of the summary. No answer where two contents of the file were measured, or where the logs do
    not agree."""
    def key(r):
        return r["engine_version"], "/".join((r["model_id"] or "").split("/")[:2]), _file(r)

    def decides(r):
        return (is_asked(r["runtime"]) and not _asked_for(r["runtime"], {}) and _release(r["engine_version"] or "") in BY_MODEL
                and r["platform"] in FILE_DECIDES_ON)
    known, contents = collections.defaultdict(set), collections.defaultdict(set)
    for r in rows:
        if decides(r) and not r.get("session_rejected"):      # a run of a session that does not count answers for no other
            contents[key(r)] |= {r["model_sha256"]} if r.get("model_sha256") else set()
            if r["cpu_library"] and r["cpu_library"] != UNKNOWN:
                known[key(r)].add(XNNPACK if r["cpu_library"].split()[0] == XNNPACK else ON)
    for r in rows:
        if r["cpu_library"] == UNKNOWN and decides(r) and len(known[key(r)]) == 1 and len(contents[key(r)]) < 2:
            r["cpu_library"] = next(iter(known[key(r)]))


def _file(row):
    """The file as its publisher names it (the Android runner puts the repository in front)."""
    name, prefix = row["model_file"] or "", (row["model_id"] or "").replace("/", "_") + "_"
    return name[len(prefix):] if name.startswith(prefix) and len(name) > len(prefix) else name


# ---------------------------------------------------------------- the words of a page

def of_rows(rows):
    """One value for the runs behind one number: the one that says most. Runs on different libraries keep both, with " / " between."""
    said = collections.Counter(r.get("cpu_library") or "" for r in rows)
    kinds = collections.defaultdict(collections.Counter)
    for value, count in said.items():
        if value:
            kinds[value if value == UNKNOWN else value.split()[0]][value] += count
    if len(kinds) > 1:
        kinds.pop(UNKNOWN, None)
    if YNNPACK in kinds or BOTH in kinds:
        kinds.pop(ON, None)
    return " / ".join(max(sorted(found), key=lambda v: (found[v], " " in v)) for _, found in sorted(kinds.items()))


def words(value):
    """'both 1921/2091 113/312' -> 'both (1,921 of 2,091 operations on YNNPACK)'; "" stays ""."""
    if " / " in value:
        return " / ".join(map(words, value.split(" / ")))
    if value in ("", UNKNOWN):
        return value
    kind, *counts = value.split()
    if kind == BOTH and counts:
        took, total = map(int, counts[0].split("/"))
        return f"both ({took:,} of {total:,} operations on YNNPACK)"
    return {XNNPACK: "XNNPACK", YNNPACK: "YNNPACK", BOTH: "both", ON: "YNNPACK on, share not recorded"}.get(kind, value)


def changed(before, now):
    """The fact beside two versions that did not run on the same library, "" where they did or where one of them is not known: 'the library that does the arithmetic
    on the CPU changed too: XNNPACK before, YNNPACK now'. It is a fact about the runs, not the reason of a difference."""
    if any(not value or value == UNKNOWN or " / " in value for value in (before, now)):
        return ""
    if (before.split()[0] == XNNPACK) == (now.split()[0] == XNNPACK):
        return ""
    before, now = ("YNNPACK (share not recorded)" if value == ON else words(value) for value in (before, now))
    return f"the library that does the arithmetic on the CPU changed too: {before} before, {now} now"
