#!/usr/bin/env python3
"""./bench track: follow a model every week, from its name to its rows.

    ./bench track LFM3-1.7B                  # a model's name, ORG/NAME, or a link to it; several may be given
    ./bench track LFM3-1.7B --place 3        # its place in the weekly run; the models from there on move back by one
    ./bench track                            # every model of models/wanted.txt that the list does not follow yet
    ./bench track LFM3-1.7B --dry-run        # where it would stand; writes nothing, downloads no model file
    ./bench track LFM3-1.7B --fetch          # on the computer the phones hang on: the files its weekly rows need there
    ./bench track --list                     # the models of the week with their places, those that left it, and the versions
    ./bench track LFM3-1.7B --stop "why"     # it leaves every weekly run; its results stay
    ./bench track LFM3-1.7B --again          # a stopped model comes back
    ./bench track --own-list off             # your weeks measure the newest list of the bench's main, not the one of your checkout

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
from collections import Counter
from collections.abc import Callable
import copy
import csv
import datetime
import functools
import http.client
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check  # noqa: E402
import bench_common  # noqa: E402
import bench_setup  # noqa: E402
import hold_eta  # noqa: E402
import linux_engines  # noqa: E402
import measured_files  # noqa: E402
import model_bits  # noqa: E402
import model_files  # noqa: E402
import model_list  # noqa: E402
import prefetch_models  # noqa: E402
import program_names  # noqa: E402
import validate_cells  # noqa: E402
from cloud_week.settings import DEFAULTS, NOT_MEASURED  # noqa: E402
from pin_bump import PUBLIC_INDEX  # noqa: E402

ROOT = model_list.ROOT
WANTED = ROOT / "models" / "wanted.txt"
WORK = Path.home() / ".cache" / "edge-llm-bench" / "answers"
SPARE_BYTES = 10_000_000_000   # what a download leaves free on the disk
MLX = ("mlx-lm==0.32.2", "mlx[cpu]")   # what the stored records of MLX files on Linux were made with
TRIES = 2                      # files of one runtime that are asked for one set before a person looks
FASTER = 1.2                   # so many times as fast is a difference; less is within what four short replies vary from run to run
QUIET = {"left": 1200}         # seconds that one command gives the machine to become quiet, for all its comparisons of files together: the lists wait behind them
LONGEST = 1800                 # seconds that one start of a comparison may take
OWN_THREADS = 4                # the threads of LiteRT-LM's engine where nobody names a number
NOT_COMPARED, BUSY, BROKE = "not compared: ", "the machine was busy", "it broke off"      # how the reason in the list begins, and two reasons
BITS_WORD = re.compile(r"(?<![a-z0-9])(?:int|wi|w|q)([248])(?!\d)", re.I)    # int8, wi4, q8 in a file's name or on its card
MEASURED = {"android": DEFAULTS["models"]["android"], "ios": DEFAULTS["models"]["iphone"]}    # how many models of the list a cloud week measures unless its settings say otherwise
WEEKS = {"android": "cloud Android phones", "ios": "cloud iPhones", "mac": "a Mac's own week"}
CLOUD = ("android", "ios")
FEWER = {"Pixel 9": DEFAULTS["models"]["tokay-35"]}               # of the cloud Android phones this one measures fewer
FIRST = (f"the first {MEASURED['android']} on {WEEKS['android']} ({', '.join(f'{n} on the {phone}' for phone, n in FEWER.items())}) and "
         f"the first {MEASURED['ios']} on {WEEKS['ios']}")
SETTINGS, NEWEST = "cloud-week.json", "new_models"    # the file of a cloud week and a Mac's week, and its word for "the newest list"
MAIN = "/".join(PUBLIC_INDEX.split("/")[3:5])         # whose main that newest list is on
NO_FILE = "no LiteRT-LM file of it is in the list"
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
             or "/" not in text and model_files.norm(text) in {model_files.norm(x) for x in (m["name"], model_list.shown(m), m["base"].split("/")[1])}]
    return found[0] if len(found) == 1 else None


def find(name: str, d: dict) -> str:
    """The Hub repo of the model a person means. A name that fits several is not guessed: the message lists them."""
    if m := listed(d, name):
        return m["base"]
    text = plain(name)
    if "/" in text:
        info = hub_model(text)
        made_from = bases_of(info)
        converted = any(t.startswith("base_model:quantized:") for t in info.get("tags", []))
        # An instruction-tuned model can carry its parent's quantized tag and still have conversions of its own.
        if converted:
            for repo, tags in model_list.litert_cards([info["id"]]).items():
                if (bases_of({"tags": tags}) == [info["id"]] and model_files.litert_files(model_files.listing(repo))
                        and (model_files.own_name("litert-lm", repo, info["id"]) or
                             not any(re.match(r"base_model:(finetune|adapter|merge):", t) for t in tags))):
                    return info["id"]
        if made_from and (converted or text.split("/")[0].lower() in CONVERTERS):   # a converted file's repo: the model it was made from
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


# ---------------------------------------------------------------- is it measured? What is stored, and what the lists run
def file_named(name: str) -> str:
    """The file of a repo that a person named, behind ORG/NAME or in a link to it; "" when only a repo or a model is named."""
    text = re.sub(r"^(https?://)?(www\.)?huggingface\.co/", "", name.strip()).split("?")[0].strip("/")
    return re.sub(r"^(blob|resolve|tree|raw)/[^/]+/?", "", "/".join(text.split("/")[2:]))


def files_of(m: dict) -> list[dict]:
    """The files of a model, and behind them the ones that are only followed: those have a row each week, whatever their bits."""
    have = {model_list.ref_of(f) for f in m["files"]}
    return [*m["files"], *({"runtime": "litert-lm", "repo": x["ref"].rsplit("/", 1)[0], "file": x["ref"].rsplit("/", 1)[1], "sha256": None, "set": None, "answers": {}}
                           for x in m.get("follow", []) if x["ref"] not in have)]


def stem(path: str) -> str:
    """A file's path in its repo as one word without its ending, for a row names it by the path, by its last part or without the ending."""
    return re.sub(r"(-\d{5}-of-\d{5})?\.(gguf|litertlm|pte|onnx|tflite)$", "", path, flags=re.I).replace("/", "_").lower()


def key_of(f: dict) -> tuple[str, str]:
    return f["repo"].lower(), stem(f["file"])


def ids_of(d: dict) -> dict[str, tuple[str, str]]:
    """{the app's id: (repo, file)} of its compiled list and of the files of the model list."""
    compiled = model_list.compiled_ids()
    out = {i: ref for ref, i in compiled.items()}
    for m in d["models"]:
        for f in files_of(m):
            out.setdefault(model_list.catalog_id(f, compiled), (f["repo"], f["file"]))
    return out


def file_run(ids: dict, model_id: str, file: str) -> tuple[str, str]:
    """(repo, stem) of the file that a row of a list or a stored run names by its id and, on some platforms, by the file's name. The stem is
    "" for a folder of MLX weights."""
    repo = "/".join(model_id.split("/")[:2])
    rest, known = model_id[len(repo) + 1:], ids.get(model_id)
    if known and (not file or stem(known[1]) == stem(file) or stem(known[1]).endswith("_" + stem(file))):
        repo, file = known
    elif "/" in rest and stem(rest).endswith("_" + stem(file)):     # the files made here: a folder for each model
        file = rest
    return repo.lower(), stem(file or rest)


def lines_that_run() -> list[tuple[str, str, str, str]]:
    """(platform, id, file, list) of the rows of every list that runs, those written by hand too."""
    rows = [(name, x.split()) for name in validate_cells.lists_that_run(model_list.SCHEDULE, ROOT)
            for x in (ROOT / name).read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]
    return [(x[0], x[2], next((w[len("file="):] for w in x if w.startswith("file=")), ""), name) for name, x in rows if len(x) > 3]


STORED = ROOT / "results" / "summary" / "device-runs.csv"    # one line for each stored run


def stored_runs() -> list[tuple[str, str, str, str, str]]:
    """(id, file, sha256, day, device) of every stored run."""
    from names import file_name
    if not STORED.is_file():
        name = STORED.relative_to(ROOT)
        raise Stop(f"{name} is not in this copy, so nobody can say what is stored; "
                   + (bench_common.left_out_here(STORED.parent, root=ROOT) or f"git checkout -- {name} brings it back"))
    with open(STORED, encoding="utf-8", newline="") as fh:
        rows = csv.reader(fh)
        head = next(rows)
        at = [head.index(x) for x in ("model_id", "model_file", "model_sha256", "timestamp", "device")]
        cut = [[x[i] for i in at] for x in rows]
    return [(i, file_name({"model_id": i, "model_file": file}) if file else "", sha, day[:10], device) for i, file, sha, day, device in cut]


