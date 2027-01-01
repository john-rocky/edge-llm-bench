"""What stands stored about the answers of a model file of the page: how many of the four short questions it answered rightly,
and of the school maths questions, where those were counted.

scripts/answer_check.py asks a file four questions with one right answer each, once, on a computer, and keeps the whole
answers in results/answer-check. Nothing is asked here. Which record counts for a content, and what is right, is
model_list.py's and answer_check.py's to say, so the page and the list of models cannot differ.

Each file in results/school-maths/DATE/*.jsonl has one line. It names the model file (ref, sha256), engine,
machine, questions and prompt. In question order, said holds the numbers read by scripts/gsm8k_answer.py
("" for no number) and right holds a 1 for each correct answer and a 0 for each wrong one. The test compares
said with the public answers and scores every entry in cut_replies (counting from 0) as wrong.
./bench answers keeps the full replies in a work file on the computer that asked.
"""
import functools
import json
import math
import os
import re

import answer_check
import right_answers
from right_answers import GAP_WORDS, RARE, comparable, comparison_count, gap, is_full, reply_room, room_words  # noqa: F401  (also for the page and ./bench answers)
import model_list
import public_files
import school_maths as maths
from names import model_name, own_build, repo_of, same_version
from records import ROOT

STORED = ("results/answer-check", right_answers.FOLDER)     # what this module reads; cloud-week.yml checks both out
RUNTIMES = {"mlx-lm": "mlx-swift", "mlx-vlm": "mlx-swift", "litert-lm-python": "litert-lm", "core-ai-ane": "core-ai"}
FOLDERS = ("mlx-swift", "core-ai")     # their files are folders: a run names no content for them that a check could be held against
PROGRAMS = {"litert-lm": "LiteRT-LM", "mlx-lm": "MLX's Python package", "mlx-vlm": "the Python package mlx-vlm"}
PROGRAMS.update({"executorch": "ExecuTorch", "onnxruntime-genai": "ONNX Runtime GenAI"})


@functools.lru_cache(None)
def checked():
    """{runtime: [a checked content]}: its names, its hash and the answer that counts, one for each processor it was asked on."""
    out = {}
    for ref, sha, runtime in model_list.records():
        found = out.setdefault(runtime, {}).setdefault(sha, {"sha256": sha, "runtime": runtime, "refs": []})
        found["refs"].append(ref)
    for runtime, found in out.items():
        for one in found.values():
            one["answers"] = model_list.stored_answers(one)
    return {runtime: list(found.values()) for runtime, found in out.items()}


def _name(ref):
    """ORG/REPO[/folder]/FILE -> what a run knows of it: the repository and the file's own name."""
    repo = repo_of(ref)
    return repo.lower(), os.path.basename(ref[len(repo) + 1:]).lower()


def _record(line, content):
    """The record for this line's processor, falling back to the CPU and then the first stored answer."""
    answers = content["answers"]
    return _load((answers.get(line["processor"].lower()) or answers.get("cpu") or next(iter(answers.values())))["record"])


