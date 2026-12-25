#!/usr/bin/env python3
"""Is every runtime timed in its fastest public form? methodology/fastest-forms.tsv says what that form is, for each runtime,
device and place of compute (CPU, GPU, NPU); this program holds the lists and the records against it.

  python3 scripts/check_fastest_forms.py                       # the open work, and what is wrong
  python3 scripts/check_fastest_forms.py --rows                # every row of the page that is not in the fastest form
  python3 scripts/check_fastest_forms.py --next                # what nobody has measured, by how many rows it touches
  python3 scripts/check_fastest_forms.py --leads               # every lead of one runtime over another that has no order or a note, and why
  python3 scripts/check_fastest_forms.py --upstream FILE       # FILE: ./bench release-watch --json FILE

Red (exit 1): a runtime that the lists run has no line; a record made after its form was written down ran an older or slower
form, or a list that the weekly job runs names an older build, and no `kept` line gives the reason.
Yellow (exit 0): a newer release is pinned, or is out, than the one a form was checked with and its trials are incomplete; a form that no row runs yet; a
form that is known and not measured. Each comes with the trial that decides it. Exit 2: the table is not whole.

A lead of one runtime over another gets one of three answers, by what the table knows above the slower one (scripts/form_answers.py): 1, nothing faster is known, the
order stands; 2, a faster form was measured here and could turn the order, no order; 3, a faster or newer form is known and its size not measured here, or too
small, so the order stays with a note.

The table, one line for each form. status:
  fastest   the fastest public form known, one for each runtime, device and place
  slower    not taken: tried, and not faster by more than 5 % of the whole task, or slower on a model, or with worse answers; or a form that is in
            no released file, which may stand beside the rows and never in their place, however fast it is
  open      known and not decided: not measured, or faster for some models only
  kept      rows that run another form for a reason
  file      a public file of one model beside another one of the same size ("4 bits: ..."), for a runtime that another runtime is compared
            with. Every file keeps its own rows and an order reads the fastest file; the line says which one that is
name: the form in a few words, for a note beside a number. proof: how that is known, the strongest first (PROOFS). times: how many times faster the form is than the rows without it,
"Qwen3 4B @ short-chat: decode_tps 1.35 ttft_ms any; any: prefill_tps 1.9" ("any" before the colon: every model that the
line does not name; after a metric: nobody knows; "<1.95": a bound, so much at the most, which no page shows;
"~5.5": an estimate, measured only on the models that the line names without it). shows: how a record says that it ran the form, by columns of
results/summary/device-runs.csv: "engine_version~snapdragon; model_file!~mixed_int4", " or " between two such groups; "-" = no
column says it, and the day decides. It may ask for engine_command too, which the pages read from the record; the summary has no such column, so here the
day decides then. against: the devices and the releases that the sizes of a measured line were measured against, "Galaxy S26: v0.19.0", "all: b11721, b13368";
"any" for a flag on top of whatever runs, words where no row of ours ran the other side. package: only for the package that a maker ships beside a build of ours, how the two stand to each other:
unpaired, faster or same (scripts/form_answers.py). joins: how the factor of a line meets those of the other lines about the same number:
  replaces             it stands in place of what ran and of every other line that replaces: of these only the largest factor counts
  adds                 it goes on top of whatever form runs: its factor multiplies
  adds, another file   the same for another file of the model. Only one file runs at a time, so of these only the largest counts, and it multiplies
  adds?                (also before ", another file") nobody has measured the two together; the product is the bound, and it takes no order away
  -                    a slower or a kept line, which gives no factor
release: the release the form was found with, with its commit where the records hold that ("3.33.0=ca661dc6885f"). since: the first day on which our rows run the form; "always"; "not yet".
tried_release, tried_threads, tried_flags, tried_file: how far a `fastest` form was searched, the same four kinds for every runtime: the newest release with its
builds, the number and place of threads (CPU), the flags that the maker recommends, the form of the model file that the maker publishes for this place. Each has the
day and the folder of the records, or "not tried", or "open, not stated here yet"; "-" where the kind does not exist. Without it nobody could tell a runtime that was tuned from one that ran as shipped.
watch: where a newer form would come out: github:owner/name (its releases; with @branch its newest commits), pypi:name, maven:group:name, hub:owner/name (the files of a model).
most: for a lighter file that was measured here in one task, how much it may gain in a task where it did not run, "Gemma 4 E4B: decode_tps 1.157": the larger of the measured size and of how many
times fewer bytes a step of the reply reads (scripts/form_answers.py); for a model that ran in no task with this file, those bytes alone, where the line has a size of another
model measured here. Such a line names the device, lists both models in times, and has joins "adds, another file". Its shows
names the new file and excludes files outside the baseline with a separate model_file!~ alternative. Of the reply alone, since those bytes say nothing about the prompt; "-" for every other line.
trial: the rows of a list, or what to do by hand. scripts/fastest_forms.py reads the table, for this program and for the pages.
"""
import argparse
import collections
import csv
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True      # it also runs in a checkout that is read-only
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import render_dashboard  # noqa: E402
import render_leaderboard as board  # noqa: E402
import validate_cells  # noqa: E402
import fastest_forms  # noqa: E402
import form_answers  # noqa: E402
import prompt_clock  # noqa: E402
from bench_common import in_cells  # noqa: E402
from fastest_forms import METRICS, OTHER_WORK, TABLE, Broken, cells_of, engine, factors, fits, in_form, numbers, older, on_device, pinned, place_of  # noqa: E402
from form_answers import width  # noqa: E402

