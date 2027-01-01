#!/usr/bin/env python3
"""The newest file of a tracked model gets measured without a person. For a daily job:

    python3 scripts/newest_files.py [--dry-run]

It asks Hugging Face for the content (sha256) of each file the Android phones run; a name alone says nothing. For a file
with new content, or a new name with the same bits in the same repository, and for a file made for a Mac's GPU (its name says
so: model_list.gpu_form) that has no speed from a Mac yet, or a timed Mac front file still waiting for its answers, it

  1. gets the answer check of that file going: here, or in the queue of the machine that a setting names;
  2. once the check has passed, writes the file's rows beside those of the older one, for the next week of the cloud phones
     and the next night of the attached ones (scripts/newer_files.py says when the older one leaves); a file for a Mac's GPU
     gets rows in the Mac's week alone, until it has its first speed;
  3. prints one line for each of found, passed and did not pass, and adds it to newest-files-news.txt. Only "did not pass",
     "not judged", "no answer" and "no speed" need a person;
  4. keeps the public files of the listed models that no list takes, each with its reason, in newest-files-left-out.json
     (scripts/left_out.py), and prints a line when new ones come.

A second start tells and queues nothing twice (newest-files.json remembers). When Hugging Face does not answer it says so, and
ends with 1. Without --commit it commits nothing: `git status` shows the changed lists and the new answer records.

Settings, in ops/local-paths.json or as environment variables. Without the first two the check runs here.

  answer_queue    BENCH_ANSWER_QUEUE     the command that puts a check into a queue. {command} is the check, to run in a clone
                                         of this repository; {name}, {memory_gb} and {disk_gb} describe it
  answer_collect  BENCH_ANSWER_COLLECT   the command that brings the finished records into the folder {folder}
  left_out_file   BENCH_LEFT_OUT_FILE    another place for newest-files-left-out.json

    python3 scripts/newest_files.py ask RUNTIME ORG/REPO/FILE --revision COMMIT --sha256 SHA256

is that check for one file: download, ask, delete. The record goes to results/answer-check/<today>. It needs the runtime of
the check (litert-lm-api, llama-server or mlx-lm) installed.

docs/model-list.md, "Every day, without a person".
"""
from __future__ import annotations

import argparse
import copy
import datetime
import fcntl
import hashlib
import http.client
import importlib.metadata
import json
import math
import os
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check
import left_out as leaves
import litertlm_context
import long_inputs
import model_bits
import model_files
import model_list as ml
import newer_files
import other_repository

ROOT = ml.ROOT
SETTINGS = ROOT / "ops" / "local-paths.json"
ANSWERS = ROOT / "results" / "answer-check"
CHECK_MINUTES = 40  # for the check of one file here, in a daily start: a large file on a busy computer takes hours
NO_SPEED_DAYS = ml.NO_SPEED_DAYS  # a file whose rows gave no speed for so long leaves its place in the Mac's week to the next one
LATE_DAYS = 3       # a check that gave no answer for so long needs a look at its machine
REF = re.compile(r"[\w-][\w.-]*(/[\w-][\w.-]*)+")     # a Hub name goes into a command line: nothing else may be in it


class Failed(Exception):
    """A step did not work; the next start tries it again."""


def setting(key: str) -> str:
    if value := os.environ.get("BENCH_" + key.upper()):
        return value
    try:
        value = json.loads(SETTINGS.read_text()).get(key, "")
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, AttributeError) as e:
        raise Failed(f"{SETTINGS} cannot be read ({type(e).__name__})") from None
    return value if isinstance(value, str) else ""


def run(template: str, what: str, **values) -> None:
    """A command of the settings, without a shell: each {word} stays inside the argument it stands in."""
    argv = [re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), x) for x in shlex.split(template)]
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"{what}: {type(e).__name__}: {str(e)[:200]}") from None
    if r.returncode:
        raise Failed(f"{what} ended with {r.returncode}: {' | '.join(r.stdout.strip().splitlines()[-3:])[-300:]}")


