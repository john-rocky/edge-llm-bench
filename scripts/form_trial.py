#!/usr/bin/env python3
"""A trial for a row of methodology/fastest-forms.tsv: its present form and a new one in one set of runs, in turns.

  ./bench form-trial plan                      a trial for each row that scripts/check_again.py says to check again
  ./bench form-trial plan ROW ...              for these rows; an `open` row brings the two forms in its column `trial`
      [--device KEY | --lab ID]                           another phone of ops/dashboard-v1/schedule.json; a rented one (android/ddp/devices.json)
      [--minutes N]                                       what does not fit into N minutes is named and gets no trial
  ./bench form-trial run TRIAL [--dry-run]     start it; a rented phone also needs --pay DOLLARS
      [--piece N]                                         one piece of a trial that is cut
  ./bench form-trial judge TRIAL [FOLDER ...]  the answer, and what it changes, as patches
  ./bench form-trial judge --given FILE        the same for launches that another program made
  ./bench form-trial list                      the trials that have no answer yet

A trial is a list of rows: two models, each task once in the present form and once in the new one, three counted launches
of each (A B, B A, A B). A model file belongs to one model, so its trial has that model alone. The new form can be another
release, another build of the same release, another file of the model, or on an attached Android phone another setting of the engine
(set= in a list). A release is tried in two tasks. The other forms are tried in every weekly task that the model has at the place,
and in its longest prompt of the long-context report (methodology/fairness-rules.md 16.8). `plan` measures nothing. It says how long the trial takes and what it costs, and names every row that gets none, with
the reason.
A trial that by this estimate would hold an attached phone for more than 90 minutes is cut into pieces of at most that, which can run on
different days. The estimate counts the anchor rows that every sitting on a phone runs first, and no wait for the phone. The two
forms of a model and task stay in one piece, in turns, also where the anchor rows then bring it above the 90 minutes.

`run` starts what measures every list: scripts/dashboard_job.py on a phone of the schedule, `bench matrix --ddp` on a rented one. On a Mac use `./bench forms`. The records lie in results/raw with a compare.json beside them, so no table and no page counts them.
A release of llama.cpp that is not in android/engine-pins.json yet is fetched and entered there first. That needs a checkout of
its own: on the branch main, `run` refuses.

`judge` counts one whole-task time per launch, the middle of its counted passes. With three launches a side, each model and task
is not slower (at most 2 percent or 5 ms longer), slower (longer than that, and every new launch takes longer than every present
launch), or open. With fewer launches there is no answer. The launches of --given have to be in turns: the judge does not look.
One slower answer keeps the present form. An open answer calls for three more launches a side once, counting all launches together.
If it is still open, the present form stays. When every answer is not slower, the new form is taken if the whole task is more than
5 percent shorter in at least one task for each of two models (one for a model file). It is not taken while a weekly task or a
longest prompt that rule 16.8 asks for is missing: the judge names the task, unless a slower answer has decided already. The right
answers of the new form are not looked at here.
The answer is written as table.patch in the trial's folder, and as lists.patch where the lists change. table.patch also brings the launches, as results/trials/<day>-<trial>/launches.tsv.
A trial with a piece that has not run gets no answer. Nothing is applied, and no pin moves.

A trial's folder lies in logs/form-trials/, or where BENCH_FORM_TRIALS says.
"""
import argparse
import collections
import csv
import datetime
import difflib
import glob
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "ddp"), str(ROOT / "android" / "bench")]
import fastest_forms  # noqa: E402
import model_files  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard  # noqa: E402
import stored_reply  # noqa: E402
import turns  # noqa: E402
import validate_cells  # noqa: E402
import version_trigger  # noqa: E402

TASKS = ("long-context-1024-gen256", "short-chat", "native-benchmark-1024x256")      # the first two that the models have
MODELS, RUNS = 2, 3
LEAST = fastest_forms.LEAST
PIECE = 90      # minutes, by the estimate, that a trial may hold an attached phone at a time
REST, LAB_REST = 120, 30      # seconds between two launches
PRESENT, NEW = "present", "new"
TWO = "a release, a build or a setting is decided with two models"
FASTER, NOT_FASTER, SLOWER, OPEN = "faster", "not faster", "slower", "not decided"
NOT_SLOWER, OVERLAP, FEW = "not slower", "open", "too few starts"
FORMATS = {"litert-lm": ".litertlm", "llama.cpp": ".gguf", "executorch": ".pte"}
PLATFORM_OF = {"iphone": "ios"}      # schedule.json's word -> the lists'

Cell = collections.namedtuple("Cell", "platform runtime model task opts")


class No(Exception):
    """Why a row gets no trial."""


# ---------------------------------------------------------------- rows of a list

def cell_of(text):
    return Cell(*validate_cells.parse_line(text))


def text_of(cell, **more):
    cell = with_opts(cell, **more)
    return " ".join([*cell[:4], *(f"{k}={v}" for k, v in cell.opts.items())])


def with_opts(cell, **more):
    opts = {k: v for k, v in {**cell.opts, **more}.items() if v is not None}
    if "beside" in opts:
        opts.pop(validate_cells.CONTEXT_WAS, None)
    return cell._replace(opts=opts)


def key_of(cell):
    return validate_cells.cell_key(*cell)


def arm(cell):
    return render_dashboard.arm_of(cell.platform, cell.runtime, cell.opts)


def model_name(cell):
    """The model as the tables name it: two files of one model have one name."""
    return render_leaderboard.form_model(cell.model, cell.opts.get("file", ""))


def at_place(cell, line):
    return (cell.platform, cell.runtime) == (line["platform"], line["runtime"]) and \
        render_leaderboard.place(cell.platform, arm(cell)) == line["processor"]


def weekly(root, device, line, files=None):
    """[(file, Cell)] of the weekly lists of a device (or of `files`): the rows of the line's place that run there and stand for the pinned form."""
    out, seen = [], set()
    for file in files or [f for f, devices in version_trigger.weekly_files(root).items() if device in devices]:
        for raw in (root / file).read_text(encoding="utf-8").splitlines():
            text = raw.split("#")[0].strip()
            if not text:
                continue
            cell = cell_of(text)
            away = validate_cells.parse_exclude_on(cell.opts["exclude-on"]) if "exclude-on" in cell.opts else {}
            if at_place(cell, line) and not {"beside", "exclude", "manual", "anchor"} & set(cell.opts) and device not in away \
                    and key_of(cell) not in seen:
                seen.add(key_of(cell))
                out.append((file, cell))
    return out


def file_sizes(root):
    """{name of a model file: its bytes} of the model list, and of the measured files that it does not name."""
    out, path, summary = {}, root / "models" / "tracked-models.json", root / "results" / "summary" / "device-runs.csv"
    if summary.is_file():
        with open(summary, encoding="utf-8", newline="") as fh:
            out = {os.path.basename(x["model_file"]): int(float(x["model_disk_mb"]) * 1e6) for x in csv.DictReader(fh) if x["model_file"] and x["model_disk_mb"]}

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("file"), str) and isinstance(node.get("bytes"), int):
                out[os.path.basename(node["file"])] = node["bytes"]
            node = node.values()
        if not isinstance(node, (str, int, float, type(None))):
            for x in node:
                walk(x)
    walk(json.loads(path.read_text()) if path.is_file() else {})
    return out


def size_of(cell, sizes):
    return sizes.get(os.path.basename(cell.opts.get("file", "")))