ROOT = os.path.dirname(HERE)
NOT_COMPARED = {"apple-fm", "coreml-llm", "anemll", "cactus", "litert"}      # no row of today's lists, or no text model
TRIED = ("tried_release", "tried_threads", "tried_flags", "tried_file")
NOT_TOLD = ("not tried", "open, not stated here yet")
PACKAGE = ("unpaired", "faster", "same")      # how our own build of a release stands to the package that its maker ships (form_answers.own_build)
COMMITS = {"mlx-swift": "mlx-swift-lm"}      # the runtimes whose records hold a commit in place of a release, and their name in environment.lock.json
SHOWN = re.compile(r"dashboard|windows")      # the names of the sessions that a page takes its numbers from


def load(path):
    """The lines of the table as fastest_forms reads them, with the columns `name`, `against`, `package`, `most` and TRIED, which only this program checks."""
    lines = fastest_forms.load(path)
    for x in lines:
        told = x.get("name") or ""
        if (told == "-") != (x["status"] in ("slower", "kept")) or not told or len(told) > 70:
            raise Broken(f"{path}: {x['id']}: name {told!r}: the form in at most 70 letters, \"-\" for a line that is slower or kept")
        told = x.get("against") or ""
        if (told == "-") == bool(x["times"] and x["proof"] in form_answers.MEASURED) or told != "-" and not re.fullmatch(r"[^:]+: [^:]+", told):
            raise Broken(f"{path}: {x['id']}: against {told!r}: the devices and the releases that its sizes were measured against, \"-\" for a line without a size measured here")
        told = x.get("package")
        if told not in ("-", *PACKAGE) or told in PACKAGE and (not x["shows"] or (x["proof"] in form_answers.MEASURED) != (told != "unpaired")):
            raise Broken(f"{path}: {x['id']}: package {told!r}: \"-\", or for the maker's package beside our own build one of {', '.join(PACKAGE)}, with `shows`, and measured unless it is unpaired")
        told = x.get("most") or ""
        ends = [(m, tasks, metric, v) for models, tasks, got in fastest_forms.read_times(told, x["id"]) for m in models or [None] for metric, v in got.items()]
        if not told or told != "-" and (x["status"] not in ("open", "file") or x["proof"] not in form_answers.MEASURED or any(tasks or metric != "decode_tps" or type(v) is not float or not has_smaller(x, m, metric, v) for m, tasks, metric, v in ends)):
            raise Broken(f"{path}: {x['id']}: most {told!r}: \"-\", or for a form measured here how much its reply (decode_tps) may gain, without a task, for a model whose measured size in `times` is not larger, or for a named model with the same file change measured on the named device")
        for kind in TRIED:
            none = x["status"] != "fastest" or kind == "tried_threads" and x["processor"] != "CPU"
            told = x.get(kind) or ""
            if (told == "-") != none or not none and told not in NOT_TOLD and not re.fullmatch(r"\d{4}-\d\d-\d\d results/(raw|trials)/[\w.*-]+", told):
                raise Broken(f"{path}: {x['id']}: {kind} {told!r}: a day and the folder of its records, \"not tried\", \"open\", or \"-\" where there is nothing to try")
    return lines


