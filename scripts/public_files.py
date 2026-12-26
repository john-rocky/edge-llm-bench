#!/usr/bin/env python3
"""Can anybody download the model file behind a number, and does a faster export of the same weights exist? models/public-files.tsv.

  python3 scripts/public_files.py --check              # files that a stored number ran and that have no line and no address in the lists named below (exit 1)
  python3 scripts/public_files.py --refresh            # ask the Hugging Face Hub about them and write their lines, and see which files it has replaced
  python3 scripts/public_files.py --refresh OWNER/NAME # about one repository
  python3 scripts/public_files.py --add-open           # only add lines, for the files of new numbers that a repository open to everybody has

An order between two numbers needs both files in reach of any reader (methodology/fairness-rules.md, public-file-rule), for every
runtime alike. The table has a line for each content of a file that a stored number ran, for the content that --refresh found in its place under the same name, and for
files that the next lists run.
  sha256, file      the content, and its path in the repository
  repository, revision, since   where that content can be fetched, and since when; of a content that another one has replaced, a day on which it stood there
  grade             1  anybody can fetch it: from an open repository, or from one that opens after a click on its licence
                    2  anybody can make it: `command` makes it from public inputs, and somebody who did not make it got this sha256 (`made_again`)
                    3  neither, also where a person has to approve each reader
                    test  the repository offers only test files. since is the day its page was read, known_by the publisher's words
                    ?  the records do not say which file it was
  newer_*           a newer export of the same weights for the same engine: its name, whether it is public (yes or no), the place of compute of a
                    run in turns of the two, and how many times as fast it read the prompt and replied there. Without such a run the columns stay "-"
  run_as            the model ids of records that name no repository of the Hub (Core AI, own exports), or id/file where they name another file of
                    its folder, with ", " between them
  known_by          how the file behind the records is known to be this content: its sha256, its name and day, its size, or whoever read it;
                    "the Hub" = found there in the place of an older content, before any number ran it
A record without a sha256 is found by its model id in run_as, else by its repository, its file's name and its day.

A file whose repository, revision and sha256 stand in models/tracked-models.json or in a matrices/*.files.json counts as public without a line:
scripts/model_list.py read them from the Hub without a login. The sha256 of an MLX model is one sum over its weight files where the repository has
several, and over all files that decide its replies; the Hub shows no such sum. --refresh takes the address of such a model from
models/tracked-models.json, and the line stays when that list moves to a newer revision.
"""
import argparse
import concurrent.futures
import csv
import functools
import glob
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "models", "public-files.tsv")
COLUMNS = ("sha256", "file", "repository", "revision", "since", "grade", "run_as", "known_by", "made_again", "command",
           "newer_form", "newer_public", "newer_on", "newer_prompt", "newer_reply")
FASTER = 1.05       # a newer export counts from this gain on
NOT_PUBLISHED, NOT_KNOWN = "this file is not published", "whether anybody can download this file is not known"
TEST_FILE = "its own page calls it a test file"
HUB = "https://huggingface.co/api/models/"
WEIGHTS = re.compile(r"\.(litertlm|gguf|safetensors|onnx|pte|task|tflite|bin|mlirb)$", re.I)
REPLACED = "an older file; its repository has a newer one under the same name"
NO_SUMS = "name and day: its repository shows no sums without a login"
OURS = ("own-export", "litert-local")      # the owners that our records give to files of our own; --refresh writes these lines as grade 3
NO_HUB_NAME = ("core-ai",)                 # ids that say nothing of where the file is: their lines are written by hand
AT_ONCE = 60        # lines that one --add-open writes at most
WAITS = "Some addresses of new model files wait for the next renewal."


def named_file(model_file):
    """The file that a record names, "" where it names a folder by its commit: MLX's Python package runs the snapshot of a whole repository."""
    return "" if re.fullmatch("[0-9a-f]{40}", model_file) else model_file


class Broken(Exception):
    """A table that does not say what it has to."""


