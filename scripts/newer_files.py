"""A newer file of a model that the Android phones run is measured beside the older one before it takes its place.

`beside` of a model holds {"old": the older file's whole entry, "new": the newer one's ref, "since": the day it was seen}, and "night": the day of
the newest comparison on an attached phone, once there is one.
The two are found when the list reads the Hub again (model_list.add): the same name with other content, or a new name in the
same repository with the same bits. From then on:

  the newer file has no usable answer yet     the week goes on with the older one alone
  it has                                      the cloud Android phones' week runs both, in turns, in the model's one job, and the
                                              attached phones' tables have a row of the older one after that of the newer one (their
                                              weekly table for one pair at a time)
  both have three counted runs from one job   the older one leaves (`replaced` names a file that is still on the Hub): from a job of
                                              the cloud phones and a night of an attached one, where both kinds run the pair; two weeks
                                              after the answers one kind is enough
  the same, and the newer one reads lower     both stay until a person takes the newer one (`newer --take REF`) or a later
                                              job says otherwise
  no room for both on a phone                 the newer one runs alone, and the older one leaves

Only the forced task (native-benchmark-1024x256) runs with both, or the first task of a file that has no forced row. docs/model-list.md, "A newer file of a model".
"""
from __future__ import annotations

import datetime
import json
import re
import statistics
from pathlib import Path

import build_summary
import changed
import lab_pairs

CLOUD, NIGHT = "the cloud phones", "an attached phone"
WAIT_DAYS = 14  # so long after its answers a newer file waits for the second kind of phone
COUNTED = 3  # runs of each side, the one that writes the engine's cache files left out
# words of a file name that say what a file is for, or how long its context is: a file that differs in one of them is
# another kind of file and takes nobody's place
KIND = re.compile(r"(?<![a-z])(?:gpu|cpu|composite|gptq|mtp|draft(?:er)?|opt|ekv\d+|ctx\d+)(?![a-z])", re.I)


def ref_of(f: dict) -> str:
    return f"{f['repo']}/{f['file']}".rstrip("/")


def kind(name: str) -> list[str]:
    return sorted({x.lower() for x in KIND.findall(name)})


def aside(old: dict, new_ref: str) -> dict:
    """The older file as a row beside the newer one names it. Two files of one name need two names on a phone and in the
    records: the older one's then ends in _at-<commit>, and `name` is what the Hub calls it."""
    if ref_of(old) != new_ref:
        return old
    stem, dot, end = old["file"].rpartition(".")
    return {**old, "file": f"{stem}_at-{old['revision'][:7]}{dot}{end}", "name": old["file"]}


def note(entry: dict, before: list[dict], listed: set[str], today: str, by_hand=()) -> list[str]:
    """Write into the model's `beside` which of the files the week ran before (`before`) have a newer one now. `listed`: the
    refs the list knew before this reading. `by_hand`: refs a person named for the week; only a person puts another name there.
    Returns what it did, as sentences."""
    said, beside, replaced = [], list(entry.get("beside", [])), dict(entry.get("replaced", {}))
    now = {ref_of(f): f for f in entry["files"]}
    for old in before:
        ref, same = ref_of(old), now.get(ref_of(old))
        # a new name counts only where the bits are known to be the same: a file of no set has none to compare
        names = sorted((r for r, f in now.items() if r not in listed and f["runtime"] == old["runtime"] and f["repo"] == old["repo"]
                        and ref not in by_hand and f["set"] and f["set"] == old["set"] and kind(f["file"]) == kind(old["file"])),
                       key=lambda r: [(int(x), "") if x.isdigit() else (-1, x) for x in re.split(r"(\d+)", r)])
        pair = next((p for p in beside if ref in (ref_of(p["old"]), p["new"])), None)
        if names:
            new = names.pop()
        elif pair is None and same and same["sha256"] != old["sha256"] and same["set"] == old["set"]:
            new = ref
        else:
            continue  # nothing newer, or the newer file of a pair changed again: the pair takes it as it is now
        if pair:  # a third file: it takes the place of the newer one, which was never measured to the end
            names += [pair["new"]] if pair["new"] != ref_of(pair["old"]) else []
            old, at = pair["old"], beside.index(pair)
            beside[at] = {**pair, "new": new}
        else:
            beside.append({"old": dict(old), "new": new, "since": today})
        replaced.update(dict.fromkeys(names, new))
        said.append(f"{entry['name']}: {new} ({now[new]['revision'][:12]}, {now[new]['bytes']:,} bytes) is newer than "
                    f"{ref_of(old)} ({old['revision'][:12]}, {old['bytes']:,} bytes)")
    keep(entry, beside, replaced)
    return said