def has_smaller(x, model, metric, most):
    """Is no size that a line measured in a task for this model larger than what its column `most` gives? A model without one needs a size of another model in the line."""
    found = [(models, got[metric]) for models, tasks, got in x["times"] if model and models and tasks and type(got.get(metric)) is float]
    sizes = [size for models, size in found if fastest_forms.one_model(model) in map(fastest_forms.one_model, models)]
    return max(sizes) <= most if sizes else bool(found) and form_answers.file_transfer(x, model, metric)


def listed(root, only=None):
    """Every list row of a chat model as (file, line number, platform, arm, options, text), `only`: these files."""
    folder = os.path.join(root, "matrices")
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".cells") or only is not None and name not in only:
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            for n, raw in enumerate(fh, 1):
                text = raw.split("#")[0].strip()
                if text:
                    platform, runtime, _, task, opts = validate_cells.parse_line(text)
                    if not OTHER_WORK.match(task) and runtime not in NOT_COMPARED:
                        yield name, n, platform, runtime, render_dashboard.arm_of(platform, runtime, opts), opts, text


def weekly_lists(schedule):
    """The files that the weekly job runs: every *.cells the schedule names."""
    return {os.path.basename(m) for m in re.findall(r"[\w./-]+\.cells", json.dumps(schedule))}


def newest_rows(summary, schedule):
    """One summary row for each number that a table of the page can show: the newest day of a device, arm, model file and task in the
    sessions that a page takes (SHOWN, and those the schedule names), with its model by the name the tables have, its device as the pages show it."""
    displays = {d["identifier"]: d["display"] for d in schedule["devices"].values() if d.get("identifier") and d.get("display")}
    out, named = {}, json.dumps(schedule.get("page_only_campaigns", []))
    for r in in_cells(summary):
        campaign = os.path.basename(r["campaign"].rstrip("/"))
        if not campaign or not SHOWN.search(campaign) and campaign not in named:
            continue
        if OTHER_WORK.match(r["task"]) or engine(r["runtime"]) in NOT_COMPARED or not (r["decode_tps"] or r["prefill_tps"]):
            continue
        key = r["device"], r["runtime"], r["model_id"], r["model_file"], r["task"]
        if key not in out or r["timestamp"] > out[key]["timestamp"]:
            out[key] = r
    for r in out.values():
        yield dict(r, shown=displays.get(r["device"], board.device_name(r["device"])), model=board.logical_model(r["model_id"]).split(" (")[0],
                   place=(r["platform"], board.place(r["platform"], r["runtime"]), engine(r["runtime"])), day=r["timestamp"][:10])


def command(x, first):
    """The trial of a line, ready to paste: its list rows beside those of the fastest form, or its words."""
    mine = cells_of(x["trial"])
    rows = list(dict.fromkeys((cells_of(first["trial"]) if first and len(mine) < 2 else []) + mine))
    if not mine:
        return x["trial"]
    if x["platform"] == "windows":
        return "these rows in one list for scripts/run_windows_matrix.py (windows/README.md): " + " | ".join(rows)
    put = "printf '%s\\n' " + " ".join(f"'{r}'" for r in rows) + " > trial.cells"
    return f"{put} && ./bench matrix trial.cells --platform {'iphone' if x['platform'] == 'ios' else x['platform']}"


def mac_trials(lines, device):
    """Repeat each comparison, including forms that lost on earlier Macs."""
    for place in sorted({place_of(x) for x in lines if x["platform"] == "mac"}):
        if fastest_forms.untried_mac(place, device, lines):
            trials = dict.fromkeys(x["form"] for x in lines if place_of(x) == place)
            yield f"{device}, {place[1]}, {place[2]}: {fastest_forms.UNTRIED_MAC}. Try in turns: " + " | ".join(trials)


