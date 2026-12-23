#!/usr/bin/env python3
"""./bench track: follow a model every week, from its name to its rows.

    ./bench track LFM3-1.7B                  # a model's name, ORG/NAME, or a link to it; several may be given
    ./bench track LFM3-1.7B --place 3        # its place in the weekly run; the models from there on move back by one
    ./bench track                            # every model of models/wanted.txt that the list does not follow yet
    ./bench track LFM3-1.7B --dry-run        # where it would stand; writes nothing, downloads no model file
    ./bench track LFM3-1.7B --fetch          # on the computer the phones hang on: the files its weekly rows need there

For each model: find its repo and the files of every runtime on the Hub, read their bits and the licence
(scripts/model_list.py add), ask one file per runtime the four questions of scripts/answer_check.py, put the model into
the weekly round, and write every list made from models/tracked-models.json. The last lines say where the model stands
now and what still waits for a person.

The questions need Linux on x86-64, because the engines are the published programs scripts/linux_engines.py pins (and
mlx-lm in an environment of its own). The files are fetched one at a time and deleted after their answers. On another
computer, or with --no-answers, the model is listed and waits for them: its rows appear when the same command has run on
such a machine. Text: docs/model-list.md, "Adding a model".
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check  # noqa: E402
import hold_eta  # noqa: E402
import linux_engines  # noqa: E402
import measured_files  # noqa: E402
import model_bits  # noqa: E402
import model_files  # noqa: E402
import model_list  # noqa: E402
import prefetch_models  # noqa: E402

ROOT = model_list.ROOT
WANTED = ROOT / "models" / "wanted.txt"
WORK = Path.home() / ".cache" / "edge-llm-bench" / "answers"
SPARE_BYTES = 10_000_000_000   # what a download leaves free on the disk
MLX = ("mlx-lm==0.32.2", "mlx[cpu]")   # what the stored records of MLX files on Linux were made with
TRIES = 2                      # files of one runtime that are asked for one set before a person looks
MEASURED = 5                   # how many models of the list a cloud week measures unless its settings say otherwise
CONVERTERS = {x.lower() for x in (*model_files.LITERT_ORGS, *model_files.GGUF_ORGS, "mlx-community")}


class Stop(Exception):
    """A model that cannot be taken in now, with the reason as one sentence."""


# ---------------------------------------------------------------- which model is meant
def hub_model(repo: str) -> dict:
    try:
        return model_bits.hub_json(f"models/{urllib.parse.quote(repo)}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 404):
            raise Stop(f"the Hub has no public model {repo}") from None
        raise


def bases_of(info: dict) -> list[str]:
    """The models a card names as the ones it was made from."""
    return sorted({t.split(":")[-1] for t in info.get("tags", []) if re.fullmatch(r"base_model:([a-z]+:)?[^:]+/[^:]+", t)})


def plain(name: str) -> str:
    """ORG/NAME or NAME of what a person typed, a link included."""
    text = re.sub(r"^(https?://)?(www\.)?huggingface\.co/", "", name.strip()).strip("/")
    return "/".join(text.split("/")[:2])


def listed(d: dict, name: str) -> dict | None:
    """The one model of the list that goes by this name."""
    text = plain(name)
    found = [m for m in d["models"] if text.lower() in (m["base"].lower(), m["id"].lower())
             or "/" not in text and model_files.norm(text) in {model_files.norm(x) for x in (m["name"], m["base"].split("/")[1])}]
    return found[0] if len(found) == 1 else None


def find(name: str, d: dict) -> str:
    """The Hub repo of the model a person means. A name that fits several is not guessed: the message lists them."""
    if m := listed(d, name):
        return m["base"]
    text = plain(name)
    if "/" in text:
        info = hub_model(text)
        made_from = bases_of(info)
        if text.split("/")[0].lower() in CONVERTERS and made_from:   # a converted file's repo: the model it was made from
            if len(made_from) > 1:
                raise Stop(f"{text} is made from {', '.join(made_from)}: name one of them")
            return made_from[0]
        return info["id"]
    same = lambda repo: model_files.norm(repo.split("/")[1]) == model_files.norm(text)  # noqa: E731
    query = urllib.parse.urlencode({"author": model_files.LITERT_ORGS[0], "search": text, "limit": 100})
    fits = {b for info in model_bits.hub_json(f"models?{query}") for b in bases_of(info) if same(b)}
    if len(fits) != 1:
        found = [x["id"] for x in model_bits.hub_json(f"models?{urllib.parse.urlencode({'search': text, 'limit': 100})}")]
        fits = [r for r in found if same(r) and r.split("/")[0].lower() not in CONVERTERS]
        known = {m["base"].split("/")[0] for m in d["models"]}
        fits = [r for r in fits if r.split("/")[0] in known] or fits   # a publisher the list follows goes first
    if not fits:
        raise Stop(f"the Hub has no public model named {text}")
    if len(fits) > 1:
        raise Stop(f"several models are named {text}: say which one, {', '.join(list(fits)[:6])}")
    return next(iter(fits))


# ---------------------------------------------------------------- the answers
def if_all_passed(d: dict, m: dict) -> tuple[dict, dict]:
    """(the list with this model alone, the model) as they would be once its licence is read and every file that nobody
    asked yet has passed: the generator then names the files its rows need."""
    trial = {**d, "models": [copy.deepcopy(m)]}
    one = trial["models"][0]
    one["licence"]["read"] = one["licence"].get("read") or "asked"
    for f in one["files"]:
        f["answers"] = f["answers"] or {"cpu": {"result": "pass", "usable": True, "right": 4}}
    return trial, one


def files_to_ask(d: dict, m: dict) -> list[dict]:
    """The files the model's rows would run and that nobody asked yet, the smallest first."""
    trial, one = if_all_passed(d, m)
    refs = {model_list.ref_of(f) for where in model_list.PLATFORMS for f in model_list.platform_rows(trial, where)[1]}
    refs |= {f["repo"] + ("/" + f["file"] if f["file"] else "") for where in model_list.WEEK
             for job in model_list.week(where, trial)["jobs"] for f in job["files"]}
    for s in model_files.SETS:      # a table waits for a file of every runtime of its set, also of one it does not run
        got = [model_list.pick(one, s, r) for r in model_files.RUNTIMES]
        if all(got):
            refs |= {model_list.ref_of(f) for f in got}
    return sorted((f for f in m["files"] if model_list.ref_of(f) in refs and not f["answers"]), key=lambda f: f["bytes"])


