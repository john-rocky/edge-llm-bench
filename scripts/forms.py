"""Read trials of public forms. Each comparison belongs to one folder of records."""
import argparse
import collections
import csv
import datetime
import itertools
import json
import re
from pathlib import Path
import sys
from functools import cache
from typing import NamedTuple

import build_summary as summary
import fastest_forms as forms
import form_answers
import render_leaderboard as board
from bench_common import atomic_write, logical_model
from cloud_week.quiet_mac import RULES

ROOT = Path(forms.ROOT)
TABLE = ROOT / forms.TABLE
LISTS = [ROOT / "matrices" / f"new-mac-forms{suffix}.cells" for suffix in ("", "-large")]
REST_LIST = ROOT / "matrices/new-mac-forms-rest.cells"
NATIVE = "native-benchmark-1024x256"
TEXT = "long-context-1024-gen256"


def read_table(path):
    with path.open(encoding="utf-8") as stream:
        return list(csv.DictReader((line for line in stream if not line.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE))


def trial_records(folder):
    """The two early trials have a launch index and one log per launch. Python kept just passes 2 to 4."""
    with (folder / "launches.tsv").open() as stream:
        launches = list(csv.DictReader(stream, delimiter="\t"))
    if launches and "ubatch" in launches[0]:
        # Unlike the app records, llama-bench leaves the device identifier in the trial notes.
        ident = re.search(r"Mac\d+,\d+", (folder / "README.md").read_text())
        if not ident:
            raise ValueError(f"No device identifier in {folder}/README.md")
    for launch in launches:
        if launch.get("counted") == "no":
            continue
        path = folder / launch["records"]
        if not path.is_file():
            continue
        start = folder.name[:10] + "T" + launch["started_jst"] + "+09:00"
        start = datetime.datetime.fromisoformat(start).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if "ubatch" in launch:
            # llama-bench also timed the reply at depth zero and the prompt at depth 1K.
            tests = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            prompt = next(t for t in tests if t["n_prompt"] and not t["n_depth"])
            reply = next(t for t in tests if t["n_gen"] and t["n_depth"] == prompt["n_prompt"])
            for i, (p, d) in enumerate(zip(prompt["samples_ts"], reply["samples_ts"])):
                yield str(path), dict(device=dict(modelIdentifier=ident[0], systemName="macOS"), runtime="llama.cpp",
                                      task=NATIVE, timestamp=start, engineVersion="b" + str(prompt["build_number"]),
                                      model=dict(id=launch["model"], primaryFile=Path(prompt["model_filename"]).name, quantization="Q4_K_M"),
                                      metrics=dict(promptTokensPerSecond=p, decodeTokensPerSecond=d, coldRun=i == 0,
                                                   promptTokenCount=prompt["n_prompt"], generatedTokenCount=reply["n_gen"]),
                                      conditions=dict(engineCommand="-ub " + str(prompt["n_ubatch"]))), str(i)
        else:
            for i, (key, record) in enumerate(summary.keyed_jsonl(str(path)).items(), 2):
                record["timestamp"] = start
                if record["runtime"] == "mlx-lm":
                    record["counted"] = i
                yield str(path), record, key


def records(folder):
    index = folder / "launches.tsv"
    asked = {text for x in templates().values() for group in forms.read_shows(x["shows"])
             for column, _, text in group if column == "engine_command"}
    source = trial_records(folder) if index.is_file() else summary.iter_device_records([str(folder)], with_source_key=True)
    screens, rows = {}, []
    for path, record, key in source:
        row = summary.device_row(path, record, screens, raw_dirs=[str(folder.parent)])
        if not row:
            continue
        if index.is_file():
            row.update(campaign=folder.name, source=path + ".jsonl")  # the log itself has several JSON objects
            if record.get("counted"):
                row.update(counted_pass=4, launch_pass=record["counted"])
        if summary.text_check_of(record).startswith("FAIL"):
            row["text_check"] = summary.text_check_of(record)
        conditions = record.get("conditions") or {}
        command = conditions.get("engineCommand") or (record.get("provenance") or {}).get("command", "")
        row["engine_command"] = " ".join(sorted(t for t in asked if t in str(command).lower()))
        rows.extend(summary.launch_pass_rows(summary.with_record(row, key), path, record))
    summary.mark_first_ever_launches(rows)
    return list(map(summary.as_csv_row, summary.with_first_tokens(rows)))


def numbers(rows, skipped):
    fields = ("model_id", "task", "engine_version", "engine_artifact", "harness_stamp", "engine_command", "quantization")
    groups = collections.defaultdict(list)
    extra = rest_models()
    failed, failed_text = set(), set()
    for r in rows:
        if forms.OTHER_WORK.match(r["task"]):
            continue
        identity = r["device"], r["runtime"], board._file_name(r), r["campaign"], r["engine_version"], r["task"]
        if board.text_fail_flags(r) or (r["text_check"].startswith("MARKED:") and r["text_check"] != "MARKED:" + board.run_flags.BEGINNING):
            failed.add(identity)
            if r["task"] == TEXT and r["model_id"] in extra:
                failed_text.add((*identity[:-1], r["engine_artifact"]))
        groups[(identity, *(r[k] for k in fields))].append(r)
    for (identity, mid, task, *_), group in groups.items():
        a = board.arm_row(group)
        plat, arm = group[0]["platform"], identity[1]
        row, _ = board.form_row(plat, task, arm, a)
        row["model"] = extra.get(mid, row["model"])
        row["engine_command"] = group[0]["engine_command"]
        bits = board.size_class(a) or form_answers.width(row)
        why = board._disturbed(plat, arm, a)
        # A bad reply also rules out the native run beside it in the same campaign.
        bad_reply = identity in failed or (*identity[:-1], group[0]["engine_artifact"]) in failed_text
        if bad_reply or a["text_fail_n"] or (board.headline_reply(plat, task, a, "told") and not a.get("every_reply")):
            why = "failed the text check"
        elif any(float(r["beside_gpu_pct"] or 0) > RULES["drop_gpu_percent"] for r in group):
            why = "another program used the GPU"
        elif a["reply_fell_n"] or a["run_ended_n"] or any(r["session_rejected"] for r in group):
            why = "a launch failed or was rejected"
        elif not bits:
            why = "unknown bits"
        elif len(a["launches"]) < 2:
            why = "only one counted launch" if a["launches"] else "no counted launches"
        if why:
            description = row["engine_command"] or row["engine_version"][:12]
            skipped.add(f"{arm} {mid} {row['model_file']} {task} {description} – {why}")
            continue
        row.update(bits=int(bits), number=a, campaign=a["campaign"])
        yield row


def quality(path):
    """Compare counts only for matching evaluations. Several reports of one test count once."""
    results = collections.defaultdict(dict)
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for r in sorted(csv.DictReader(stream), key=lambda r: r.get("timestamp", "")):
                if r.get("model_id") and r.get("n") and r.get("correct"):
                    test = tuple(r.get(k, "") for k in ("bundle", "questions", "n", "max_tokens", "thinking"))
                    if test[0] or test[1]:
                        results[r["runtime"], r["model_id"]][test] = int(r["correct"])
    return results


def answer_lead(scores, left, right):
    a, b = [scores.get((r["runtime"], r["model_id"]), {}) for r in (left, right)]
    return sum(a[k] - b[k] for k in a.keys() & b.keys())


def applies(x, row):
    """Some rules match a whole family of files. Their model names say which line a match belongs to."""
    if x["id"] == "mac-gpu-llama.cpp-q4_0":
        return "lfm3" not in row["model"].lower()
    times = forms.read_times(x["times"])
    return not times or x["status"] == "fastest" or any(not models or forms.one_model(row["model"]) in map(forms.one_model, models) for models, _, _ in times)


def templates():
    table = {}
    for x in read_table(TABLE):
        if x["status"] == "kept" or "@" in x["id"]:
            continue
        if x["id"] == "mac-gpu-llama.cpp-ub2048" and x["shows"] == "-":
            x["shows"] = "engine_command~-ub 2048"
        table[x["id"]] = x
    for line in TABLE.read_text().splitlines():
        if line.startswith("# definition\t"):
            x = json.loads(line.split("\t", 1)[1])
            table.setdefault(x["id"], x)
    return table


def match(lines, a, b):
    """Which line distinguishes these two forms? The other side is the form our lists run."""
    for x in lines:
        if x["shows"] == "-" or (x["id"] != "mac-gpu-mlx-python" and not applies(x, a)):
            continue
        tests = forms.read_shows(x["shows"])
        left, right = [forms.fits(tests, r) for r in (a, b)]
        if left != right:
            return x, a if left else b, b if left else a
    return None


class Trial(NamedTuple):
    device: str
    model: str
    bits: int
    task: str
    source: str
    base: str
    form: str
    version: str
    first: float
    second: float
    gains: dict
    verdict: str
    files: list
    ended: str = ""
    usual: int = 1
    partial: bool = False

    def winner(self):
        if self.verdict == "same":
            return self.usual
        return int(self.verdict in ("slower", "fewer right"))


def compare(base, x, candidate, default, source, scores, skipped):
    plat = base["platform"]
    task = candidate["task"]
    a, b = candidate["number"], default["number"]
    if len(a["launches"]) != len(b["launches"]) or not board._in_turns(a, b) or set(a["launches"]) & set(b["launches"]):
        skipped.add(f"{x['id']} {candidate['model']} – launches did not take turns")
        return
    seconds, missing = board._task_seconds(plat, task, {0: a, 1: b})
    if missing or not seconds or not all(r["gen_tokens"] for r in (a, b)):
        skipped.add(f"{x['id']} {candidate['model']} – incomplete times")
        return
    first, second = seconds[0], seconds[1]
    files = [board._file_name(r) for r in (a, b)]
    lead = answer_lead(scores, candidate, default) if files[0] != files[1] else 0
    verdict = ("faster" if forms.faster(forms.saved_seconds_pct(second, first)) else "slower" if forms.faster(forms.saved_seconds_pct(first, second)) else
               "more right" if lead > 0 else "fewer right" if lead < 0 else "same")

    def speed(r):
        return r["warm" if board._reads_warm(plat, task, r) else "cold_median"]
    gains = {m: v / w for m, v, w in (("prefill_tps", a["prefill"], b["prefill"]), ("ttft_ms", b["ttft"], a["ttft"]),
                                        ("decode_tps", speed(a), speed(b))) if v and w}
    version = default["engine_version"]
    if form_answers.ran(version, base["release"]):
        version = base["release"]
    ids = [candidate["model_id"], default["model_id"]]
    usual = next((ids.index(mid) for mid in listed() if mid in ids), 1) if files[0] != files[1] else 1
    return Trial(candidate["shown"], candidate["model"], candidate["bits"], task, source, base["id"], x["id"],
                 version, first, second, gains, verdict, files, max(a["launches"] + b["launches"]), usual)


@cache
def rest_models():
    """Files of the same extra model page take one name in the comparison."""
    models = {}
    for line in REST_LIST.read_text().splitlines():
        if line.startswith("mac "):
            mid = line.split()[2]
            repo = "/".join(mid.split("/")[:2])
            models[mid] = logical_model(repo).split(" (")[0]
    return models


@cache
def listed():
    return [line.split()[2] for path in LISTS for line in path.read_text().splitlines() if line.startswith("mac ")] + list(rest_models())


def unlisted(base, a, b):
    """For new files without a line yet, take the runtime's release and name the exact file in the list."""
    ids = listed()
    if a["model_id"] == b["model_id"] or not all(r["model_id"] in ids for r in (a, b)):
        return
    other, first = sorted((a, b), key=lambda r: ids.index(r["model_id"]), reverse=True)
    return file_line(base, other["model_id"]), other, first


def file_line(base, mid):
    return dict(base, id=base["id"] + "/" + mid, form=mid, name=mid.split("/")[-1][:70], shows="model_id~" + mid,
                joins="adds, another file", status="open", trial="Run the two files in turns.")


def pairs(rows, table, source, scores, skipped):
    pin = json.loads((ROOT / "environment.lock.json").read_text())["arms"]["mlx-lm"]["mac"]["engine_version"]
    groups = collections.defaultdict(list)
    for r in numbers(rows, skipped):
        plat, proc, runtime = r["place"]
        groups[plat, proc, r["number"]["device"], r["campaign"], r["model"], r["bits"], r["task"]].append(r)
    for (plat, proc, device, campaign, model, bits, task), group in groups.items():
        paired = set()
        for a, b in itertools.combinations(group, 2):
            ra, rb = a["place"][2], b["place"][2]
            if ra != rb and {ra, rb} != {"mlx-swift", "mlx-lm"}:
                continue
            files = board._file_name(a), board._file_name(b)
            if ra != rb and (files[0] != files[1] or "mlx-step-1024" in a["harness_stamp"] + b["harness_stamp"]):
                continue
            place = plat, proc, ra if ra == rb else "mlx-swift"
            lines = [x for x in table.values() if forms.place_of(x) == place]
            base = next((x for x in lines if x["status"] == "fastest"), None)
            if not base:
                continue
            found = match([x for x in lines if x is not base], a, b)
            if ra == rb == "mlx-lm":
                if a["engine_version"] == b["engine_version"]:
                    continue
                found = next(((base, r, s) for r, s in ((a, b), (b, a)) if r["engine_version"] == base["release"]), None)
            elif ra != rb:
                if not found or found[0]["id"] != "mac-gpu-mlx-python":
                    continue
                if found[1]["engine_version"] != pin:
                    continue
            elif files[0] == files[1]:
                found = found or match([base], a, b)
                if not found and ra == "mlx-swift":
                    found = match([dict(base, shows="harness_stamp~mlx-default-step")], a, b)
            elif not found:
                found = unlisted(base, a, b)
            if not found:
                skipped.add(f"{ra} {model} – no rule distinguishes the forms")
                continue
            if len(group) > 2 and ra == rb and files[0] != files[1]:
                # With three files, compare each against the one our list runs first.
                ids = [r["model_id"] for r in group if r["runtime"] == a["runtime"]]
                first = next((mid for mid in listed() if mid in ids), None)
                if first and first not in (a["model_id"], b["model_id"]):
                    continue
            result = compare(base, *found, source, scores, skipped)
            if result:
                paired.update((id(a), id(b)))
                yield result
        for r in group:
            if id(r) not in paired:
                skipped.add(f"{r['runtime']} {r['model_id']} {bits} bits – no matching second form for {task}")


def read(folders):
    table, skipped, trials = templates(), set(), {}
    scores = quality(ROOT / "results/summary/quality.csv")
    roots = set()
    for folder in folders:
        folder = folder.resolve()
        if (folder / "launches.tsv").exists() or not folder.is_dir():
            roots.add(folder)
            continue
        # An enclosing folder may contain several independent sets of runs.
        children = {p.parent for p in folder.rglob("*.jsonl")}
        children.update(p.parent for p in folder.rglob("launches.tsv"))
        roots.update(children or [folder])
    for folder in sorted(roots):
        if not folder.is_dir():
            skipped.add(f"{folder} – no such folder")
            continue
        source = str(folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder)
        omissions = folder / "forms-skipped.json"
        partial = set()
        if omissions.is_file():
            for item in json.loads(omissions.read_text(encoding="utf-8")):
                partial.add(item["row"].split()[3])
                skipped.add(f"{item['row']} – missing package. {item['reason']}")
        for t in pairs(records(folder), table, source, scores, skipped):
            if t.task in partial:
                t = t._replace(partial=True)
            key = t.device, t.model, t.bits, t.task, t.form
            if key not in trials or trials[key].ended <= t.ended:
                trials[key] = t
    if not trials and not skipped:
        skipped.add("No records were found")
    return list(trials.values()), skipped


def lines(trials):
    table = templates()
    groups = collections.defaultdict(list)
    for t in trials:
        groups[t.device, t.form].append(t)
        if t.form != t.base:
            groups[t.device, t.base].append(t)
    for (device, name), group in groups.items():
        base, _, mid = name.partition("/")
        x = file_line(table[base], mid) if mid else table[name].copy()
        mine = [t for t in group if t.form == name]
        wins = [t for t in mine if t.verdict in ("faster", "more right")]
        faster = [t for t in wins if t.verdict == "faster"]
        status = x["status"]
        if status == "file" and not wins and any(t.verdict == "slower" for t in mine):
            # The other public file won here. Point the line and the factors at that file.
            faster = [t._replace(gains={k: 1 / v for k, v in t.gains.items()}, first=t.second, second=t.first)
                      for t in mine if t.verdict == "slower"]
            a, b = faster[0].files
            x.update(form=f"{faster[0].bits} bits: {b[0]}, beside {a[0]}", name=b[0].split("/")[-1],
                     shows="model_id~" + b[0])
        elif status != "fastest":
            status = "not taken" if not wins else "file" if status == "file" and faster else "open"
        elif all(t.form == name for t in group):
            if not wins and (x["since"] == "not yet" or any(t.verdict == "slower" for t in mine)):
                status = "not taken"
            elif wins and any(t.verdict == "slower" for t in mine):
                status = "open"
                if x["shows"] == "-":
                    x.update(shows="engine_version~" + x["release"])
        times = "; ".join(filter(None, (forms.gains(t.model, t.task, t.gains) for t in faster))) or "-"
        versions = ", ".join(sorted({t.version for t in faster}))
        facts = [f"{t.model} ({t.bits} bits, {t.task}) took {t.first:.3f} against {t.second:.3f} s ({t.verdict})" for t in mine]
        if status == "file" and not wins:
            facts = [f"{t.model} ({t.bits} bits, {t.task}) took {t.first:.3f} against {t.second:.3f} s" for t in faster]
        if not facts:
            facts = [f"{t.model} ({t.bits} bits, {t.task}) took {t.second:.3f} s against {t.first:.3f} s with {t.form}" for t in group]
        found = " and ".join(facts) + "."
        if any(t.partial for t in group):
            found += " A form was left out because its package was missing."
        x.update(devices=device, status=status, times=times, against=f"{device}: {versions}" if times != "-" else "-",
                 proof="measured in turns", source="; ".join(sorted({t.source for t in group})),
                 found=found, checked_on=datetime.date.today().isoformat(), most="-", package="-")
        if status == "not taken":
            x.update(name="-", joins="-")
        elif x["name"] == "-":
            # The public line may describe a flag that lost on the previous Mac.
            x.update(name=x["form"][:70], joins="adds")
        if status != "fastest":
            x.update(since="-")
        if status == "open" and x["trial"] == "-":
            x.update(trial="Run both forms in turns.")
        for key in ("tried_release", "tried_threads", "tried_flags", "tried_file"):
            x[key] = "not tried" if status == "fastest" and (key != "tried_threads" or x["processor"] == "CPU") else "-"
        yield x


def save(trials, publish=False, replace=False):
    """Merge complete trials. A partial run never erases the previous result."""
    import check_fastest_forms

    path = TABLE if publish else Path(forms.local_table())
    if publish:
        shown = set(board._shown_devices().values()) | set(board.DEVICE_DISPLAY.values())
        unknown = {t.device for t in trials} - shown
        if unknown:
            raise ValueError("Only devices that the tables of this repository show can be published. Unknown device " + ", ".join(sorted(unknown)))
    if not trials:
        return path
    columns = list(read_table(path if path.exists() else TABLE)[0])
    old = path.read_text().splitlines() if path.exists() else ["\t".join(columns)]
    rows = read_table(path) if path.exists() else []
    stored = forms.load(path) if rows else []
    by_id = {x["id"]: x for x in stored}
    devices = {t.device for t in trials}
    earlier = [Trial(**t) for x in stored for t in x.get("trials", []) if t["device"] in devices]
    merged = {(t.device, t.model, t.bits, t.task, t.form): t for t in sorted(earlier + trials, key=lambda t: t.ended)}
    changed = {(t.device, key) for t in trials for key in (t.form, t.base)}
    remove, add = set(), []

    def text(x):
        return "\t".join(x[k] for k in columns)

    for x in lines(merged.values()):
        device, name = x["devices"], x["id"]
        if (device, name) not in changed:
            continue
        x["id"] += "@" + device
        conflicts = [r for r in rows if r["id"] != x["id"] and by_id[r["id"]]["devices"]
                     and forms.on_device(by_id[r["id"]], device) and forms.place_of(r) == forms.place_of(x)
                     and (r["id"] == name or r["form"] == x["form"] or r["status"] == x["status"] == "fastest")]
        if conflicts and publish:
            for r in conflicts:
                print("Written by hand\t" + text(r))
            print("Measured now\t" + text(x))
            if not replace:
                print("Kept the hand-written line. Use --replace to change it.")
                continue
            for r in conflicts:
                remove.add(r["id"])
                rest = [d for d in by_id[r["id"]]["devices"] if d != device]
                if rest:
                    add.append(text(dict(r, devices=", ".join(rest))))
                else:
                    # Keep the definition available even if a form now loses its name and joins.
                    add.append("# definition\t" + json.dumps(r))
        remove.add(x["id"])
        for t in merged.values():
            if t.device == device and t.form == name:
                add.append(forms.TRIAL + x["id"] + "\t" + json.dumps(t._asdict(), separators=(",", ":")))
        add.append(text(x))
    kept = [line for line in old if line.removeprefix(forms.TRIAL).partition("\t")[0] not in remove]
    if kept == old and not add:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, encoding="utf-8") as stream:
        stream.write("\n".join(kept + add) + "\n")
        stream.flush()
        check_fastest_forms.load(stream.name)
    return path