def _whole(x, where):
    """Does a line say what its grade needs?"""
    said = lambda *keys: all(x[k] != "-" for k in keys)  # noqa: E731
    if x["grade"] not in ("1", "2", "3", "?", "test"):
        raise Broken(f"{where}: grade {x['grade']!r}, not 1, 2, 3, ? or test")
    if x["grade"] == "test" and not said("repository", "since", "known_by"):
        raise Broken(f"{where}: a test repository needs its name, the day and the words of its page")
    if x["grade"] == "1" and not (said("repository", "revision", "since") and (re.fullmatch("[0-9a-f]{64}", x["sha256"]) or x["known_by"].startswith(NO_SUMS))):
        raise Broken(f"{where}: grade 1 without a repository, revision, day and sha256")
    if x["grade"] == "2" and not (said("command", "made_again") and re.fullmatch("[0-9a-f]{64}", x["sha256"])):
        raise Broken(f"{where}: grade 2 without the command, the sha256 and who made the file again")
    if said("newer_prompt") or said("newer_reply"):
        if not said("newer_form", "newer_on") or x["newer_public"] not in ("yes", "no"):
            raise Broken(f"{where}: a gain without the newer export, whether it is public, and where the two ran")


@functools.lru_cache(maxsize=None)
def load(path):
    """({sha256: line}, {repository in small letters: [lines]}, {model id of run_as: line}) of the table."""
    by_sha, by_repository, by_id = {}, {}, {}
    with open(path, encoding="utf-8", newline="") as fh:
        rows = csv.DictReader(fh, delimiter="\t")
        if tuple(rows.fieldnames or ()) != COLUMNS:
            raise Broken(f"{path}: the first line has to name the columns {', '.join(COLUMNS)}")
        for n, x in enumerate(rows, 2):
            if None in x or not all(x.values()):
                raise Broken(f"{path}:{n}: an empty cell, or more or fewer cells than columns; \"-\" says that there is nothing")
            _whole(x, f"{path}:{n}")
            old = by_sha.get(x["sha256"])
            if x["sha256"] != "-" and (old is None or x["grade"] < old["grade"]):
                by_sha[x["sha256"]] = x
            by_repository.setdefault(x["repository"].lower(), []).append(x)
            for name in x["run_as"].split(", ") if x["run_as"] != "-" else ():
                if by_id.setdefault(name, x) is not x:
                    raise Broken(f"{path}:{n}: {name} stands in two lines")
    if not by_sha:      # an empty table would take every order away without a word
        raise Broken(f"{path} has no line with a sha256: git checkout -- models/public-files.tsv, or scripts/public_files.py --refresh")
    return by_sha, by_repository, by_id


def repository(model_id):
    """The Hub's part of a record's model id: "litert-community/Qwen3-0.6B/dynamic_int8" has a name of ours behind it."""
    return "/".join(model_id.split("/")[:2])


def test_file(model_id):
    """Does the repository say that its files are for testing only? A model id may name a file after the repository."""
    return any(x["grade"] == "test" for x in load(TABLE)[1].get(repository(model_id).lower(), ()))


def find(model_id, model_file, sha256, day):
    """The line of the file that a number ran, None = the table does not know it. Its sha256 alone decides where the record has one. Else the content that
    stood on the number's day in the repository under the file's name, or under a folder of that name (ONNX Runtime); an engine whose model is the whole
    repository (MLX) records no file."""
    by_sha, by_repository, by_id = load(TABLE)
    commit, model_file = model_file, named_file(model_file)
    if sha256:
        return by_sha.get(sha256)
    for name in (f"{model_id}/{os.path.basename(model_file)}", model_id):
        if name in by_id:
            return by_id[name]
    repo = repository(model_id)
    name = model_file.removeprefix(repo.replace("/", "_") + "_").lower()
    mine = [x for x in by_repository.get(repo.lower(), ()) if (not name or name in x["file"].lower().split("/")) and (x["since"] == "-" or x["since"] <= day)]
    return max(mine, key=lambda x: (x["revision"] == commit, x["since"].replace("-", "") or "0"), default=None)