def look(lines, root, summary, schedule, pins, lock, windows, linux, upstream=None):
    """{"red": [...], "yellow": [...], "slow": [(line, [numbers that are not in the form])], "open": [(line, [numbers])],
    "file": [(line, [numbers of a slower file that has none of the faster one beside it])], "beside": [(line, [those that have one])]}."""
    red, yellow, slow, open_ = [], [], [], []
    if summary:      # a column that the summary lacks tells nothing here
        lines = [dict(x, shows=[]) if {column for group in x["shows"] for column, _, _ in group} - set(summary[0]) else x for x in lines]
    fastest = [x for x in lines if x["status"] == "fastest"]
    kept = [x for x in lines if x["status"] == "kept"]
    have = {place_of(x) for x in fastest}
    macs = {d["display"] for d in schedule["devices"].values() if d.get("platform") == "mac" and d.get("display")}
    weekly = weekly_lists(schedule)
    missing = collections.Counter()
    for name, n, platform, runtime, arm, opts, text in listed(root):
        place = platform, board.place(platform, arm), runtime
        if place not in have:
            missing[place] += 1
        build = opts.get("engine-build")
        if name in weekly and build and numbers(build) and not opts.get("exclude") and not opts.get("beside"):
            mine = [x for x in fastest if place_of(x) == place and x["since"] != "not yet"]
            if platform == "mac":
                mine = [x for x in mine if any(on_device(x, device) for device in macs)]
            named = dict(model_id=text.split()[2], model_file=opts.get("file", ""), engine_version=build, task=text.split()[3])
            if mine and all(older(build, x["release"]) for x in mine) and not any(place_of(k) == place and fits(k["shows"], named) for k in kept):
                red.append(f"matrices/{name}:{n}: a weekly row runs {build}, and {mine[0]['id']} was found with {mine[0]['release']}: {text}")
    red[:0] = [f"no line for {rt} on {platform}, {proc}: {n} rows of the lists" for (platform, proc, rt), n in sorted(missing.items())]
    for x in lines:
        arm = lock["arms"].get(COMMITS.get(x["runtime"]), {}).get(x["platform"], {})
        tag, _, commit = x["release"].partition("=")
        if tag == arm.get("tag") and not (commit and arm["revision"].startswith(commit)):
            red.append(f"{x['id']}: the records name {tag} by its commit, so the release of this line has to be {tag}={arm['revision'][:12]} (environment.lock.json)")
    rows = [r for r in newest_rows(summary, schedule) if r["place"] in have]
    lone = collections.Counter()
    macs.update(r["shown"] for r in rows if r["platform"] == "mac")
    for device in sorted(macs):
        yellow.extend((None, text) for text in mac_trials(lines, device))
    for r in rows:
        mine = [x for x in fastest if place_of(x) == r["place"] and on_device(x, r["shown"])]
        if not mine:
            if r["platform"] != "mac":
                lone[(r["shown"], *r["place"][1:])] += 1
            continue
        r["line"], r["ok"] = mine[0], in_form(mine[0], r)
        reason = next((k for k in kept if place_of(k) == r["place"] and on_device(k, r["shown"]) and fits(k["shows"], r)), None)
        r["reason"] = reason
        start = mine[0]["since"]
        if not r["ok"] and not reason and start != "not yet" and r["day"] > max(mine[0]["checked_on"], mine[0]["checked_on"] if start == "always" else start).isoformat():
            red.append(f"{r['source_record'] or r['source']}: {r['shown']}, {r['runtime']}, {r['model']}, {r['task']} of {r['day']} ran "
                       f"{r['engine_version'] or 'a build without a version'}, not the form of {mine[0]['id']}, and no line gives the reason")
    for (device, proc, rt), n in sorted(lone.items()):
        yellow.append((None, f"{device}, {proc}, {rt}: {n} numbers and no line for this device"))
    for x in fastest:
        first = [y for y in lines if y["status"] in ("open", "slower") and place_of(y) == place_of(x) and cells_of(y["trial"])]
        pin = pinned(x["platform"], x["runtime"], pins, lock, windows, linux)
        out = (upstream or {}).get(x["runtime"])
        for words, tag in (("pinned", pin), ("out", out if isinstance(out, str) else None)):
            if tag and older(x["release"], tag):
                tried = [y for y in lines if y["status"] in ("open", "slower") and place_of(y) == place_of(x)
                         and y["devices"] == x["devices"] and numbers(y["release"]) == numbers(tag)]
                if tried and all(y["proof"] in form_answers.MEASURED for y in tried):
                    continue
                yellow.append((x, f"checked with {x['release']}, {words}: {tag}. To be checked again: "
                                  + (" ; ".join(command(y, x) for y in first) or "read what changed for this place between the two "
                                     "(./bench release-watch), then write the new release and the day into the line")))
                break
        if x["since"] == "not yet":
            yellow.append((x, f"no row of ours runs it yet. {command(x, None)}"))
        slow.append((x, [r for r in rows if r.get("line") is x and not r["ok"]]))
    for x in kept:
        n = sum(r.get("reason") is x and not r["ok"] for r in rows)
        yellow.append((x, f"{n} numbers are kept on {x['form']}: {x['found']}. {command(x, None)}"))
    for x in lines:
        if x["status"] == "open":
            open_.append((x, [r for r in rows if place_of(x) == r["place"] and on_device(x, r["shown"]) and not (x["shows"] and fits(x["shows"], r))
                              and (not x["times"] or factors(x, r))]))
    files, beside = [], []
    for x in lines:
        if x["status"] == "file":
            here = [r for r in rows if place_of(x) == r["place"] and on_device(x, r["shown"]) and width(r) == x["form"][0] and factors(x, r)]
            have_it = {(r["shown"], r["runtime"], r["task"]) for r in here if fits(x["shows"], r)}
            others = [r for r in here if not fits(x["shows"], r)]
            files.append((x, [r for r in others if (r["shown"], r["runtime"], r["task"]) not in have_it]))
            beside.append((x, [r for r in others if (r["shown"], r["runtime"], r["task"]) in have_it]))
    return {"red": red, "yellow": yellow, "slow": slow, "open": open_, "file": files, "beside": beside, "rows": [r for r in rows if "line" in r], "lines": lines, "newer": {rt: tag for rt, tag in (upstream or {}).items() if isinstance(tag, str)}}