def this_mac():
    import bench_setup
    ident = bench_setup.output(["sysctl", "-n", "hw.model"]) or ""
    return board._shown_devices().get(ident, board.device_name(ident))


def mac_hint():
    device = this_mac()
    if any(x["devices"] and forms.on_device(x, device) for x in forms.table(local=True)):
        return ""
    return "No trial of the fastest files and settings on this Mac yet. ./bench forms --plan shows the time and space it takes."


def choices(trials):
    """One choice for each task of a runtime, model and size."""
    table = templates()
    picks = {}
    for t in trials:
        line = table[t.base]
        key = t.device, line["processor"], line["runtime"], t.model, t.bits, t.task
        if t.verdict in ("faster", "more right"):
            name = table.get(t.form, {}).get("name", t.form.split("/")[-1])
            if t.files[0] != t.files[1]:
                name = t.files[0][1] or t.files[0][0]
            if name == "-":
                name = table[t.form]["form"]
            if t.form == "mac-gpu-mlx" and not board.mlx_variable(t.model.replace(" ", "-")):
                name = "MLX Swift with a 512-token prompt step"
            score = t.first / t.second if t.verdict == "faster" else 1
        else:
            repo, filename = t.files[t.winner()]
            name = (filename or repo) if t.files[0] != t.files[1] else "current settings"
            if t.form == "mac-gpu-mlx-lm":
                name = "MLX " + t.version
            elif t.form == "mac-gpu-mlx-python":
                name = "MLX Swift"
            elif t.form == "mac-gpu-llama.cpp-ub2048":
                name = "-ub 512"
            elif t.form == "mac-gpu-mlx" and not board.mlx_variable(t.model.replace(" ", "-")):
                name = "MLX Swift with a 1,024-token prompt step" if t.verdict == "slower" else "MLX Swift with a 512-token prompt step"
            score = 2
        if key not in picks or score < picks[key][0]:
            picks[key] = score, name, t
    return picks


