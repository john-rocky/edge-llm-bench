"""The Mac GPU columns of the results page, read from the stored summary."""
import collections
import csv
import datetime
import functools
import json
import os
from pathlib import Path
import re
import sys

import bench_common
import measured_files
import model_list as ml
import public_files
import render_leaderboard as table

sys.path.insert(0, str(Path(__file__).resolve().parent / "history_page"))
import asked
import records
import standings


CHOOSES = "Mac16,9"     # the Mac whose numbers choose the week's files, on every Mac that runs the week: the one this bench is built on (devices/mac-m4-max.md)


@functools.lru_cache(1)
def _runs(summary, stamp):
    folder = records.Folder(Path(summary).parent)
    with open(Path(summary) / "device-runs.csv", encoding="utf-8", newline="") as stream:
        records.add_summary_rows(folder, bench_common.in_cells(r for r in csv.DictReader(stream) if r["platform"] == "mac"
                                                               and table.place("mac", r["runtime"]) == "GPU" and not table.drafter_of(r["runtime"])))
    lines = standings.build_lines(folder)
    standings.mark_standing(lines)
    last = standings.last_run(folder, lines)[0]
    failed = collections.defaultdict(set)
    for line in lines:
        a = line["current"]["a"]
        if a["text_fail_n"]:
            failed[line["device"]].add((line["arm"], table.file_of(a)))
    return lines, last, failed


def runs():
    path = Path(table.SUMMARY) / "device-runs.csv"
    return _runs(table.SUMMARY, path.stat().st_mtime_ns) if path.exists() else ([], set(), {})


def shown(line):
    return line.get("stands") or line


def name(line):
    row = shown(line)
    return row["repo"] if row["arm"] == "mlx-swift" else row["repo"] + "/" + row["file"]


def matches(line, f):
    row = shown(line)
    p = row["current"]
    if measured_files.model_sha256(p["sha256"]) == measured_files.model_sha256(f["sha256"]):
        return True
    if row["arm"] == "mlx-swift":
        identity = asked.identity(row)
        if identity == ml.mlx_content(f["repo"], f["sha256"], f["revision"]):
            return True
        # The public table can name a single weight, the whole folder or the folder fetched without merges.txt.
        # All three pin the same MLX export at this commit, even before a new folder has been saved.
        if row["repo"].lower() == f["repo"].lower():
            a = p["a"]
            pin = public_files.find(a["model_id"], a["model_file"], a["model_sha256"], a["date"])
            if (pin and pin["grade"] == "1" and pin["revision"] == f["revision"]
                    and pin["repository"].lower() == f["repo"].lower()
                    and (pin["file"] == "-" or pin["file"].endswith(".safetensors"))):
                return True
    if p["sha256"] or replaced(line) or table._file_name(p["a"]) != (f["repo"].lower(), Path(f["file"]).name.lower()):
        return False
    # The name alone fits every content that the file has had. The public table knows which one stood there on the day of the run.
    a = p["a"]
    at = f["file"] and public_files.find(a["model_id"], a["model_file"], "", a["date"])
    return at["sha256"] in ("-", f["sha256"]) if at else "earlier" not in f


def replaced(line):
    return table._replaced(shown(line)["current"]["a"])


def outdated(f, listed, columns):
    """Did this content stand under the name before the listed one? The days of the public table say it, else the newest runs of the two."""
    since = {x["revision"]: x["since"] for x in public_files.load(public_files.TABLE)[1].get(f["repo"].lower(), ()) if x["since"] != "-"}
    days = since.get(f["revision"]), since.get(listed["revision"])
    if all(days) and days[0] != days[1]:
        return days[0] < days[1]
    ran = [max((shown(line)["current"]["time"] for arm, task, _, group in columns if arm == x["runtime"]
                and (line := number(task, group, lambda one: matches(one, x)))), default="") for x in (f, listed)]
    return ran[0] < ran[1]