def download(f: dict, folder: Path) -> Path:
    """The file, or an MLX folder, at the revision the list names; its content must be the one the list has."""
    _, there = model_bits.hub_files(f["repo"], f["revision"])
    names = model_list.shards(f) if f["file"] else [n for n in there if "/" not in n and not n.endswith((".md", ".py", ".gitattributes"))]
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with model_bits.open_hub(f"{model_bits.HUB}/{f['repo']}/resolve/{f['revision']}/{urllib.parse.quote(name)}") as source, \
                path.open("wb") as target:
            shutil.copyfileobj(source, target, 1 << 22)
        if path.stat().st_size != there[name]["size"]:
            raise OSError(f"{f['repo']}/{name}: the download ended early")
    path = folder / f["file"] if f["file"] else folder
    if answer_check.content_key(path, f["runtime"]) != f["sha256"]:
        raise OSError(f"{model_list.ref_of(f)}: the download is not the content the list names")
    return path


def engine(runtime: str, folder: Path) -> tuple[list[str], dict, list[str]]:
    """(the Python to run answer_check.py with, its environment, more arguments) for a runtime on this machine."""
    if runtime == "mlx-swift":
        home = WORK.parent / "linux-cpu" / MLX[0].replace("==", "-")
        python = home / "bin" / "python"
        if subprocess.run([python, "-c", "import mlx_lm"], capture_output=True).returncode if python.exists() else True:
            print("  mlx-lm: installing it into an environment of its own", flush=True)
            subprocess.run([sys.executable, "-m", "venv", "--clear", home], check=True)
            subprocess.run([python, "-m", "pip", "install", "-q", *MLX], check=True)
        return [str(python)], dict(os.environ, PYTHONPATH=""), []
    program, _ = linux_engines.install(runtime, linux_engines.releases()[runtime], folder)
    more = ["--llama-server", str(program)] if runtime == linux_engines.LLAMA else []
    return [sys.executable], linux_engines.engine_env(runtime, program), more