def show(trials, short=False):
    grouped = collections.defaultdict(list)
    for key, (_, name, t) in sorted(choices(trials).items()):
        device, place, runtime, model, bits, task = key
        who = device, place, runtime, "" if short else model
        task = {"long-context-1024-gen256": "text", NATIVE: "native"}.get(task, task)
        tied = f" (within {forms.LEAST:g}%)" if t.verdict == "same" else ""
        if short and t.verdict == "same":
            name, tied = "listed form", ""
        partial = " (incomplete comparison)" if t.partial else ""
        grouped[who].append(f"{model + ' ' if short else ''}{bits} bits {task} – {name}{tied}{partial}")
    for (device, place, runtime, model), names in list(grouped.items())[:8 if short else None]:
        title = {"mlx-swift": "MLX Swift", "mlx-lm": "MLX Python"}.get(runtime, board.runtime_name(runtime))
        if short and len(names) > 1:
            names.sort(key=lambda n: n.endswith("listed form"))
            names = [names[0], f"{len(names)-1} more in --show"]
        print(f"{device} {place} {title} {model}".strip() + " | " + ", ".join(names))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="./bench forms", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read", nargs="+", type=Path, metavar="FOLDER", help="use existing records without measuring")
    mode.add_argument("--plan", action="store_true", help="list the files, disk space and time without downloading")
    mode.add_argument("--show", action="store_true", help="show this computer's choices")
    parser.add_argument("--models", default="", metavar="NAME[,NAME]", help="only these models or groups, for example q06,e2b")
    parser.add_argument("--publish", action="store_true", help="write the public table for a device that the tables of this repository show")
    parser.add_argument("--replace", action="store_true", help="replace a hand-written line with --publish")
    args = parser.parse_args(argv)
    if args.replace and not args.publish:
        parser.error("--replace needs --publish")
    if args.show:
        device = this_mac()
        trials = [Trial(**t) for x in forms.table(local=True) for t in x.get("trials", []) if not device or t["device"] == device]
        if trials:
            show(trials)
        else:
            print("No trials here yet. Run ./bench forms --plan.")
        return 0
    folders = args.read
    named = any(map(forms.one_model, args.models.split(",")))
    paths = [*LISTS, REST_LIST] if named else LISTS
    if not folders:
        import forms_mac
        folders = forms_mac.run(paths, args, this_mac())
        if args.plan:
            if not named:
                names = dict.fromkeys(forms_mac.short_name(label) for _, label, _ in forms_mac.groups([REST_LIST], ""))
                print("More models you can choose by name with --models are " + ", ".join(names) + ".")
            return 0
    trials, skipped = read(folders)
    if args.read and named:
        import forms_mac
        models = {model for model, _, _ in forms_mac.groups(paths, args.models)}
        trials = [t for t in trials if t.model in models]
    path = save(trials, args.publish, args.replace)
    for why in sorted(skipped):
        print(why.replace("litert-lm ", "LiteRT-LM ", 1), file=sys.stderr)
    if skipped:
        reasons = collections.Counter(why.split(" – ")[-1].split(" for ")[0] for why in skipped)
        print("Left out " + ", ".join(f"{n} ({why})" for why, n in reasons.most_common(3)) + ".")
    if trials:
        print(f"Fastest forms in {path}. Use ./bench forms --show for each model.")
        show(trials, short=True)
    else:
        print("No two forms could be compared.")
    return int(not trials)


if __name__ == "__main__":
    import signal

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Stopped. Run ./bench forms with the same options to continue.")
    except (OSError, ValueError) as exc:
        sys.exit(f"forms: {exc}")