def _size(point, repo, file, revision, sha):
    """Use only exact bytes of this content. Older runs have a name and date but no size."""
    sizes = {int(row["model_bytes"]) for row in point["rows"] if row.get("model_bytes")}
    exact = measured_files.content_at(repo, file, revision)
    if exact and exact["sha256"] != sha:
        raise ValueError(f"pin says sha256 {sha}, record at {revision} says {exact['sha256']}")
    for item in (exact, measured_files.recorded(repo, file)):
        if item and item["sha256"] == sha and item.get("bytes"):
            sizes.add(item["bytes"])
    a = point["a"]
    entry = bench_common.artifact_entry(point["arm"], a["model_id"], "mac", a["model_file"], a["date"], sha256=sha)
    if entry and entry.get("bytes"):
        sizes.add(entry["bytes"])
    if size := bench_common.size_by_sha256(sha):
        sizes.add(size)
    if len(sizes) > 1:
        raise ValueError(f"conflicting byte counts for {sha}: {sorted(sizes)}")
    return next(iter(sizes), 0)


def _folder(repo, revision, weight):
    """An MLX weight alone does not identify a folder. Include the config and tokenizer in its key."""
    files = measured_files.names_at(repo, revision)
    weights = ml.model_bits.mlx_shards(files)
    if weight not in {files[k]["sha256"] for k in weights}:
        raise ValueError("no matching MLX weights at this revision")
    names = weights + [k for k in ml.model_bits.MLX_SIDE_FILES if k in files]
    sha = ml.model_bits.content_key({k: files[k]["sha256"] for k in names})
    return sha, sum(files[k]["bytes"] for k in weights) if all(files[k]["bytes"] for k in weights) else 0


def pin(line):
    """Reconstruct a tracked file from the page's public pin and the records of its content, offline."""
    row = shown(line)
    runtime, point = row["arm"], row["current"]
    a = point["a"]
    public = public_files.find(a["model_id"], a["model_file"], a["model_sha256"], a["date"])
    if not public:
        raise ValueError("no public repository and revision for this content")
    repo, file, revision, sha = (public[k] for k in ("repository", "file", "revision", "sha256"))
    if public["grade"] == "test" or public_files.test_file(repo):
        raise ValueError("test repository")
    if (public["grade"] != "1" or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo)
            or repo.split("/")[0].lower() in public_files.OURS + public_files.NO_HUB_NAME + ("own", "local")):
        raise ValueError("no public repository")
    if runtime != "mlx-swift" and (not file or file == "-" or re.search(r"[\s,#]", file)):
        raise ValueError("missing public file name")
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("missing public revision")
    if not measured_files.is_sha256(sha):
        raise ValueError("missing public sha256")
    shards = 1
    if runtime == "mlx-swift":
        if file != "-":
            sha, size = _folder(repo, revision, sha)
        else:
            size = _size(point, repo, None, revision, sha)
        file = ""
    elif re.search(r"-of-\d{5}\.gguf$", file):
        parts = measured_files.names_at(repo, revision)
        names = ml.model_bits.shard_names(file, parts)
        if not names or names[0] != file or not all(measured_files.is_sha256(parts[n]["sha256"]) for n in names):
            raise ValueError("missing first shard or shard sha256")
        whole = ml.model_bits.content_key({Path(n).name: parts[n]["sha256"] for n in names})
        if sha != whole:
            raise ValueError("missing public sha256 for the complete GGUF")
        shards = len(names)
        size = sum(parts[n]["bytes"] for n in names) if all(parts[n].get("bytes") for n in names) else 0
    else:
        size = _size(point, repo, file, revision, sha)
    return runtime, repo, file, revision, sha, shards, size