def one_content(model_id, model_file, first, last):
    """The sha256 of a file that had one content in its repository from the day `first` to the day `last`, else None: also where a content of it has no day or no
    sha256 on record, where the table begins after `first`, and for a model that is a whole repository. On the day of a change it may have been either."""
    name = named_file(model_file)
    repo = repository(model_id)
    name = os.path.basename(name).lower().removeprefix(repo.replace("/", "_").lower() + "_")
    mine = sorted((x for x in load(TABLE)[1].get(repo.lower(), ()) if name and name == x["file"].lower().split("/")[-1]), key=lambda x: x["since"])
    if not mine or any("-" in (x["since"], x["sha256"]) for x in mine) or mine[0]["since"] > first:
        return None
    there = {x["sha256"] for x, after in zip(mine, [*mine[1:], None]) if x["since"] <= last and (after is None or after["since"] >= first)}
    # a content that the followed models' list has and this table does not came after the newest line, and nobody wrote down when
    there |= {sha for sha, (where, file, _) in followed(ROOT).items() if where.lower() == repo.lower() and file.lower().split("/")[-1] == name and sha not in {x["sha256"] for x in mine}}
    return there.pop() if len(there) == 1 else None


def download(repo, name, revision, sha):
    """The checksum of a file with a download address, or None for a local or incomplete entry."""
    if (isinstance(repo, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", repo)
            and repo.split("/")[0].lower() not in OURS + NO_HUB_NAME
            and isinstance(name, str) and name.strip() and name != "-"
            and isinstance(revision, str) and revision.strip() and revision != "-"
            and isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha)):
        return sha


def as_fetched(repo, revision):
    """The sum of an MLX folder as the lists fetch it: without merges.txt, which MLX does not read (scripts/prefetch_models.py). A record that ran such a
    folder names another content than the whole repository has. None where models/measured-files.json does not have the folder at that revision."""
    import measured_files
    import model_bits
    shas = {name: entry["sha256"] for name, entry in measured_files.names_at(repo, revision).items() if name != "merges.txt"}
    try:
        return model_bits.content_key({name: shas[name] for name in model_bits.mlx_shards(shas) + [n for n in model_bits.MLX_SIDE_FILES if n in shas]})
    except ValueError:
        return None


