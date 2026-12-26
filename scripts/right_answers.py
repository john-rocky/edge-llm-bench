"""The stored counts of right answers (results/school-maths), the models that are not asked, and the exact test of two files on the same questions."""
import csv
import functools
import glob
import json
import math
import os
import re

FOLDER = "results/school-maths"
NOT_ASKED = "models/not-asked.tsv"
RARE = 0.05
FIRST, FEW = 300, 60      # so many questions each file is asked first (school_maths.COUNT); with fewer right than this a count tells no two files apart
GAP_WORDS = ("a gap that chance alone would rarely give", "too close to tell apart")


def _maths():
    """Loaded on use: it brings the programs that ask a model, and the nightly jobs only read tables."""
    import school_maths
    return school_maths


@functools.lru_cache(None)
def counted(root):
    """{runtime: [a counted content]} from results/school-maths, one entry per stored count."""
    out = {}
    for path in sorted(glob.glob(os.path.join(root, FOLDER, "*", "*.jsonl"))):
        with open(path, encoding="utf-8") as fh:
            record = dict(json.loads(fh.readline()), path=os.path.relpath(path, root))
        out.setdefault(record["runtime"], []).append({"sha256": record["sha256"], "refs": [record["ref"]], "record": record})
    return out


def _one_model(name):
    from fastest_forms import one_model
    return one_model(name.split(" (")[0])


@functools.lru_cache(None)
def not_asked_lines(root):
    """The lines of models/not-asked.tsv: model, job, page, words, read_on."""
    path = os.path.join(root, NOT_ASKED)
    if not os.path.isfile(path):
        return ()
    with open(path, encoding="utf-8") as fh:
        return tuple(csv.DictReader((line for line in fh if not line.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE))


def one_job_tags(info):
    """What on a model's page on the Hub can mean that it is made for one other job than answering questions in text, in words; "" without such a tag.
    It is no proof: "ocr" stands on MiniCPM-V, which answers questions too, and T5, made for any text task, has translation as its task on the Hub."""
    tags = info.get("tags") or ()
    task = info.get("pipeline_tag") == "translation"
    return " and ".join([*["the task translation"] * task, *(f"the tag {tag}" for tag in ("translation", "ocr") if tag in tags and not (task and tag == "translation"))])


@functools.lru_cache(None)
def not_asked(root, model):
    """Why the files of a model are not asked, by its name or its id: its line of models/not-asked.tsv with "why" and "says", or None where they are.
    The one place that decides it, for every file and every runtime of the model alike."""
    if not (lines := not_asked_lines(root)):
        return None
    with open(os.path.join(root, "models", "tracked-models.json"), encoding="utf-8") as fh:
        names = {m["id"]: m["name"] for m in json.load(fh)["models"]}
    for line in lines:
        if _one_model(model) in (_one_model(line["model"]), _one_model(names.get(line["model"], line["model"]))):
            return dict(line, why=f"not asked: made for {line['job']}",
                        says=f"The questions are school maths in text. The publisher says what this model is for: “{line['words']}”")
    return None


def of_folder(root, repo, sha, revision=""):
    """The counted contents that are an MLX folder: a count names the sum over the folder or that of its weights."""
    import model_list
    key = model_list.mlx_content(repo, sha, revision)
    return [c for c in counted(root).get("mlx-swift", ()) if key and model_list.mlx_content("/".join(c["refs"][0].split("/")[:2]), c["sha256"]) == key]


def version(record):
    """The program that asked, as the record names it: its version, "b13368" for a build of llama.cpp."""
    engine = record.get("engine") or ""
    build = re.search(r"\(build (\d+)", engine)
    number = re.search(r"\d+(?:\.\d+)+", engine)
    return f"b{build[1]}" if build else number[0] if number else ""


def is_full(record):
    return len(record["right"]) == _maths().ALL


def few(right):
    """Does a string of right (1) and wrong (0) answers have a smaller share right than FEW of FIRST?"""
    return right.count("1") * FIRST < FEW * len(right)


def newest(contents):
    """The record that counts: by the program's newest version, of one version the one of all questions, and of these one asked question
    by question; None without one."""
    return max((c["record"] for c in contents), default=None,
               key=lambda r: (tuple(map(int, re.findall(r"\d+", version(r)))), is_full(r), r.get("how") == _maths().HOW, r["date"], r["path"]))


def comparable(one, two):
    """Were two files asked the same questions with the same token limit? A file that holds less than the limit is asked with the room it has."""
    if one.get("token_limit") != two.get("token_limit"):
        return False
    if is_full(one) == is_full(two):
        return one.get("questions") == two.get("questions")
    return all(r.get("questions") == _maths().question_info(len(r["right"])) for r in (one, two))


def reply_room(record):
    """The room a reply had: "2,048 tokens for the reply", or less where the file itself sets it."""
    return record.get("room") or f"{record['token_limit']:,} tokens for the reply"


def not_ended(record, n):
    """How many of the first n replies had not ended by themselves."""
    return sum(i < n for i in record["cut_replies"]) if "cut_replies" in record else record.get("cut", 0)


def room_words(one, two, names, n):
    """For the words about two counts whose files had different room for a reply: both rooms, and the replies that had not ended."""
    if reply_room(one) == reply_room(two):
        return ""
    each = "; ".join(f"{name} {reply_room(r)}, {not_ended(r, n)} of {n:,} replies had not ended" for name, r in zip(names, (one, two)))
    return f"the files had different room for a reply ({each}), and each count is what the file did under its own condition"


def comparison_count(one, two):
    maths, common = _maths(), min(len(one), len(two))
    return maths.ALL if common == maths.ALL else min(common, maths.COUNT)


def too_few(one, mlx):
    """Has MLX's file too few right answers, of the questions that both were asked, to judge the other one by?"""
    return mlx["right"][:comparison_count(one["right"], mlx["right"])].count("1") < FEW


@functools.lru_cache(maxsize=256)
def gap(one, two):
    """Two counts of the same questions -> (how many only the first had right, how many only the second, the chance p of a split at
    least as uneven if both were equally good, the page's words for it). The exact McNemar test, two-sided: only the questions
    that one of the two had right say anything. One rule for every pair: below RARE it is a gap, else it is none."""
    count = comparison_count(one, two)
    one, two = one[:count], two[:count]
    alone = [sum(x == "1" and y == "0" for x, y in zip(*pair)) for pair in ((one, two), (two, one))]
    n = sum(alone)
    p = min(1.0, 2 * sum(math.comb(n, k) for k in range(min(alone) + 1)) / 2 ** n)
    return (*alone, p, GAP_WORDS[0] if p < RARE else GAP_WORDS[1])