def public_front(d, m, line, known):
    runtime, repo, file, revision, sha, shards, size = pin(line)
    bits = known.get(sha, {})
    if bits.get("bytes") and size and size != bits["bytes"]:
        raise ValueError(f"record says {size} bytes, Hub says {bits['bytes']}")
    size = size or bits.get("bytes", 0)
    missing = [key for key, value in (("size", size > 0), ("bits", bits and bits.get("groups")),
                                      ("MLX model type", runtime != "mlx-swift" or bits and bits.get("model_type"))) if not value]
    if missing:
        raise ValueError("missing " + " and ".join(missing))
    if size > d["week"]["max_file_bytes"]["mac"]:
        raise ValueError("over the weekly size limit")
    if (bits.get("format") != ml.model_files.FORMATS[runtime] or ml.model_files.TARGETED.search(file)
            or file and not file.endswith("." + bits["format"])):
        raise ValueError("not a file for this runtime")
    if not ml.mac_export(m, runtime, repo, file) or not any(
            ml.model_files.same_shape(bits, known[f["sha256"]]) for f in m["files"] if f["sha256"] in known):
        raise ValueError("not a confirmed export of the same base model")
    licences = [x["licence"] for x in d["models"] if x["base"].lower() == repo.lower()]
    licences += d.get("licence_readings", {}).get(repo.lower(), [])[-1:]
    if any(x.get("tag") and x["tag"] != m["licence"].get("tag") for x in licences):
        raise ValueError("repository licence differs from the base model's")
    f = dict(runtime=runtime, repo=repo, file=file, revision=revision, sha256=sha, shards=shards,
             bytes=size, set=ml.model_files.set_of(bits), mac_front=True)
    if runtime == "mlx-swift":
        f["model_type"] = bits["model_type"]
    f["answers"] = ml.stored_answers(f)
    return f


def columns(m, data=None):
    """(runtime, task, the fastest line that may lead, every line) of each ordinary Mac GPU column with this model. The week's own file has no
    say here: a faster one has to be found before the week can take it."""
    lines, last, failed = data or runs()
    names = {standings.model_name(f["repo"], f["file"]) for f in m["files"]}
    groups = collections.defaultdict(list)
    for line in lines:
        if (line["model"] in names and line["arm"] in ml.model_files.RUNTIMES and not line["variant"]
                and line["task"] in (*ml.TASKS["mac"], ml.WEEK_SHORT)):
            groups[line["arm"], line["device"], line["task"]].append(line)
    for (arm, device, task), group in groups.items():
        group.sort(key=lambda l: l["current"]["time"], reverse=True)
        front, _ = table.front_file("mac", task, group, failed[device], asked.identity, last)
        if front:
            yield arm, task, front, group


def runs_without_number(m, f, since):
    """How many weekly runs of the Mac had this new content in their list after the day `since`. The caller knows that it has no number. A run can take
    several nights. One that ended before this model's turn does not count, nor does a night whose numbers are not in the summary yet."""
    lines, last, _ = runs()
    ref, found, there, weekly = ml.catalog_id(f, ml.compiled_ids()), collections.defaultdict(set), set(), collections.defaultdict(list)
    for line in lines:
        there.add(line["device"])
        for p in line["every"]:
            if table.weekly_mac(p["a"]):
                weekly[line["device"], os.path.basename(p["a"]["campaign"])].append(dict(line, stands=None, current=p))
    known = {campaign for _, campaign in weekly}
    for path in sorted((Path(table.SUMMARY).parent / "raw").glob("*-cloud-*-this-mac*-mac/SESSION.json")):
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
            mac, day = session["mac"]["model"], datetime.datetime.fromisoformat(session["started"]).astimezone(datetime.timezone.utc).date().isoformat()
            jobs = [job for job in session["jobs"] if job["base"] == m["base"] and job["state"] in ("complete", "skipped", "failed")]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for key in [key for key in weekly if key[1] == path.parent.name]:
            del weekly[key]         # the folder says more than its rows in the summary
        states = {line["state"] for job in jobs for line in job["launches"] if line["row"].split()[1:3] == [f["runtime"], ref]}
        if day > since and states and "look" not in session and (path.parent.name in known or "measured" not in states):
            found[mac].add(session["run"])
    names = {standings.model_name(x["repo"], x["file"]) for x in m["files"]}
    for (mac, campaign), group in weekly.items():       # a checkout without the folder
        day = min(one["current"]["time"] for one in group)[:10]
        here = [one for one in group if one["model"] in names]
        if day > since and here and (any(matches(one, f) for one in here) or not any(one["arm"] == f["runtime"] for one in here)):
            found[mac].add(datetime.date.fromisoformat(day).isocalendar()[:2])
    return len(found[CHOOSES]) if CHOOSES in there else max(map(len, found.values()), default=0)


