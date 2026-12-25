"""The stored counts of right answers (results/school-maths) and the exact test of two files on the same questions."""
import functools
import glob
import json
import math
import os
import re

FOLDER = "results/school-maths"
RARE = 0.05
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


def newest(contents):
    """The record that counts: by the program's newest version, and of one version the one of all questions; None without one."""
    return max((c["record"] for c in contents), default=None,
               key=lambda r: (tuple(map(int, re.findall(r"\d+", version(r)))), is_full(r), r["date"], r["path"]))


def comparable(one, two):
    """Were two files asked the same questions with the same token limit and room for a reply?"""
    if any(one.get(key) != two.get(key) for key in ("token_limit", "room")):
        return False
    if is_full(one) == is_full(two):
        return one.get("questions") == two.get("questions")
    return all(r.get("questions") == _maths().question_info(len(r["right"])) for r in (one, two))


def comparison_count(one, two):
    maths, common = _maths(), min(len(one), len(two))
    return maths.ALL if common == maths.ALL else min(common, maths.COUNT)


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
