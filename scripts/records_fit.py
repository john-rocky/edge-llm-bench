#!/usr/bin/env python3
"""Read the current public records and lists. Print one actionable line per discrepancy.

This is a read-only report. Findings do not change the result of the program tests. With --github the findings also stand on the page
of the run, and the first ones are its warnings: scripts/night_report.py reads those and puts them into the morning report.
"""
from collections import Counter, defaultdict
import contextlib
import csv
import datetime
import fnmatch
import io
import json
import math
import os
from pathlib import Path
import re
import sys

import bench_common
import check_fastest_forms as forms
import fastest_forms
import form_answers
import public_files
import render_leaderboard as board
import widths

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "results/summary/device-runs.csv"


def check_numbers(row, numbers, counts=()):
    for key in (*numbers, *counts):
        value = row.get(key)
        if not value or key in ("threads", "cpu_threads") and value == "default":
            continue
        try:
            if not math.isfinite(int(value) if key in counts else float(value)):
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError(f"invalid {key} {value!r}") from None


def table(path, numbers=(), counts=()):
    """Read a list strictly, keeping physical line numbers including comments."""
    rows = []
    with open(path, encoding="utf-8", newline="") as fh:
        data = csv.reader(fh, delimiter="\t", strict=True)
        try:
            lines = (r for r in data if r and not r[0].startswith("#"))
            header = next(lines, [])
            for fields in lines:
                if len(fields) != len(header):
                    raise ValueError("wrong number of columns")
                row = dict(zip(header, fields))
                check_numbers(row, numbers, counts)
                rows.append(row)
        except (csv.Error, ValueError) as error:
            raise ValueError(f"{Path(path).name} line {data.line_num}: {error}") from error
    return rows


def addresses():
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = public_files.main(["--check"])
    gaps = [line for line in output.getvalue().splitlines() if line.startswith("no line:")]
    for gap in gaps:
        yield f"{gap} — run python3 scripts/public_files.py --refresh and commit models/public-files.tsv"
    if code and not gaps:
        yield "Run python3 scripts/public_files.py --check and repair the public file list"


def steps():
    import first_steps
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = first_steps.main(["--check"])
    if output.getvalue().startswith("methodology/first-steps.tsv line "):
        yield output.getvalue().strip() + " — repair the first-step table"
        return
    # The recount checks the timed lines. These limits come from another clock.
    expected = {("iPhone 17 Pro", "GPU", "new engine", "")}
    expected.update((device, "GPU", state, "") for device in ("iPhone 18 Pro", "Mac Studio (M4 Max)")
                    for state in ("later", "new engine"))
    bounds = [line for line in first_steps.prompt_clock.first_steps() if first_steps.bound_only(line)]
    for key in sorted(expected - {first_steps.kind(line) for line in bounds}):
        name = first_steps.kind_text(dict(zip(first_steps.KIND, key)))
        yield f"Missing limit for {name} — restore the line in methodology/first-steps.tsv"
    changes = []
    for line in output.getvalue().splitlines():
        if line.startswith("  ") and "(expected " in line and changes:
            changes[-1] += " " + line.strip()
        elif (". Changed." in line or "runs with the first token in the prompt" in line
              or "missing, invalid or future date" in line or "the runs no longer give" in line
              or line.startswith(("Missing line:", "No results/raw folder"))):
            changes.append(line)
    for bound in bounds:
        if "results/raw/" not in bound["measured on"]:
            changes.append(f"Missing source for {first_steps.kind_text(bound)}")
    for line in changes or (["First-step recount failed"] if code else []):
        yield (f"{line} — inspect python3 scripts/first_steps.py --runs, update methodology/first-steps.tsv "
               "or explain the difference in scripts/first_steps.py")