def held(columns, files, current):
    """The numbers of the page that beat the week's file (or the page's front, where that one has none) and wait for a count of right
    answers or for a run with a newer release: (runtime, line, seconds, the other's seconds, Mac, task, the page's reason)."""
    _, last, failed = runs()
    for arm, task, front, group in columns:
        if task == ml.WEEK_SHORT:
            continue
        lines = table.newest_files(group, asked.identity, last)
        ours = next((line for line in lines if arm in current and matches(line, files[current[arm]])), front)
        for line in lines:
            if line is not ours:
                for row, new, old, why in table.front_file("mac", task, [line, ours], failed[front["device"]], asked.identity, last)[1]:
                    yield arm, row, new, old, front["device"], task, why


def number(task, group, same, data=None):
    """The line with the one number of a content on a Mac and task: its newest one, if that may stand on the page, else None. group: the lines
    of that Mac and task, same(line): is it that content? A line shows the newest content of its name; the number of an earlier one is still in it."""
    _, last, failed = data or runs()

    def stands(line):
        return table.front_file("mac", task, [line], failed[line["device"]], asked.identity, last)[0]

    if line := next((line for line in table.newest_files(group, asked.identity, last) if same(line)), None):
        return stands(line)
    kept = [dict(line, stands=None, current=p) for line in group
            for p in [p for p in line["every"] if p["engine"] not in line.get("beside", ())] or line["every"]]
    kept = [line for line in kept if same(line)]
    return stands(max(kept, key=lambda line: line["current"]["time"])) if kept else None


def numbers(columns, files, data=None):
    """{file: {task: the line with its number}}, those of one runtime all from one Mac: CHOOSES, and where that one has no number of this
    runtime and model, the Mac with the most of its files, of several the one with the newest number. A new content that has no number there
    yet has the one of the content before it (model_list.mac_content)."""
    macs, columns = collections.defaultdict(lambda: collections.defaultdict(dict)), list(columns)

    def read(f):
        found = {}
        for arm, task, front, group in columns:
            if arm == f["runtime"] and task != ml.WEEK_SHORT and (line := number(task, group, lambda one: matches(one, f), data)):
                found.setdefault(front["device"], {})[task] = line
        return found

    for ref, f in files.items():
        found = read(f)
        if "earlier" in f and ref == ml.ref_of(f):
            found = {**read(f["earlier"]), **found}
        for mac, tasks in found.items():
            macs[f["runtime"]][mac][ref] = tasks

    def order(item):
        mac, found = item
        return mac == CHOOSES, len(found), max(shown(line)["current"]["time"] for tasks in found.values() for line in tasks.values()), mac

    return {ref: tasks for found in macs.values() for ref, tasks in max(found.items(), key=order)[1].items()}


def seconds(numbers, task, refs):
    """{file: its time on this task} of those that have a number there."""
    points = {k: shown(numbers[k][task])["current"] for k in refs if task in numbers.get(k, {})}
    return table.front_seconds(points) if points else {}


def common(numbers, *refs):
    """The first of the week's tasks on which all of these files have a number, else None."""
    return next((task for task in ml.TASKS["mac"] if all(task in numbers.get(k, {}) for k in refs)), None)


def week_after(holder, numbers, may):
    """The file that a week runs after `holder`: the same one, until the time of another is five percent shorter, then the shortest. The page's
    front row on a Mac with a week of its own asks this too (methodology/fairness-rules.md, 3). may: the files that a week can run.
    The first task on which today's file has a number decides. A file without a number there can take the place on the other task, where no file at all
    is five percent shorter than it. Each file has one time on a task, so no ring of files goes round. `left` ends the search in any case."""
    left = set()
    while True:
        first, step = common(numbers, holder), None
        for task in ml.TASKS["mac"]:
            found = seconds(numbers, task, {holder, *may})
            new = [k for k in found if k not in left and (task == first or first not in numbers[k])]
            best = min(new, key=lambda k: (found[k], k), default=holder)
            if holder in found and table.takes_over(found[best], found[holder]) and not table.takes_over(min(found.values()), found[best]):
                step = best
                break
        if not step:
            return holder
        left.add(holder)
        holder = step