def is_named(repo: str, file: str) -> Callable[[tuple[str, str]], bool]:
    """Whether a (repo, stem) of file_run() is the file that a person named, or a file of the repo they named."""
    parts = file.split("/")
    fits = {stem(x) for n in range(len(parts), 0, -1) for x in ("/".join(parts[:n]), parts[n - 1])}   # a file inside a folder that a row runs
    fits |= {""} if file.endswith((".safetensors", ".json")) else set()
    return lambda key: key[0] == repo.lower() and (not file or key[1] in fits)


def is_model(base: str, m: dict | None, ids: dict) -> Callable[[str, str], bool]:
    """Whether a row or a stored run, by its id and file, is of this model, whoever converted the file: by the files of the list, by the name
    that the pages give it (history_page/names.py), or by the repo's name without its words for a format. A name of the pages that stands
    for several models (LFM2.5 1.2B, of which there are four) is not used."""
    from names import _without_format, model_name
    org, name = base.split("/")
    ours, shown = {key_of(f) for f in files_of(m)} if m else set(), model_name(base)
    exact = model_files.norm(name).removeprefix(model_files.norm(shown)) in ("", "it", "instruct")
    called = {model_files.norm(x) for x in (name, f"{org}_{name}")}
    return functools.lru_cache(None)(lambda i, file: file_run(ids, i, file) in ours or exact and model_name(i, file) == shown
                                     or model_files.norm(_without_format((i.split("/") + [""])[1])) in called)


PLATFORMS = {"android": "Android phones", "ios": "iPhones", "mac": "Macs", "linux": "Linux", "windows": "Windows"}


def planned(rows: list[tuple[str, str, str, str]]) -> str:
    """11 rows (Android phones 4, iPhones 3, Macs 4)"""
    by = Counter(x[0] for x in rows)
    return f"{len(rows)} row{'s' * (len(rows) > 1)} ({', '.join(f'{PLATFORMS.get(p, p)} {n}' for p, n in sorted(by.items()))})"


def far_down(d: dict, m: dict | None, rows: list[tuple[str, str, str, str]]) -> str:
    """What to add where a model's rows stand in a cloud week's list behind the models that a week measures."""
    out = ""
    for where in CLOUD:
        n = sum(x[3] == f"matrices/{model_list.WEEK[where][0]}.cells" for x in rows)
        place = next((k for k, j in enumerate(jobs_of(d, where), 1) if m and j["model"] == m["id"]), 0) if n else 0
        if place > MEASURED[where]:
            out += f"; {n} of them wait: the week on {WEEKS[where]} measures the first {MEASURED[where]} models of its list, and this is number {place}"
    return out


def stored(runs: list[tuple[str, str, str, str, str]], sha256: str | None = None) -> str:
    """How many runs, the newest day and the devices, those with the most runs first."""
    from names import device_name
    if not runs:
        return "stored: no run"
    devices = list(dict.fromkeys(device_name(x, [])[0] for x, _ in Counter(r[4] for r in runs).most_common()))
    more = f" and {len(devices) - 6} more" if len(devices) > 6 else ""
    other = sum(bool(r[2] and sha256) and measured_files.model_sha256(r[2]) != measured_files.model_sha256(sha256) for r in runs)
    unsaid = sum(not r[2] for r in runs) if sha256 else 0
    return (f"stored: {len(runs):,} run{'s' * (len(runs) > 1)}, newest {max(r[3] for r in runs)}, on {', '.join(devices[:6])}{more}"
            + (f"; {other:,} of them with another version of the file under the same name" if other else "")
            + (f"; {unsaid:,} without a record of the version" if unsaid else ""))


def why_no_row(d: dict, m: dict, f: dict, runs_now: Callable[[dict], bool]) -> str:
    """Why no list has a row with this file of the model list, by the rules that write the lists."""
    if m.get("retired"):
        return left_on(m)
    if f["answers"] and not model_list.passed(f):
        return may_run(f)
    if f["set"] is None:
        known = json.loads(model_files.BITS_FILE.read_text(encoding="utf-8")).get(f["sha256"])
        return "its bits" + (f" ({model_files.describe(known)})" if known else "") + " and its number of weights fit no set that the tables compare"
    # what the generator writes for this model once it is in the weekly lists: the files it takes, or its reason for no rows
    would = [model_list.platform_rows({**d, "models": [{**m, "weekly_round": True}]}, p, True) for p in model_list.PLATFORMS]
    takes = [g for _, used in would for g in used if (g["set"], g["runtime"]) == (f["set"], f["runtime"])]
    bits, away = f"at these bits ({f['set']})", f"{model_list.shown(m)} is not in the weekly lists: ./bench track {m['base']} puts it there"
    refs = {x["ref"] for x in m.get("by_processor", []) if (x["set"], x["runtime"]) == (f["set"], f["runtime"])}
    for g in (*takes, *(g for g in m["files"] if model_list.ref_of(g) in refs), model_list.pick(m, f["set"], f["runtime"])):
        if g and key_of(g) != key_of(f) and runs_now(g):
            return f"{bits} the lists run {model_list.ref_of(g)}"
    if any(key_of(g) == key_of(f) for g in takes) and not m["weekly_round"]:
        return f"the model list has it, but {away}"
    if takes and key_of(takes[0]) != key_of(f):
        return f"{bits} the lists would take {model_list.ref_of(takes[0])}" + ("" if m["weekly_round"] else f", and {away}")
    if not f["answers"]:
        return "its answer check has not run yet"
    if (state := model_list.set_state(m, f["set"])) != "complete":
        return f"{bits} there is {state}"
    head = f"# --- {m['name']} {f['set']}: "
    return "; ".join(dict.fromkeys(x.removeprefix(head) for lines, _ in would for x in lines if x.startswith(head))) or "the lists do not say why"


def why_not_listed(m: dict, repo: str, file: str) -> str:
    """Why the model list does not have this file of a listed model, as far as its name or the list says it."""
    if gone := next((u for u in m.get("unread") or [] if u["ref"] == f"{repo}/{file}".rstrip("/")), None):
        return f"it could not be read: {gone['error']}"
    if mark := model_files.TARGETED.search(file):
        return f'its name holds "{mark[0]}": files made for one chip, for the browser, for pictures or as a draft model are left out'
    owner = repo.split("/")[0]
    for end, runtime, orgs in ((".litertlm", "LiteRT-LM", model_files.LITERT_ORGS), (".gguf", "llama.cpp", (m["base"].split("/")[0], *model_files.GGUF_ORGS))):
        if file.endswith(end):
            if owner not in orgs:
                return f"for {runtime} the search reads the accounts {', '.join(dict.fromkeys(orgs))}"
            if end == ".gguf" and not model_files.gguf_name(file, m["base"]):
                return "of the GGUF files the list takes those with Q4_0, Q8_0 or Q4_K behind the model's name"
            return f"nobody has read it since it was published, or its card names another model: python3 scripts/model_list.py add {m['base']} reads the Hub again"
    return "it is no .litertlm or .gguf file and no MLX folder" if file else "it is not among the repositories that the search of this model reads"