def leads(found):
    """Every lead of more than 5 % between two runtimes on one device, place, model and task: (faster row, slower row, metric, how many times faster, the kind of the
    answer, the form_answers.Answer about the slower one). Files of one size class only, and of a runtime with two such files the faster one."""
    places, out = collections.defaultdict(list), []
    slower = {id(r) for _, rows in found["beside"] for r in rows}
    for r in found["rows"]:
        if r["place"][2] in board.ENGINES and id(r) not in slower:
            places[(r["shown"], r["place"][1], r["model"], r["task"])].append(r)
    for (_, _, _, task), rows in sorted(places.items()):
        for b in rows:
            above = {}
            for a in rows:
                if a["place"][2] == b["place"][2] or width(a) and width(b) and width(a) != width(b):
                    continue
                for metric in METRICS:
                    if metric == "ttft_ms" and any(prompt_clock.python_prompt_time(r) for r in (a, b)):
                        continue
                    x, y = (float(r.get(metric) or 0) for r in (a, b))
                    if not x or not y or metric == "prefill_tps" and task.startswith("short-chat"):      # a prompt of 20 tokens gives no speed
                        continue
                    lead = y / x if metric == "ttft_ms" else x / y
                    if lead > 1.05:
                        got = above[metric] = above.get(metric) or form_answers.answer(b, found["lines"], metric, found["newer"])
                        out.append((a, b, metric, lead, form_answers.kind(got, lead), got))
    return out


def note_words(n):
    """A form_answers.Note in this program's words: "b13642, its maker says 1.2 times"."""
    size = f"{n.size:g} times" if n.size else ""
    return f"{n.name}, " + (n.says or {"maker": f"its maker says {size}", "elsewhere": f"{size} on another model, task, phone or release", "bound": f"{size} at the most, not measured", "": "not measured here"}[n.by])