def width_notes(far, rows):
    """Newest set beyond twice a hand-entered width, by the counting method of its line."""
    if not far:
        return
    days = {}
    for move in widths.sets(bench_common.in_cells(rows), widths.left_out()):
        key = tuple(move[k] for k in ("device_kind", "processor", "number", "task"))
        if key in far and move["how"] == widths.lines()[key]["how_counted"] and move["move"] > far[key]:
            days[key] = max(days.get(key, ""), move["day"])
    for k in far:
        yield days.get(k, "2000-01-01"), (f"methodology/widths.tsv: the {k[2]} of a text on {k[0]}, {k[1]}: "
                                         "more than one set in twenty lies past twice the width, and no note says why")


def distances(rows):
    import published_devices

    table(widths.WIDTHS_TSV, ("width_percent", "largest_percent"),
          ("sets", "sets_past_the_width", "one_in_twenty_lies_past_percent", "model_files", "days"))
    if published_devices.pattern().search(Path(widths.WIDTHS_TSV).read_text(encoding="utf-8")):
        yield "A local phone appears in methodology/widths.tsv — split out its widths with python3 scripts/widths.py"
    lines, far = widths.lines(), {}
    want = {(kind, place, number, task) for kind in widths.KIND.values()
            for place in ("CPU", "GPU", "NPU")[:3 if kind in ("Android", "Windows PC") else 2]
            for number in widths.NUMBER.values() for task in (widths.TEXT, widths.CHAT)}
    for key in sorted(want - lines.keys()):
        yield f"Missing width for {', '.join(key)} — add the line to methodology/widths.tsv"
    for key, line in lines.items():
        count, width = int(line["sets"]), float(line["width_percent"])
        wrong = (width < widths.ELSEWHERE or int(line["sets_past_the_width"]) > count
                 or bool(count) != bool(line["measured_on"]))
        if not count:
            wrong |= (line["how_counted"], width) != (widths.NOT_COUNTED, widths.beside(key, lines))
        else:
            counted = line["one_in_twenty_lies_past_percent"]
            wrong |= count < widths.FEWEST
            if key[3] == widths.CHAT:
                wrong |= line["width_percent"] != counted
            elif int(counted) > 2 * width and not line["note"]:
                far[key] = 2 * width
        if wrong:
            yield f"Inconsistent width or count for {', '.join(key)} — recount with python3 scripts/widths.py"
    for _, message in width_notes(far, rows):
        yield f"{message} — document the outlying sets in the note column"


def states(rows):
    lines = widths.state_lines()
    sets = {key: re.findall(r" in (\S+)", r["largest_launches"]) for key, r in lines.items()}
    names = {name for pair in sets.values() for name in pair}
    moves = {(x["device"], x["processor"], x["runtime"], x["number"], x["task"], *x["states"].split(", "),
              f"{1.5 * x['move']:.1f}", f"{x['move']:.1f}", x["launches"])
             for x in widths.state_moves([r for r in rows if Path(r["campaign"]).name in names])}
    if len(lines) <= 50:
        yield f"Only {len(lines)} two-state limits in methodology/widths.tsv — check for missing runs and recount with python3 scripts/widths.py"
    for key, r in lines.items():
        if (len(sets[key]) != 2 or widths.STATES.index(key[-2]) >= widths.STATES.index(key[-1])
                or (*key, r["width_percent"], r["largest_percent"], r["largest_launches"]) not in moves):
            yield f"State limit for {', '.join(key)} disagrees with {r['largest_launches']} — recount with python3 scripts/widths.py"


def stored_places(rows):
    return {(Path(r["campaign"]).name, board.place(r["platform"], r["runtime"])) for r in rows}