def about(d: dict, name: str) -> tuple[list[str], str]:
    """What a person asks first: is this measured? For a file, or a repo of converted files, that very file comes first, then its model:
    the stored runs, and the rows in the lists that run. -> (the lines, "file" or "model" when no list has a row of what was named, else "")."""
    sys.path.insert(0, str(ROOT / "scripts" / "history_page"))
    repo, file, ids = plain(name), file_named(name), ids_of(d)
    lines, runs = lines_that_run(), stored_runs()
    named = is_named(repo, file)
    mine = [x for x in lines if named(file_run(ids, x[1], x[2]))]
    ran = [x for x in runs if named(file_run(ids, x[0], x[1]))]
    try:
        base = listed(d, name)["base"] if listed(d, name) and not file else find(repo, d)
    except (Stop, OSError, http.client.HTTPException):      # a row's own name, as core-ai/qwen3-4b-gpu, or the Hub gives no answer
        of_list = {x["base"] for x in d["models"] if any(named(key_of(f)) for f in files_of(x))}
        if not (mine or ran or of_list):
            raise
        base = of_list.pop() if len(of_list) == 1 else None
    m = next((x for x in d["models"] if base and x["base"].lower() == base.lower()), None)
    out, without = [], ""
    if file or base is None or "/" in repo and base.lower() != repo.lower():
        known = [f for f in files_of(m) if named(key_of(f))] if m else []
        one = known[0] if len(known) == 1 else None
        running = {file_run(ids, x[1], x[2]) for x in lines}
        why = [] if mine else [f"{model_list.ref_of(f)}: {why_no_row(d, m, f, lambda g: key_of(g) in running)}" for f in known] or [
            f"the model list does not have it; {why_not_listed(m, repo, file)}" if m else f"its model{f', {base},' if base else ''} is not in the model list"]
        out = [f"{repo}/{file}".rstrip("/") + (f" (sha256 {one['sha256'][:12]})" if one and one["sha256"] else ""),
               "  " + stored(ran, one and one["sha256"]),
               "  planned: " + (f"{planned(mine)} in the lists that run{far_down(d, m, mine)}" if mine else f"no row; {why[0].removeprefix(f'{model_list.ref_of(one)}: ') if one else why[0]}"),
               *(f"    {x}" for x in why[1:])]
        without = "" if mine else "file"
    if base is None:
        return out, without
    of = is_model(base, m, ids)
    rows = [x for x in lines if of(x[1], x[2]) or out and named(file_run(ids, x[1], x[2]))]     # what was named is a file of this model
    all_runs = [x for x in runs if of(x[0], x[1]) or out and named(file_run(ids, x[0], x[1]))]
    how = left_on(m) if m and m.get("retired") else f"./bench track {base} puts it into the weekly lists" + (
        "" if m else ", when it finds its files on the Hub")
    out += [f"{model_list.shown(m) if m else base}" + ", every file" * bool(out), "  " + stored(all_runs),
            "  planned: " + (f"{planned(rows)} in the lists that run{far_down(d, m, rows)}" if rows else f"in no list that runs; {how}")]
    if len(out) > 3 and rows:      # a file was named: which ones does the model run?
        by: dict[tuple[str, str], list] = {}
        for x in rows:
            by.setdefault(file_run(ids, x[1], x[2]), []).append(x)
        shown = {key_of(f): model_list.ref_of(f) for f in files_of(m)} if m else {}
        out += [f"    {shown.get(k) or f'{x[0][1]}/{x[0][2]}'.rstrip('/')}: {planned(x)}" for k, x in sorted(by.items(), key=lambda i: -len(i[1]))]
    return out, without or ("" if rows else "model")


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


def mlx_python() -> Path:
    return WORK.parent / "linux-cpu" / MLX[0].replace("==", "-") / "bin" / "python"


def mlx_ready() -> bool:
    python = mlx_python()
    return python.exists() and not subprocess.run([python, "-c", "import mlx_lm"], capture_output=True).returncode


def engine(runtime: str, folder: Path) -> tuple[list[str], dict, list[str]]:
    """(the Python to run answer_check.py with, its environment, more arguments) for a runtime on this machine."""
    if runtime == "mlx-swift":
        python = mlx_python()
        if not mlx_ready():
            print("  mlx-lm: installing it into an environment of its own", flush=True)
            subprocess.run([sys.executable, "-m", "venv", "--clear", python.parent.parent], check=True)
            subprocess.run([python, "-m", "pip", "install", "-q", *MLX], check=True)
        return [str(python)], dict(os.environ, PYTHONPATH=""), []
    program, _ = linux_engines.install(runtime, linux_engines.releases()[runtime], folder)
    more = ["--llama-server", str(program)] if runtime == linux_engines.LLAMA else []
    return [sys.executable], linux_engines.engine_env(runtime, program), more


def ask(f: dict, threads: int, longest: int | None = None) -> str:
    """Fetch the file, ask it the questions, keep the record under results/answer-check, delete the file -> the verdict line."""
    WORK.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(WORK).free < f["bytes"] + SPARE_BYTES:
        raise Stop(f"{WORK} has no room for {f['bytes'] / 1e9:.1f} GB more")
    with tempfile.TemporaryDirectory(dir=WORK) as scratch:
        (Path(scratch) / "model").mkdir()
        return answer(f, download(f, Path(scratch) / "model"), engine(f["runtime"], Path(scratch)), threads, longest=longest)