def keep(entry: dict, beside: list[dict], replaced: dict[str, str]) -> None:
    """Store the two fields, without what no longer means anything: a pair or a name whose file is not listed any more."""
    now = {ref_of(f) for f in entry["files"]}
    for field, value in (("beside", [p for p in beside if p["new"] in now]),
                         ("replaced", {a: b for a, b in sorted(replaced.items()) if a in now and b in now})):
        if value:
            entry[field] = value
        else:
            entry.pop(field, None)


def behind(m: dict) -> set[str]:
    """Refs that stand behind the others of their set: files a newer one replaced, and a newer name still measured."""
    return {*m.get("replaced", {}), *(p["new"] for p in m.get("beside", []) if p["new"] != ref_of(p["old"]))}


def place(m: dict) -> dict[str, str]:
    """{ref of a file: the name it is sorted by}: a newer file stands where the first of those it replaced stood."""
    first = {}
    for old, new in m.get("replaced", {}).items():
        first[new] = min(first.get(new, "\uffff"), old)
    for _ in first:  # a file that replaced one that had replaced another
        first = {new: first.get(old, old) for new, old in first.items()}
    return {ref: old.split("/", 2)[2] for ref, old in first.items()}


def before(m: dict) -> dict:
    """The model as it was before the newer files that are still measured came, for tests that say how rows look without them."""
    files = m["files"]
    for p in m.get("beside", []):
        old = ref_of(p["old"])
        files = [p["old"] if ref_of(f) == old else f for f in files if ref_of(f) == old or ref_of(f) != p["new"]]
    return {**{k: v for k, v in m.items() if k != "beside"}, "files": files}


def in_turns(m: dict, usable) -> tuple[dict, dict[str, dict]]:
    """(the model with the files the week runs, {ref of a newer file: the older one that runs beside it}).
    usable(file) says whether its answers let it into a row."""
    files, older, replaced = list(m["files"]), {}, dict(m.get("replaced", {}))
    for p in m.get("beside", []):
        old, new = p["old"], next(f for f in files if ref_of(f) == p["new"])
        ready = new["set"] == old["set"] and usable(new)
        stays, goes = (new, old) if ready else (old, new)
        at = {ref_of(old), p["new"]}
        first = next(i for i, f in enumerate(files) if ref_of(f) in at)
        files = [stays if i == first else f for i, f in enumerate(files) if i == first or ref_of(f) not in at]
        if ref_of(old) != p["new"] and ready:
            replaced[ref_of(old)] = p["new"]
        if ready and usable(goes):
            older[p["new"]] = old
    return {**m, "files": files, "beside": [], "replaced": replaced}, older


def counts(path: Path, r: dict, task: str) -> bool:
    """A run of this task that says how fast its file is: it ended well, printed both speeds, no check speaks against it,
    and it is not one that wrote the engine's cache files, by its marks or by its log (build_summary.device_row)."""
    c, x = r.get("conditions") or {}, r.get("metrics") or {}
    return (r.get("task") == task and c.get("exitCode") == 0 and not x.get("firstEver")
            and bool(x.get("promptTokensPerSecond")) and bool(x.get("decodeTokensPerSecond"))
            and not any(v for k, v in c.items() if k.endswith("Flags"))
            and not (c.get("launchFirstEver") or lab_pairs.built_cache(r) or build_summary.wrote_cache(str(path), r)))