def ask(f: dict, threads: int) -> str:
    """Fetch the file, ask it the questions, keep the record under results/answer-check, delete the file -> the verdict line."""
    WORK.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(WORK).free < f["bytes"] + SPARE_BYTES:
        raise Stop(f"{WORK} has no room for {f['bytes'] / 1e9:.1f} GB more")
    out = ROOT / "results" / "answer-check" / datetime.date.today().isoformat()
    with tempfile.TemporaryDirectory(dir=WORK) as scratch:
        (Path(scratch) / "model").mkdir()
        path = download(f, Path(scratch) / "model")
        python, env, more = engine(f["runtime"], Path(scratch))
        done = subprocess.run([*python, str(ROOT / "scripts" / "answer_check.py"), f["runtime"], str(path), "--ref",
                               model_list.ref_of(f), "--out", str(out), "--threads", str(threads), *more],
                              env=env, capture_output=True, text=True)
    line = (done.stdout.strip().splitlines() or [""])[-1]
    if not re.match(r"(pass|fail|not loaded) ", line):     # no record: the check itself broke, which says nothing of the file
        raise Stop(f"the answer check of {model_list.ref_of(f)} did not run: {(done.stderr.strip().splitlines() or ['no output'])[-1]}")
    return line


def refresh(d: dict) -> None:
    model_list.records.cache_clear()
    for m in d["models"]:
        for f in m["files"]:
            f["answers"] = model_list.stored_answers(f)


def ask_all(d: dict, m: dict, threads: int) -> None:
    """Ask until every row has its files. A runtime whose file fails gets its next one, up to TRIES in a set."""
    failed: dict[tuple, int] = {}
    while left := [f for f in files_to_ask(d, m) if failed.get((f["runtime"], f["set"]), 0) < TRIES]:
        f = left[0]
        print(f"  asking {model_list.ref_of(f)} ({f['bytes'] / 1e9:.1f} GB; {len(left)} left)", flush=True)
        print(f"    {ask(f, threads)}", flush=True)
        refresh(d)
        if not model_list.passed(f):
            failed[f["runtime"], f["set"]] = failed.get((f["runtime"], f["set"]), 0) + 1


# ---------------------------------------------------------------- the files on the computer that measures
def weekly_lines(d: dict, m: dict, where: str) -> list[str]:
    return model_list.row_lines("\n".join(model_list.platform_rows({**d, "models": [m]}, where, True)[0]))


def not_here(d: dict, m: dict) -> list[str]:
    """The files of the model's phone rows that this computer has no copy of."""
    refs = {(x.split()[2], x.partition(" file=")[2].split()[0]) for x in weekly_lines(d, m, "android")}
    return sorted(f"{repo}/{file}" for repo, file in refs if measured_files.find(repo, file).path is None)


def fetch(d: dict, m: dict) -> int:
    """The files of the weekly rows this computer runs, its phones' and, on a Mac, its own, into its Hub cache."""
    code = 0
    for where in ("android", *(["mac"] if sys.platform == "darwin" else [])):
        if rows := weekly_lines(d, m, where):
            with tempfile.TemporaryDirectory() as scratch:
                cells = Path(scratch) / f"{m['id']}-{where}.cells"
                cells.write_text("\n".join(rows) + "\n")
                code = max(code, prefetch_models.main([str(cells), "--platform", where]))
    return code


# ---------------------------------------------------------------- where it stands
def nights(schedule: dict, key: str) -> dict[str, int]:
    """{cells file: the night of the phone's week it comes in at the earliest}: by the hours alone, when no night is lost. The
    job also leaves a list out for a week when the phone has no room for its files (dashboard_job_selftest.py plays that)."""
    lengths = json.loads(model_list.PHONE_WEEK.read_text(encoding="utf-8"))["lengths"][key]
    week, out, night = hold_eta.PhoneWeek(schedule, key, lengths), {}, 0
    left = [(run.cells, week.need(run)) for run in week.runs]
    while left:
        night += 1
        n = hold_eta.night_holds([need for _, need in left], week.room) or 1
        out.update({cells: night for cells, _ in left[:n]})
        left = left[n:]
    return out


def too_long(d: dict, m: dict) -> list[str]:
    """One line for each phone that runs this model and whose week is longer than its seven nights: what no longer fits."""
    out, schedule = [], json.loads(model_list.SCHEDULE.read_text())
    for key, dev in d["devices"].items():
        if dev["platform"] == "android" and part_rows_of(d, m, key):
            late = [Path(cells).stem for cells, n in nights(schedule, key).items() if n > 7]
            if late:
                out.append(f"a person to shorten the week of {schedule['devices'][key].get('display', key)}: it is longer than seven "
                           f"nights, and the last lists wait for the next week: {', '.join(late)} (its lists: {model_list.SCHEDULE.relative_to(ROOT)})")
    return out