def answer(f: dict, path: Path, start: tuple[list[str], dict, list[str]], threads: int, out: Path | None = None, longest: int | None = None) -> str:
    """Ask the file at `path` with what engine() gave, and keep the record (under results/answer-check, or in `out`) -> the verdict line."""
    python, env, more = start
    out = out or ROOT / "results" / "answer-check" / datetime.date.today().isoformat()
    check = subprocess.Popen([*python, str(ROOT / "scripts" / "answer_check.py"), f["runtime"], str(path), "--ref",
                              model_list.ref_of(f), "--out", str(out), "--threads", str(threads), *more],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        said, errors = check.communicate(timeout=longest)
    except BaseException:       # too long, or Ctrl-C: the engine that the check started ends with it
        os.killpg(check.pid, signal.SIGKILL)
        check.communicate()
        raise
    line = (said.strip().splitlines() or [""])[-1]
    if not re.match(r"(pass|fail|not loaded) ", line):     # no record: the check itself broke, which says nothing of the file
        raise Stop(f"the answer check of {model_list.ref_of(f)} did not run: {(errors.strip().splitlines() or ['no output'])[-1]}")
    return line


def refresh(d: dict) -> None:
    model_list.records.cache_clear()
    for m in d["models"]:
        for f in m["files"]:
            f["answers"] = model_list.stored_answers(f)


def record_of(f: dict) -> dict:
    """The record that counts for this file: one that is no pass before one that is."""
    answers = sorted(f["answers"].values(), key=lambda a: (a["usable"], a["result"] == "pass"))
    return json.loads((ROOT / answers[0]["record"]).read_text(encoding="utf-8")) if answers else {}


def in_words(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def may_run(f: dict) -> str:
    """May the lists run a file with a wrong answer? That is model_list.passed(), as for every row; "" for a file without one."""
    record, all_of = record_of(f), len(answer_check.QUESTIONS)
    if record.get("error"):
        return "this file did not run, so it stays out of the lists"
    right = f"{all_of - len(answer_check.wrong(record))} of {all_of} right"
    if not model_list.passed(f):
        return f"this file stays out of the lists, with {right}: a file needs half of them, and answers that end and do not repeat themselves"
    return f"this file may run in the lists, and the model list notes its {right}" if answer_check.wrong(record) else ""


def what_it_means(m: dict, files: list[dict]) -> list[str]:
    """One sentence for each question that a file of these got wrong, a file of each runtime at the same bits."""
    said = {model_list.RUNTIME_NAMES[f["runtime"]]: record_of(f) for f in files}
    out, wrong = [], {name: answer_check.wrong(r) for name, r in said.items() if r.get("answers")}
    beside = [(f, answer_check.wrong(r)) for f in m["files"] if f not in files and (r := record_of(f)).get("answers")]
    for question, _ in answer_check.QUESTIONS:
        bad = [name for name in wrong if question in wrong[name]]
        good = [name for name in wrong if name not in bad]
        if not bad:
            continue
        other = next((f for f, its in beside if question not in its), None)
        everywhere = len(bad) > 1 or any(model_list.RUNTIME_NAMES[f["runtime"]] not in bad for f, _ in beside)
        out.append(f'"{question}" is wrong in {in_words(bad)}' + (
            f" and right in {in_words(good)}: that points to the file or the engine of {in_words(bad)}, not to the model" if good else
            f" and right in {model_list.ref_of(other)}: that points to the file{'s' * (len(bad) > 1)}, not to the model" if other else
            ": that points to the model, not to one file" if everywhere else "; no other runtime's file has answered it"))
    return out


def ask_all(d: dict, m: dict, threads: int) -> None:
    """Ask until every row has its files. A runtime whose file fails gets its next one, up to TRIES in a set."""
    failed: dict[tuple, int] = {}
    asked = []
    while left := [f for f in files_to_ask(d, m) if failed.get((f["runtime"], f["set"]), 0) < TRIES]:
        f = left[0]
        print(f"  asking {model_list.ref_of(f)} ({f['bytes'] / 1e9:.1f} GB; {len(left)} left)", flush=True)
        print(f"    {ask(f, threads)}", flush=True)
        refresh(d)
        asked.append(f)
        for question, (expected, came) in answer_check.wrong(record_of(f)).items():
            print(f"      wrong: {question} Expected: {expected}. Came: {came}", flush=True)
        if line := may_run(f):
            print(f"      {line}", flush=True)
        if not model_list.passed(f):
            failed[f["runtime"], f["set"]] = failed.get((f["runtime"], f["set"]), 0) + 1
    for s in dict.fromkeys(f["set"] for f in asked):
        files = [model_list.pick(m, s, r) or next((f for f in reversed(asked) if (f["runtime"], f["set"]) == (r, s)), None) for r in model_files.RUNTIMES]
        for line in what_it_means(m, [f for f in files if f]):
            print(f"  {line}", flush=True)


def on_card(f: dict) -> list[str]:
    """The lines of the repository's card that name this file, without the names of files and links in them."""
    try:
        with model_bits.open_hub(f"{model_bits.HUB}/{f['repo']}/resolve/{f['revision']}/README.md") as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
    except urllib.error.HTTPError as e:
        if e.code != 404:       # no card says nothing; a card that did not come must not pass for one that says nothing
            raise
        return []
    return [re.sub(r"\S*\.litertlm\S*|https?://\S+", " ", x) for x in lines if f["file"] in x]


def told_bits(f: dict) -> tuple[str, str]:
    """(the bits of a file's weights by its card, else by its name, where that was read); ("", "") when neither says it."""
    for line in on_card(f):
        if word := BITS_WORD.search(line):
            return word[1], "bits read from the card"
    word = BITS_WORD.search(f["file"])
    return (word[1], "bits read from the file's name") if word else ("", "")


def bits_note(made: dict, plain: dict, known: dict) -> tuple[str, bool]:
    """(what a list says of the bits of a file that is not in the set of the plain one beside it, whether the two have the same by the card).
    The reader counts every number stored in a file, so one that keeps padding beside its weights is "mixed" to it: then the card tells."""
    ours, theirs = (model_files.describe(known[f["sha256"]]) if f["sha256"] in known else "not read" for f in (made, plain))
    if "mixed" not in ours and ours != "not read":
        return f"other bits: {ours} against {theirs}", False
    bits, source = told_bits(made)
    same = bool(bits) and bits == model_list.BODY_BITS.get(plain["set"])
    return (f"{bits} bits{'' if same else f' against {theirs}'} ({source}; counted in the file: {ours})" if bits else f"other bits: {ours} against {theirs}"), same


def gpu_files(m: dict, known: dict) -> list[dict]:
    """by_processor for LiteRT-LM on a GPU, read from the names in the repository: the file made for GPUs, with a word about its bits where they are not
    those of the set. One that the card gives to the web (Gemma 4 E2B's) is not meant: then the plain file stays."""
    out = []
    for s in model_files.SETS:
        both = [(made, f) for f in model_list.members(m, s, "litert-lm") if (made := model_list.file_for_gpus(m, f))]
        if web := {made["file"] for made, _ in both if any(re.search(r"\bweb\b", x, re.I) for x in on_card(made))}:
            print(f"  {', '.join(sorted(web))}: a file for the web by its card, so the GPU rows keep the plain one", flush=True)
            both = [x for x in both if x[0]["file"] not in web]
        if both:
            made, plain = min(both, key=lambda x: (not model_list.twins(*x), x[0]["set"] != s, abs(x[0]["bytes"] - x[1]["bytes"])))
            out.append({"set": s, "runtime": "litert-lm", "on": "gpu", "ref": model_list.ref_of(made), "why": f"made for GPUs by its name, beside {plain['file']}",
                        **({"bits": bits_note(made, plain, known)[0]} if made["set"] != s else {})})
    return out


def others_share(threads: int, before: tuple) -> float:
    """How many cores other programs used since `before` = usage(), over what they may use on a quiet machine (run_linux_cpu.gate)."""
    import run_linux_cpu as linux
    (began, busy, own), (now, busy_now, own_now) = before, usage()
    return ((busy_now - busy) - (own_now - own)) / max(now - began, 0.001) / (threads * linux.OTHERS_PERCENT / 100)


def usage() -> tuple[float, float, float]:
    """(when, the seconds for which the machine's cores were busy, those of this program and of what it started and has seen end)."""
    import run_linux_cpu as linux
    return time.monotonic(), linux.busy_ticks() / os.sysconf("SC_CLK_TCK"), sum(os.times()[:4])


def two_rounds(files: list[dict], threads: int) -> tuple[dict[str, list[float]], str]:
    """({file: its tokens a second in each round}, why there is no comparison or ""). Every file is asked anew twice, the second time the other way
    round, by the same engine with the same threads and questions. A start counts only on a quiet machine, before it and while it runs, as for
    ./bench compare on Linux. The machine gets what is left of QUIET to become quiet; with nothing left it is looked at once. The records stay out of
    results/answer-check: what the list says of a file's answers does not come from here."""
    import run_linux_cpu as linux
    speeds: dict[str, list[float]] = {model_list.ref_of(f): [] for f in files}
    right = {model_list.ref_of(f): model_list.all_right(f) for f in files}
    if files[0]["runtime"] == "litert-lm":
        threads = OWN_THREADS     # answer_check.py leaves the number to this engine
    try:
        WORK.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(WORK).free < sum(f["bytes"] for f in files) + SPARE_BYTES:
            return speeds, "the disk has no room for the files side by side"
        program_names.log_beside(WORK)      # what kept the machine busy, by name, for the person at this machine alone
        with tempfile.TemporaryDirectory(dir=WORK) as scratch:
            paths = {}
            for n, f in enumerate(files):
                (Path(scratch) / f"model-{n}").mkdir()
                paths[model_list.ref_of(f)] = download(f, Path(scratch) / f"model-{n}")
            start, first = engine(files[0]["runtime"], Path(scratch)), True
            for turn, f in [(1, f) for f in files] + [(2, f) for f in reversed(files)]:
                ref = model_list.ref_of(f)
                while True:
                    began = time.monotonic()
                    try:
                        linux.gate(max(QUIET["left"], 0), cores=threads, first=first)
                    except ValueError as e:
                        print(f"    {e}", flush=True)
                        return speeds, BUSY
                    finally:
                        QUIET["left"] -= time.monotonic() - began
                    first = False
                    out, before, began = Path(tempfile.mkdtemp(dir=scratch)), usage(), time.monotonic()
                    answer(f, paths[ref], start, threads, out, LONGEST)
                    if others_share(threads, before) <= 1:
                        break
                    print(f"    round {turn}, {ref}: not counted, other programs used the processor beside it", flush=True)
                    QUIET["left"] -= time.monotonic() - began
                    if QUIET["left"] <= 0:
                        return speeds, BUSY
                try:
                    record = json.loads("".join(p.read_text(encoding="utf-8") for p in out.glob("*.json")))
                except ValueError:
                    raise Stop(f"the answer check of {ref} left no record that can be read") from None
                if not (speed := answer_check.speed(record)):
                    return speeds, f"{ref} gave no speed in round {turn}"
                if right[ref] and answer_check.wrong(record):
                    return speeds, f"{ref} had every answer right before, and not in round {turn}"
                speeds[ref].append(speed)
                print(f"    round {turn}, asked anew: {ref} {speed:g} tokens a second", flush=True)
    except (Stop, OSError, http.client.HTTPException, subprocess.SubprocessError) as e:     # the answers are there, so the model does not wait for this
        print(f"    the comparison broke off: {e}", flush=True)
        return speeds, BROKE
    return speeds, ""


def judged(files: list[dict], speeds: dict[str, list[float]]) -> tuple[dict, str]:
    """(the file that runs, why the rounds do not say or ""); files[0] runs unless another one is faster in both rounds by a difference that counts."""
    of = lambda f: speeds[model_list.ref_of(f)]  # noqa: E731
    if loose := [f for f in files if max(of(f)) > round(FASTER * min(of(f)), 6)]:
        return files[0], f"the two rounds of {model_list.ref_of(loose[0])} are too far apart"
    wins = {model_list.ref_of(f): [a >= round(FASTER * b, 6) for a, b in zip(of(f), of(files[0]))] for f in files[1:]}
    if clear := [f for f in files[1:] if all(wins[model_list.ref_of(f)])]:
        return max(clear, key=lambda f: min(of(f))), ""
    return files[0], "only one of the two rounds shows a difference that counts" if any(map(any, wins.values())) else ""


def not_compared(m: dict) -> set[tuple[str, str]]:
    """{(set, runtime)} whose files wait for a comparison on a quiet machine."""
    return {(x["set"], x["runtime"]) for x in m.get("by_processor", []) if x["on"] == "cpu" and x["why"].startswith(NOT_COMPARED)}


def faster_files(m: dict, threads: int, known: dict, only: set[tuple[str, str]] | None = None) -> tuple[list[dict], list[str]]:
    """(by_processor for the CPU rows, what a person has to settle). Where a runtime has several files at the bits of a set that has rows, each is
    asked the same questions on this machine, and the faster one runs: the one that is faster in both of two_rounds(). Without two rounds that agree
    the first file stays, the list says "not compared" with the reason, and a later run of the command looks again: at those sets alone (`only`).
    Files whose answers contradict each other are left to a person."""
    out, waits, machine = [], [], f"{platform.system()} {platform.machine()}"
    for s in model_files.SETS:
        for runtime in ("litert-lm", linux_engines.LLAMA):
            if only is not None and (s, runtime) not in only:
                continue
            first = model_list.pick(m, s, runtime, "cpu", "android")
            files, notes = [f for f in model_list.members(m, s, runtime) if not model_list.MADE_FOR_AN_ENGINE.search(f["file"])], {}
            for f in list(files) if runtime == "litert-lm" else ():    # the file for GPUs, too, where only padding keeps it out of the set
                if (made := model_list.file_for_gpus(m, f)) and made not in files and made["set"] is None and (note := bits_note(made, f, known))[1]:
                    files.append(made)
                    notes[model_list.ref_of(made)] = note[0]
            if first is None or len(files) < 2:      # no row, or one file
                continue
            broke = False
            for f in [f for f in files if not f["answers"]]:
                print(f"  asking {model_list.ref_of(f)} too ({f['bytes'] / 1e9:.1f} GB): of files at the same bits the faster one runs on a CPU", flush=True)
                try:
                    print(f"    {ask(f, threads, LONGEST)}", flush=True)
                except (Stop, OSError, http.client.HTTPException, subprocess.SubprocessError) as e:
                    print(f"    {e}", flush=True)
                    broke = True
            refresh({"models": [m]})
            first = model_list.pick(m, s, runtime, "cpu", "android")        # as the lists have it now
            if first not in files:      # a form made for one engine version, all right where the others are not
                continue
            if broke:
                out.append({"set": s, "runtime": runtime, "on": "cpu", "ref": model_list.ref_of(first), "why": NOT_COMPARED + BROKE, "machine": machine,
                            **({"bits": notes[model_list.ref_of(first)]} if model_list.ref_of(first) in notes else {})})
                continue
            files = [f for f in files if model_list.passed(f)]
            if len(files) < 2:
                continue
            files.sort(key=lambda f: (not model_list.all_right(f), f is not first))      # the others' answers are known now
            print(f"  asking {len(files)} files twice more, the second time the other way round, for their speeds: "
                  + ", ".join(map(model_list.ref_of, files)), flush=True)
            speeds, why = two_rounds(files, threads)
            runs = files[0]
            if not why:
                runs, why = judged(files, speeds)
            if model_list.all_right(files[0]) and not model_list.all_right(runs):
                waits.append(f"a person to say which file runs on a CPU: {model_list.ref_of(runs)} is the faster one ({in_rounds(speeds)}), and only "
                             f"{model_list.ref_of(files[0])} has every answer right. Until then the lists run that one")
                continue
            takes = model_list.ref_of(runs)
            out.append({"set": s, "runtime": runtime, "on": "cpu", "ref": takes,
                        "why": NOT_COMPARED + why if why else "the faster one in the answer check" if runs is not files[0] else
                        "no other file is faster by a difference that counts",
                        **({"bits": notes[takes]} if takes in notes else {}), "speeds": speeds, "machine": machine})
    return out, waits


def in_rounds(speeds: dict[str, list[float]]) -> str:
    """The speeds in the order in which the files were asked."""
    refs = [ref for ref in speeds if speeds[ref]]
    if not refs:
        return "no speed was counted"
    rounds = [[f"{ref} {speeds[ref][n]:g}" for ref in order if len(speeds[ref]) > n] for n, order in enumerate((refs, refs[::-1]))]
    return "tokens a second here, each file asked anew, in this order: " + "; ".join(
        f"round {n}: {', '.join(x)}" for n, x in enumerate(rounds, 1) if x)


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
    """{cells file: the night of the phone's week it comes in at the earliest, or whose day}: by the hours alone, those by day on
    this computer among them, when no night is lost. A newer release's lines take no night from a list: they give way where the
    time is short. The job also leaves a list out for a week when the phone has no room for its files (dashboard_job_selftest.py
    plays that)."""
    import dashboard_job
    lengths = json.loads(model_list.PHONE_WEEK.read_text(encoding="utf-8"))["lengths"][key]
    week = hold_eta.PhoneWeek(schedule, key, {**lengths, "by_day": hours_by_day(schedule, key)})
    pinned = [run if dashboard_job.one_version(run.cells) else run.with_rows([r for r in run.rows or () if not r.beside]) for run in week.runs]
    return {week.runs[n].cells: night for n, night in week.turns([week.need(run) for run in pinned]).items()}


def hours_by_day(schedule: dict, key: str) -> list[list]:
    """The hours in which this computer measures the phone by day (dashboard_job.week_hours)."""
    import dashboard_job
    return dashboard_job.week_hours(schedule, key)


def too_long(d: dict, m: dict) -> list[str]:
    """One line for each phone that runs this model and whose week is longer than its seven nights and hours by day: what no
    longer fits."""
    out, schedule = [], json.loads(model_list.SCHEDULE.read_text())
    for key, dev in d["devices"].items():
        if dev["platform"] == "android" and part_rows_of(d, m, key):
            late = [Path(cells).stem for cells, n in nights(schedule, key).items() if n > 7]
            if late:
                out.append(f"a person to shorten the week of {schedule['devices'][key].get('display', key)}: it is longer than its seven "
                           f"nights and its hours by day, and these lists wait for the next week: {', '.join(late)} (its lists: {model_list.SCHEDULE.relative_to(ROOT)})")
    return out


def part_rows_of(d: dict, m: dict, key: str) -> list[str]:
    """The model's rows that this device runs."""
    return [x for x in weekly_lines(d, m, d["devices"][key]["platform"])
            if key not in x.partition("exclude-on=")[2].split(":")[0].split(",")]


def jobs_of(d: dict, where: str) -> list[dict]:
    """The jobs of a week in the order in which it takes them."""
    return model_list.as_taken(d, where, model_list.week(where, d)["jobs"])


def measured_first(d: dict, where: str) -> dict[str, str]:
    """{id: name} of the models that a cloud week measures."""
    return {j["model"]: j["name"] for j in jobs_of(d, where)[:MEASURED[where]]}


def last_place(d: dict, where: str) -> int:
    """The place to give to a model so that a cloud week measures it: that of the last model it measures now."""
    last = list(measured_first(d, where))[-1]
    return next(model_list.week_plan(m, where).get("order", MEASURED[where]) for m in d["models"] if m["id"] == last)


def standing(d: dict, m: dict, written: bool, before: dict | None = None) -> tuple[list[str], str]:
    """One line for each run the model is in, or is not in, with the reason. `written`: the lists on the disk have it.
    `before`: the list without this change, to name a model that the new place moves out of the cloud week.
    Return the lines and the reason if no list took the model."""
    included, reasons = False, []
    out, schedule = [], json.loads(model_list.SCHEDULE.read_text())
    names = {k: v.get("display", k) for k, v in schedule["devices"].items()}
    rows = {p: [x for x in model_list.platform_rows({**d, "models": [m]}, p, True)[0]] for p in model_list.PLATFORMS}
    for key, dev in d["devices"].items():
        lines = rows[dev["platform"]]
        mine = part_rows_of(d, m, key)
        why = "; ".join(x.partition(": ")[2].removeprefix("no rows, ") for x in lines if x.startswith("# --- ") and ": " in x)
        if mine:
            included = True
            more = f", about {model_list.part_hours(mine, key):.1f} hours a week" if dev["platform"] == "android" else ""
            if written and dev["platform"] == "android":
                parts = {p.relative_to(ROOT).as_posix() for p, text in model_list.android_cuts(d).items() if set(mine) & set(text.splitlines())}
                when = [n for cells, n in nights(schedule, key).items() if cells in parts]
                more += f", in night {min(when)} of its week at the earliest" if when else ", in no part of its week"
            out.append(f"{names.get(key, key)}: {len(mine)} rows{more}")
        else:
            out.append(f"{names.get(key, key)}: no row. " + (model_list.holds(d, m, key, m["files"]) or why
                                                              if not why or "over this" in why else why))
    dropped = []
    for where, what in WEEKS.items():
        week = model_list.week(where, d)
        jobs = model_list.as_taken(d, where, week["jobs"])
        at = next((n for n, j in enumerate(jobs, 1) if j["model"] == m["id"]), None)
        if at is None:
            reasons.append(next(x["reason"] for x in week["not_yet"] if x["model"] == m["id"]))
            out.append(f"{what}: not in the list: {reasons[-1]}")
        else:
            included = True
            more = ""
            if where != "mac" and at > MEASURED[where]:
                more = f"; a week measures the first {MEASURED[where]}, so give it a place: --place {last_place(d, where)}"
            elif where != "mac" and before:
                previous = jobs_of(before, where)
                limits = {"Galaxy S26": MEASURED[where], **FEWER} if where == "android" else {"iPhone 16 Pro": MEASURED[where]}
                for phone, limit in limits.items():
                    now = {job["model"] for job in jobs[:limit]}
                    dropped.extend(f"{phone} drops {job['name']}" for job in previous[:limit] if job["model"] not in now)
            if where == "ios" and at > MEASURED[where]:
                omitted = NOT_MEASURED.get(("iPhone 16 Pro", jobs[at - 1]["label"]))
                if omitted:
                    more += f". The iPhone 16 Pro skips {omitted[0]} because {omitted[1]}."
            if where == "android":
                for phone, n in FEWER.items():
                    if n < at <= MEASURED[where]:
                        more += f"; the {phone} measures the first {n}"
                        omitted = NOT_MEASURED.get((phone, jobs[at - 1]["label"]))
                        more += f". It skips {omitted[0]} because {omitted[1]}." if omitted else ", so not this one"
            out.append(f"{what}: place {at} of {len(week['jobs'])}{more}")
    if dropped:
        out.append("Full lists in the default week: " + ", ".join(dropped) + ".")
    return out, "" if included else "; ".join(dict.fromkeys(reasons))


def named_by_card(base: str) -> tuple[list[str], list[str]]:
    """(the LiteRT-LM repos that hold this model under another spelling of its name, those that may hold a model trained from it). The card
    names the base of both. The Hub marks a plain conversion as "finetune" too when its card does not say how it was made, so such a repo is
    this model only by its name, which the search by name has read."""
    others, tuned = [], []
    for repo, tags in sorted(model_list.litert_cards([base]).items()):
        if model_files.own_name("litert-lm", repo, base) or len([t for t in tags if re.fullmatch(r"base_model:[^:]+/[^:]+", t)]) != 1:
            continue
        if not any(x.endswith(".litertlm") for x in model_files.listing(repo)):     # the accounts hold files for other programs too
            continue
        (tuned if any(re.match(r"base_model:(finetune|adapter|merge):", t) for t in tags) else others).append(repo)
    return others, tuned


def new_on_hub(m: dict) -> list[str]:
    """What the Hub has of a listed model's LiteRT-LM files where the list has it otherwise, a sentence each. Reads listings, no file."""
    ours = {model_list.ref_of(f): f["sha256"] for f in m["files"] if f["runtime"] == "litert-lm"}
    known, out = {*ours, *(u["ref"] for u in m.get("unread") or [])}, []
    for repo in sorted({f["repo"] for f in m["files"] if f["runtime"] == "litert-lm"} | set(m.get("litert_repos", []))):
        for name, x in sorted(model_files.listing(repo).items()):
            ref = f"{repo}/{name}"
            if ref in ours and x["sha256"] != ours[ref]:
                out.append(f"{ref} has other content now")
            elif name.endswith(".litertlm") and ref not in known and x["sha256"] not in ours.values() and not model_files.TARGETED.search(name):
                out.append(f"{ref} is new")
    return out


def look_again(d: dict, m: dict, known: dict, asks: bool = True) -> None:
    """Read a listed model anew when the Hub has a LiteRT-LM file that the list does not. The rows keep their files: a newer one of the same kind runs
    beside the old one first (newer_files.py), and one for GPUs takes the GPU rows when a person names it. A file with other content under its old
    name has no answers, and a row waits for them: so only a computer that can ask it reads the model anew."""
    try:
        news = new_on_hub(m)
    except (OSError, http.client.HTTPException):
        print("  the Hub gave no answer, so nobody looked for newer files of it", flush=True)
        return
    if not news:
        return
    print(f"  since the list last read the Hub: {'; '.join(news)}. " + ("Reading its files anew, minutes when the Hub is slow" if asks else
          f"The rows keep their files; ./bench track {m['base']} on a Linux x86-64 computer reads the new ones and asks them"), flush=True)
    if not asks:
        return
    had = {model_list.ref_of(f) for f in m["files"]}
    model_list.add(d, m["base"], [], None, datetime.datetime.now(datetime.timezone.utc).date().isoformat(), known=known, quiet=True)
    for f in m["files"]:
        made = model_list.file_for_gpus(m, f) if f["runtime"] == "litert-lm" and f["set"] else None
        if made and model_list.ref_of(made) not in had:
            print(f"  {model_list.ref_of(made)} is made for GPUs by its name. The GPU rows keep the file they have until a person names this one for "
                  "them: `choose` in models/tracked-models.json, docs/model-list.md", flush=True)


def asks_here(a) -> bool:
    """May this command ask files, and can this machine do it?"""
    return not (a.dry_run or a.no_answers) and (platform.system(), platform.machine()) == ("Linux", "x86_64")


def follow(d: dict, name: str, place: int | None, known: dict, a) -> list[str]:
    """Take one model in -> the lines that say what still waits for a person."""
    base = find(name, d)
    m = next((x for x in d["models"] if x["base"].lower() == base.lower()), None)
    # nobody has asked a file of it yet, as far as the list knows; a start that was cut off leaves answers on the disk and none in the list
    unasked = m is None or not any(f["answers"] for f in m["files"])
    back = m is not None and bool(m.get("retired"))
    if back:
        if not a.again:
            raise Stop(f"{left_on(m)}. To follow it again: ./bench track {base} --again")
        del m["retired"]
    print(f"{name}: {base}" + ("" if m is None else ", in the list since " + m["added"]), flush=True)
    if new := m is None:
        print("  reading its files on the Hub: about a hundred questions, minutes when the Hub is slow", flush=True)
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        others, tuned = named_by_card(base)
        m = model_list.add(d, base, ["named"], None, today, known=known, quiet=True, litert_repos=others or None)
        for r in model_files.RUNTIMES:
            print(f"  {model_list.RUNTIME_NAMES[r]}: {sum(f['runtime'] == r for f in m['files'])} files")
    else:
        look_again(d, m, known, asks_here(a))
    if a.licence_read:
        m["licence"].update(read=datetime.date.today().isoformat(), note=a.licence_read)
    if not back:    # a stopped model comes back to the runs it had
        m["weekly_round"] = True
    if place:
        model_list.put_in_place(d, m, place)
    refresh(d)
    waits = []
    if unasked:      # what a list runs now is not changed by asking for the model again
        m["by_processor"] = gpu_files(m, known)
        for x in m["by_processor"]:
            print(f"  LiteRT-LM on a GPU: {x['ref']}: {x['why']}" + (f"; {x['bits']}" if "bits" in x else ""), flush=True)
    if not model_list.licence_ok(m):
        waits.append(f"a person to read the licence, https://huggingface.co/{m['base']}, and to say what it allows: "
                     f"./bench track {m['base']} --licence-read \"...\"")
    asks = asks_here(a)
    if left := files_to_ask(d, m):
        size = f"{len(left)} files, {sum(f['bytes'] for f in left) / 1e9:.1f} GB"
        if asks:
            print(f"  the answer check: {size}, one at a time", flush=True)
            if (any(f["runtime"] == "mlx-swift" for f in left)
                    and not all(importlib.util.find_spec(module) for module in ("venv", "ensurepip")) and not mlx_ready()):
                raise Stop("The MLX answer check needs python3-venv. On Ubuntu or Debian run: sudo apt install python3-venv")
            ask_all(d, m, a.threads)
        else:
            waits.append(f"the answer check of {size}: ./bench track {m['base']} on a Linux x86-64 computer")
    again = not_compared(m)
    if asks and (unasked or again):      # also when a start was cut off after the last answer, so that none is left to ask
        timed, more = faster_files(m, a.threads, known, None if unasked else again)
        m["by_processor"] = [x for x in m["by_processor"] if x["on"] != "cpu" or (x["set"], x["runtime"]) not in again] + timed
        waits += more
        for x in timed:
            print(f"  {model_list.RUNTIME_NAMES[x['runtime']]} on a CPU: {x['ref']}: {x['why']}; {in_rounds(x.get('speeds', {}))}"
                  + "; the next ./bench track on a quiet machine looks again" * x["why"].startswith(NOT_COMPARED), flush=True)
    if asks and (left := files_to_ask(d, m)):
        waits.append(f"files that failed the answer check, see results/answer-check: "
                     + ", ".join(sorted({f['runtime'] for f in left})))
    if not m.get("by_processor", True):
        del m["by_processor"]
    if not any(f["runtime"] == "litert-lm" for f in m["files"]):
        shut = [u["ref"] for u in m.get("unread") or [] if u["runtime"] == "litert-lm"]
        waits.append(NO_FILE + (f"; the Hub has {len(shut)} that this command could not read, for example {shut[0]}" if shut else
                                "; the search of the Hub just now found none" + (f", only {', '.join(tuned[:3])}: made from this model, and called a fine-tune "
                                                                                 "or marked as one by the Hub" if tuned else "") if new else ""))
    return waits


# ---------------------------------------------------------------- a model that leaves, and the list as it stands
def left_on(m: dict) -> str:
    return f"{m['base']} left the weekly runs on {m['retired']['date']}: {m['retired']['reason']}"


def by_hand(m: dict) -> list[str]:
    """The lists that run, name a file of this model and are written by a person: a generated one says so in its head."""
    out = []
    for name in validate_cells.lists_that_run(model_list.SCHEDULE, ROOT):
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        rows = [x.split() for x in lines if not x.startswith("#")]
        if not any("GENERATED by scripts/" in x for x in lines[:5]) and any(len(x) > 3 and model_list.covers(m, x[2]) for x in rows):
            out.append(name)
    return out


def runs_of(d: dict) -> dict[str, dict[str, str]]:
    """{id: {run: its place or its number of rows}} for every model that a weekly run has."""
    out: dict[str, dict[str, str]] = {}
    for where, what in WEEKS.items():
        for n, j in enumerate(jobs_of(d, where), 1):
            out.setdefault(j["model"], {})[what] = f"place {n}"
    names = {k: v.get("display", k) for k, v in json.loads(model_list.SCHEDULE.read_text())["devices"].items()}
    for m in d["models"]:
        for key in d["devices"] if not m.get("retired") else ():
            if rows := part_rows_of(d, m, key):
                out.setdefault(m["id"], {})[names.get(key, key)] = f"{len(rows)} rows"
    return out


def stop(d: dict, name: str, why: str) -> dict:
    """Take one model out of every weekly run and say what that changes -> the model."""
    m = listed(d, name)
    if m is None:
        raise Stop("not in the list; ./bench track --list shows the models that are")
    if m.get("retired"):
        raise Stop(left_on(m))
    runs, first = runs_of(d).get(m["id"], {}), {w: measured_first(d, w) for w in CLOUD}
    m["retired"] = {"date": datetime.datetime.now(datetime.timezone.utc).date().isoformat(), "reason": why}
    model_list.leave_place(d, m)
    print(f"{name}: {m['base']} leaves " + (", ".join(f"{k} ({v})" for k, v in runs.items()) or "the list; no weekly run had it"))
    for where in CLOUD:
        if come := [x for i, x in measured_first(d, where).items() if i not in first[where]]:
            print(f"  {WEEKS[where]}: a week now measures {', '.join(come)} in its place")
    print("  its entry and its results stay")
    return m


def show(d: dict) -> None:
    """The models of the week in their order, those that left it, and the versions they are measured with."""
    runs, order = runs_of(d), model_list.week_order(d)
    phones = [x for x in dict.fromkeys(k for r in runs.values() for k in r) if x not in WEEKS.values()]
    heads = [*WEEKS.values(), *phones]
    here = [m for m in order if m["id"] in runs]
    wide = max(len(m["base"]) for m in here)
    print(f"{'model':{wide}}  " + "  ".join(heads))
    for m in here:
        cells = (runs[m["id"]].get(h, "-").removeprefix("place ") for h in heads)
        print(f"{m['base']:{wide}}  " + "  ".join(f"{c:>{len(h)}}" for c, h in zip(cells, heads)).rstrip())
    print(f"\nThe first three columns are places: an ordinary cloud week measures {FIRST} unless its settings say otherwise, a Mac's "
          "week goes down the list as long as its time lasts.\nThe phones and the Mac also run lists written by hand, which are not in "
          f"this table: {model_list.SCHEDULE.relative_to(ROOT)} names them.")
    if waiting := len(order) - len(here):
        print(f"{waiting} more models are listed and in no weekly run; ./bench track NAME --dry-run says what one waits for.")
    for m in d["models"]:
        if m.get("retired"):
            print(left_on(m))
    pins = json.loads((ROOT / "android" / "engine-pins.json").read_text(encoding="utf-8"))["android_pins"]
    print("Versions on the phones: " + ", ".join(f"{model_list.RUNTIME_NAMES[r]} {pins[r]}" for r in ("litert-lm", "llama.cpp"))
          + ". To move to a new release: docs/OPERATIONS.md, \"Runbook: an engine shipped a release\".")
    print("To add a model or give it a place: ./bench track NAME --place N. To stop one: ./bench track NAME --stop \"why\".")


def recut(before: dict, d: dict) -> None:
    """Say what a change in the middle of a week costs: the job takes a phone's part as done by its name, whatever rows it holds."""
    old, new = ([set(model_list.row_lines(text)) for text in model_list.android_cuts(x).values()] for x in (before, d))
    if moved := [str(n) for n, (a, b) in enumerate(zip(old, new), 1) if b - a]:
        print(f"The phones' parts were cut again; other rows are now in part {', '.join(moved)}. A part that a phone has already run this week "
              "stays done, so rows that moved into it wait until next week. To miss none, commit after the week's last night.")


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


# ---------------------------------------------------------------- whose list a week measures
def week_settings(path: Path) -> dict:
    """What the settings file says; {} without one."""
    try:
        given = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise SystemExit(f"{path}: not valid JSON: {e}")
    if not isinstance(given, dict):
        raise SystemExit(f"{path}: one JSON object expected")
    return given


def whose_list(path: Path) -> str:
    """The sentence on what a cloud week and a Mac's week do with the list of this checkout."""
    if not week_settings(path).get(NEWEST):
        return "A cloud week and a Mac's week that start here measure the list of this checkout."
    return (f"{path} has \"{NEWEST}\": true: a cloud week and a Mac's week started with it read the newest list from the main of {MAIN}, so in a "
            "clone or a fork of your own they do not see this change. To have them measure your own list: ./bench track --own-list on")


def own_list(path: Path, on: bool) -> int:
    """Write or take out the one setting, and leave every other character of the file as it is."""
    given = week_settings(path)
    again = "" if path == Path(SETTINGS) else f" --settings {path}"
    if bool(given.get(NEWEST)) != on:
        print(f"{path}: nothing to change. {whose_list(path)}")
        return 0
    want = {k: v for k, v in given.items() if k != NEWEST}
    text = path.read_text(encoding="utf-8") if path.exists() else "{}\n"
    text = re.sub(rf'\s*"{NEWEST}"\s*:\s*(true|false)\s*,|,?\s*"{NEWEST}"\s*:\s*(true|false)', "", text, count=1)
    if not on:
        text = text.replace("{", f'{{\n  "{NEWEST}": true' + ("," if want else "\n"), 1)
        want[NEWEST] = True
    try:
        same = json.loads(text) == want
    except ValueError:
        same = False
    path.write_text(text if same else json.dumps(want, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(whose_list(path))
    if on:
        print(f"  models that the bench adds reach your weeks only when you update this checkout; an ordinary week measures {FIRST} "
              "unless its settings say otherwise: ./bench track --list")
        print(f"  a workflow measures the list at the commit whose sha it names, so it has to name one of your own repository: docs/cloud-week.md")
    print(f"  to undo: ./bench track --own-list {'off' if on else 'on'}{again}")
    return 0


def on_record() -> int:
    """Each file that the lists name now gets its line in models/measured-files.json, which main's checks ask for."""
    import model_files_ahead
    return model_files_ahead.record(model_list.SCHEDULE)


def written(d: dict, code: int, settings: Path) -> int:
    if errors := model_list.check(d):
        print("\n".join(errors), file=sys.stderr)
        return 1
    if on_record():     # it says what is missing
        code = 1
    print("Every list is written. Commit models, matrices, ops, scripts/testdata and results/answer-check: the weekly runs read them from main.")
    print(whose_list(settings))
    return code


def stop_all(d: dict, a) -> int:
    known, code, stopped, before = json.loads(model_files.BITS_FILE.read_text()), 0, [], copy.deepcopy(d)
    places = {m["id"]: model_list.week_plan(m).get("order") for m in d["models"]}
    for name in a.model:
        try:
            stopped.append(stop(d, name, a.stop.strip()))
        except Stop as e:
            print(f"{name}: nothing to stop. {e}", file=sys.stderr)
            code = 1
    for m in stopped:
        if left := by_hand(m):
            print(f"  WAITS for a person to take {m['base']} out of the lists written by hand, which still measure it: {', '.join(left)}")
            code = 1
    if errors := model_list.validate(d, known) if stopped else []:
        print("nothing written: " + "; ".join(errors[:5]), file=sys.stderr)
        return 1
    if a.dry_run:
        print("nothing was written (--dry-run)")
        return code
    if not stopped:
        return code
    model_list.write(d, known)
    for m in stopped:
        print(f"  to undo: ./bench track {m['base']} --again" + (f" --place {places[m['id']]}" if places[m["id"]] else ""))
    recut(before, d)
    return written(d, code, a.settings)


def records() -> set[Path]:
    return set((ROOT / "results" / "answer-check").rglob("*.json"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="./bench track", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", nargs="*", help="a name, ORG/NAME or a link; none: the lines of models/wanted.txt")
    ap.add_argument("--place", type=int, help="the place in the weekly run, from 1")
    ap.add_argument("--licence-read", metavar="TEXT", help="a person has read the whole licence; what it allows")
    ap.add_argument("--no-answers", action="store_true", help="list the model, leave the answer check for later")
    ap.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--dry-run", action="store_true", help="say where it would stand; write nothing")
    ap.add_argument("--fetch", action="store_true", help="only fetch the files its weekly rows need on this computer")
    ap.add_argument("--list", action="store_true", help="show the models of the week, those that left it, and the versions")
    ap.add_argument("--stop", metavar="WHY", help="take the model out of every weekly run, for this reason; its results stay")
    ap.add_argument("--again", action="store_true", help="follow a stopped model again")
    ap.add_argument("--own-list", choices=("on", "off"), help="whether a cloud week and a Mac's week measure the list of this checkout, as they do without the setting")
    ap.add_argument("--settings", type=Path, default=Path(SETTINGS), help=f"their settings file (default: {SETTINGS} here)")
    a = ap.parse_args(argv)
    others = [f"--{k.replace('_', '-')}" for k in ("place", "licence_read", "no_answers", "fetch", "again") if getattr(a, k)]
    if a.list and (a.model or others or a.stop is not None or a.dry_run or a.own_list):
        ap.error("--list stands alone")
    if a.own_list and (a.model or others or a.stop is not None or a.dry_run):
        ap.error("--own-list takes on or off, and nothing else but --settings")
    if a.stop is not None and (not a.model or not a.stop.strip() or others):
        ap.error("--stop takes a model and the reason, and nothing else but --dry-run")
    if a.again and not a.model:
        ap.error("--again takes the model that comes back")
    if a.place is not None and (a.place < 1 or len(a.model) != 1):
        ap.error("--place takes a number from 1 and one model")
    if a.licence_read is not None and (len(a.model) != 1 or not a.licence_read.strip()):
        ap.error("--licence-read takes what the text allows, for one model")
    if a.own_list:
        return own_list(a.settings, a.own_list == "on")
    d = model_list.load()
    if a.list:
        show(d)
        return 0
    if not a.fetch and (gap := bench_common.left_out_here(ROOT / "results" / "answer-check", root=ROOT)):
        print(f"the stored answer checks are not in this copy, so every file would be asked anew; {gap}", file=sys.stderr)
        return 1
    if a.stop is not None:
        return stop_all(d, a)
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
            if m is not None and m.get("retired"):
                print(f"{name}: stays out. {left_on(m)}")
            elif m is None or not m["weekly_round"] or files_to_ask(d, m):
                asked.append((name, place))
        if asks_here(a):
            taken_up = {m["id"] for name, _ in asked if (m := listed(d, name))}
            asked += [(m["base"], None) for m in d["models"] if not m.get("retired") and m["weekly_round"] and m["id"] not in taken_up and not_compared(m)]
        if not asked:
            print(f"every other model of {WANTED.relative_to(ROOT)} is followed" if any((listed(d, x) or {}).get("retired") for x, _ in wanted())
                  else f"every model of {WANTED.relative_to(ROOT)} is followed")
            return 0
    known = json.loads(model_files.BITS_FILE.read_text())
    code, first, taken, answered = 0, copy.deepcopy(d), 0, records()
    omitted = []
    for name, place in asked:
        before = copy.deepcopy(d)
        try:
            said, without = about(d, name) if a.model else ([], "")
            for line in said:
                print(line, flush=True)
            waits = follow(d, name, place, known, a)
            for m in d["models"]:
                model_list.prune_extras(m)
            if errors := model_list.validate(d, known):
                raise Stop("; ".join(errors[:5]))
        except (Stop, OSError, http.client.HTTPException, ValueError, subprocess.SubprocessError) as e:
            again = (". Run the same command again." if isinstance(e, (OSError, http.client.HTTPException))     # the network, or the disk
                     and getattr(e, "code", 0) not in (401, 403, 404, 429) else "")      # 429: the line before says how long to wait
            why = "a server gave no answer in time" if isinstance(getattr(e, "reason", None) or e, model_bits.SILENT) else e
            print(f"{name}: not taken in. {why}{again}", file=sys.stderr)
            d, code = before, 1
            continue
        base, taken = find(name, d), taken + 1
        m = next(x for x in d["models"] if x["base"].lower() == base.lower())
        shown = if_all_passed(d, m)[1] if a.dry_run else m
        if a.dry_run:
            d = {**d, "models": [shown if x is m else x for x in d["models"]]}
            weekly = any(x["base"].lower() == base.lower() and x["weekly_round"] for x in before["models"])
            print("  " + "in the weekly lists it would have, " * (not weekly) + "once its files have passed the answer check and its licence is read:")
        else:
            model_list.write(d, known)
            if said := model_list.note_one_job(m):
                print(f"  {said}")
        lines, why = standing(d, shown, not a.dry_run, before)
        if why and not a.dry_run:
            omitted.append(f"{base}: {why}")
        for line in lines:
            print(f"  {line}")
        for line in waits + ([] if a.dry_run else too_long(d, m)):
            print(f"  WAITS for {line}" if not line.startswith(NO_FILE) else f"  {line}")
        if a.dry_run and without:
            print(f"  To ask for this {without} to be measured: open an issue with its Hugging Face link, {bench_setup.ISSUES}")
        if not a.dry_run and (away := not_here(d, m)):
            print(f"  then, on the computer the phones hang on: ./bench track {m['base']} --fetch ({len(away)} files are not on this one)")
        if not why or a.dry_run:
            code = code or bool(waits or not a.dry_run and too_long(d, m))
    if a.dry_run or not taken:
        more = len(records() - answered)    # of files that were asked before the one that stopped the command
        print("nothing was written" + " (--dry-run)" * a.dry_run if not more else
              f"no list was changed. The answers of {more} file{'s' * (more > 1)} stay in results/answer-check and are not asked for again")
        return code
    recut(first, d)
    result = written(d, code or (3 if omitted else 0), a.settings)
    if omitted:
        print("Left out of every list: " + "; ".join(omitted))
    return result


if __name__ == "__main__":
    sys.exit(main())
