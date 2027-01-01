"""The stored counts of right answers (results/school-maths), the models that are not asked, and the exact test of two files on the same questions."""
import csv
import functools
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sys

FOLDER = "results/school-maths"
PAGE_FILES = "next/lists/files.jsonl"
CATALOG = "models/public-files.tsv"
NOT_ASKED = "models/not-asked.tsv"
RARE = 0.05
FIRST, FEW = 300, 60      # so many questions each file is asked first (school_maths.COUNT); with fewer right than this a count tells no two files apart
GAP_WORDS = ("a gap that chance alone would rarely give", "too close to tell apart")


def _maths():
    """Loaded on use: it brings the programs that ask a model, and the nightly jobs only read tables."""
    import school_maths
    return school_maths


class Counts(dict):
    """Keep the rejected paths so a writer can refuse a partial renewal."""
    def __init__(self):
        super().__init__()
        self.bad = set()


class Known:
    """The files that a count can be of. The page's own list names them too when they have left the model list; the rest costs a look at every speed."""
    def __init__(self, root):
        self.root, path = root, root / PAGE_FILES
        self.listed = set(re.findall(r'"sha256:([0-9a-f]{64})"', path.read_text(encoding="utf-8"))) if path.is_file() else set()

    @functools.cached_property
    def others(self):
        return _maths().known_files(self.root)

    def __contains__(self, sha):
        return sha in self.listed or sha in self.others


def _record(path, known):
    """A published count is scored again from its numbers. Beside no catalog a short trial can lie, which nobody could hold against one."""
    with open(path, "rb") as stream:
        data = stream.read()
    if known is not None:
        return _maths().checked(data, known)
    row = json.loads(data)
    if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("runtime", "ref", "sha256", "right")):
        raise ValueError("not a count of right answers")
    return row


def _stamp(path):
    try:
        info = path.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except OSError:
        return None


@functools.lru_cache(maxsize=1)
def _read(root, files, catalog):
    out = Counts()
    known = Known(catalog) if catalog else None
    for path, _ in files:
        name = path.relative_to(root).as_posix()
        try:
            record = dict(_record(path, known), path=name)
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
            out.bad.add(name)
            reason = getattr(error, "strerror", None) or str(error) or type(error).__name__
            print(f"{name}: {reason}", file=sys.stderr)
            continue
        out.setdefault(record["runtime"], []).append({"sha256": record["sha256"], "refs": [record["ref"]], "record": record})
    return out


def counted(root, *, refresh=False):
    """{runtime: [a counted content]}, one entry per stored count. The page and the list writer start fresh and hold every count against the
    model catalog, that of this checkout where `root` has none. Other readers can also see short trials that lie beside no catalog."""
    root = Path(root)
    catalog = root if (root / CATALOG).is_file() else Path(__file__).resolve().parents[1] if refresh else None
    if refresh:
        _read.cache_clear()
    files = tuple((path, _stamp(path)) for path in sorted((root / FOLDER).glob("*/*.jsonl")))
    return _read(root, files, catalog)


counted.cache_clear = _read.cache_clear


@functools.lru_cache(None)
def cpu_files(root):
    return tuple(_cpu_files(root))


def _cpu_files(root):
    """The CPU exports with their pins. Old ONNX speeds name only the graph."""
    import model_bits
    import ortgenai_recipe
    models = Path(root) / "models"
    exports = models / "executorch-files.json"
    if exports.is_file():
        for name, f in json.loads(exports.read_text(encoding="utf-8")).items():
            if not name.startswith("Qwen3-") or "-xnnpack-" not in name:
                continue
            recipe = Path(root) / "scripts/executorch/recipes" / (name + ".recipe.json")
            if recipe.is_file():
                data = json.loads(recipe.read_text(encoding="utf-8"))
                context = min(map(int, re.findall(r"max_(?:context|seq)_length:\s*(\d+)", data["resolved_config_yaml"])))
                files = data["checkpoint"]["files"]
                hashes = {n: files[n]["sha256"] for n in ("tokenizer.json", "tokenizer_config.json", "generation_config.json")}
                yield dict(f, runtime="executorch", context=context, tokenizer=dict(f["made_from"], files=hashes), shards=1)
    for r in ortgenai_recipe.load_registry(models / "ortgenai-recipes.json")["recipes"]:
        if r["folder"] == "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128":
            members = {n: f["sha256"] for n, f in r["files"].items()}
            size = sum(f["bytes"] for n, f in r["files"].items() if n.startswith("model.onnx"))
            yield dict(runtime="onnxruntime-genai", repo=r["model_id"], file=r["folder"], revision=r["revision"],
                       graph=r["model_onnx_sha256"], members=members, sha256=model_bits.content_key(members), bytes=size, shards=1)


@functools.lru_cache(None)
def _export(graph):
    files = [f for f in cpu_files(Path(__file__).resolve().parents[1]) if f.get("graph") == graph]
    return files[0] if len(files) == 1 else None


def _opened_file(part):
    if not isinstance(part, dict):
        return "", part
    name = part.get("file") or part.get("path") or part.get("name")
    path = posixpath.normpath(str(name).replace("\\", "/")) if name else ""
    return path, part.get("sha256")


def _member_name(path, folder, roots):
    """A bare name is local to the model, and so is a relative path where no run says where the graph lay. Another path can name a library outside it."""
    if "/" not in path:
        return path
    _, found, name = ("/" + path).partition(f"/{folder}/")
    if found:
        return name
    inside = None if roots or re.match("/|[A-Za-z]:", path) else path
    return next((path.removeprefix(root) for root in roots if path.startswith(root)), inside)


def folder_of(graph, revisions=(), opened=(), file=""):
    """A graph can identify one folder only if every run agrees with its pin."""
    pin = _export(graph)
    if not pin or any(rev and rev != pin["revision"] for rev in revisions):
        return graph
    if re.fullmatch("[0-9a-f]{40}", file or "") and file != pin["revision"]:
        return graph
    members = pin["members"]
    files = [_opened_file(part) for part in opened]
    paths = [path for path, _ in files] + [(file or "").replace("\\", "/")]
    roots = [path.removesuffix("model.onnx") for path in paths if path.endswith("/model.onnx")]
    for path, sha in files:
        if not path:
            if sha and sha not in members.values():
                return graph
            continue
        name = _member_name(path, posixpath.basename(pin["file"]), roots)
        if name is not None and (name not in members or sha and sha != members[name]):
            return graph
    return pin["sha256"]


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
    if engine.startswith("core-ai "):
        return engine.removeprefix("core-ai ")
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