def sources(lines, root):
    """What is wrong with the column `source`: each part is a link or a path of this repository that is there, and a form "measured in turns" names
    the records of its launches. A checkout may leave results/raw out (README.md), so a path below it is looked up only when it is there."""
    wrong = []
    for x in lines:
        parts = [p.removeprefix("the cause: ") for p in x["source"].split("; ")]
        for p in parts:
            if not p.startswith("https://") and not glob.glob(os.path.join(root, p)) and (not p.startswith("results/raw/") or os.path.isdir(os.path.join(root, "results", "raw"))):
                wrong.append(f"{x['id']}: its source {p!r} is no link and no file of this repository")
        if x["proof"] == "measured in turns" and not any(p.startswith(("results/raw/", "results/trials/")) for p in parts):
            wrong.append(f"{x['id']}: measured in turns, and no folder of records is named")
        for folder in (x[kind].partition(" ")[2] for kind in TRIED if " results/" in x[kind]):
            if not glob.glob(os.path.join(root, folder)) and (not folder.startswith("results/raw/") or os.path.isdir(os.path.join(root, "results", "raw"))):
                wrong.append(f"{x['id']}: {folder!r} was tried and is not in this repository")
    return wrong


def upstream_versions(path):
    """The newest releases that ./bench release-watch --json wrote, by the runtime's name in the lists."""
    with open(path, encoding="utf-8") as fh:
        got = json.load(fh)
    return {{"mlx-swift-lm": "mlx-swift", "mlx-swift": None}.get(k, k): v for k, v in got.items() if isinstance(v, str)}


def run(root, upstream=None):
    """The table and what look() finds with the lists, the pins and the records of a checkout."""
    def read(*parts):
        with open(os.path.join(root, *parts), encoding="utf-8") as fh:
            return json.load(fh)
    lines = load(os.path.join(root, TABLE))
    pins, lock = read("android", "engine-pins.json"), read("environment.lock.json")
    linux = {rt: pins["android_pins"].get(rt) for rt in ("litert-lm", "llama.cpp")}      # scripts/linux_engines.py takes them from there
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
        summary = list(csv.DictReader(fh))
    found = look(lines, root, summary, read("ops", "dashboard-v1", "schedule.json"), pins, lock, read("windows", "engine-pins.json"), linux,
                 upstream_versions(upstream) if upstream else None)
    found["red"] += sources(lines, root)
    return lines, found


def report(root, whole):
    """Sentences for the morning report (scripts/night_report.py): one line, and on the day of the week that it asks for (`whole`) the
    list. A table that is not whole is a sentence too: the report goes on."""
    try:
        _, found = run(root)
    except (Broken, OSError, KeyError, ValueError) as e:
        return [f"not known, the table could not be read: {type(e).__name__}: {e}"]
    slow = sum(len(rows) for _, rows in found["slow"])
    out = [f"{len(found['rows'])} numbers, {slow} not in that form or on an older release; {len(found['red'])} red, {len(found['yellow'])} to do: "
           f"`python3 scripts/check_fastest_forms.py` ({TABLE})"]
    return out + [f"RED: {text}" for text in found["red"]] + ([(where_words(x) + ": " if x else "") + text for x, text in found["yellow"]] if whole else [])