def shortest(numbers, refs):
    """The shortest of these files on the first of the week's tasks that any of them has, for a runtime whose file has no number."""
    found = next(filter(None, (seconds(numbers, task, refs) for task in ml.TASKS["mac"])), {})
    return min(found, key=lambda k: (found[k], k), default=None)


def step(numbers, ref, before):
    """A file held against another one, as the list saves it. Without a common task the other one has no time."""
    task = common(numbers, ref, before) or common(numbers, ref)
    found = seconds(numbers, task, (ref, before))
    points = [shown(numbers[k][task])["current"] for k in (ref, before) if k in found]
    return dict(task=task, seconds=found[ref], previous_seconds=found.get(before), device=points[0]["device"],
                runs=list(dict.fromkeys(p["sitting"] for p in points)))


def week_fronts(lines, last, failed):
    """{(Mac, task, model, runtime): (the line in front or None, what waits behind it, its content where the next week takes it, the contents of the
    newest week, its own file first, the contents whose number keeps its place with a note where none may lead: those with checked answers and what the
    week ran)} for the page, on each Mac that has a week of its own. The week's file is in front until week_after names another one with a number here."""
    lines = [line for line in lines if line["platform"] == "mac" and line["arm"] in ml.model_files.RUNTIMES and not line["variant"]
             and line["task"] in (*ml.TASKS["mac"], ml.WEEK_SHORT)]
    groups, weeks, fronts = collections.defaultdict(dict), collections.defaultdict(tuple), {}
    for line in lines:
        key = line["device"], line["model"], line["arm"]
        groups[key].setdefault(line["task"], []).append(line)
        weeks[key] = max([weeks[key], *((p["time"], p["sitting"]) for p in line["every"] if table.weekly_mac(p["a"]))])
    if not any(weeks.values()):
        return {}
    data, d, read = (lines, last, failed), ml.load(), {}
    # A retired model keeps the rows of its last week, and its answers still say what may lead there.
    models = {standings.model_name(f["repo"], f["file"]): m for found in (d["models"], ml.week_order(d, "mac")) for m in found for f in m["files"]}
    for (mac, model, arm), newest in weeks.items():
        if not newest:
            continue
        mine, m = groups[mac, model, arm], models.get(model)
        if model not in read:
            files = ml.mac_contents(m) if m else {}
            read[model] = (files, set(ml.mac_candidates(d, m)) if m else set(), numbers(columns(m, data), files, data) if m else {},
                           {ml.ref_of(f) for f in ml.week_files(d, m, "mac")[1].values()} if m else set())
        files, every, times, listed = read[model]
        may = {k for k in every if files[k]["runtime"] == arm}
        asks = [x for f in files.values() if f["runtime"] == arm for x in (f, f.get("earlier")) if x and not ml.mac_waits(x)]
        checked = [x for x in asks if ml.passed(x) and x["sha256"] not in ml.broken_records()]
        unusable = [x for x in asks if x not in checked]
        ran, broken = {}, set()
        for one in (dict(line, stands=None, current=p) for group in mine.values() for line in group for p in line["every"] if p["sitting"] == newest[1]):
            ran.setdefault(asked.identity(one), next((k for k, f in files.items() if f["runtime"] == arm and k == ml.ref_of(f) and (
                k.lower() == name(one).lower() or matches(one, f) or "earlier" in f and matches(one, f["earlier"]))), None))
            if any(matches(one, x) for x in unusable) or measured_files.model_sha256(one["current"]["sha256"]) in ml.broken_records():
                broken.add(asked.identity(one))
        # A week may time a second file of a runtime for its first number. The listed one is the week's file, else the shortest.
        own = {content: lambda one, content=content: asked.identity(one) == content for content in ran}
        here = {content: {task: line for task, group in mine.items() if (line := number(task, group, same, data))
                          and not any(matches(line, x) for x in unusable)} for content, same in own.items()}
        first = next((content for content in ran if ran[content] in listed), None) or shortest(here, ran) or next(iter(ran))
        holder, order = ran[first], [first, *(content for content in ran if content != first)]
        taken = week_after(holder, times, may)
        for task, group in mine.items():
            line = None
            if taken != holder:
                contents = [files[taken], *([files[taken]["earlier"]] if "earlier" in files[taken] else [])]
                line = next(filter(None, (number(task, group, lambda one, f=f: matches(one, f), data) for f in contents)), None)
            # An old number must not hide that a new release is slower: the next week runs that file, and until then one with the newest release stays.
            week, late = [here[content][task] for content in order if task in here[content]], []
            kept = max(week, key=lambda one: (not table.only_tried(one), table.release_key(shown(one)["current"]["engine"]) or ()), default=None)
            for other in {asked.identity(shown(one)): one for one in (line, *week) if one}.values() if kept else ():
                if table.waits_for_release(other, kept):
                    both = table.front_seconds({0: shown(other)["current"], 1: shown(kept)["current"]})
                    if both[0] < both[1]:
                        late.append((shown(other), both[0], both[1], table.why_it_waits(other, kept, asked.identity)))
                    if line and asked.identity(shown(other)) == asked.identity(shown(line)):
                        line = None
            after = line and asked.identity(shown(line))
            line = line or kept
            if not line:        # the week's file has no number that may stand here: the best one with checked answers
                has = [x for f in checked if (x := number(task, group, lambda one, f=f: matches(one, f), data))]
                line, waits = table.front_file("mac", task, has, failed[mac], asked.identity, last)
                late = [wait for wait in waits if wait[3].startswith(table.RAN)]
            waits = late + _behind(line, task, group, [f for f in files.values() if f["runtime"] == arm], last, failed[mac]) if line else []
            # What the week ran keeps its number, also when the Hub has another content of the file by now or the list has it no more.
            stays = ran.keys() - broken | {asked.identity(shown(x)) for x in group if any(matches(x, f) for f in checked)}
            fronts[mac, task, model, arm] = line, waits, after, order, stays
    return fronts