def part_rows_of(d: dict, m: dict, key: str) -> list[str]:
    """The model's rows that this device runs."""
    return [x for x in weekly_lines(d, m, d["devices"][key]["platform"])
            if key not in x.partition("exclude-on=")[2].split(":")[0].split(",")]


def measured_first(d: dict, where: str) -> dict[str, str]:
    """{id: name} of the models that a cloud week measures."""
    return {j["model"]: j["name"] for j in model_list.week(where, d)["jobs"][:MEASURED]}


def standing(d: dict, m: dict, written: bool, before: dict | None = None) -> list[str]:
    """One line for each run the model is in, or is not in, with the reason. `written`: the lists on the disk have it.
    `before`: the list without this change, to name a model that the new place moves out of the cloud week."""
    out, schedule = [], json.loads(model_list.SCHEDULE.read_text())
    names = {k: v.get("display", k) for k, v in schedule["devices"].items()}
    rows = {p: [x for x in model_list.platform_rows({**d, "models": [m]}, p, True)[0]] for p in model_list.PLATFORMS}
    for key, dev in d["devices"].items():
        lines = rows[dev["platform"]]
        mine = part_rows_of(d, m, key)
        why = "; ".join(x.partition(": ")[2].removeprefix("no rows, ") for x in lines if x.startswith("# --- ") and ": " in x)
        if mine:
            more = f", about {model_list.part_hours(mine, key):.1f} hours a week" if dev["platform"] == "android" else ""
            if written and dev["platform"] == "android":
                parts = {p.relative_to(ROOT).as_posix() for p, text in model_list.android_cuts(d).items() if set(mine) & set(text.splitlines())}
                when = [n for cells, n in nights(schedule, key).items() if cells in parts]
                more += f", in night {min(when)} of its week at the earliest" if when else ", in no part of its week"
            out.append(f"{names.get(key, key)}: {len(mine)} rows{more}")
        else:
            out.append(f"{names.get(key, key)}: no row. " + (model_list.holds(d, m, key, m["files"]) or why
                                                              if not why or "over this" in why else why))
    for where, what in (("android", "cloud Android phones"), ("ios", "cloud iPhones"), ("mac", "a Mac's own week")):
        week = model_list.week(where, d)
        at = next((n for n, j in enumerate(week["jobs"], 1) if j["model"] == m["id"]), None)
        if at is None:
            out.append(f"{what}: not in the list: " + next(x["reason"] for x in week["not_yet"] if x["model"] == m["id"]))
        else:
            more = ""
            if where != "mac" and at > MEASURED:
                more = f"; a week measures the first {MEASURED}, so give it a place: --place {MEASURED}"
            elif where != "mac" and before:
                now = measured_first(d, where)
                gone = [name for i, name in measured_first(before, where).items() if i not in now]
                more = f"; a week measures the first {MEASURED}, and now no longer {', '.join(gone)}" if gone else ""
            out.append(f"{what}: place {at} of {len(week['jobs'])}{more}")
    return out


def follow(d: dict, name: str, place: int | None, known: dict, a) -> list[str]:
    """Take one model in -> the lines that say what still waits for a person."""
    base = find(name, d)
    m = next((x for x in d["models"] if x["base"].lower() == base.lower()), None)
    if m is not None and m.get("retired"):
        raise Stop(f"{base} left the list on {m['retired']['date']}: {m['retired']['reason']}")
    print(f"{name}: {base}" + ("" if m is None else ", in the list since " + m["added"]), flush=True)
    if m is None:
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        m = model_list.add(d, base, ["named"], None, today, known=known, quiet=True)
        for r in model_files.RUNTIMES:
            print(f"  {model_list.RUNTIME_NAMES[r]}: {sum(f['runtime'] == r for f in m['files'])} files")
    if a.licence_read:
        m["licence"].update(read=datetime.date.today().isoformat(), note=a.licence_read)
    m["weekly_round"] = True
    if place:
        model_list.put_in_place(d, m, place)
    refresh(d)
    waits = []
    if not model_list.licence_ok(m):
        waits.append(f"a person to read the licence, https://huggingface.co/{m['base']}, and to say what it allows: "
                     f"./bench track {m['base']} --licence-read \"...\"")
    if left := files_to_ask(d, m):
        size = f"{len(left)} files, {sum(f['bytes'] for f in left) / 1e9:.1f} GB"
        if a.dry_run or a.no_answers or (platform.system(), platform.machine()) != ("Linux", "x86_64"):
            waits.append(f"the answer check of {size}: ./bench track {m['base']} on a Linux x86-64 computer")
        else:
            print(f"  the answer check: {size}, one at a time", flush=True)
            ask_all(d, m, a.threads)
            if left := files_to_ask(d, m):
                waits.append(f"files that failed the answer check, see results/answer-check: "
                             + ", ".join(sorted({f['runtime'] for f in left})))
    if not any(f["runtime"] == "litert-lm" for f in m["files"]):
        waits.append("nobody has published a LiteRT-LM file of it")
    return waits