def measured(p: dict, new: dict, raw: Path, task: str) -> tuple[list[dict], list[str]]:
    """(the newest comparison of a pair on each phone, what the last job without one lacks). A comparison is one job in which
    each file has COUNTED runs that count, on every processor on which either has any; for an attached phone the job is a night's
    folder, and the tasks are those in which the older file ran: {folder, phone, place, speeds: [(processor,
    "prompt speed" or "decode", the older file, the newer one)]}, a file as scripts/changed.py takes a side: {median, low, high, n}."""
    shas, found, lacks = {p["old"]["sha256"]: 0, new["sha256"]: 1}, {}, []
    for folder in sorted(raw.glob("20*-android")):
        if folder.name[:10] < p["since"]:
            continue
        jobs: dict[tuple, dict[str, dict]] = {}
        for path in sorted(folder.glob("app-path-android/*.json")):
            text = path.read_text(errors="replace")
            if not any(sha in text for sha in shas):
                continue
            try:
                r = json.loads(text)
            except ValueError:
                continue
            side = shas.get((r.get("model") or {}).get("sha256"))
            ddp = (r.get("conditions") or {}).get("ddp") or {}
            if side is not None and (ddp.get("turns") and r.get("task") == task if ddp else r.get("task")):
                about = r.get("device") or {}
                job = jobs.setdefault((ddp.get("deviceId"), CLOUD, ddp.get("sessionId"), ddp.get("jobId"), ddp.get("executionId")) if ddp else
                                      (about.get("modelIdentifier"), NIGHT, about.get("serialSha256"), r["task"]), {})
                # a newer engine build may run beside the pinned one in the same job: its runs are counted for themselves
                runs = job.setdefault(r.get("runtime"), {}).setdefault(r.get("engineVersion"), ([], []))
                if counts(path, r, r["task"]):
                    runs[side].append(r["metrics"])
        for (phone, place_, *_), job in jobs.items():
            if place_ == NIGHT and not any(old for builds in job.values() for old, _ in builds.values()):
                continue    # a task the older file had no row for
            best = {arm: max(builds.values(), key=lambda runs: min(map(len, runs))) for arm, builds in job.items()}
            best = {arm: runs for arm, runs in best.items() if any(runs)}  # neither file runs there: nothing to wait for
            short = [f"{changed.processor('android', arm)}: {len(runs[1])} of the newer file, {len(runs[0])} of the older one"
                     for arm, runs in sorted(best.items()) if min(map(len, runs)) < COUNTED]
            if short or not best:
                lacks = [f"{folder.name}, counted runs on the {x}" for x in short]
                continue
            found[phone] = {"folder": folder.name, "phone": phone, "place": place_, "speeds": [
                (changed.processor("android", arm), name, *(spread([x[key] for x in runs[side]]) for side in (0, 1)))
                for arm, runs in sorted(best.items())
                for name, key in (("prompt speed", "promptTokensPerSecond"), ("decode", "decodeTokensPerSecond"))]}
    return list(found.values()), lacks


def waited(new: dict, p: dict, today: str) -> bool:
    """The newer file has had its answers for so long that a comparison on one kind of phone is enough."""
    day = max([a["date"] for a in new["answers"].values() if a.get("date")] or [p["since"]])
    return (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(max(day, p["since"]))).days >= WAIT_DAYS


def spread(values: list[float]) -> dict:
    return {"median": statistics.median(values), "low": min(values), "high": max(values), "n": len(values)}


def lower(comparison: dict) -> bool:
    """The newer file reads lower in any speed: by more than scripts/changed.py asks of one night, and every run of it is below
    every run of the older one. The larger limits that file has for some phones are not used here: they say when a change is
    certain, and here a doubt keeps the older file for another week."""
    return any(changed.percent(old, new) < -changed.ONE_NIGHT and changed.apart(old, new) == -1 for _, _, old, new in comparison["speeds"])


def numbers(comparison: dict) -> str:
    return f"{comparison['folder']}: " + "; ".join(
        f"{where} {name} {new['median']:.1f} tokens/s with the newer file, {old['median']:.1f} with the older one ({changed.percent(old, new):+.1f} %)"
        for where, name, old, new in comparison["speeds"])


def errors(m: dict, known: dict) -> list[str]:
    """What is wrong with `beside` and `replaced`."""
    out, refs = [], {ref_of(f) for f in m["files"]}
    for p in m.get("beside", []):
        old = p.get("old") or {}
        if set(p) - {"night"} != {"old", "new", "since"} or not re.fullmatch(r"\d{4}-\d\d-\d\d", str(p["since"])) \
                or not {"runtime", "repo", "file", "revision", "sha256", "bytes", "shards", "set", "answers"} <= set(old):
            out.append("beside needs old (a file's whole entry), new (a ref) and since (a day)")
        elif p["new"] not in refs:
            out.append(f"beside names {p['new']}, not a file of this model")
        elif not re.fullmatch(r"[0-9a-f]{40}", old["revision"]) or old["sha256"] not in known:
            out.append(f"beside: {ref_of(old)} needs a 40-digit revision and bits that were read")
    olds = [ref_of(p["old"]) for p in m.get("beside", []) if p.get("old")]
    out += [f"beside names {x} twice" for x in sorted({x for x in olds if olds.count(x) > 1})]
    out += [f"replaced names {x}, not a file of this model" for x in sorted({*m.get("replaced", {}), *m.get("replaced", {}).values()} - refs)]
    return out