def annotations(rows):
    stored = {(Path(r["campaign"]).name, r["runtime"], r["model_id"], r["task"]) for r in rows}
    for note in table(board.ROW_NOTES_TSV):
        key = tuple(note[k] for k in ("campaign", "runtime", "model_id", "task"))
        if key not in stored:
            yield f"No stored row for {', '.join(key)} — correct devices/row-notes.tsv"
    places = stored_places(rows)
    disturbed = table(board.DISTURBED_RUNS_TSV)
    with open(board.DISTURBED_RUNS_TSV, encoding="utf-8") as fh:
        if fh.readline().rstrip("\n") != "campaign\tplace\twhy":
            yield "Restore campaign, place and why as the three columns of devices/disturbed-runs.tsv"
    if disturbed != sorted(disturbed, key=lambda x: tuple(x.values())):
        yield "Sort devices/disturbed-runs.tsv by campaign and place"
    for line in disturbed:
        key = line["campaign"], line["place"]
        if key not in places or not re.fullmatch(r"[a-z].+[^.;]", line["why"]):
            yield f"Check the campaign, processor and reason for {', '.join(key)} in devices/disturbed-runs.tsv"
    unknown = {Path(r["campaign"]).name for r in bench_common.in_cells(rows)
               if r["platform"] == "mac" and board.place("mac", r["runtime"]) == "CPU"
               and r["timestamp"] >= board.LOAD_SINCE and not r["beside_read"]}
    for name in sorted(unknown - {r["campaign"] for r in disturbed if r["place"] == "CPU"}):
        yield f"No load on record for {name} — name the CPU in devices/disturbed-runs.tsv"
    programs = {(s, board.place(r["platform"], r["runtime"])) for r in rows for s in re.findall("[0-9a-f]{64}", r["engine_artifact"])}
    for program, lines in board._our_builds(board.OUR_BUILDS_TSV).items():
        for place, _, order, why in lines:
            if (program, place) not in programs or order not in ("none", "stays") or not re.fullmatch(r"[a-z].+[^.;]", why):
                yield f"Check {program} on {place} and its order and reason in devices/our-builds.tsv"
    rules = board._repairs(board.REPAIRS_TSV)
    names = Counter(r["name"] for r in rules)
    for rule in rules:
        if names[rule["name"]] != 1 or not any(matches(rule, r) for r in rows):
            yield f"Duplicate repair or no matching run — check {rule['name']} in devices/repairs.tsv"


def matches(rule, row):
    # Like before_repair, but check each rule even when another takes precedence.
    stamp = row["harness_stamp"]
    fields = {"platforms": "platform", "engines": "runtime", "tasks": "task", "models": "model_id"}
    return ((not rule["before"] or row["timestamp"] < rule["before"])
            and (not rule["stamp_has"] or rule["stamp_has"] in stamp)
            and (not rule["stamp_lacks"] or rule["stamp_lacks"] not in stamp)
            and all(any(fnmatch.fnmatchcase(row[col].lower(), pat) for pat in rule[key]) for key, col in fields.items()))


def costs():
    for line in board._reserved_lines():
        if line["how"] == "measured" and (not line["records"] or line["times"] != [1, 1] and line["longer"] <= 1):
            yield f"Check records and length ratio for {line['engine']} in devices/reserved-context.json"
    seen = set()
    for x in table(board.BESIDE_COST_TSV, ("cores_from", "cores_to", "cost_pct"), ("threads", "launches")):
        key = tuple(x[k] for k in ("platform", "machine", "engine", "threads", "number", "task", "cores_from"))
        if (key in seen or x["number"] not in ("reply", "prompt") or x["task"] not in ("1K and longer", "short chat", "any")
                or x["engine"] != board._engine(x["engine"] + "-cpu")
                or not board.cores_beside(x["platform"], "CPU") <= float(x["cores_from"]) < float(x["cores_to"])
                or float(x["cost_pct"]) < 0 or x["threads"] != "default" and int(x["threads"]) <= 0):
            yield f"Check duplicate or invalid cost for {', '.join(key)} in devices/beside-cost.tsv"
        seen.add(key)