def _unchecked(line, f):
    """Is it known that nobody has asked this file the questions? f: its entry in the list, None without one."""
    if f:
        return ml.mac_waits(f)
    ref, sha = name(line).lower(), measured_files.model_sha256(shown(line)["current"]["sha256"])
    return not any(runtime == line["arm"] and ((r or "").lower() == ref or sha and s == sha) for r, s, runtime in ml.records())


def _behind(front, task, group, files, last, failed):
    """[(a line, its seconds, the front's, what it waits for)]: the files that are faster than the front row of a Mac's week and may not lead yet."""
    out = []
    for line in table.newest_files(group, asked.identity, last):
        if asked.identity(shown(line)) == asked.identity(shown(front)):
            continue
        out += [wait for wait in table.front_file("mac", task, [line, front], failed, asked.identity, last)[1] if not wait[3].startswith(table.RAN)]
        if table.front_file("mac", task, [line], failed, asked.identity, last)[0]:
            both = table.front_seconds({0: shown(line)["current"], 1: shown(front)["current"]})
            f = next((f for f in files if matches(line, f)), None)
            ran = any(table.weekly_mac(p["a"]) and asked.identity(dict(line, stands=None, current=p)) == asked.identity(shown(line)) for p in line["every"])
            why = ("a file whose answers are not checked yet" if _unchecked(line, f) else
                   "a file whose answers cannot be used" if f and (not ml.passed(f) or f["sha256"] in ml.broken_records()) else
                   "a newer content of this file that no week has run yet" if f and not ran and name(line).lower() == name(front).lower() else "")
            if both[0] < both[1] and why:
                out.append((shown(line), both[0], both[1], why))
    return out


def words(pair):
    old = pair["previous_seconds"]
    return (f"{pair['seconds']:.3f} s vs {f'{old:.3f} s' if old else 'no time'}, {pair['device']}, {pair['task']}, "
            f"{', '.join(pair['runs'])}")


def bits(f, known):
    if entry := known.get(f["sha256"]):
        return table._step_bits(entry)