def wanted() -> list[tuple[str, int | None]]:
    """[(name, place or None)] of models/wanted.txt."""
    out = []
    for n, line in enumerate(WANTED.read_text(encoding="utf-8").splitlines(), 1):
        words = line.partition("#")[0].split()
        if not words:
            continue
        place = re.fullmatch(r"place=([1-9]\d*)", words[1]) if len(words) == 2 else None
        if len(words) > 2 or len(words) == 2 and not place:
            raise SystemExit(f"{WANTED.name}, line {n}: a model's name, and place=N after it if it has one")
        out.append((words[0], int(place[1]) if place else None))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="./bench track", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", nargs="*", help="a name, ORG/NAME or a link; none: the lines of models/wanted.txt")
    ap.add_argument("--place", type=int, help="the place in the weekly run, from 1")
    ap.add_argument("--licence-read", metavar="TEXT", help="a person has read the whole licence; what it allows")
    ap.add_argument("--no-answers", action="store_true", help="list the model, leave the answer check for later")
    ap.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--dry-run", action="store_true", help="say where it would stand; write nothing")
    ap.add_argument("--fetch", action="store_true", help="only fetch the files its weekly rows need on this computer")
    a = ap.parse_args(argv)
    if a.place is not None and (a.place < 1 or len(a.model) != 1):
        ap.error("--place takes a number from 1 and one model")
    if a.licence_read is not None and (len(a.model) != 1 or not a.licence_read.strip()):
        ap.error("--licence-read takes what the text allows, for one model")
    d = model_list.load()
    if a.fetch:
        code = 0
        for name in a.model or [name for name, _ in wanted()]:
            m = listed(d, name)
            if m is None:
                print(f"{name}: not in the list yet: ./bench track {name}", file=sys.stderr)
            code = max(code, 1 if m is None else fetch(d, m))
        return code
    asked = [(x, a.place) for x in a.model]
    if not asked:
        for name, place in wanted():
            m = listed(d, name)
            if m is None or not m["weekly_round"] or files_to_ask(d, m):
                asked.append((name, place))
        if not asked:
            print(f"every model of {WANTED.relative_to(ROOT)} is followed")
            return 0
    known = json.loads(model_files.BITS_FILE.read_text())
    code = 0
    for name, place in asked:
        before = copy.deepcopy(d)
        try:
            waits = follow(d, name, place, known, a)
            for m in d["models"]:
                model_list.prune_extras(m)
            if errors := model_list.validate(d, known):
                raise Stop("; ".join(errors[:5]))
        except (Stop, OSError, ValueError, subprocess.SubprocessError) as e:
            print(f"{name}: not taken in. {e}", file=sys.stderr)
            d, code = before, 1
            continue
        base = find(name, d)
        m = next(x for x in d["models"] if x["base"].lower() == base.lower())
        shown = if_all_passed(d, m)[1] if a.dry_run else m
        if a.dry_run:
            d = {**d, "models": [shown if x is m else x for x in d["models"]]}
            print("  once its files have passed the answer check and its licence is read:")
        else:
            model_list.write(d, known)
        for line in standing(d, shown, not a.dry_run, before):
            print(f"  {line}")
        for line in waits + ([] if a.dry_run else too_long(d, m)):
            print(f"  WAITS for {line}" if not line.startswith("nobody") else f"  {line}")
        if not a.dry_run and (away := not_here(d, m)):
            print(f"  then, on the computer the phones hang on: ./bench track {m['base']} --fetch ({len(away)} files are not on this one)")
        code = code or bool(waits or not a.dry_run and too_long(d, m))
    if a.dry_run:
        print("nothing was written (--dry-run)")
        return code
    if errors := model_list.check(d):
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Every list is written. Commit models, matrices, ops, scripts/testdata and results/answer-check: the weekly runs read them from main.")
    return code


if __name__ == "__main__":
    sys.exit(main())