def planning():
    import dashboard_job as job
    import model_list
    import where_row

    schedule = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text())
    for key, device in schedule["devices"].items():
        paths = {e["cells"] for part in ("split", "parts", "extra_cells") for e in device.get(part) or []}
        for path in sorted(paths):
            for number, line in enumerate((ROOT / path).read_text().splitlines(), 1):
                if not line.startswith("android litert-lm ") or " native-benchmark-1024x256 " not in line:
                    continue
                opts = dict(o.split("=", 1) for o in line.split("#")[0].split()[4:])
                if opts.get("backend") in ("cpu", "gpu") and opts.get("regime") != "warm":
                    yield f"{key} in {path} line {number} — set regime=warm for the weekly protocol cell"

    for gap in model_list.coverage(model_list.load()):
        yield f"{gap} — align the lists with models/tracked-models.json and run python3 scripts/model_list.py check"
    rows = where_row.load(str(ROOT), where_row.Lists(str(ROOT)))
    names = Counter(r.name.lower() for r in rows)
    for name in sorted({r.name for r in rows if r.lists and names[r.name.lower()] > 1}):
        yield f"Ambiguous scheduled name {name} — distinguish the rows in the lists used by ./bench where"

    def phones(at, tag):
        return {k for k, dev in job.schedule_at(schedule, at)["devices"].items()
                if dev["platform"] == "android" and tag in job.tagged_lists(dev)}

    if "for_now" not in schedule:
        return
    end = job.for_now_until(schedule["for_now"])
    during = end - datetime.timedelta(minutes=1)
    guide = " ".join((ROOT / "docs/dashboard-recurring-job-v1.md").read_text().split())
    if ([phones(during, t) for t in ("a", "b1", "a1", "a2", "native-a-cpu")] != [{"s26"}, {"s26"}, set(), set(), {"s26"}]
            or phones(during, "ort") != {"s26", "pixel11pro"}
            or phones(end, "native-a-cpu") != {"s26", "pixel11pro", "pixel8a"}
            or "Both Pixels skip `a1` and `a2`" not in guide
            or "Only the S26 and Pixel 11 Pro run the separate ONNX Runtime GenAI list" not in guide):
        yield "Align the two phone weeks in docs/dashboard-recurring-job-v1.md and ops/dashboard-v1/schedule.json"


def files(rows):
    from ynnpack_onoff import LIST
    for name in sorted({Path(r["model_file"]).name for r in rows if r["runtime"].startswith("litert-lm-cpu")}):
        if "gpu" in name.lower() and not bench_common.file_is(name, board.FOR_THE_GPU + board.FOR_BOTH):
            yield f"CPU ran {name} — check the model page and classify in FOR_THE_GPU or FOR_BOTH"
    allowed = {"catalog-x13-gpu-vs-cpu-s26.cells", "catalog-x13-gpu-vs-cpu-pixel8a.cells"}
    found = set()
    for path in sorted((ROOT / "matrices").glob("*.cells")):
        if LIST.fullmatch(path.name):
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            words = line.split()
            if words[1:2] == ["litert-lm"] and "backend=cpu" in words:
                file = next((w[5:] for w in words if w.startswith("file=")), words[2].split("/")[-1] + ".litertlm")
                if any(name.endswith(Path(file).name) for name in board.FOR_THE_GPU):
                    found.add(path.name)
                    if path.name not in allowed:
                        yield f"{path.name} line {n} — choose a CPU file instead of {file}"
    for name in sorted(allowed - found):
        yield f"Check whether {name} should still compare GPU and CPU files in scripts/records_fit.py"
    if any(r["runtime"].split(" ")[0] == "mlx-lm" for r in rows):
        for name in ("README.md", "docs/compare.md", "docs/weekly-on-your-mac.md"):
            if "(mlx-lm) is in this repository yet" in " ".join((ROOT / name).read_text().split()):
                yield f"{name} — remove the sentence saying there are no mlx-lm measurements"
    sizes = defaultdict(set)
    for item in bench_common._load_json(bench_common.ARTIFACT_BYTES_JSON)["artifacts"]:
        model = item["model_id"]
        repo = item["source"][3:] if item.get("source", "").startswith("hf:") else "/".join(model.split("/")[:2])
        if bool(item.get("experts")) != board.mixture_of_experts("/".join([repo, *item["files"][:1]])):
            yield f"Check the experts flag for {model} in models/artifact-bytes.json against the model list"
        if item.get("sha256"):
            sizes[item["sha256"]].add((item["bytes"], item.get("streamed_bytes")))
    if len(sizes) < 10:
        yield "Check for missing hashes in models/artifact-bytes.json with python3 scripts/artifact_bytes.py --check"
    for sha, found in sizes.items():
        if len(found) > 1:
            yield f"Conflicting sizes for {sha} — check models/artifact-bytes.json with scripts/artifact_bytes.py --check"