@functools.lru_cache(None)
def _load(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return dict(json.load(fh), path=path)


def _newest(line, contents):
    return max((_record(line, c) for c in contents), key=lambda r: (r["date"], r["path"]))


def stored():
    """Does this copy of the bench hold the answer checks at all? A sparse one may not, and then no file can be called unchecked."""
    return bool(checked())


def _runtime(line):
    arm = next((arm for arm in (*RUNTIMES, *answer_check.CPU_ASK, *checked()) if line["arm"] == arm or line["arm"].startswith(arm + "-")), line["arm"])
    return RUNTIMES.get(arm, arm)


def _match(line, contents):
    """-> (the contents that are this line's file, the ones that have its name, whether a checksum or revision identifies it)."""
    sha, name = line["current"]["sha256"], (line["repo"].lower(), line["file"].lower())
    named = [c for c in contents if name in map(_name, c["refs"])]
    runtime = _runtime(line)
    if runtime == "mlx-swift":
        revisions, hashes = _revisions(line), contents_of(line)
        revision = next(iter(revisions)) if len(revisions) == 1 else ""
        keys = {content_key(line, h) for h in hashes} - {None}
        matched = [c for c in contents if c["sha256"] in hashes or any(
            model_list.mlx_content(repo_of(ref), c["sha256"]) in keys or
            revision and model_list.mlx_content(repo_of(ref), c["sha256"], revision) == (name[0], revision, "")
            for ref in c["refs"])]
        if matched or revisions:
            return matched, named, True
    # a folder and a file in several parts have a hash of their own kind in the checks, and a line may hold several contents
    sure = bool(sha) and " / " not in sha and runtime not in FOLDERS and not re.search(r"-of-\d{5}\.gguf$", line["file"])
    return [c for c in contents if c["sha256"] == sha] if sure else named, named, sure


BY_NAME = "matched by the file's name, not by its content"


def of(line):
    """-> {right: "4 of 4 right" or "not checked", notes: what a reader has to know of it, other: which other file of the model was
    asked, record: the record or None}. The check of another file, or of another content under this file's name, is named as
    that and never taken over."""
    contents = checked().get(_runtime(line), [])
    mine, named, sure = _match(line, contents)
    said = {"right": "not checked", "notes": [], "other": "", "record": None}
    if mine:
        record = _newest(line, mine)
        return {**said, "right": words(record), "notes": _notes(record, line, sure), "record": record}
    if named:
        record = _newest(line, named)
        return {**said, "notes": [f"another version of this file was checked: {words(record)}"]}
    others = [c for c in contents if any(_model(ref) == line["model"] for ref in c["refs"])]
    if others:
        first = min(others, key=lambda c: (repo_of(c["refs"][0]).lower() != line["repo"].lower(), c["refs"][0]))
        said["other"] = (f"another file of this model was: {first['refs'][0]}, {words(_record(line, first))}"
                         + (f"; and {len(others) - 1} more" if len(others) > 1 else ""))
    return said


def counted():
    """{runtime: [a counted content]} from results/school-maths, in the form of checked()."""
    return right_answers.counted(ROOT)


counted.cache_clear = right_answers.counted.cache_clear


def contents_of(line):
    ran = _hashes(line["current"])
    if not line["arm"].startswith("onnxruntime-genai"):
        return ran
    rows = line["current"].get("rows") or ()
    opened = [part for row in rows for part in row.get("_opened_files") or row.get("_opened") or ()]
    revisions = {row.get(k) for row in rows for k in ("_revision", "_hf_revision")}
    return {right_answers.folder_of(h, revisions, opened, line.get("file")) for h in ran}


def _hashes(point):
    """The sha256 of the content that this number ran: the record's own, or the files that every one of its counted runs opened; none where a run does not say it."""
    if point["sha256"]:
        return {point["sha256"]}
    opened = [set(run.get("_opened") or ()) for run in point.get("rows") or []]
    return set.intersection(*opened) if opened else set()


def _revisions(line):
    return {rev for rev in (line.get("file"), *(row.get("_revision") for row in line["current"].get("rows") or ()))
            if re.fullmatch("[0-9a-f]{40}", rev or "")}


def content_key(line, sha):
    """The identity of a checksum from a speed, using its measured commit where it says one."""
    if _runtime(line) != "mlx-swift":
        return sha
    revisions = _revisions(line)
    if len(revisions) > 1:
        return None
    keys = {model_list.mlx_content(line["repo"], part, next(iter(revisions), "")) for part in sha.split(" / ")}
    return keys.pop() if len(keys) == 1 else None


def not_asked(model):
    """Why no file of this model is asked for right answers (right_answers.not_asked), or None."""
    return right_answers.not_asked(ROOT, model)


def count(line):
    """The count of the school maths questions for this line's file -> {right, of, notes, record}, or None. Of several, the one by the
    program's newest version, and of one version the one of all questions. A count belongs to a content: it joins a speed by its
    checksum or the shared pin of an MLX folder and its weights. A model that is not asked shows none, also where one is stored."""
    runtime = _runtime(line)
    if line.get("unavailable") or not_asked(line["model"]):
        return None
    ran = contents_of(line)
    if runtime == "mlx-swift":
        keys = {content_key(line, sha) for sha in ran} - {None}
        mine = [c for c in counted().get(runtime, []) if model_list.mlx_content(repo_of(c["refs"][0]), c["sha256"]) in keys]
    else:
        mine = [c for c in counted().get(runtime, []) if c["sha256"] in ran]
    if not (record := right_answers.newest(mine)):
        return None
    right = record["right"][:maths.COUNT]
    cut = sum(i < maths.COUNT for i in record["cut_replies"]) if is_full(record) else record.get("cut", 0)
    return {"right": right.count("1"), "of": len(right), "cut": cut, "notes": _notes(record, line, True), "record": record}


def counted_by_name(line):
    """Was a file with this line's name counted? For the words at an empty place only."""
    return any((line["repo"].lower(), line["file"].lower()) == _name(ref) for c in counted().get(_runtime(line), []) for ref in c["refs"])


def binomial_bound(k, n, tail, upper):
    """One exact binomial limit, found by inverting the lower tail."""
    end = k if upper else k - 1
    if end < 0 or end == n:
        return float(upper)
    terms = [math.log(math.comb(n, i)) for i in range(end + 1)]
    target = tail if upper else 1 - tail
    lo, hi = 0.0, 1.0
    for _ in range(40):
        p = (lo + hi) / 2
        log_p, log_other = math.log(p), math.log1p(-p)
        cdf = math.fsum(math.exp(term + i * log_p + (n - i) * log_other) for i, term in enumerate(terms))
        if cdf > target:
            lo = p
        else:
            hi = p
    return hi if upper else lo


def no_difference(first, second, n):
    """Simultaneous exact binomial bounds for the two discordant shares, with Bonferroni coverage."""
    tail = RARE / 4
    lower = 100 * (binomial_bound(first, n, tail, False) - binomial_bound(second, n, tail, True))
    upper = 100 * (binomial_bound(first, n, tail, True) - binomial_bound(second, n, tail, False))
    return (f"no difference was seen (95 % interval for the first minus the second, "
            f"{lower:+.1f} to {upper:+.1f} percentage points)")


def counts(cells):
    """Every count of a row's files. Whether two of them can be compared is asked for each pair (comparable)."""
    return {rt: one for rt, line in cells.items() if (one := count(line))}


def identity(line):
    """A measured content, or the repository and file where no content is known."""
    p = line["current"]
    sha = p["sha256"]
    if not sha:
        a = p["a"]
        item = public_files.find(a["model_id"], a["model_file"], "", a["date"])
        sha = item and item["sha256"]
    if sha and sha != "-":
        return content_key(line, sha) or sha
    return line["repo"], line["file"]


@functools.lru_cache(None)
def _model(ref):
    if ref.endswith(".pte"):
        for f in right_answers.cpu_files(ROOT):
            if model_list.ref_of(f) == ref:
                return model_name(f["tokenizer"]["repo"])
    repo = repo_of(ref)
    return model_name(repo, ref[len(repo) + 1:])


def rights(model):
    """The right (1) and wrong (0) answers of each counted file of a model, of every runtime."""
    return [c["record"]["right"] for group in counted().values() for c in group if any(_model(ref) == model for ref in c["refs"])]


def words(record):
    """'4 of 4 right'; '3 of 4 right, 1 cut at the token limit'; '4 of 4 right, 1 without an end'."""
    if record.get("error"):
        return "no answer, it did not run"
    out = f"{answer_check.right(record)} of {len(answer_check.QUESTIONS)} right"
    cut = sum(answer_check.was_cut(record, x, want) for x, (_, want) in zip(record["answers"], answer_check.QUESTIONS))
    return out + (f", {cut} {'cut at the token limit' if answer_check.verdict(record) == 'cut' else 'without an end'}" if cut else "")


def version(record):
    """The program that asked, as the record names it -> (its name, its version)."""
    program = (record.get("engine") or "").split(" ")[0]
    return PROGRAMS.get(program, program), right_answers.version(record)


def _notes(record, line, sure):
    return [*filter(None, [_program(record, line["current"])]), *([] if sure else [BY_NAME])]


def _program(record, point):
    """Where the check was not asked with the program and version that was timed: with which."""
    program, number = version(record)
    if record["runtime"] == "mlx-swift" and not point["arm"].startswith((record.get("engine") or "mlx-lm").split()[0]):
        return f"asked with {program} {number}, not with the program timed here"
    if own_build(point["engine"]) or not same_version(point["engine"], number) and number not in point["engine"].split():
        return f"asked with {program} {number}, another version than the one timed here"
    return ""


def wrong(record, letters=80):
    """[(question, what the file said to it)] of the answers that are not right, without the thought, cut to so many letters."""
    out = []
    for x, (_, want) in zip(record.get("answers") or [], answer_check.QUESTIONS):
        if not answer_check.judge(x["text"], want):
            said = " ".join(re.split(answer_check.THOUGHT_END, x["text"])[-1].split()).rstrip(".")
            out.append((x["question"], said[:letters] + ("…" if len(said) > letters else "")))
    return out