def where_words(x):
    return f"{', '.join(x['devices']) if x['devices'] else x['platform'] + ', all devices'}, {x['processor']}, {x['runtime']} [{x['id']}]"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--mac", metavar="DISPLAY", help="list the trials for a Mac even before its first record")
    ap.add_argument("--rows", action="store_true")
    ap.add_argument("--next", action="store_true")
    ap.add_argument("--leads", action="store_true")
    ap.add_argument("--upstream", metavar="FILE")
    args = ap.parse_args(argv)

    try:
        lines, found = run(args.root, args.upstream)
    except (Broken, OSError, KeyError, ValueError) as e:
        print(f"check_fastest_forms: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if args.mac:
        for text in mac_trials(lines, args.mac):
            if (None, text) not in found["yellow"]:
                found["yellow"].append((None, text))
    behind = [(x, rows) for x, rows in found["slow"] if rows]
    print(f"Fastest forms: {len([x for x in lines if x['status'] == 'fastest'])} places, {len(found['rows'])} numbers, "
          f"{sum(len(rows) for _, rows in behind)} of them not in the fastest public form or on an older release than it was found with.")
    print(f"\nRED, {len(found['red'])}:" if found["red"] else "\nNothing red.")
    for text in found["red"]:
        print(f"- {text}")
    print(f"\nTo do, {len(found['yellow'])}:")
    for x, text in found["yellow"]:
        print(f"- {where_words(x) + ': ' if x else ''}{text}")
    first = [x for x in lines if x["status"] == "fastest"]
    print("\nHow far the fastest forms were searched: " + ", ".join(f"{kind.removeprefix('tried_')} {sum(x[kind] not in ('-', *NOT_TOLD) for x in first)} of {sum(x[kind] != '-' for x in first)}" for kind in TRIED)
          + f"; all of them {sum(not {x[kind] for kind in TRIED} & set(NOT_TOLD) for x in first)} of {len(first)} places.")
    own = collections.Counter((word, form_answers.package_of(r, lines)["id"]) for r in found["rows"] if (word := form_answers.own_build(r, lines)))
    print("\nNumbers of our own build where the maker ships a package: " + ("; ".join(f"{n} beside {name} ({word})" for (word, name), n in sorted(own.items(), key=lambda t: -t[1])) or "none") + ".")
    told = leads(found)
    count = collections.Counter(k for *_, k, _ in told)
    print(f"\nLeads of more than 5 % between two runtimes, files of one size class: {len(told)}. In {count[1]} no faster form of the slower one is known; {count[2]} have no order, because a "
          f"faster form was measured here and could turn it; {count[3]} keep the order with a note.\nNo order, by the runtime that is ahead:")
    for ahead in ("litert-lm", None):
        mine = [t for t in told if (t[0]["place"][2] == "litert-lm") == bool(ahead)]
        held = collections.Counter(f"{b['shown']}, {b['place'][1]}, over {b['place'][2]}" for _, b, _, _, k, _ in mine if k == 2)
        print(f"- {ahead or 'another runtime'}, {sum(held.values())} of {len(mine)}: " + ("; ".join(f"{where} {n}" for where, n in sorted(held.items(), key=lambda t: (-t[1], t[0]))) or "none"))
    if args.leads:
        for a, b, metric, lead, k, got in told:
            if k != 1:
                print(f"    {'no order' if k == 2 else 'note'}: {b['shown']}, {b['place'][1]}, {b['model']}, {b['task']}, {metric}: {a['runtime']} {a['engine_version'][:20]} {float(a[metric]):g} is {lead:.2f} times as fast as "
                      f"{b['runtime']} {b['engine_version'][:20]} {float(b[metric]):g}." + (f" {'Measured with another model, here it may be up to' if got.foreign else 'Measured in another task, here it may be up to' if got.most else 'Measured here:'} {got.factor:g} times with {' and '.join(x['name'] for x in got.used)}." if got.used else "")
                      + "".join(f" Known: {note_words(n)}." for n in got.notes))
    print("\nNumbers that are not in the fastest form:")
    for x, rows in sorted(behind, key=lambda t: -len(t[1])):
        sized = sum(1 for r in rows if any(f is None or f > 1.05 for f in factors(x, r).values()))
        print(f"- {len(rows)}, {sized} of them with a measured or named gain: {where_words(x)}")
        if args.rows:
            for r in sorted(rows, key=lambda r: (r["shown"], r["model"], r["task"])):
                print(f"    {r['shown']}, {r['model']}, {r['task']}, {r['model_file'] or r['quantization']}: {r['engine_version']} of {r['day']}"
                      + (f" (kept: {r['reason']['found']})" if r["reason"] else ""))
    print("\nPublic files of one size beside each other; an order reads the faster one:")
    for (x, rows), (_, more) in zip(found["file"], found["beside"]):
        print(f"- {where_words(x)}: {x['form']}. {len(more)} numbers of another file have it beside them, {len(rows)} have not")
    if args.next:
        print("\nNot measured, by the numbers it touches:")
        for x, rows in sorted(found["open"], key=lambda t: -len(t[1])):
            if x["proof"] in ("not measured", "by its maker's words"):
                first = next((y for y in lines if y["status"] == "fastest" and place_of(y) == place_of(x) and (not x["devices"] or not y["devices"] or set(x["devices"]) & set(y["devices"]))), None)
                print(f"- {len(rows)}: {where_words(x)}: {x['form']}. {command(x, first)}")
    return 1 if found["red"] else 0


if __name__ == "__main__":
    sys.exit(main())