def windows():
    import render_dashboard

    device = "Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop)"
    cells = render_dashboard.load_cells(ROOT / "matrices/dashboard-windows-v1.cells")
    for arm in sorted({c.get("base_arm", c["arm"]) for c in cells}):
        if not bench_common.bandwidth_ceiling(device, arm)[0]:
            yield f"Add memory bandwidth for {arm} on {device} to devices/memory-bandwidth.json"
    for cell in cells:
        arm = cell.get("base_arm", cell["arm"])
        file = cell["opts"]["file"]
        if not bench_common.artifact_entry(arm, cell["model_id"], "windows", file, str(datetime.date.today()), device=device):
            yield f"Check the file and register its size for Windows {arm} {file} in models/artifact-bytes.json"


def measured_models(measured):
    models = set()
    for model_id in measured:
        name = board.logical_model(model_id)
        models.add(fastest_forms.one_model(name.split(" (")[0]))
        if name == model_id:
            models.add(fastest_forms.one_model("/".join(model_id.split("/")[:2])))
    return models


def trials(rows):
    if rows is None:
        lines = forms.load(ROOT / forms.TABLE)
        found = {"red": forms.sources(lines, str(ROOT))}
    else:
        lines, found = forms.run(str(ROOT))
    for text in found["red"]:
        yield f"{text} — check the list or methodology/fastest-forms.tsv with python3 scripts/check_fastest_forms.py --rows"
    schedule = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text())
    devices = {d["display"] for d in schedule["devices"].values()}
    models = measured_models({r["model_id"] for r in rows or []})
    by_place = defaultdict(list)
    for r in rows or []:
        by_place[r["platform"], board.place(r["platform"], r["runtime"]), fastest_forms.engine(r["runtime"])].append(r)
    for x in lines:
        fix = f" — review {x['id']} in methodology/fastest-forms.tsv"
        if x["platform"] == "mac" and x["proof"].startswith("measured") and not x["devices"]:
            yield f"Name the Mac used for the measurement{fix}"
        for name in sorted(set(x["devices"] or ()) - devices):
            yield f"No scheduled device {name}{fix}"
        named = {fastest_forms.one_model(m) for group, _, _ in x["times"] for m in group or ()}
        if rows is not None:
            for name in sorted(named - models):
                yield f"No measurement for {name}{fix}"
        if x["times"] and x["proof"] in form_answers.MEASURED:
            if re.search(r"not published|no released file|nobody can (repeat|download)", x["form"] + " " + x["found"]):
                yield f"Measurement relies on an unpublished file{fix}"
            for group in re.findall(r"For ([^.]*(?:\.\d[^.]*)*) the trial ran files that are in no public repository", x["found"]):
                hidden = {fastest_forms.one_model(m) for m in re.split(r", | and ", group)}
                if len(hidden) < 2 or named & hidden:
                    yield f"Check unavailable files for {group}{fix}"
        if rows is None:
            continue
        mine = by_place[forms.place_of(x)]
        for release, runtime in re.findall(r"(\S+) has rows of its own|rows of its own as (\S+)", x["form"] + " " + x["found"]):
            if not (any(release in r["engine_version"] for r in mine) if release else any(k[2] == runtime for k in by_place)):
                yield f"No rows of {release or runtime}{fix}"
        for rev in re.findall(r"our rows ran the revision ([0-9a-f]{8})", x["found"]):
            if not any(r["engine_version"].startswith(rev) for r in mine):
                yield f"No revision {rev}{fix}"
        if "Both files in one run of our lists" in x["found"]:
            names = [name.split("/")[-1].lower() for name in x["form"].split("bits: ")[1].split(", beside ")]
            sets = [{r["campaign"] for r in mine if (r["model_file"] or r["model_id"]).lower().endswith(name)} for name in names]
            if not set.intersection(*sets):
                yield f"No run of both files {', '.join(names)}{fix}"
    for place, expected, _ in getattr(board, "OUR_BUILDS_LACK", {}).values():
        measured = {fastest_forms.one_model(m) for x in lines if x["package"] == "faster" and x["processor"] == place
                    for group, _, got in x["times"] if any(isinstance(v, float) for v in got.values()) for m in group or ()}
        if measured != set(map(fastest_forms.one_model, expected)):
            yield f"Check {place} in OUR_BUILDS_LACK against the faster packages in methodology/fastest-forms.tsv"