def four(cells, sizes):
    """Of the rows of a place two models in two tasks: of the models that have both tasks the one with the smallest file and the middle
    one, so that a trial is short and still sees more than one size; else as many as there are."""
    by = {}
    for cell in cells:
        by.setdefault(model_name(cell), {}).setdefault(cell.task, cell)
    best = []
    for tasks in ([TASKS[0], TASKS[1]], [TASKS[2], TASKS[1]], [TASKS[0], TASKS[2]], *([t] for t in TASKS)):
        got = sorted(([rows[t] for t in tasks] for rows in by.values() if all(t in rows for t in tasks)), key=lambda rows: size_of(rows[0], sizes) or math.inf)
        got = [got[0], got[len(got) // 2]] if len(got) > MODELS else got
        if (len(got), sum(map(len, got))) > (len(best), sum(map(len, best))):      # two models in one task before one model in two
            best = got
    return [cell for rows in best for cell in rows]


def longest(root, device, line):
    """The row with the longest prompt that each model of the place has in the lists of the long-context report on this device: weekly ones, and
    the monthly ones of scripts/long_inputs.py."""
    kind = "mac" if line["platform"] == "mac" else f"{line['platform']}-{device}"
    monthly = sorted(f"matrices/{f.name}" for f in (root / "matrices").glob(f"dashboard-longinput-v1-{kind}-*.cells"))
    best = {}
    for _, cell in [*weekly(root, device, line), *(weekly(root, device, line, monthly) if monthly else ())]:
        tokens = int((re.match(render_leaderboard.LONG_INPUT_TASK_PATTERN, cell.task) or (0, 0))[1])
        if tokens >= render_leaderboard.LONG_CONTEXT_TOKENS and tokens > best.get(model_name(cell), (0, None))[0]:
            best[model_name(cell)] = tokens, with_opts(cell, **{"exclude-on": None})
    return [cell for _, cell in best.values()]


def every_task(picked, cells, long=()):
    """Rule 16.8: the rows of the picked models in every weekly task that they have in `cells`, and in the longest prompt."""
    rows = {}
    for cell in [*picked, *(c for c in cells if c.task in TASKS), *long]:
        rows.setdefault((model_name(cell), cell.task), cell)
    return [cell for name in dict.fromkeys(map(model_name, picked)) for (mine, _), cell in rows.items() if mine == name]


ASIDE = {"cooldown", "runs", "battery-max", "context-tokens", "exclude-on", "turns", validate_cells.CONTEXT_WAS}      # options that make no other form


def changes(old, new):
    """{option: (its value in the present form, in the new one)}, and "model" where the new file lies in another repository."""
    out = {k: (old.opts.get(k), new.opts.get(k)) for k in sorted((old.opts.keys() | new.opts.keys()) - ASIDE) if old.opts.get(k) != new.opts.get(k)}
    return {**out, "model": (old.model, new.model)} if old.model != new.model else out


def is_new(cell, change):
    """Does this row run the new form already?"""
    return all((cell.model if k == "model" else cell.opts.get(k)) == new for k, (_, new) in change.items() if k != "beside")


def two_forms(cell, change):
    """A row of the lists in the present form and in the new one. A file is compared with the present file at every length, whatever file the
    row runs. For a build or a setting the row as it stands is the present form, unless it runs the new one already."""
    old, new = (with_opts(cell, **{k: v[side] for k, v in change.items() if k != "model"}) for side in (0, 1))
    if "model" in change:
        old, new = old._replace(model=change["model"][0]), new._replace(model=change["model"][1])
    return (old if {"file", "model"} & set(change) or is_new(cell, change) else cell), new


def knows(cell, change):
    """Does the engine know the new setting in this task?"""
    if change.get("set", (None, None))[1]:
        try:
            validate_cells.settings_of(cell.platform, cell.runtime, cell.task, change["set"][1], cell.opts.get("backend"))
        except ValueError:
            return False
    return True


# ---------------------------------------------------------------- the new form of a row

def label(registry, runtime, what):
    """A release as a registry names it: "1.6.0" is "v1.6.0" there."""
    mine = fastest_forms.numbers(what)
    return next((have for have in registry.get(runtime, {}) if mine and re.fullmatch(r"v?\d+(\.\d+)+|b\d+", have)
                 and fastest_forms.numbers(have) == mine), what)


def new_release(cell, tag, root):
    """What a row of the lists changes to run another release: the same kind of build of it."""
    if cell.platform == "android" and cell.runtime in ("litert-lm", "llama.cpp", "executorch"):
        pins = json.loads((root / version_trigger.PINS).read_text())
        tag, pin = label(pins, cell.runtime, tag), pins["android_pins"].get(cell.runtime)
        present = cell.opts.get("engine-build", pin)
        kind = next((k for k in ("-snapdragon", "-pregpu") if present.endswith(k)), "")
        if present.removesuffix(kind) != pin and not fastest_forms.numbers(present):
            raise No(f"its rows run {present}, a build that is no release")
        build = tag + kind
        beside = tag if cell.runtime == "litert-lm" else build
        if build not in validate_cells.beside_builds(cell.runtime, cell.opts.get("backend"), beside) or not validate_cells.BESIDE_TAG.match(beside):
            raise No(f"the lists have no name for the build {build}")
        if build not in pins.get(cell.runtime, {}) and cell.runtime != "llama.cpp":
            raise No(f"{version_trigger.PINS} has no {build}" + (": ./bench version-trigger enters LiteRT-LM's builds" if cell.runtime == "litert-lm" else ""))
        return {"engine-build": build, "beside": beside}
    raise No({"ios": "the app holds one release of a runtime: it has to be built again",
              "windows": "the Windows runner takes no second release", "linux": "the Linux runner takes no second release"}.get(
                  cell.platform, f"the {cell.platform} runner takes no second release of {cell.runtime}"))


def file_pairs(line, repo, file, cells, sizes, long=()):
    """[(present, new)] for another file of a model."""
    if not file.endswith(FORMATS.get(line["runtime"], "\0")):
        raise No(f"{file} is no file that {line['runtime']} opens")
    if line["processor"] != "NPU" and model_files.TARGETED.search(os.path.basename(file)):
        raise No(f"{file} is made for one chip or for the browser")
    mine = [c for c in cells if c.model == repo]
    if not mine:
        raise No(f"a {line['platform']} row names its model by the runner's catalog: the new file needs an entry there first"
                 if any(c.model.startswith(repo + "/") for c in cells) else f"no weekly row runs a file of {repo}")
    if all(c.opts.get("file") == file for c in mine):
        raise No(f"{file} has been replaced under its old name: the lists have to name its revision first")
    if "file" not in mine[0].opts:
        raise No(f"a {line['platform']} row names no file: the new one needs an entry in the runner's catalog first")
    mine = [c for c in mine if c.opts["file"] != file]
    name = model_name(mine[0])
    mine = [c for c in mine if model_name(c) == name and c.opts["file"] == mine[0].opts["file"]]
    change = {"model": (repo, repo), "file": (mine[0].opts["file"], file), "revision": (mine[0].opts.get("revision"), None)}
    return [two_forms(c, change) for c in every_task(four(mine, sizes), mine, long)]


def trial_pairs(line, root, cells, sizes, long=()):
    """[(present, new)] for the two forms that a line names in its column `trial`."""
    own = [cell_of(text) for text in fastest_forms.cells_of(line["trial"])]
    if not own:
        raise No(line["trial"] if line["trial"] != "-" else "its column `trial` names no rows")
    pins = json.loads((root / version_trigger.PINS).read_text())["android_pins"]
    pairs, groups = [], collections.defaultdict(list)
    for c in own:      # two rows of one task are the pair, also where the new file lies in a repository of another name
        groups[c.task if len(own) == 2 else (model_name(c), c.task)].append(c)
    mine = {key_of(c) for c in cells}
    for both in groups.values():
        fit = [bool(line["shows"]) and fastest_forms.fits(line["shows"], {
            "engine_version": c.opts.get("beside") or c.opts.get("engine-build") or pins.get(c.runtime, ""), "model_file": c.opts.get("file", ""),
            "model_id": c.model, "runtime": arm(c)}) for c in both]
        if sum(fit) != 1:
            fit = [key_of(with_opts(c, runs=None)) not in mine for c in both]      # the weekly lists run the present form
        if len(both) != 2 or sum(fit) != 1:
            raise No("its column `trial` does not hold the present form and the new one of a model" if len(both) != 2 else
                     "neither its column `shows` nor the weekly lists tell which of the two rows is the new form")
        pairs.append((both[fit.index(False)], both[fit.index(True)]))
    differ = {k for a, b in pairs for k in a.opts.keys() | b.opts.keys()
              if k != validate_cells.CONTEXT_WAS and a.opts.get(k) != b.opts.get(k)}
    if all(a.model == b.model for a, b in pairs) and differ <= {"engine-build", "beside", "set"}:      # another build or setting: any model can show it
        change = {k: pairs[0][1].opts.get(k) for k in differ | {"engine-build", "beside"}}
        if change["engine-build"] and not change["beside"]:
            change["beside"] = change["engine-build"].removesuffix("-pregpu") if line["runtime"] == "litert-lm" else change["engine-build"]
        if "set" in differ and "engine-build" not in differ:
            change = {"set": change["set"]}
        change = {k: (pairs[0][0].opts.get(k), v) for k, v in change.items()}
        cells, long, own = ([c for c in rows if knows(c, change)] for rows in (cells, long, [a for a, _ in pairs]))
        picked = four([c for c in cells if not is_new(c, change)], sizes) or own
        if not picked:
            raise No(f"{line['runtime']} knows no set={change['set'][1]} in the lists")
        return [two_forms(c, change) for c in every_task(picked, cells, long)]
    out = {(model_name(a), a.task): (with_opts(a, runs=None), with_opts(b, runs=None)) for a, b in pairs}
    for a, b in list(out.values()):
        for c in every_task([a], cells, long):
            out.setdefault((model_name(c), c.task), two_forms(c, changes(a, b)))
    return list(out.values())


def pairs_of(line, due, root, device):
    sizes, cells = file_sizes(root), [with_opts(c, **{"exclude-on": None}) for _, c in weekly(root, device, line)]
    if due is None:
        return trial_pairs(line, root, cells, sizes, longest(root, device, line))
    if due.kind == "release":      # a runtime without weekly rows may have a list that is run by hand
        rows = four(cells or [c for _, c in weekly(root, device, line, sorted(f"matrices/{f.name}" for f in (root / "matrices").glob("*.cells")))], sizes)
        if not rows:
            raise No(f"no list has a row of its place that runs on {device}")
        return [(c, with_opts(c, **new_release(c, due.what, root))) for c in rows]
    if due.kind == "file":
        return file_pairs(line, due.place.removeprefix("hub:").partition("@")[0], due.what, cells, sizes, longest(root, device, line))
    raise No(f"a person first: {due.next}")


# ---------------------------------------------------------------- how long, and how much

def cost(pairs, runs, root, device, lab):
    """(launches, minutes, dollars or None) of a trial, by rough speeds; the start of a rented phone's job is one minute more."""
    phones = json.loads((root / "android" / "ddp" / "devices.json").read_text())
    phones = phones.get("devices", phones)
    entry = phones[lab] if lab else next((p for k, p in phones.items() if isinstance(p, dict) and p.get("scheduleKey") == device and p.get("speeds")), {})
    speeds = entry.get("speeds") or next((p["speeds"] for p in phones.values() if isinstance(p, dict) and p.get("speeds")), {})
    if not speeds:
        raise No("no phone speeds for a time estimate")
    sizes, seconds, launches = file_sizes(root), 0, 0
    for cell in (c for pair in pairs for c in pair):
        each = sum(turns.launch_seconds({"task": cell.task}, arm(cell), size_of(cell, sizes), speeds, None, 1))
        parts = 2 if cell.runtime == "llama.cpp" and cell.task.startswith("native-benchmark-") else 1      # the prompt and the reply apart
        each += parts * (LAB_REST if lab else int(cell.opts.get("cooldown", REST)))
        seconds, launches = seconds + runs * each, launches + runs
    minutes = math.ceil(seconds / 60) + (1 if lab else 0)
    return launches, minutes, round(minutes * price(), 2) if lab else None


def anchor_minutes(root, device):
    """The minutes of the rows that every sitting on this phone runs before its own list (`anchors` of schedule.json)."""
    plan = json.loads((root / "ops" / "dashboard-v1" / "schedule.json").read_text())
    path, platform = root / plan.get("anchors", ""), plan["devices"][device]["platform"]
    lines = [x.split("#")[0].strip() for x in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
    rows = [cell for cell in map(cell_of, filter(None, lines)) if cell.platform == PLATFORM_OF.get(platform, platform)]
    return cost([rows], RUNS, root, device, None)[1] if rows else 0


def pieces(pairs, runs, root, device):
    """The pairs in runs of at most PIECE minutes, the anchor rows of each counted -> [([index of a pair, ...], minutes), ...]. A pair stays
    whole: its two forms are compared in turns. One that passes PIECE only with the anchor rows is a piece of its own."""
    first = anchor_minutes(root, device)

    def minutes(part):
        return cost([pairs[i] for i in part], runs, root, device, None)[1]
    if first + minutes(range(len(pairs))) <= PIECE:
        return [(list(range(len(pairs))), first + minutes(range(len(pairs))))]
    out = []
    for i in sorted(range(len(pairs)), key=lambda i: -minutes([i])):
        if minutes([i]) > PIECE:
            a = pairs[i][0]
            raise No(f"{model_name(a)} in {a.task} alone takes {minutes([i])} minutes, more than the {PIECE} that a trial may hold a phone at a time")
        part = next((p for p in out if first + minutes(p + [i]) <= PIECE), None)
        if part is None:
            out.append([i])
        else:
            part.append(i)
    return [(sorted(p), first + minutes(p)) for p in out]


def price():
    from cloud_week import settings
    return settings.price_of({"dollars_per_minute": None}, datetime.datetime.now(datetime.timezone.utc).timestamp())


def builds_cache(cell):
    """Does the first launch of a file build a cache of the engine? It is no counted launch then."""
    return cell.runtime == "litert-lm" or cell.opts.get("backend") == "gpu"


# ---------------------------------------------------------------- the trials

def folder(root=ROOT):
    return Path(os.environ.get("BENCH_FORM_TRIALS") or Path(root) / "logs" / "form-trials").expanduser()


def trials(root=ROOT):
    """{name: what compare.json says of it}, the oldest first."""
    out = {}
    for path in glob.glob(str(folder(root) / "*" / "compare.json")):
        with open(path, encoding="utf-8") as fh:
            out[Path(path).parent.name] = json.load(fh)["form_trial"]
    return dict(sorted(out.items(), key=lambda t: (t[1]["made"], t[0])))


def open_trials(root=ROOT):
    """{row id: the day its trial was made} of the trials without an answer."""
    return {t["row"]: t["made"] for name, t in trials(root).items() if not (folder(root) / name / "answer.json").is_file()}


def schedule(root):
    return json.loads((root / "ops" / "dashboard-v1" / "schedule.json").read_text())["devices"]


def device_for(line, root, device=None, lab=None):
    """The schedule's key of the device a trial of this line runs on."""
    if lab:
        phones = json.loads((root / "android" / "ddp" / "devices.json").read_text())
        entry = phones.get("devices", phones).get(lab)
        if not isinstance(entry, dict):
            raise No(f"android/ddp/devices.json has no {lab}")
        device = entry.get("scheduleKey")
    fit = [key for key, dev in schedule(root).items() if PLATFORM_OF.get(dev["platform"], dev["platform"]) == line["platform"]
           and device in (None, key) and fastest_forms.on_device(line, dev["display"])]
    if fit:
        return next((key for key in fit if weekly(root, key, line)), fit[0])
    raise No(f"no device of the schedule for it{f' named {device}' if device else ''}")


def make(line, due, root, device=None, lab=None):
    """The trial of a line -> (its dict, the text of its list). Raises No."""
    if line["platform"] == "mac":
        raise No("use ./bench forms on the Mac")
    if line["platform"] in ("windows", "linux"):
        raise No(f"no trial by machine on {line['platform'].capitalize()} yet: " + (line["trial"] if line["trial"] != "-" else "its runner starts one form a run"))
    key = device_for(line, root, device, lab)
    pairs = pairs_of(line, due, root, key)
    if line["platform"] == "ios" and any("beside" in b.opts for _, b in pairs):
        raise No("the iPhone's runner reads no beside=")
    if lab and any("set" in c.opts for pair in pairs for c in pair):
        raise No("the driver of the rented phones takes no set= yet")
    runs = RUNS + any(builds_cache(c) for pair in pairs for c in pair)
    named = {"runs": runs, **({"cooldown": LAB_REST, "turns": "trial"} if lab else {})}
    texts = [text_of(c, **named) for pair in pairs for c in pair]
    if len({key_of(cell_of(t)) for t in texts}) != len(texts):
        raise No("the lists cannot tell its two forms apart")
    launches, minutes, dollars = cost(pairs, runs, root, key, lab)
    what = due.what if due else line["form"]
    short = re.sub(r"[^\w.]+", "-", due.what if due else "forms").strip("-")[:40]
    trial = {"row": line["id"], "what": what, "kind": due.kind if due else "forms", "made": datetime.date.today().isoformat(),
             "platform": line["platform"], "device": key, "display": schedule(root)[key]["display"], "lab": lab, "runs": runs,
             "launches": launches, "minutes": minutes, "dollars": dollars, "models": sorted({model_name(a) for a, _ in pairs}),
             "tasks": sorted({a.task for a, _ in pairs}), "pairs": [[text_of(a), text_of(b)] for a, b in pairs]}
    if not lab and line["platform"] in ("android", "ios"):
        trial["pieces"] = [{"pairs": p, "minutes": n} for p, n in pieces(pairs, runs, root, key)]
        trial["minutes"] = sum(p["minutes"] for p in trial["pieces"])
    if for_every_model(trial) and len(trial["models"]) < 2:
        raise No(f"only {trial['models'][0]} has rows for it, and {TWO}")
    return f"{line['id']}-{short}" + (f"-{lab}" if lab else ""), trial, "\n".join(texts) + "\n"


def wanted(root, rows, lines):
    """[(line, Due or None)] to try, {row id: reason} for the others, [what could not be looked at]. A new release is tried in the `fastest` row of a place, a new file in one row."""
    by, out, no, due, unknown = {x["id"]: x for x in lines}, [], {}, {}, []
    if not rows or any(by.get(name, {}).get("status") != "open" for name in rows):
        import check_again      # it asks the places where new releases and files appear
        report = check_again.look(root)
        due, unknown = report.due, report.unknown
    order, files = ("fastest", "file", "open", "kept", "not taken"), {}
    for name in rows:
        if name not in by:
            raise SystemExit(f"form_trial: {fastest_forms.TABLE} has no row {name}")
    for name in rows or sorted(due, key=lambda name: order.index(by[name]["status"])):
        line, mine = by[name], due.get(name, ())
        if line["status"] != "fastest":
            theirs = [d for d in mine if d.kind == "file" and line["status"] in ("file", "open")]
            if mine and not theirs:
                no[name] = "what came out is tried in the `fastest` row of its place"
            mine = theirs
        for d in mine:
            if d.kind == "file" and files.setdefault((d.place, d.what), name) != name:
                no[f"{name} {d.what}"] = f"tried in the row {files[d.place, d.what]}"
        mine = [d for d in mine if d.kind != "file" or files[d.place, d.what] == name]
        if rows and line["status"] == "open":
            out.append((line, None))
            no.pop(name, None)
        elif rows and not due.get(name):
            no[name] = "nothing to check again"
        else:      # the newest release and the newest file; what they leave out is named
            first = {}
            for d in sorted(mine, key=lambda d: (str(d.day), fastest_forms.numbers(d.what) or ()), reverse=True):
                if d.kind not in first:
                    first[d.kind] = d
                    out.append((line, d))
                elif d.what != first[d.kind].what:
                    no[f"{name} {d.what}"] = f"{first[d.kind].what} is newer and is tried"
    return out, no, unknown


def refused(text):
    """The first thing that scripts/validate_cells.py has against a list, "" for none."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "trial.cells")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        said = subprocess.run([sys.executable, str(Path(__file__).with_name("validate_cells.py")), path], capture_output=True, text=True)
    return (said.stdout + said.stderr).replace(path + ":", "line ").strip().split("\n")[0] if said.returncode else ""


def plan(root, rows, device=None, lab=None, limit=None):
    """Write the trials -> (their names, {row id: why it gets none}, the names of those that had one, what could not be looked at)."""
    lines = fastest_forms.load(str(root / fastest_forms.TABLE))
    want, no, unknown = wanted(root, rows, lines)
    made, had, left, there = [], [], limit, trials(root)
    for line, due in want:
        try:
            name, trial, text = make(line, due, root, device, lab)
        except No as e:
            no[line["id"] + (f" {due.what}" if due else "")] = str(e)
            continue
        if name in there:
            had.append(name)
            continue
        if left is not None and trial["minutes"] > left:
            no[line["id"]] = f"does not fit: {trial['minutes']} minutes, {left} are left"
            continue
        left = None if left is None else left - trial["minutes"]
        why = refused(text)
        if why:
            no[line["id"]] = f"its list does not pass: {why}"
            continue
        place = folder(root) / name
        place.mkdir(parents=True)
        row, parts = text.splitlines(keepends=True), trial.get("pieces", ())
        for at, mine in [(place, text)] + [(place / f"piece-{n}", "".join(row[2 * i] + row[2 * i + 1] for i in p["pairs"]))
                                           for n, p in enumerate(parts, 1) if len(parts) > 1]:
            at.mkdir(exist_ok=True)
            (at / "compare.cells").write_text(mine, encoding="utf-8")
            (at / "compare.json").write_text(json.dumps({"form_trial": {**trial, "name": name}}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        made.append(name)
    return made, no, had, unknown


def words(trial):
    n, m = len(trial["models"]), len(trial["tasks"])
    where = f"{trial['display']}" + (f", rented ({trial['lab']})" if trial["lab"] else "")
    what = trial["what"] if len(trial["what"]) < 90 else trial["what"][:87] + "..."
    return (f"{trial['row']}: {what}\n"
            f"  on the {where}: {n} model{'s' * (n > 1)}, {m} task{'s' * (m > 1)}, {trial['launches']} launches, about {trial['minutes']} minutes"
            + (f", about {trial['dollars']:.2f} dollars" if trial["dollars"] is not None else "")
            + (f"\n  in {len(trial['pieces'])} pieces, on any days (--piece 1 to {len(trial['pieces'])}): "
               + ", ".join(str(p["minutes"]) for p in trial["pieces"]) + " minutes" if len(trial.get("pieces", ())) > 1 else ""))


# ---------------------------------------------------------------- run

def missing_builds(root, trial):
    pins = json.loads((root / version_trigger.PINS).read_text())
    names = {(cell_of(t).runtime, cell_of(t).opts.get("engine-build")) for pair in trial["pairs"] for t in pair} if trial["platform"] == "android" else set()
    return sorted((rt, b) for rt, b in names if b and b not in pins.get(rt, {}))


def enter_builds(root, builds, dry):
    """Fetch the builds of llama.cpp's releases that android/engine-pins.json lacks: its fetch script enters each one there."""
    if not builds:
        return
    branch = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    if branch == "main":
        raise No(f"{', '.join(b for _, b in builds)} would be entered into {version_trigger.PINS} on the branch main, which the regular runs read. "
                 "Start it in a checkout of its own: git worktree add --detach ../form-trial")
    for runtime, build in builds:
        tag, _, flavor = build.partition("-")
        if runtime != "llama.cpp":
            raise No(f"{version_trigger.PINS} has no {runtime} {build}")
        if not shutil.which("gh"):
            raise No(f"gh is not installed, so {build} cannot be held against GitHub's checksum")
        name = f"llama-{tag}-bin-android-arm64{f'-{flavor}' if flavor else ''}.tar.gz"
        asked = subprocess.run(["gh", "api", f"repos/ggml-org/llama.cpp/releases/tags/{tag}"], capture_output=True, text=True)
        digest = {a["name"]: a.get("digest") or "" for a in json.loads(asked.stdout)["assets"]}.get(name, "") if asked.returncode == 0 else ""
        if not digest.startswith("sha256:"):
            raise No(f"GitHub names no SHA-256 for {name}, so it is not fetched")
        print(f"fetching {name}, SHA-256 {digest.removeprefix('sha256:')}", flush=True)
        if not dry:
            subprocess.run(["bash", str(root / "android" / "scripts" / "fetch_llama_android.sh")], cwd=root, check=True,
                           env={**os.environ, "LLAMA_TAG": tag, "LLAMA_FLAVOR": flavor, "LLAMA_SHA256": digest.removeprefix("sha256:")})


def lab_question(said):
    """(phone minutes, minutes at the most, [skipped rows]) of the lab driver's --dry-run."""
    rows = [json.loads(x) for x in said.splitlines() if x.startswith("{")]
    total = next((r["summary"] for r in rows if "summary" in r), {})
    most = sum(int(str(r["executionTimeout"]).rstrip("s")) for r in rows if "executionTimeout" in r) / 60
    return total.get("deviceMinutes", 0), most, [f"{r['skip']}: {r['reason']}" for r in rows if "skip" in r]


def campaign_of(name, day=None):
    return f"{day or datetime.date.today().isoformat()}-trial-{name}"


def mark(root, place, campaign):
    """compare.json into the folder of the records before the first one: no table counts them."""
    out = root / "results" / "raw" / campaign
    out.mkdir(parents=True, exist_ok=True)
    (out / "compare.json").write_bytes((place / "compare.json").read_bytes())


def submitted(submit, *args):
    try:
        return submit(*args)
    except (ValueError, subprocess.CalledProcessError) as e:
        raise No(str(e))


def run(root, name, pay=None, dry=False, holder=None, piece=None):
    place = folder(root) / name
    if name not in trials(root):
        raise No(f"no trial {name} in {folder(root)}")
    trial = trials(root)[name]
    parts = len(trial.get("pieces", ())) or 1
    if piece not in (range(1, parts + 1) if parts > 1 else (None, 1)):
        raise No(f"{name} runs in {parts} piece{'s: --piece 1 to ' + str(parts) if parts > 1 else ''}")
    place = place / f"piece-{piece}" if parts > 1 else place
    cells = place / "compare.cells"
    enter_builds(root, missing_builds(root, trial), dry)
    bench = [sys.executable, str(root / "bench"), "matrix", str(cells), "--campaign", campaign_of(name)]
    if trial["lab"]:
        command = [*bench, "--ddp", trial["lab"]]
        said = subprocess.run([*command, "--dry-run"], cwd=root, capture_output=True, text=True)
        minutes, most, skipped = lab_question(said.stdout)
        if said.returncode or skipped or not minutes:
            raise No("the lab driver would not run all of it: " + ("; ".join(skipped) or (said.stderr or said.stdout).strip()[-400:]))
        if not most:
            raise No("the lab driver names no longest time of its jobs, so nobody knows what they can cost")
        dollars, limit = minutes * price(), most * price()
        print(f"{trial['display']}, rented: about {minutes:.0f} phone minutes and {dollars:.2f} dollars, {limit:.2f} dollars at most.")
        if dry or pay is None or not pay >= limit:      # "nan" is neither below nor above
            print(f"Nothing was started. To start it: ./bench form-trial run {name} --pay {limit:.2f}")
            return 0 if dry else 3
        mark(root, place, campaign_of(name) + "-android")
        return subprocess.run(command, cwd=root).returncode
    import compare
    command = compare.phone_command(trial["device"], place, f"trial-{name}" + (f"-{piece}" if parts > 1 else ""))
    if dry:
        return subprocess.run([*command, "--dry-run"], cwd=root).returncode
    if holder:
        (place / "running.json").write_text(json.dumps({"pid": os.getpid()}) + "\n", encoding="utf-8")
        return subprocess.run([*command, "--hold-held-by", str(holder)], cwd=root).returncode
    pid = submitted(compare.submit_phone, command, place)
    (place / "running.json").write_text(json.dumps({"pid": pid}) + "\n", encoding="utf-8")
    print(f"started, process {pid}; its log: {place / 'sitting.log'}")
    return 0


# ---------------------------------------------------------------- judge

def launches_of(root, trial, folders):
    """[{side, model, task, start, night, device, prompt_tokens, prefill_tps, decode_tps, out}] of the records; out: why a launch does not count."""
    import build_summary
    import run_mac_matrix
    pairs = [(cell_of(a), cell_of(b)) for a, b in trial["pairs"]]
    out = []
    for path in folders:
        for source, record, _ in run_mac_matrix.campaign_records(Path(path)):
            row = build_summary.device_row(source, record, {}, raw_dirs=[str(Path(path).parent)])
            if row is None:
                continue
            row = build_summary.as_csv_row(row)
            found = [(a, b) for a, b in pairs if row["task"] == a.task and row["runtime"] in (arm(a), arm(b)) and row["model_id"] in (a.model, b.model)]
            if not found:
                continue      # the runs before the trial that show the device's state
            a, b = found[0]
            sides = [side for side, c in ((PRESENT, a), (NEW, b)) if (row["model_id"], row["runtime"]) == (c.model, arm(c))
                     and (a.opts.get("file") == b.opts.get("file") or render_dashboard.same_file(c.platform, c.model, c.opts.get("file"), row["model_file"]))
                     and (row["engine_version"] == b.opts.get("beside")) == ("beside" in c.opts)
                     and ((record.get("conditions") or {}).get("settings") or None) == c.opts.get("set")]
            if len(sides) != 1:
                raise No(f"{source}: it is not to be told which of the two forms it ran")
            why = render_leaderboard.why_not_counted(row) or ("the engine built its cache" if row["first_ever"] == "True" else "")
            out.append({"side": sides[0], "model": model_name(a), "task": row["task"], "start": row["timestamp"], "night": str(path), "device": row["device"],
                        "cold": row["cold_run"] == "True", "prompt_tokens": float(row["prompt_tokens"] or 0),
                        "prefill_tps": float(row["prefill_tps"] or 0), "decode_tps": float(row["decode_tps"] or 0), "out": why})
    warm = {(x["side"], x["model"], x["task"]) for x in out if not x["cold"]}
    for x in out:      # where a process measures more than once its first pass is none of the numbers
        if x["cold"] and (x["side"], x["model"], x["task"]) in warm and not x["out"]:
            x["out"] = "the first pass of its process"
    return out


def whole(x):
    """The seconds of the whole task: the prompt, and a reply of the length that the task asks for (prompts/text/budgets.tsv), whatever this one had."""
    reply = stored_reply.task_budgets().get(x["task"]) or turns.token_counts(x["task"])[1]
    return x["prompt_tokens"] / x["prefill_tps"] + reply / x["decode_tps"]


def start_passes(entries, platform):
    """The passes of each start, including excluded passes that mark its beginning. On an iPhone, a Mac and a Linux computer every pass
    has a time of its own, and a start begins with its cold pass. On an Android phone and a Windows computer the passes of a start
    share their time, and some records hold only the warm pass: there another time is another start."""
    by_cold = platform in ("ios", "iphone", "mac", "linux")
    nights = collections.defaultdict(list)
    for x in entries:
        nights[x["night"]].append(x)
    for night in nights.values():
        passes = []
        for x in sorted(night, key=lambda x: (x["start"], not x.get("cold"))):
            if passes and ("cold" not in x or (x["cold"] if by_cold else x["start"] != passes[-1]["start"])):
                yield passes
                passes = []
            passes.append(x)
            if "cold" not in x:      # supplied without pass information: a start by itself
                yield passes
                passes = []
        if passes:
            yield passes


def speed_verdict(old, new):
    """Rule 16.8's answer from the whole-task seconds of each start."""
    if min(len(old), len(new)) < RUNS:
        return FEW
    middle = statistics.median(old)
    if statistics.median(new) <= middle + max(middle * .02, .005):
        return NOT_SLOWER
    return SLOWER if min(new) > max(old) else OVERLAP


Judged = collections.namedtuple("Judged", "model task shorter verdict times counted")


def judge_rows(launches, platform, runtime):
    """One Judged per model and task: percent of time saved, verdict, rate factors, and start counts."""
    groups = collections.defaultdict(list)
    for x in launches:
        groups[x["model"], x["task"]].append(x)
    out = []
    for (model, task), mine in groups.items():
        sides = []
        for side in (PRESENT, NEW):
            starts = [[x for x in passes if not x["out"] and x["prefill_tps"] and x["decode_tps"] and x["prompt_tokens"]]
                      for passes in start_passes((x for x in mine if x["side"] == side), platform)]
            sides.append([passes for passes in starts if passes])
        old, new = [[statistics.median(map(whole, passes)) for passes in starts] for starts in sides]
        verdict = speed_verdict(old, new)
        saved = fastest_forms.saved_seconds_pct(statistics.median(old), statistics.median(new)) if verdict != FEW else None
        times = {}
        if old and new:
            for metric in ("prefill_tps", "decode_tps"):
                a, b = [statistics.median(statistics.median(x[metric] for x in passes) for passes in starts) for starts in sides]
                times[metric] = b / a
        out.append(Judged(model, task, saved, verdict, times, (len(old), len(new))))
    return out


def decide(rows, models_needed=MODELS, missing=()):
    """The trial's answer and reason, after judging each model and task."""
    lost = [f"{r.model} in {r.task}" for r in rows if r.verdict == SLOWER]
    if lost:
        return SLOWER, f"the whole task takes longer with {', '.join(lost)}"
    still_open = [f"{r.model} in {r.task}" for r in rows if r.verdict == OVERLAP and min(r.counted) >= 2 * RUNS]
    if still_open:
        return NOT_FASTER, f"still open after at least {2 * RUNS} starts a side with {', '.join(still_open)}. The present form stays"
    if missing:
        return OPEN, f"not measured yet: {', '.join(missing)}"
    if not rows or any(r.verdict == FEW for r in rows):
        few = [f"{r.model}, {r.task}: {r.counted[0]} and {r.counted[1]}" for r in rows if r.verdict == FEW]
        return OPEN, f"fewer than {RUNS} counted launches a side ({'; '.join(few) or 'no record at all'})"
    unsure = [f"{r.model} in {r.task}" for r in rows if r.verdict == OVERLAP]
    if unsure:
        return OPEN, f"open with {', '.join(unsure)}. Run the same trial once more with {RUNS} more starts a side"
    faster = {r.model for r in rows if fastest_forms.faster(r.shorter)}
    needed = f"{models_needed} {'models' if models_needed != 1 else 'model'}"
    if len(faster) >= models_needed:
        return FASTER, f"the whole task is more than {LEAST:g} % shorter for {len(faster)} {'models' if len(faster) != 1 else 'model'}, and every comparison is not slower"
    return NOT_FASTER, f"the whole task is not more than {LEAST:g} % shorter for {needed}"


def for_every_model(trial):
    """Does the trial speak of a place with all its models (a release, a build, a setting), and not of one model's file?"""
    pairs = [(cell_of(a), cell_of(b)) for a, b in trial.get("pairs") or ()]
    return trial["kind"] == "release" or bool(pairs) and all((a.runtime, a.model, a.opts.get("file")) == (b.runtime, b.model, b.opts.get("file")) for a, b in pairs)


def times_text(rows):
    return "; ".join(filter(None, (fastest_forms.gains(r.model, r.task, r.times) for r in rows if r.shorter is not None and fastest_forms.faster(r.shorter)))) or "-"


def new_line(raw, first, trial, answer, reason, rows, sources, day):
    """What the trial changes in the table -> {row id: its columns, None = the row goes}. raw, first: the row and the `fastest` row of its place, as text."""
    kind = {"release": "tried_release", "file": "tried_file"}.get(trial["kind"], "tried_release")
    counted = f"{min(min(r.counted) for r in rows)} launches a side in turns on the {trial['display']}"
    base = {"proof": "measured in turns", "source": "; ".join(sources), "checked_on": day}
    if raw["trial"] == "-":
        base["trial"] = " | ".join(trial["pairs"][0]) if trial.get("pairs") else "by hand: both forms in turns (A B, B A)"
    tried = {kind: f"{day} {sources[-1]}"}
    was = first if raw["status"] == "open" and first else raw
    # a table without these two columns stays without them
    against = {"against": f"{trial['display']}: {was['release']}" if times_text(rows) != "-" else "-"} if "against" in raw else {}

    def called(text):
        return {"name": text[:70].rstrip()} if "name" in raw else {}
    if raw["status"] == "open":
        found = f"{reason[0].upper()}{reason[1:]}; {counted}"
        if answer != FASTER:
            return {raw["id"]: {**raw, **base, "status": "not taken", "joins": "-", "times": "-", "found": found, **({"against": "-"} if against else {}), **called("-")}}
        told = {**base, "found": found, "times": times_text(rows), **against}
        if raw["joins"].replace("adds?", "adds") != "replaces" or first is None:
            return {raw["id"]: {**raw, **told}}
        return {first["id"]: {**first, **told, **tried, "trial": raw["trial"], "form": raw["form"], "shows": raw["shows"], "joins": "replaces", "since": "not yet",
                              **called(raw.get("name", "-"))}, raw["id"]: None}
    if answer != FASTER:
        return {raw["id"]: {**raw, "checked_on": day, **tried, "found": f"{raw['found'].rstrip('. ')}. {trial['what']}: {answer}, {counted}. {reason}"}}
    old = trial.get("old") or raw["release"].partition("=")[0]
    return {raw["id"]: {**raw, **base, **tried, **against, "times": times_text(rows), "since": "not yet", "found": f"{trial['what']}: {reason}; {counted}",
                        **({"release": trial.get("release") or trial["what"], "form": raw["form"].replace(old, trial["what"]),
                            **called(raw.get("name", "-").replace(old, trial["what"]))} if trial["kind"] == "release" else
                           {"form": f"{raw['form'].rstrip('. ')}; file {trial['what']}", **called(os.path.basename(trial["what"]))})}}


def table_text(text, changes):
    """The text of the table with the changed rows; the other lines stay byte for byte."""
    head = next(x for x in text.splitlines() if x and not x.startswith("#")).split("\t")
    out = []
    for raw in text.splitlines(keepends=True):
        name = raw.split("\t")[0]
        if name in changes and not raw.startswith("#"):
            if changes[name] is not None:
                out.append("\t".join(changes[name][c] for c in head) + "\n")
        else:
            out.append(raw)
    return "".join(out)


def raw_rows(text):
    rows = [x.split("\t") for x in text.splitlines() if x and not x.startswith("#")]
    return {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}


def diff(path, old, new):
    """old None: a new file."""
    return (f"diff --git a/{path} b/{path}\n" + ("new file mode 100644\n" if old is None else "")
            + "".join(difflib.unified_diff((old or "").splitlines(keepends=True), new.splitlines(keepends=True),
                                           "/dev/null" if old is None else f"a/{path}", f"b/{path}")))


def launches_text(trial, launches, rows=()):
    columns = ("side", "model", "task", "start", "prompt_tokens", "prefill_tps", "decode_tps", "out", "night", "cold")
    head = ["# a trial; no row of the page",
            f"# {trial['row']}: {trial['what']} ({NEW}) and the form of the row before ({PRESENT}), on the {trial['display']}, in turns.",
            "# prefill_tps, decode_tps: tokens a second of the prompt and of the reply. out: why a launch does not count, - when it does.",
            *(f"# {verdict_text(r)}" for r in rows)]
    nights = {night: i for i, night in enumerate(dict.fromkeys(x["night"] for x in launches if "night" in x), 1)}
    records = [dict(x, night=nights[x["night"]]) if "night" in x else x for x in launches]
    return "\n".join([*head, "\t".join(columns),
                      *("\t".join(str(x[c]) if c in x and x[c] != "" else "-" for c in columns) for x in records)]) + "\n"


def list_patch(root, line, trial):
    """(the patch that gives the weekly rows of the place the new form, [what it cannot do])."""
    if trial["kind"] == "file":
        return "", ["the model list (models/tracked-models.json) names the files of the weekly rows: enter the new one there"]
    present, new = (cell_of(text).opts for text in trial["pairs"][0])
    if "set" in new:
        return "", [f"every row of the place gets its settings from android/bench/run_cell.py: enter {new['set']} there"]
    change = {k: v for k, v in new.items() if k == "engine-build" and v != present.get(k)}
    if not change:
        return "", ["the weekly rows run the pinned release: move the pin (docs/OPERATIONS.md)"]
    patches, no = {}, []
    names = {key: dev["display"] for key, dev in schedule(root).items()}
    measured = trial.get("device") or next((key for key, name in names.items() if name == trial["display"]), None)
    for file, devices in version_trigger.weekly_files(root).items():
        mine = [d for d in devices if d in names and fastest_forms.on_device(line, names[d])]
        text = (root / file).read_text(encoding="utf-8")
        new = []
        for raw in text.splitlines(keepends=True):
            body, mark_, note = raw.partition("#")
            cell = cell_of(body.strip()) if body.strip() else None
            if cell and mine and at_place(cell, line) and not {"beside", "exclude", "manual", "anchor"} & set(cell.opts) \
                    and cell.opts.get("engine-build") != change["engine-build"]:
                others = [names[d] for d in devices if d in names and d != measured]
                if others:
                    no.append(f"{file} is {'also ' if measured in devices else ''}the list of {', '.join(others)}, which the trial did not measure: {body.strip()}")
                elif "engine-build" not in cell.opts and trial["kind"] == "release":
                    no.append(f"it runs the pinned release: move the pin (docs/OPERATIONS.md): {body.strip()}")
                else:
                    end = body[len(body.rstrip()):]
                    raw = text_of(cell, **change) + end + mark_ + note
            new.append(raw)
        if "".join(new) != text:
            patches[file] = diff(file, text, "".join(new))
    return "".join(patches[f] for f in sorted(patches)), list(dict.fromkeys(no))


def entered(root, trial):
    """The entry of the new build that `run` wrote into android/engine-pins.json of this checkout: the check of the lists refuses a build without one."""
    build = cell_of(trial["pairs"][0][1]).opts.get("engine-build")
    got = subprocess.run(["git", "-C", str(root), "diff", "--", version_trigger.PINS], capture_output=True, text=True)
    return got.stdout if got.returncode == 0 and f'"{build}"' in got.stdout else ""


def runs_now(place):
    from phone_line import pid_alive
    return any(pid_alive(json.loads(path.read_text())["pid"]) for path in [*place.glob("running.json"), *place.glob("piece-*/running.json")])


def not_run(trial, rows):
    """The models and tasks of a trial without a launch: what the others say is no answer for them."""
    seen = {(r.model, r.task) for r in rows}
    return [f"{model_name(a)} in {a.task}" for a in (cell_of(pair[0]) for pair in trial["pairs"]) if (model_name(a), a.task) not in seen]


def not_tried(root, line, trial, rows):
    """(what rule 16.8 asks of a setting, a build or a file and this trial does not hold, what could not be looked up). Asked for: every weekly
    task that a model of the trial has at the place, and its longest prompt. A release follows 16.9, which names no tasks."""
    device = trial.get("device") or next((key for key, dev in schedule(root).items() if dev["display"] == trial["display"]), None)
    if trial["kind"] == "release":
        return [], ""
    if device not in schedule(root):
        return [], f"No schedule names {trial['display']}, so nobody looked whether a weekly task is missing"
    pairs = [(cell_of(a), cell_of(b)) for a, b in trial.get("pairs") or ()]
    change = changes(*pairs[0]) if pairs else {}
    seen = {(r.model, r.task) for r in rows} | {(model_name(a), a.task) for a, _ in pairs}
    cells = [c for c in [*(c for _, c in weekly(root, device, line) if c.task in TASKS), *longest(root, device, line)] if knows(c, change)]
    models = list(dict.fromkeys(r.model for r in rows))
    alone = [m for m in models if m not in set(map(model_name, cells))]
    return (list(dict.fromkeys(f"{m} in {c.task}" for m in models for c in cells if model_name(c) == m and (m, c.task) not in seen)),
            f"No weekly list of this place has {', '.join(alone)}, so nobody looked whether a task is missing" if alone else "")


def judge(root, name=None, folders=(), given=None):
    """-> (the answer, its reason, the rows, the folder of the answer)."""
    if given:
        with open(given, encoding="utf-8") as fh:
            data = json.load(fh)
        trial = data["form_trial"]
        launches = [{"night": x["start"][:10], "device": trial["identifier"], "out": "", **x, "model": render_dashboard.model_row(x["model"])}
                    for x in data["launches"]]      # another program may name the repository
        name = f"{max(x['start'] for x in launches)[:10]}-{trial['name']}"
    else:
        if name not in trials(root):
            raise No(f"no trial {name} in {folder(root)}")
        trial = trials(root)[name]
        if runs_now(folder(root) / name):
            raise No(f"{name} is still running")
        if not folders:
            for path in sorted(glob.glob(str(root / "results" / "raw" / "*" / "compare.json"))):
                with open(path, encoding="utf-8") as fh:
                    if json.load(fh).get("form_trial", {}).get("name") == name:
                        folders = [*folders, str(Path(path).parent)]
        if not folders:
            raise No(f"no records of {name} in results/raw")
        launches = launches_of(root, trial, folders)
    path = root / fastest_forms.TABLE
    text = path.read_text(encoding="utf-8")
    line = next((x for x in fastest_forms.load(str(path)) if x["id"] == trial["row"]), None)
    if line is None:
        raise No(f"{fastest_forms.TABLE} has no row {trial['row']}")
    cell = cell_of(trial["pairs"][0][0]) if trial.get("pairs") else None
    rows = judge_rows(launches, line["platform"], arm(cell) if cell else trial["runtime"])
    asked, unknown = not_tried(root, line, trial, rows)
    missing = [*(not_run(trial, rows) if trial.get("pairs") else []), *asked]
    one_file = trial["kind"] == "file" or trial.get("pairs") and not for_every_model(trial)
    answer, reason = decide(rows, 1 if one_file and len({r.model for r in rows}) == 1 else MODELS, missing)
    if answer == FASTER and unknown:
        reason += f". {unknown}"
    place = folder(root) / name
    place.mkdir(parents=True, exist_ok=True)
    left = []
    for old in ("answer.json", "table.patch", "lists.patch"):
        (place / old).unlink(missing_ok=True)
    if answer != OPEN:
        raw = raw_rows(text)
        first = next((x["id"] for x in fastest_forms.load(str(path)) if x["status"] == "fastest" and fastest_forms.place_of(x) == fastest_forms.place_of(line)
                      and fastest_forms.on_device(x, trial["display"])), None)
        day = max(x["start"] for x in launches)[:10]
        source = f"results/trials/{name if given else f'{day}-{name}'}"
        after = table_text(text, new_line(raw[trial["row"]], raw.get(first), trial, answer, reason, rows, [source], day))
        checked = place / "fastest-forms.tsv"
        checked.write_text(after, encoding="utf-8")
        fastest_forms.load(str(checked))
        checked.unlink()
        # the launches come with the patch: the row's source has to be there for everybody
        records = diff(f"{source}/launches.tsv", None, launches_text(trial, launches, rows))
        (place / "table.patch").write_text(records + diff(fastest_forms.TABLE, text, after), encoding="utf-8")
        if answer == FASTER and trial.get("pairs"):
            patch, left = list_patch(root, line, trial)
            if patch:
                (place / "lists.patch").write_text(patch + entered(root, trial), encoding="utf-8")
        (place / "answer.json").write_text(json.dumps({"answer": answer, "reason": reason, "day": day, "by hand": left}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return answer, reason, rows, left, place


def verdict_text(r):
    change = "too few counted launches" if r.shorter is None else f"{abs(r.shorter):.1f} % {'shorter' if r.shorter >= 0 else 'longer'}"
    return f"{r.model}, {r.task}: {r.verdict}; {change}; counted launches {r.counted[0]} and {r.counted[1]}"


def told(answer, reason, rows, left, place):
    print(f"{answer}: {reason}")
    if answer == FASTER:
        print("  not looked at here: the right answers of the new form, and its memory (methodology/fairness-rules.md 16.8)")
    for r in rows:
        print(f"  {verdict_text(r)}")
    for file in ("table.patch", "lists.patch"):
        if (place / file).is_file():
            print(f"  git apply {place / file}")
    for text in left:
        print(f"  by hand: {text}")


# ---------------------------------------------------------------- the command

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("rows", nargs="*", metavar="ROW")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--device", metavar="KEY")
    where.add_argument("--lab", metavar="ID")
    p.add_argument("--minutes", type=int, metavar="N")
    p = sub.add_parser("run")
    p.add_argument("trial")
    p.add_argument("--pay", type=float, metavar="DOLLARS")
    p.add_argument("--piece", type=int, metavar="N")
    p.add_argument("--hold-held-by", type=int, metavar="PID", help="an attached phone, in the foreground: this process waited for the phone and holds it")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("judge")
    p.add_argument("trial", nargs="?")
    p.add_argument("folders", nargs="*", metavar="FOLDER")
    p.add_argument("--given", metavar="FILE")
    sub.add_parser("list")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "plan":
            made, no, had, unknown = plan(ROOT, args.rows, args.device, args.lab, args.minutes)
            every = trials(ROOT)
            for name in made:
                print(f"{words(every[name])}\n  start: ./bench form-trial run {name}")
            for name in had:
                print(f"{every[name]['row']}: has a trial since {every[name]['made']}: {name}")
            if no:
                print(f"\nNo trial, {len(no)}:")
                for why in dict.fromkeys(no.values()):
                    print(f"- {', '.join(row for row, reason in no.items() if reason == why)}: {why}")
            if unknown:
                print(f"\nNot looked at, {len(unknown)}, so nobody knows what came out there:")
                for text in unknown:
                    print(f"- {text}")
            total = [every[n] for n in made]
            print(f"\n{len(made)} new trial{'s' if len(made) != 1 else ''}, {sum(t['launches'] for t in total)} launches, about {sum(t['minutes'] for t in total)} minutes"
                  + (f", about {sum(t['dollars'] or 0 for t in total):.2f} dollars" if args.lab else "") + ". Nothing was measured.")
            return 2 if unknown else 0
        if args.cmd == "run":
            return run(ROOT, args.trial, args.pay, args.dry_run, args.hold_held_by, args.piece)
        if args.cmd == "judge":
            if bool(args.trial) == bool(args.given):
                ap.error("judge needs a trial or --given FILE")
            told(*judge(ROOT, args.trial, args.folders, args.given))
            return 0
        for name, trial in trials(ROOT).items():
            if not (folder(ROOT) / name / "answer.json").is_file():
                print(f"{name}, made {trial['made']}\n{words(trial)}")
        return 0
    except (No, fastest_forms.Broken) as e:
        print(f"form_trial: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