@functools.cache
def followed(root):
    """{sha256: (repository, file or "-" for a whole repository, revision)} of the files of the models in models/tracked-models.json; an MLX folder also
    under its sum as the lists fetch it."""
    path, found = os.path.join(root, "models", "tracked-models.json"), {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            models = json.load(fh).get("models", [])
        for item in (x for m in models for f in m.get("files", ()) for x in (f, f.get("earlier")) if x):
            repo, name, revision = item.get("repo"), item.get("file"), item.get("revision")
            if sha := download(repo, name or "the whole repository", revision, item.get("sha256")):
                found[sha] = repo, name or "-", revision
                if not name and (fetched := item.get("fetched_sha256") or as_fetched(repo, revision)):
                    found.setdefault(fetched, (repo, "-", revision))
    return found


@functools.cache
def listed(root):
    """The files the lists download, including the files beside an ExecuTorch model in the same repository, and those of the followed models."""
    found = set(followed(root))
    for path in glob.glob(os.path.join(root, "matrices", "*.files.json")):
        with open(path, encoding="utf-8") as fh:
            lists = json.load(fh)
        for model, files in lists.items():
            for name, item in files.items():
                repo, revision = item.get("repo", model), item.get("revision")
                for part in (item, item.get("tokenizer"), item.get("how")):
                    if part and (sha := download(repo, part.get("file", name), revision, part.get("sha256"))):
                        found.add(sha)
    return found


@functools.cache
def android_downloads(folder):
    """The model files that this session's Android jobs took from the Hub. A local copy has no Hub address."""
    found = set()
    for path in glob.glob(os.path.join(glob.escape(folder), "ddp", "plan-*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                jobs = json.load(fh)["jobs"]
            for job in jobs:
                for cell in job.get("cells") or [job]:
                    for item in cell["push"]:
                        hub = item.get("hub") or {}
                        if item["kind"] == "model" and (sha := download(hub.get("repo"), hub.get("file"), hub.get("revision"), item.get("sha256"))):
                            found.add(sha)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue    # a missing or damaged plan cannot vouch for a file
    return found


def phone_file(source, record):
    """The checksum of the model downloaded for a lab record, or None without a matching download."""
    lab = (record.get("conditions") or {}).get("ddp") or {}
    sha = (record.get("model") or {}).get("sha256")
    if not lab:
        return None
    if lab.get("modelSha256"):     # the iPhone keeps the list of downloads in the record itself
        sha = sha or lab["modelSha256"]
        for item in lab.get("modelFiles") or []:
            if isinstance(item, dict) and sha == lab["modelSha256"] == item.get("sha256"):
                return download(item.get("repo"), item.get("file"), item.get("revision"), sha)
    elif sha and sha in android_downloads(os.path.dirname(os.path.dirname(source))):
        return sha
    return None


def mac_access(line):
    """Why a checked Mac file has no public download, or "" when the session gives one."""
    repo, revision, sha = (line.get(k) for k in ("repo", "revision", "sha256"))
    name = line.get("file")
    if name == "":
        name = "the whole repository"
    if (not download(repo, name, revision, sha) or not re.fullmatch("[0-9a-f]{40}", revision)
            or repo.split("/")[0].lower() in ("own", "local")):
        return NOT_KNOWN
    by_sha, by_repo, _ = load(TABLE)
    there = by_repo.get(repo.lower(), ())
    if ((by_sha.get(sha) or {}).get("grade") == "3"
            or any(x["revision"] == revision and x["grade"] == "3" for x in there)
            or there and all(x["grade"] == "3" for x in there)):
        return NOT_PUBLISHED
    return ""


def not_public(model_id, model_file, sha256, day, downloads=(), checked=None):
    """Why a number's file is not offered for use, in words for a reader. An empty string means anybody can fetch or make it for use."""
    if test_file(model_id):
        return TEST_FILE
    grades = set()
    for sha in (sha256 or "").split(" / "):
        if checked and sha in checked:
            why = checked[sha]
            grades.add("3" if why == NOT_PUBLISHED else "?" if why else "1")
            continue
        line = find(model_id, model_file, sha, day)
        if line:
            grades.add(line["grade"])
        elif not sha or (sha not in listed(ROOT) and sha not in downloads):
            grades.add("?")
    return NOT_PUBLISHED if "3" in grades else NOT_KNOWN if "?" in grades else ""


def replaced(model_id, model_file, sha256, day):
    """What a reader is told of a number whose file has another content by now in its repository, under the same name; "" = nothing. This note appears once
    the newer file has been seen on Hugging Face (--refresh). Of two contents of one day the table does not say which is the newer one."""
    for s in (sha256 or "").split(" / "):
        x = find(model_id, model_file, s, day)
        if x and x["grade"] == "1":
            there = load(TABLE)[1][x["repository"].lower()]
            same = [y for y in there if y["sha256"] == x["sha256"]]      # one content can stand under two names: the record's own name counts
            same = [y for y in same if _named(x["repository"], named_file(model_file), y["file"])] or same
            if all(y["sha256"] not in _newest(there, y["file"]) for y in same):
                return REPLACED
    return ""


def _newest(lines, file):
    """{sha256} of the last day on which one path of a repository got a new content."""
    mine = [x for x in lines if x["file"] == file]
    return {x["sha256"] for x in mine if x["since"] == max(x["since"] for x in mine)}


def older_export(model_id, model_file, sha256, day, place):
    """What a reader is told of a number whose file is an older export, "" = nothing: a run in turns at this place of compute has to have shown that
    a newer export of the same weights is more than 5 % faster."""
    for s in (sha256 or "").split(" / "):
        x = find(model_id, model_file, s, day)
        if x and x["newer_on"] == place and max(float(x[k]) if x[k] != "-" else 0 for k in ("newer_prompt", "newer_reply")) > FASTER:
            return "an older export of this model" + (
                "" if x["newer_public"] == "yes" else "; a newer export of the same weights ran faster in our trial and is not published")
    return ""


def _get(url):
    """(the JSON answer or None where there is nothing for us, the next page's address or "")."""
    for wait in (2, 5, 20, 60, 60, 0):
        try:
            with urllib.request.urlopen(url, timeout=60) as answer:
                link = answer.headers.get("Link") or ""
                return json.load(answer), link.split(";")[0].strip("<> ") if 'rel="next"' in link else ""
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                return None, ""
            if e.code == 429:       # so many calls in five minutes, for each address: the answer says how many seconds are left
                left = re.search(r"\bt=(\d+)", e.headers.get("ratelimit") or "")
                wait = int(left[1]) + 1 if left else 60
        except (OSError, ValueError):
            pass
        time.sleep(wait)
    raise SystemExit(f"{url}: no answer")


def _pages(url):
    out = []
    while url:
        got, url = _get(url)
        out += got or []
    return out


def _contents(repo, revision, expand=False):
    """[(path, sha256, the day and the revision that brought the content; both "" without expand)] of the weights files at one revision."""
    out = []
    for f in _pages(f"{HUB}{repo}/tree/{revision}?recursive=true" + ("&expand=true" if expand else "")):
        sha, last = (f.get("lfs") or {}).get("oid"), f.get("lastCommit") or {}
        if sha and WEIGHTS.search(f["path"]):
            # who has not signed in sees stars in place of the sums of a repository that asks for it
            out.append((f["path"], sha if re.fullmatch("[0-9a-f]{64}", sha) else "-", last.get("date", "")[:10], last.get("id", "")))
    return out


def _named(repo, model_file, path):
    """Is a path of a repository the file, or in the folder, that a record names? A record without a name ran the whole repository."""
    name = model_file.removeprefix(repo.replace("/", "_") + "_").lower()
    return name in path.lower().split("/") if name else path.endswith(".safetensors")


def history(repo, wanted):
    """What a repository of the Hub has and, where that does not answer for every file of `wanted`, all that it ever had: (its gate: False, "auto" or
    "manual"; None = nobody can see it, [(path, sha256, day, revision)] in the order of time)."""
    info, _ = _get(HUB + repo) if repo.split("/")[0] not in OURS else (None, "")
    if info is None or info.get("private"):
        return None, []
    now = _contents(repo, "main", expand=True)
    if now and all(c[1] == "-" for c in now):
        return info.get("gated"), now

    def settled(model_id, name, sha, day):
        return any(sha == c[1] if sha else _named(repo, name, c[0]) for c in now) and (
            sha or all(c[2] <= day for c in now if _named(repo, name, c[0])))      # replaced after the first run: which content was it?
    if all(settled(*w) for w in wanted):
        return info.get("gated"), sorted(now, key=lambda c: c[2])
    commits, out, last = _pages(f"{HUB}{repo}/commits/main?limit=100")[::-1], [], {}
    have, first = {c[1] for c in now}, min(day for *_, day in wanted)
    if all(sha in have for _, _, sha, _ in wanted if sha):      # only what stood there on the first day, and since
        commits = commits[max((n for n, c in enumerate(commits) if c["date"][:10] < first), default=0):]
    for commit in commits:
        for path, sha, *_ in _contents(repo, commit["id"]):
            if last.get(path) != sha:
                last[path] = sha
                out.append((path, sha, commit["date"][:10], commit["id"]))
    since = {c[:2]: c[2:] for c in now}     # a content that is still there says itself when it came
    return info.get("gated"), [(*c[:2], *min(c[2:], since.get(c[:2], c[2:]))) for c in out]


def ran(summary):
    """{(model id, file, sha256): the first day} of every number with a reply speed in the summary."""
    out = {}
    with open(summary, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["decode_tps"] and not r["runtime"].startswith("apple-foundation"):
                key = r["model_id"], named_file(r["model_file"]), r.get("model_sha256") or ""
                out[key] = min(out.get(key, "9"), r["timestamp"][:10])
    return out


def day_of(repo, revision):
    """The day of a commit of a repository, "" where the Hub does not say it."""
    said, _ = _get(f"{HUB}{repo}/commits/{revision}?limit=1")
    return said[0]["date"][:10] if said else ""


def lines_of(repo, wanted, found):
    """The table's lines for what ran from one repository. wanted: [(model id, file, sha256, first day)]; found: history(repo)."""
    gate, contents = found
    grade, out = "3" if gate in (None, "manual") else "1", []
    empty = dict.fromkeys(COLUMNS, "-")
    for model_id, name, sha, day in wanted:
        no_sums = bool(contents) and all(c[1] == "-" for c in contents)
        by_name = [c for c in contents if _named(repo, name, c[0])]
        mine = [c for c in contents if c[1] == sha][:1] if sha and not no_sums else by_name
        known = "sha256" if sha else "name and day"
        if no_sums:     # nothing in the repository has changed since before the first run: it is the file of that name
            sure = [c for c in by_name if c[2] <= day]
            path, _, since, rev = sure[0] if sure else (name or "-", "", "-", "-")
            out.append(dict(empty, sha256=sha or "-", file=path, repository=repo, since=since, revision=rev, grade=grade if sure or grade == "3" else "?", known_by=NO_SUMS))
            continue
        out += [dict(empty, sha256=s, file=path, repository=repo, revision=rev, since=since, grade=grade, known_by=known) for path, s, since, rev in mine]
        at = followed(ROOT).get(sha)
        if not mine and at and at[0].lower() == repo.lower() and grade == "1" and (since := day_of(repo, at[2])):
            out.append(dict(empty, sha256=sha, file=at[1], repository=repo, revision=at[2], since=since, grade=grade, known_by="models/tracked-models.json"))
            continue
        if not mine:    # "not published" can be said of a file with weights alone: a record that names a settings file (ONNX Runtime's genai_config.json) does not say what it ran
            told = sha or WEIGHTS.search(name) or gate is None
            out.append(dict(empty, sha256=sha or "-", file=name or "-", repository="-" if repo.split("/")[0] in OURS else repo, grade="3" if told else "?",
                            run_as="-" if sha else model_id, known_by=known))
    return out


def open_lines(files):
    """The lines, one repository after the other, of the files that stand under their sha256 in a repository that everybody can open, without a login or a
    click on a licence. files: [(model id, file, sha256, first day)] without a line. A file that has left the main branch, and one that not everybody can
    get, are left out without a word: the name of such a repository may not be public. None = a repository gave no answer."""
    groups = {}
    for model_id, name, sha, _ in files:
        repo = repository(model_id)
        if re.fullmatch("[0-9a-f]{64}", sha) and re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", repo, re.ASCII) and repo.split("/")[0] not in OURS + NO_HUB_NAME:
            groups.setdefault(repo, {})[sha] = name
    for repo, wanted in sorted(groups.items()):
        there = {}
        try:
            info, _ = _get(HUB + repo)
            contents = _contents(repo, "main", expand=True) if info and info.get("private") is False and info.get("gated") is False else ()
        except SystemExit:      # the others are asked all the same
            yield None
            continue
        for path, sha, since, revision in contents:
            if sha in wanted and since and revision and (sha not in there or _named(repo, wanted[sha], path)):      # the record's own name of two
                there[sha] = dict(dict.fromkeys(COLUMNS, "-"), sha256=sha, file=path, repository=repo, revision=revision, since=since, grade="1", known_by="sha256")
        yield list(there.values())


def put_in(path, new):
    """Write lines into their places. Every line that stands there stays as it is, and a reader finds the old or the new table, never half of one."""
    place = lambda x: (x["repository"].lower(), x["file"].lower(), x["since"], x["sha256"])    # noqa: E731 - as write() sorts
    with open(path, encoding="utf-8", newline="") as fh:
        head, *lines = fh
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if len(list(csv.DictReader(lines, COLUMNS, delimiter="\t"))) != len(lines):
        raise Broken(f"{path}: a blank line, or a line break inside a cell")
    for x in new:
        said = io.StringIO()
        csv.DictWriter(said, COLUMNS, delimiter="\t", lineterminator="\n").writerow(x)
        at = next((n for n, there in enumerate(csv.DictReader(lines, COLUMNS, delimiter="\t")) if place(there) > place(x)), len(lines))
        lines.insert(at, said.getvalue())
    with open(path + ".new", "w", encoding="utf-8", newline="") as fh:
        fh.write("".join([head, *lines]))
    os.replace(path + ".new", path)


def put_since(lines, contents):
    """Lines for the contents that a repository has today in the place of those in its lines. contents: _contents(repo, "main", expand=True)."""
    out = []
    for path, sha, since, rev in contents:
        mine = [x for x in lines if x["file"] == path and x["grade"] == "1"]
        if mine and sha != "-" and "-" not in {x["sha256"] for x in mine} and sha not in _newest(mine, path):
            out.append(dict(dict.fromkeys(COLUMNS, "-"), sha256=sha, file=path, repository=mine[0]["repository"], revision=rev, since=since, grade="1", known_by="the Hub"))
    return out


def write(path, lines):
    reached = [x for x in lines if x["grade"] in ("1", "2")]
    open_to_all, named = {x["sha256"] for x in reached}, {name for x in reached for name in x["run_as"].split(", ")} - {"-"}
    keep = {}
    for x in lines:     # one content that nobody can get has one line, whatever names it was run under, and none where it is public in another place
        if x["grade"] in ("3", "?") and x["run_as"] in named:
            continue    # the record's name says "own-export", and a line says where that very file can be fetched
        if x["grade"] != "3" or x["sha256"] == "-":
            keep[tuple(x[k] for k in COLUMNS)] = x
        elif x["sha256"] not in open_to_all:
            keep.setdefault(x["sha256"], x)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        out = csv.DictWriter(fh, COLUMNS, delimiter="\t", lineterminator="\n")
        out.writeheader()
        out.writerows(sorted(keep.values(), key=lambda x: (x["repository"].lower(), x["file"].lower(), x["since"], x["sha256"])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--refresh", nargs="?", const="", metavar="OWNER/NAME")
    ap.add_argument("--add-open", action="store_true")
    ap.add_argument("--summary", default=os.path.join(ROOT, "results", "summary", "device-runs.csv"))
    args = ap.parse_args(argv)
    if [args.check, args.refresh is not None, args.add_open].count(True) != 1:
        ap.error("one of --check, --refresh and --add-open")
    files = ran(args.summary)
    missing = [(*k, day) for k, day in sorted(files.items()) if not os.path.exists(TABLE) or find(*k, day) is None]
    if args.check:
        unknown = [m for m in missing if m[2] not in listed(ROOT)]
        for model_id, name, sha, day in unknown:
            print(f"no line: {model_id} {name or '(the repository)'} {sha[:12] or 'no sha256'} (first run {day})")
        by_list = len(missing) - len(unknown)
        print(f"{len(files) - len(unknown)} of {len(files)} files that a number ran have a line in {os.path.relpath(TABLE, ROOT)}"
              + (f" or, {by_list} of them, an address in models/tracked-models.json or matrices/" if by_list else ""))
        return 1 if unknown else 0
    old = [x for some in load(TABLE)[1].values() for x in some] if os.path.exists(TABLE) else []
    if args.add_open:
        wanted, done, waits = [m for m in missing if m[2] not in listed(ROOT)], set(), False
        for new in open_lines(wanted):
            waits |= new is None
            if new := (new or [])[:AT_ONCE - len(done)]:
                put_in(TABLE, new)
                done |= {x["sha256"] for x in new}
        left = len({m[:3] for m in wanted if m[2] not in done})
        if waits:
            print(WAITS)
        elif left:
            print(f"{left} file{'s' * (left > 1)} of new numbers without an open address")
        return 0
    groups = {}
    for m in missing if not args.refresh else [(*k, day) for k, day in files.items() if repository(k[0]) == args.refresh]:
        if m[0].split("/")[0] not in NO_HUB_NAME:
            groups.setdefault(repository(m[0]), []).append(m)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for done in concurrent.futures.as_completed([pool.submit(lambda g: lines_of(*g, history(*g)), g) for g in groups.items()]):
            old += done.result()
            write(TABLE, old)       # a run that is cut off goes on where it stopped
        there = {}
        for x in old:
            if x["grade"] == "1" and args.refresh in ("", x["repository"]):
                there.setdefault(x["repository"], []).append(x)
        new = [x for some in pool.map(lambda r: put_since(there[r], _contents(r, "main", expand=True)), there) for x in some]
    write(TABLE, old + new)
    for x in new:
        print(f"replaced on {x['since']}: {x['repository']} {x['file']}, now {x['sha256'][:12]}")
    print(f"{len(old + new)} lines in {os.path.relpath(TABLE, ROOT)}; asked about {len(groups.keys() | there.keys())} repositories")
    return 0


if __name__ == "__main__":
    sys.exit(main())