def one_answer(rows):
    """The newest sets of runs in the leaderboard, the dashboard, bench page and bench compare: a pair of numbers with two answers is a fault of a program."""
    if bench_common.left_out_records(ROOT):
        return
    import test_same_answer as same

    with same.newest_sets(rows) as (results, newest):
        shared, apart, _, _ = same.asked_everywhere(newest, results, datetime.date.today())
        orders, worded, denied = same.cards(results, same.listed(newest))
    if orders <= 50 or not worded:
        yield f"Only {orders} card orders, {worded} with words — check coverage in scripts/test_same_answer.py"
    for pair in apart:
        yield f"Two answers for one pair of numbers: {pair} — a program is wrong: mend it and add the pair to scripts/test_same_answer.py"
    for pair in denied:
        yield f"A card of bench page denies an order: {pair} — a program is wrong: mend it and add the pair to scripts/test_same_answer.py"
    for place in ("leaderboard", "bench compare", "dashboard", "bench page"):
        if shared[place] < 20:
            yield f"Only {shared[place]} pairs of the newest runs were compared in the {place} — find out in scripts/test_same_answer.py why it takes no part"


def mac_weeks(rows):
    """A record of another file can lead the page before the week's list follows it: then the list needs its words."""
    import mac_times
    import model_list as ml

    listed, notes = ml.load(), []
    macs = {(Path(r["campaign"]).name, r["device"]) for r in rows if r["platform"] == "mac"}
    for m in listed["models"]:
        for x in m.get("fastest", {}).values():
            for run in x["runs"]:
                if (run, x["device"]) not in macs:
                    yield f"{m['name']}: its saved fastest file names run {run} on {x['device']}, which has no record — run python3 scripts/model_list.py fastest"
    ml.fastest(listed, notices=notes)
    page = mac_times.standings
    lines, last, _ = mac_times.runs()
    page.mark_newest(lines, last)
    models = {page.model_name(f["repo"], f["file"]): m for m in ml.week_order(listed) for f in m["files"]}
    for (_, _, _, task), group in page.build_rows(lines, last).items():
        for row in group if task in (*ml.TASKS["mac"], ml.WEEK_SHORT) else ():
            m = models.get(row["model"])
            files = {r: f for (r, _), f in ml.week_files(listed, m, "mac")[1].items()} if m else {}
            if m and not files and not any(n.startswith(m["name"] + " — ") for n in notes):
                yield f"{m['name']}: no Mac file in the week and no reason — see notices of scripts/model_list.py"
            for line in (row["cells"][key] for key in row["eligible"]) if files else ():
                r = line["arm"]
                title = f"{m['name']} {ml.RUNTIME_NAMES.get(r, r)}"
                if r not in ml.model_files.RUNTIMES or line["variant"] or r in files and mac_times.matches(line, files[r]):
                    continue
                # the same bytes can stand in two repositories: the page names one, the list the other
                names = {page.file_title(line), *(ml.ref_of(f) for f in m["files"] if mac_times.matches(line, f))}
                if not any(n.startswith(title + ": ") and name in n for n in notes for name in names):
                    yield (f"{title}, {task}: {page.file_title(line)} leads the page, the week runs another file and gives no reason"
                           " — see notices of scripts/model_list.py")