# ---------------------------------------------------------------- the check of one file
def engine_missing(runtime: str, server: str) -> str:
    """Why this computer cannot ask a file of this runtime, "" when it can. Asked before the download: a check without its
    engine would leave a record that says the file failed."""
    lock = json.loads((ROOT / "environment.lock.json").read_text())["arms"]
    if runtime == "litert-lm":
        want = lock["litert-lm"]["android"]["tag"].removeprefix("v")
        try:
            have = importlib.metadata.version("litert-lm-api")
        except importlib.metadata.PackageNotFoundError:
            have = "not installed"
        return "" if have == want else f"litert-lm-api is {have}, the list's files are asked with {want}: pip install litert-lm-api=={want}"
    if runtime == "mlx-swift":
        try:
            importlib.metadata.version("mlx-lm")
        except importlib.metadata.PackageNotFoundError:
            return "mlx-lm is not installed"
        return ""
    if runtime == "llama.cpp":
        want = lock["llama.cpp"]["tag"].removeprefix("b")
        try:
            said = subprocess.run([server, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            said = ""
        have = re.search(r"\b(?:build:? |b)(\d+)", said)
        return "" if have and have[1] == want else (f"llama-server is {'build ' + have[1] if have else 'not here'}, the list's files are "
                                                    f"asked with b{want}: github.com/ggml-org/llama.cpp/releases, then --llama-server PATH")
    return f"no check of a {runtime} file from here: scripts/answer_check.py"


def download(ref: str, revision: str, sha256: str, to: Path) -> Path:
    if ref.count("/") == 1 or re.search(r"-\d{5}-of-\d{5}\.gguf$", ref):
        import compare
        org, repo, *name = ref.split("/", 2)
        compare.download(ref, f"{org}/{repo}", revision, to, lambda files:
                         model_bits.shard_names(name[0], files) if name else
                         model_bits.mlx_shards(files) + [n for n in model_bits.MLX_SIDE_FILES if n in files])
        path = to / name[0] if name else to
        if answer_check.content_key(path) != sha256:
            raise Failed(f"{ref}: the download does not match the listed content")
        return path
    org, repo, name = ref.split("/", 2)
    path, digest = to / name.rsplit("/", 1)[-1], hashlib.sha256()
    with model_bits.open_hub(f"{model_bits.HUB}/{org}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}") as r, open(path, "wb") as out:
        size = int(r.headers.get("Content-Length") or 0)
        if size and shutil.disk_usage(to).free < 2.3 * size:    # the file and the caches the engine writes beside it
            raise Failed(f"{to} has no room for {ref} ({size / 1e9:.1f} GB and as much again for the engine's caches)")
        while block := r.read(1 << 22):
            digest.update(block)
            out.write(block)
    if digest.hexdigest() != sha256:
        raise Failed(f"{ref} at {revision[:12]}: the download has sha256 {digest.hexdigest()[:12]}, not {sha256[:12]}")
    return path


def answers(argv: list[str], minutes: float | None) -> tuple[int, str]:
    """Run a check -> its exit code and text. Past `minutes` it is stopped with all it started: llama-server is a program of its own."""
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    try:
        said = p.communicate(timeout=minutes and minutes * 60)[0]
    except BaseException as e:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        if isinstance(e, subprocess.TimeoutExpired):
            raise Failed(f"no end after {minutes:g} minutes here: `answer_queue` gives the check to another computer") from None
        raise
    return p.returncode, said


def ask(runtime: str, ref: str, revision: str, sha256: str, server: str, backend: str | None = None, minutes: float | None = None) -> Path:
    """Download the file, ask it the four questions, delete it -> the record's path. Failed when there is no record: a computer
    that could not ask says nothing about the file."""
    if why := engine_missing(runtime, server):
        raise Failed(why)
    out = ANSWERS / datetime.date.today().isoformat()
    before = set(out.glob("*.json"))
    with tempfile.TemporaryDirectory(prefix="newest-file-") as tmp:
        try:
            path = download(ref, revision, sha256, Path(tmp))
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Failed(f"{ref}: not downloaded ({type(e).__name__}: {str(e)[:160]})") from None
        code, said = answers([sys.executable, str(ROOT / "scripts" / "answer_check.py"), runtime, str(path), "--ref", ref, "--out", str(out),
                              "--llama-server", server, *(["--backend", backend] if backend else [])], minutes)
    made = [p for p in out.glob("*.json") if p not in before and json.loads(p.read_text()).get("sha256") == sha256]
    if not made:
        raise Failed(f"{ref}: the check ended with {code} and left no record: {' | '.join(said.strip().splitlines()[-2:])[-300:]}")
    return made[0]


# ---------------------------------------------------------------- the day
def bring(pending: dict[str, dict]) -> list[Path]:
    """Take the finished records of the files that wait for one into results/answer-check -> their new paths."""
    command = setting("answer_collect")
    if not command or not pending:
        return []
    made = []
    with tempfile.TemporaryDirectory(prefix="newest-files-") as tmp:
        run(command, "answer_collect", folder=tmp)
        for path in sorted(Path(tmp).rglob("*.json")):
            try:
                r = json.loads(path.read_text())
                waits = pending.get(r["sha256"])
                day = datetime.date.fromisoformat(r["date"]).isoformat()
                if (not waits or (waits.get("gpu") and r.get("backend") != "gpu")
                        or (r["ref"], r["runtime"]) != (waits["ref"], waits["runtime"]) or answer_check.verdict(r) == "not loaded"):
                    continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue    # not a record of a check
            to = ANSWERS / day / re.sub(r"[^\w.-]+", "_", path.name)
            if not to.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                to.write_text(path.read_text())
                made.append(to)
    return made


def left_out_path() -> Path:
    return Path(setting("left_out_file") or ROOT / "newest-files-left-out.json").expanduser()


def left_out() -> dict | None:
    """What the last start left out: {"read_on": day, "files": [{"ref", "sha256" (None when the Hub names none), "day" of its last
    commit, "runtime", "base", "reason"}], "not_read": [sentences]}. None before the first reading. Asks no Hub."""
    try:
        kept = json.loads(left_out_path().read_text())
    except FileNotFoundError:
        return None
    return {k: kept[k] for k in ("read_on", "files", "not_read")}


def tell_left_out(d: dict, today: str) -> list[str]:
    path = left_out_path()
    before = json.loads(path.read_text()) if path.exists() else {}
    now = leaves.read(d, before, today)
    save(path, now)
    print("\n".join([f"left out: {len(now['files'])} files, in {path}", *(f"not looked at: {x}" for x in now["not_read"])]))
    return leaves.news(before, now)


def save(path: Path, state: dict) -> None:
    new = path.with_name(path.name + ".new")
    new.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    os.replace(new, path)


def words(f: dict) -> str:
    return f"{newer_files.ref_of(f)} (commit {f['revision'][:12]}, sha256 {f['sha256'][:12]}, {f['bytes'] / 1e9:.2f} GB)"


def where(d: dict, m: dict, ref: str) -> str:
    """Where a newer file that passed runs beside the older one."""
    job = next((j for j in ml.week("android", d)["jobs"] if j["model"] == m["id"]), {})
    places = [x for x, runs in (("the next week of the cloud phones", any(x["new"] == ref and x["room"] for x in job.get("newer", []))),
                                ("the next night of the attached phones", ref in ml.night_pairs(d, m))) if runs]
    return f"it runs beside the older file in {' and in '.join(places)}" if places else "no phone has rows or room for both files"


def where_first(d: dict, m: dict, f: dict) -> str:
    if newer_files.ref_of(f) not in [x["ref"] for x in m.get("first_run", [])]:
        return "the Mac's week runs it"
    return "it runs in the next week of the Mac" if newer_files.ref_of(f) in ml.first_rows(d).get(m["id"], []) else \
        f"the Mac's week has {ml.FIRST_RUNS} such files already, it runs after them"


def unended(f: dict) -> str:
    """How many answers of a file the token limit ended."""
    def cut(path: Path) -> int:
        r = json.loads(path.read_text()) if path.is_file() else {}
        return sum(answer_check.was_cut(r, x, want) for x, (_, want) in zip(r.get("answers") or [], answer_check.QUESTIONS))
    count = max(cut(ROOT / a["record"]) for a in f["answers"].values())
    return f", {'one answer was' if count == 1 else f'{count} answers were'} cut at the limit of {answer_check.LIMIT} tokens" if count else ""


def needs_answer(one, f):
    return ml.mac_waits(f) if one.get("gpu") else ml.not_asked([f])


def start_check(f: dict, one: dict, today: str, server: str) -> Path | None:
    """Queue the check of a file, or run it here."""
    ref, queue = newer_files.ref_of(f), setting("answer_queue")
    if not REF.fullmatch(ref) or (ref.count("/") == 1) != (f["runtime"] == "mlx-swift"):
        raise Failed(f"{ref!r}: a name with other signs than letters, digits, '.', '_' and '-' goes into no command: ask it by hand")
    gpu = one.get("gpu", False)
    if not queue:
        print(f"asks {ref} here", flush=True)
        return ask(f["runtime"], ref, f["revision"], f["sha256"], server, minutes=CHECK_MINUTES, **({"backend": "gpu"} if gpu else {}))
    gb = f["bytes"] / 1e9
    run(queue, "answer_queue", name=f"answer-check-{f['sha256'][:12]}", memory_gb=math.ceil(1.5 * gb + 4), disk_gb=math.ceil(2.3 * gb + 1),
        command=shlex.join(["python3", "scripts/newest_files.py", "ask", f["runtime"], ref, "--revision", f["revision"], "--sha256", f["sha256"],
                            *(["--backend", "gpu"] if gpu else [])]))
    one["asked"] = today


def context_of(f: dict) -> tuple[int, int, tuple[int, ...]]:
    """What models/context-lengths.json holds of a LiteRT-LM file, read from the Hub at the file's commit without a full download."""
    r = litertlm_context.summary(litertlm_context.read(model_bits.HubFile(f["repo"], f["file"], f["revision"], f["bytes"])))
    if not r["limit"]:
        raise ValueError("it states no length")
    return r["limit"], r["kv_bytes_per_token"], tuple(r["prefill"])


def git(*args: str) -> str:
    done = subprocess.run(["git", "--literal-pathspecs", *args], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise Failed(f"git {args[0]}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def changed(paths: set[Path]) -> list[str]:
    if not paths:
        return []
    names = sorted(str(p.relative_to(ROOT)) for p in paths)
    status = git("status", "--porcelain", "--no-renames", "-z", "--untracked-files=all", "--", *names)
    return [entry[3:] for entry in status.split("\0") if entry]


def clean(paths: set[Path]) -> None:
    if dirty := changed(paths):
        raise Failed("commit or put aside your changes first: " + ", ".join(dirty))


def front_bits(d, known, stopped):
    """Read each missing content once, even if it leads on several tasks or Macs."""
    import mac_times
    seen = set()
    for m in ml.week_order(d, "mac"):
        for _, _, front, _ in mac_times.columns(m):
            try:
                runtime, repo, file, revision, sha, _, size = mac_times.pin(front)
            except ValueError:
                continue  # fastest explains missing or inconsistent pins
            if sha in seen or sha in known or any(mac_times.matches(front, f) for f in m["files"] if f["runtime"] == runtime):
                continue
            seen.add(sha)
            ref = f"{repo}/{file}".rstrip("/")
            try:
                bits = model_bits.read_model(ref, revision)
                files = bits["files"]
                keys = model_files.identity(repo, revision, files, files if file else model_bits.hub_files(repo, revision)[1])
                total = sum(f["size"] for f in files.values())
                if sha not in keys.values() or size and total != size or total <= 0:
                    raise ValueError(f"expected {sha} ({size or 'unknown'} bytes), Hub says {keys['sha256']} ({total} bytes)")
                model_files.remember(known, sha, ref, bits)
                known[sha]["bytes"] = total
                print(f"{ref} at {revision}: {total} bytes, {bits['bpw']} bits per weight")
            except (OSError, ValueError, KeyError, struct.error, IndexError, http.client.HTTPException) as e:
                stopped(f"bits of {ref}: {e}")


def day(a, today: str, commit=False) -> int:
    lists, records = set(), set()
    if commit:
        clean({ml.LIST, model_files.BITS_FILE, long_inputs.FILES_FILE, ANSWERS})

    kept = json.loads(a.state.read_text()) if a.state.exists() else {}
    state = copy.deepcopy(kept)
    known, d = json.loads(model_files.BITS_FILE.read_text()), ml.load()
    try:
        model_bits.hub_json(f"models/{next(m for m in d['models'] if not m.get('retired'))['base']}")
    except (OSError, ValueError, http.client.HTTPException) as e:
        print(f"Hugging Face did not answer ({type(e).__name__}: {str(e)[:160]}). Nothing was read and nothing changed; the next start asks again.")
        return 1
    well, news = True, []

    def stopped(why) -> None:
        nonlocal well
        print(f"not done: {why}")
        well = False

    if not a.dry_run:
        try:
            # A CPU record does not finish a request sent to a GPU.
            answered = {sha for (_, sha, _), checks in ml.records().items()
                        if not state.get(sha, {}).get("gpu") or "gpu" in checks}
            if brought := bring({sha: x for sha, x in state.items() if x.get("asked") and sha not in answered}):
                records.update(brought)
                n = len(brought)
                print(f"{n} answer record{'s' if n > 1 else ''} came in")
                ml.records.cache_clear()
        except Failed as e:
            stopped(e)
    ml.read_answers(d)
    d, said, read = ml.newer(d, today, known, a.raw)
    print("\n".join(said) or "no newer file")
    listed = {newer_files.ref_of(f): f["sha256"] for m in ml.load()["models"] for f in m["files"]}
    files = {newer_files.ref_of(f): f["sha256"] for m in d["models"] for f in m["files"]}
    renewed = {ref for ref, sha in listed.items() if files.get(ref, sha) != sha}
    followed = {x["ref"] for m in d["models"] if not m.get("retired") for x in m.get("follow", []) if "mac" in x["on"]}
    shas, ids = ml.mac_speeds()

    def first_runs() -> None:
        ml.first_runs(d, lambda f, day: f["sha256"] in shas or ids.get(ml.follow_id(newer_files.ref_of(f)), "") > day, today,
                      files.keys() - listed.keys(), renewed)
    first_runs()
    if not read:
        stopped("Hugging Face did not give every model; the next start asks for them again")

    pairs = [(m, p, next(f for f in m["files"] if newer_files.ref_of(f) == p["new"])) for m in d["models"] for p in m.get("beside", [])]
    waiting = []
    front_bits(d, known, stopped)
    news.extend(ml.fastest(d, today, waiting=waiting, known=known))
    timed = {f["sha256"] for _, f in waiting}
    pairs += [(m, {"new": False, "timed": True}, f) for m, f in sorted(waiting, key=lambda x: x[1]["bytes"])]
    seen = {f["sha256"] for _, _, f in pairs}
    firsts = [(m, x, f) for m in d["models"] for x in m.get("first_run", []) for f in m["files"]
              if newer_files.ref_of(f) == x["ref"] and f["sha256"] not in seen]
    pairs += sorted(firsts, key=lambda x: (not x[1]["new"], x[2]["bytes"]))
    seen |= {f["sha256"] for _, _, f in firsts}
    # a file that the Mac's week follows: its rows run what the Hub has under the name, before its answers are checked and after
    pairs += [(m, {"new": True, "follow": True}, f) for m in d["models"] for f in m["files"]
              if newer_files.ref_of(f) in renewed & followed and f["sha256"] not in seen]
    seen |= {f["sha256"] for _, _, f in pairs}
    # a file that has its usual rows again since its new content passed: its answer was not told yet
    pairs += [(m, {"new": True}, f) for m in d["models"] if not m.get("retired") for f in m["files"]
              if f["sha256"] not in seen and state.get(f["sha256"], {}).get("found") and "answer" not in state[f["sha256"]]]
    unique = {}
    for m, p, f in pairs:
        unique.setdefault(f["sha256"], (m, p, f))
    pairs = unique.values()
    asks, local = 0, False
    for m, p, f in pairs:
        one = state.setdefault(f["sha256"], {"ref": newer_files.ref_of(f), "runtime": f["runtime"], "revision": f["revision"], "found": None})
        if f["sha256"] in timed and ml.made_for_gpu(f) and not one.get("gpu"):
            one["gpu"] = True
            one.pop("asked", None)   # any earlier request was for a CPU
            one.pop("answer", None)
        if not one["found"]:
            one["found"] = today
            news.append(f"found: {m['name']}: {words(f)} " + (
                "has a faster Mac time and needs an answer check" if p.get("timed") else
                f"is newer than {newer_files.ref_of(p['old'])} at {p['old']['revision'][:12]}" if "old" in p else
                "has new content under its old name; the Mac's week follows this file and runs the new content while its answers are checked"
                if p.get("follow") else
                "has new content under its old name, and no speed of it from a Mac's GPU, which it is made for by its name; the Mac runs it once its answers are checked"
                if p.get("renewed") else
                f"{'is new' if p['new'] else 'is in the list'} and has no speed from a Mac's GPU, which it is made for by its name; it gets rows for a Mac's GPU alone"
                + "".join(f". The phones run {newer_files.ref_of(x)} as this model's own file: a person gives the new one that place with `week`"
                          for x in ml.own_files(m) if p["new"] and x is not f and newer_files.kind(x["file"]) == newer_files.kind(f["file"]))))
        if a.dry_run or one.get("asked") or not needs_answer(one, f):
            continue
        if "old" not in p or f["sha256"] in timed:      # the Mac's week takes no more of these at once, and one can be 20 GB: the others wait for the next start
            if asks == ml.FIRST_RUNS:
                continue
            asks += 1
        try:
            if path := start_check(f, one, today, a.llama_server):
                records.add(path)
                local = True
            if one.get("asked"):    # remembered at once: whatever happens below, it is not queued a second time
                kept[f["sha256"]] = {**one, "found": kept.get(f["sha256"], {}).get("found")}
                save(a.state, kept)
        except Failed as e:
            stopped(f"the answer check of {newer_files.ref_of(f)}: {e}")
    ml.records.cache_clear()
    ml.read_answers(d)
    if local:
        news.extend(ml.fastest(d, today, known=known))
    first_runs()    # a file whose new content passed has its usual rows again, and needs none of these
    for m in d["models"]:
        for x in m.get("first_run", []):
            if x.get("rows") and not x.get("late") and (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(x["rows"])).days >= NO_SPEED_DAYS:
                x["late"] = today
                one = state.setdefault(files[x["ref"]], {"ref": x["ref"], "found": x["since"]})
                if not one.get("no_speed"):
                    one["no_speed"] = today
                    news.append(f"no speed: {m['name']}: {x['ref']}: it has rows in the Mac's week since {x['rows']}, and no run gave a speed: a person "
                                "looks at the Mac's runs; its place goes to the next file")
    rows = ml.first_rows(d)
    for m in d["models"]:
        for x in m.get("first_run", []):
            if x["ref"] in rows.get(m["id"], []):
                x.setdefault("rows", today)
    for m, p, f in pairs:
        one, name = state[f["sha256"]], f"{m['name']}: {newer_files.ref_of(f)}"
        if needs_answer(one, f):
            late = one.get("asked") and (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(one["asked"])).days
            if late and late >= LATE_DAYS and not one.get("late"):
                one["late"] = today
                news.append(f"no answer: {name}: its check was queued on {one['asked']} and gave no record: a person looks at the machine that runs it")
            continue
        passed = ml.usable_in(m)(f)
        if one.get("answer") == passed:
            continue
        one["answer"] = passed
        right = f["answers"]["gpu"]["right"] if one.get("gpu") else min(x["right"] for x in f["answers"].values())
        stays, cut = "the older file runs on" if "old" in p else "it gets no row", unended(f)
        until = " until it was asked"
        if "old" not in p and newer_files.ref_of(f) in followed:
            stays, until = "the Mac's week follows this file and runs it all the same", ". To ask it"
        if not passed and any("note" in x for x in f["answers"].values()) and "gpu" not in f["answers"]:
            news.append(f"not judged: {name}: it is made for a GPU and was asked on a CPU, where {right} of {len(answer_check.QUESTIONS)} answers were right{cut}: "
                        f"that says nothing about the file; {stays}{until} on a computer with that GPU: python3 scripts/newest_files.py ask "
                        f"{f['runtime']} {newer_files.ref_of(f)} --revision {f['revision']} --sha256 {f['sha256']} --backend gpu")
            continue
        news.append(f"passed: {name}: {right} of {len(answer_check.QUESTIONS)} answers right{cut}; {where(d, m, newer_files.ref_of(f)) if 'old' in p else where_first(d, m, f)}"
                    if passed else f"did not pass: {name}: {right} of {len(answer_check.QUESTIONS)} answers right{cut}; {stays}. A person looks at "
                    + ", ".join(x["record"] for x in f["answers"].values()))
    if a.dry_run:
        print("\n".join(news))
        return 0 if well else 1
    lengths = 0
    for f in long_inputs.unread(d, ml):     # a file of the long-input lists: without its length its rows there would run nothing
        try:
            long_inputs.FILES[f["sha256"]] = context_of(f)
            lengths += 1
        except (OSError, ValueError, struct.error, IndexError, http.client.HTTPException) as e:
            stopped(f"the context length of {newer_files.ref_of(f)} was not read ({type(e).__name__}: {str(e)[:160]}): the long-input lists leave it out")

    def before_write(paths):
        lists.update(paths)
        if lengths:
            lists.add(long_inputs.FILES_FILE)
        clean(lists)

    errors = ml.store(d, known, before_write) if commit else ml.store(d, known)
    if errors:
        print("\n".join(["not done: the list was not written, and nothing below is told as news yet:", *errors, *news]))
        return 1
    if lengths:
        long_inputs.write_files()
    if news:
        with open(a.news, "a", encoding="utf-8") as out:
            out.write("".join(f"{today} {x}\n" for x in news))
        print("\n".join(news))
    save(a.state, state)
    if late_news := tell_left_out(d, today):      # last: what comes before is written whatever happens here
        with open(a.news, "a", encoding="utf-8") as out:
            out.write("".join(f"{today} {x}\n" for x in late_news))
        print("\n".join(late_news))
    if commit and (paths := changed(lists | records)):
        message = "\n".join(news + late_news) or "Update the tracked model files and their answer checks"
        if present := [path for path in paths if (ROOT / path).exists()]:
            git("add", "-N", "--", *present)
        result = git("commit", "--only", "-m", message, "--", *paths)
        sha = git("rev-parse", "HEAD").strip()
        try:
            if why := other_repository.guard(ROOT, sha + "^", sha):
                raise Failed(why)
        except Exception as e:
            git("update-ref", "HEAD", sha + "^", sha)
            git("restore", "--staged", "--", *paths)
            raise Failed(f"the commit was not made: {e}") from e
        print(result.strip())
    return 0 if well else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--install-schedule", nargs="?", const="02:00", metavar="HH:MM", help="on a Mac run daily with --commit (default 02:00)")
    mode.add_argument("--remove-schedule", action="store_true", help="remove the Mac schedule for new files")
    mode.add_argument("--commit", action="store_true", help="commit only the lists and answer records written here, without pushing")
    mode.add_argument("--dry-run", action="store_true", help="say what is new; ask, queue and write nothing")
    ap.add_argument("--raw", type=Path, default=ROOT / "results" / "raw", help="the folder of the stored runs (default: results/raw)")
    ap.add_argument("--state", type=Path, default=ROOT / "newest-files.json", help="what earlier starts did")
    ap.add_argument("--news", type=Path, default=ROOT / "newest-files-news.txt", help="the file the lines for a person are added to")
    ap.add_argument("--llama-server", default=os.environ.get("BENCH_LLAMA_SERVER", "llama-server"))
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("bits", help="read missing bits of Mac GPU fronts from the Hub")
    p = sub.add_parser("ask", help="the answer check of one file: download, ask, delete")
    p.add_argument("runtime", choices=("litert-lm", "llama.cpp", "mlx-swift"))
    p.add_argument("ref", help="ORG/REPO[/FILE]")
    p.add_argument("--revision", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--backend", choices=("cpu", "gpu"), help="default: cpu, but gpu for mlx-swift on a Mac")
    a = ap.parse_args(argv)
    if a.cmd and (a.install_schedule is not None or a.remove_schedule or a.commit):
        ap.error("the schedule and --commit are for the daily search only")
    if a.install_schedule is not None or a.remove_schedule:
        if sys.platform != "darwin":
            ap.error("the schedule needs a Mac. For Linux see docs/model-list.md")
        from cloud_week.schedule import LaunchAgent
        command = [sys.executable, str(Path(__file__).resolve()), "--commit"]
        for option, path, default in (("--state", a.state, ROOT / "newest-files.json"), ("--news", a.news, ROOT / "newest-files-news.txt"),
                                      ("--raw", a.raw, ROOT / "results/raw")):
            if path != default:
                command += [option, str(path.absolute())]
        if a.llama_server != "llama-server":
            command += ["--llama-server", a.llama_server]
        agent = LaunchAgent(command, "newest-files")
        try:
            if a.remove_schedule:
                print("Schedule removed." if agent.remove() else "There was no schedule.")
            else:
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", a.install_schedule):
                    ap.error("give a time like 02:00")
                notes = agent.install(None, *map(int, a.install_schedule.split(":")))
                print(f"New files are checked daily at {a.install_schedule}. Read {agent.log}.", *notes, sep="\n")
            return 0
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
    if a.cmd == "bits":
        known, errors = json.loads(model_files.BITS_FILE.read_text()), []
        front_bits(ml.load(), known, errors.append)
        if not a.dry_run:
            model_files.keep_bits(known)
        for error in errors:
            print(error, file=sys.stderr)
        return int(bool(errors))
    if a.cmd == "ask":
        try:
            path = ask(a.runtime, a.ref, a.revision, a.sha256, a.llama_server, a.backend)
        except Failed as e:
            print(f"no answer: {e}", file=sys.stderr)
            return 1
        print(f"{json.loads(path.read_text())['result']}: {path}")
        return 0
    with open(a.state.with_name(a.state.name + ".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another start of this command is at work: this one did nothing")
            return 1
        try:
            return day(a, datetime.datetime.now(datetime.timezone.utc).date().isoformat(), a.commit)  # the Hub's day
        except (Failed, OSError) as exc:
            print(f"newest files: {exc}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    sys.exit(main())