def week():
    """The phones' lists of the week and their change for some days: what would leave a night empty, short or one-sided."""
    import week_fits

    schedule = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))
    for problem in week_fits.week_problems(schedule):
        yield f"{problem} — mend the list or ops/dashboard-v1/schedule.json, then python3 scripts/week_fits.py"


def on_github(findings):
    """Keep the whole list as it arrives. Reserve one of ten annotations for the final count."""
    counts = Counter()
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
        print("### Records and lists\n", file=fh)
        for finding in findings:
            text = " ".join(finding.split())
            print(f"    {text}", file=fh, flush=True)
            counts[re.sub(r":(?=:)", ": ", text)] += 1
        total = sum(counts.values())
        print(f"\n{total} findings", file=fh)
    left = total
    for text, count in list(counts.items())[:9]:
        safe = text.replace("%", "%25")
        print(f"::warning title=Records and lists::{count} × {safe}")
        left -= count
    print(f"::notice title=Records and lists::{total} findings, {left} more on the run page", flush=True)


def main(argv=()):
    if "--github" in argv and os.environ.get("GITHUB_STEP_SUMMARY"):
        on_github(found())
    else:
        for finding in found():
            print(finding, flush=True)


def found():
    """Report a broken input without losing the findings of independent readers."""
    rows = None
    data = None
    try:
        with SUMMARY.open(encoding="utf-8", newline="") as fh:
            data = csv.DictReader(fh, strict=True)
            required = {"campaign", "platform", "timestamp", "runtime", "model_id", "task"}
            if not required.issubset(data.fieldnames or ()):
                raise csv.Error("missing column names")
            numbers = [key for key in data.fieldnames if key.endswith(("_ms", "_mb", "_tps", "_tokens", "_pct", "_cores", "_bytes"))
                       or key in ("decode_tps_mean", "prefill_tps_mean", "decode_tps_wall", "energy_j_per_tok", "cpu_threads", "launch_index", "launch_pass")]
            rows = []
            for row in data:
                try:
                    if None in row or None in row.values() or any(not row[k].strip() for k in required):
                        raise ValueError("missing field or wrong number of columns")
                    check_numbers(row, numbers)
                except ValueError as error:
                    yield f"Damaged device-runs.csv line {data.line_num}: {error} — run python3 scripts/build_summary.py"
                else:
                    rows.append(row)
    except (Exception, SystemExit) as error:
        rows = None
        line = max(1, data.reader.line_num) if data else 1
        yield (f"device-runs.csv line {line}: {' '.join(str(error).split())} — run python3 scripts/build_summary.py. "
               "Skipped one_answer, distances, states, annotations, files, mac_weeks and trial comparisons that need those rows.")
    for reader, args in ((one_answer, (rows,)), (addresses, ()), (steps, ()), (distances, (rows,)), (states, (rows,)), (annotations, (rows,)),
                         (costs, ()), (files, (rows,)), (windows, ()), (planning, ()), (week, ()), (mac_weeks, (rows,)), (trials, (rows,))):
        name = getattr(reader, "__name__", type(reader).__name__)
        try:
            if args and rows is None and reader is not trials:
                continue
            for finding in reader(*args):
                yield " ".join(finding.split())
        except (Exception, SystemExit) as error:
            yield (f"{name} — repair the input and rerun scripts/records_fit.py ({' '.join(str(error).splitlines())})")


if __name__ == "__main__":
    main(sys.argv[1:])
