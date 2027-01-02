"""Ask the pinned questions and keep each answer before asking the next one."""
import collections
import contextlib
import datetime
from decimal import Decimal
import errno
import functools
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path

import answer_check
import answer_plans
import gsm8k_answer
import litertlm_context
import right_answers
from bench_common import atomic_write, retry_file

try:
    import fcntl
except ImportError:
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evaldata/gsm8k_test.jsonl"
SHA = "3730d312f6e3440559ace48831e51066acaca737f6eabec99bccb9e4b3c39d14"
SOURCE = "https://github.com/openai/grade-school-math/blob/master/grade_school_math/data/test.jsonl"
PROMPT = ("QUESTION\n\nSolve this step by step. After your reasoning, write the final answer on its own "
          "line in the exact form:\n#### <number>")
HOW = "The most probable token each time, without a thought."
TOGETHER = 8
HOW_TOGETHER = f"{HOW} {TOGETHER} questions at a time."
JUDGED = ('The answer is the number directly behind the last "####", or the result of a calculation there. '
          'Without one it is the number in the last \\boxed{}, and without that the last number of the reply. '
          'A reply that had not ended by itself within the room both programs had counts as wrong (cut_replies, counted from 0). '
          'Replies are not stored here, but ./bench answers asks again and keeps them on the computer that asked.')
# extract strips commas and normalizes decimals before comparing answers.
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
COUNT_PATH = re.compile(r"\d{4}-\d{2}-\d{2}/[A-Za-z0-9][A-Za-z0-9._-]*\.jsonl")
COUNT = 300
ALL = 1319
COUNTS = (COUNT, ALL)
# A processor or card with a word that is not here is refused until somebody has added the word.
_VERSION = r"\d[\d.]*(-?(dev|rc|a|b|post)\d*)?"
_CHIP = (r"(AMD|Apple|Intel(\(R\))?|Core(\((TM|tm)\))?|Xeon(\(R\))?|Atom(\(TM\))?|(Celeron|Pentium)(\(R\))?|Ryzen|RYZEN|EPYC(-(Rome|Milan|Genoa|Turin))?|Threadripper|"
         r"PRO|Pro|Max|MAX\+?|Ultra|AI|HX|Gen|Gold|Silver|Bronze|Platinum|Extreme|CPU|Processor|w/|with|Radeon|Graphics|@|(Neoverse|Cortex)-[A-Z]\d{1,3}|"
         r"i[3579]-(\d{3,5}[A-Z]{0,2}|\d{4}G\d|N\d{3})|[EWDNw][357]?-?\d{3,5}[A-Z]{0,2}|v\d|\d\dth|\d{1,3}-Cores?|\d\.\d{1,2}GHz|[A-Z]?\d{1,5}[A-Z]?(\d{1,2}|[A-Z])?[A-Z]?(-C)?)")
# How a virtual machine names its processor, and how Windows does.
_VIRTUAL = r"( \((Virtual|(Haswell|Broadwell|Skylake|Cascadelake|Icelake|SapphireRapids)(, (no )?(IBRS|TSX))*)\))?"
_WINDOWS = r"(Intel64|AMD64|ARMv8 \(64-bit\)) Family \d{1,3} Model [0-9A-F]{1,4} +(Stepping|Revision) +[0-9A-F]{1,4}(, (GenuineIntel|AuthenticAMD|Qualcomm Technologies Inc))?"
_CARD = (r"(NVIDIA|Tesla) [ABGHKLMPTV][0-9]{1,3}S?(-(SXM[2-6]?|PCIE)(-[0-9]{1,3}GB)?| (PCIe|NVL|[0-9]{1,3}GB( HBM[23]e?| PCIe)?))?|"
         r"NVIDIA (A10G|GH200 480GB|RTX 4000 SFF Ada Generation)|"
         r"NVIDIA GeForce (GTX|RTX) [0-9]{3,4}( Ti)?( SUPER)?( Laptop GPU)?|"
         r"NVIDIA RTX (PRO )?A?[0-9]{4}(( Ada Generation| Blackwell)?( Laptop GPU)?| Blackwell( Server| Workstation| Max-Q Workstation) Edition)")
WORDS = dict(ref=r"[A-Za-z0-9][\w.-]*(/[\w.()+ -]+){1,6}",
             engine=rf"llama\.cpp version: {_VERSION} \((build \d{{1,6}}, commit )?[0-9a-f]{{7,40}}\)|litert-lm(-api-nightly)? {_VERSION}|mlx-v?lm {_VERSION} \(mlx {_VERSION}\)",
             on=r"Linux (x86_64|aarch64)|macOS|Windows", machine=rf"{_CHIP}( {_CHIP}){{0,9}}{_VIRTUAL}|{_WINDOWS}|{_CARD}")
LIMIT = 2048
ASK = {**answer_check.ASK, **answer_check.CPU_ASK, "core-ai": answer_check.ask_core_ai}
WORDS["engine"] += rf"|(?:executorch|onnxruntime-genai) {answer_check.CPU_RELEASE}"
WORDS["engine"] += r"|core-ai \d+\.\d+\.\d+(?:-\d+-g[0-9a-f]+)?"
RESULTS = ROOT / "results/school-maths"


def questions(n):
    data = DATA.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA:
        raise ValueError(f"{DATA} does not match the pinned GSM8K test split")
    rows = map(json.loads, data.splitlines()[:n])
    return [(PROMPT.replace("QUESTION", row["question"]), gsm8k_answer.norm(row["answer"].split("####")[-1].strip()))
            for row in rows]


@functools.lru_cache(None)
def numbers(n):
    """The right numbers. The page scores every stored count again."""
    return tuple(number for _, number in questions(n))


def engine(runtime, server, nightly=None):
    if runtime == "core-ai":
        return answer_check.core_ai_engine()
    if runtime == "mlx-vlm":
        return answer_check.mlx_vlm_engine()
    if runtime in answer_check.CPU_ASK:
        return answer_check.cpu_version(runtime)
    if runtime == "llama.cpp":
        version = answer_check.llama_version(server)
        if version == "unknown":
            raise ValueError(f"{server} did not report its version")
        return f"llama.cpp {version}"
    if runtime == "mlx-swift":
        return "mlx-lm {} (mlx {})".format(importlib.metadata.version("mlx-lm"), importlib.metadata.version("mlx"))
    return answer_check.litert_version(nightly)


def computer():
    if platform.system() == "Darwin":
        return "macOS", subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    if platform.system() == "Linux":
        from run_linux_cpu import cpu_name
        return "Linux " + platform.machine(), cpu_name()
    return platform.system(), platform.processor() or platform.machine()


def nvidia_card():
    """Name the card only when its name is clear."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    query = "name"
    if visible is not None:
        visible = visible.strip()
        if re.fullmatch("[0-9]+", visible):
            query = "index,name"
        elif re.fullmatch("GPU-[0-9a-fA-F][0-9a-fA-F-]{0,35}", visible):
            query = "uuid,name"
        else:
            return None
    try:
        output = subprocess.check_output(["nvidia-smi", "--query-gpu=" + query, "--format=csv,noheader"],
                                         stderr=subprocess.DEVNULL, timeout=2, encoding="utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    names, listed = [], set()
    for row in output.splitlines():
        if visible is None:
            names.append(row.strip())
            continue
        key, _, name = row.partition(",")
        name = name.strip()
        listed.add(name)
        # CUDA also accepts a unique prefix of a GPU UUID.
        if key == visible or (query == "uuid,name" and key.lower().startswith(visible.lower())):
            names.append(name)
    # CUDA and nvidia-smi can number the cards in different orders.
    if query == "index,name" and len(listed) != 1:
        return None
    if len(names) == 1 and re.fullmatch(_CARD, names[0]):
        return names[0]
    return None


def room(file, path, raise_io=False):
    if file["runtime"] == "core-ai" and file.get("backend") == "npu":
        metadata = json.loads((path / "metadata.json").read_bytes())
        # Older stock exports name their fixed size in the model ID.
        if size := metadata.get("language", {}).get("max_context_length"):
            return size
        if match := re.search(r"ctx(\d+)$", file["ref"]):
            return int(match[1])
    if file["runtime"] == "executorch":
        return min(4096, answer_check.pte_room(path))
    if file["runtime"] == "onnxruntime-genai":
        return min(4096, json.loads((path / "genai_config.json").read_text())["model"]["context_length"])
    if file["runtime"] == "litert-lm":
        known = litertlm_context.listed().get(file["sha256"])
        if not known:
            return (litertlm_context.fixed(path, raise_io=raise_io) if path else None) or 4096
        if known["fixed"]:
            return known["tokens"]
        return min(4096, known["tokens"])
    return 4096


def reply_identity(file, backend, together):
    """What the plan and the run both know about a count."""
    system, machine = computer()
    if backend == "gpu" and system.startswith("Linux "):    # a Windows PC may have a second GPU, and the driver does not say which one answered
        machine = nvidia_card() or machine
    how = HOW if together == 1 else HOW_TOGETHER
    key = dict(sha256=file["sha256"], runtime=file["runtime"], on=system, machine=machine,
               backend=backend, prompt=PROMPT, how=how, token_limit=LIMIT, data=SHA)
    if file["runtime"] == "core-ai":
        key["bundle_sha256"] = file["bundle_sha256"]
    return key


def identity(file, args, context):
    key = reply_identity(file, args.backend, getattr(args, "together", 1))
    return dict(key, engine=args.engine, context=context)


def question_info(n):
    span = f"all {ALL:,}" if n == ALL else f"the first {n}"
    return dict(set="GSM8K, test split", source=SOURCE, sha256=SHA, lines=f"1-{n}",
                words=f"{span} questions of the GSM8K test set")


def known_files(root):
    """Model contents named by this checkout, independently of any count being offered."""
    import csv
    import measured_files
    import public_files

    models = Path(root) / "models"
    known = set(public_files.load(models / "public-files.tsv")[0])
    known.update(f["sha256"] for f in answer_plans.listed(root))
    known.update(f["sha256"] for f in right_answers.cpu_files(root))
    tracked = json.loads((models / "tracked-models.json").read_text(encoding="utf-8"))
    known.update(f["sha256"] for model in tracked["models"] for f in model["files"])
    known.update(f.get("sha256") for f in measured_files.load_record(models / "measured-files.json").values())
    table = Path(root) / "results/summary/device-runs.csv"
    if table.exists():
        with table.open(encoding="utf-8", newline="") as stream:
            known.update(row.get("model_sha256") for row in csv.DictReader(stream))
    return known


def known_names(root):
    """The names of files that this checkout says where to fetch: a repository of the Hub, with its file where one file is the model."""
    import public_files

    models = Path(root) / "models"
    files = [(f["repo"], f.get("file") or "") for model in json.loads((models / "tracked-models.json").read_text())["models"] for f in model["files"]]
    files += [(f["repo"], f["file"]) for f in right_answers.cpu_files(root)]
    files += [(x["repository"], x["file"]) for some in public_files.load(models / "public-files.tsv")[1].values() for x in some if x["grade"] == "1"]
    names = {name for repo, file in files for name in (repo, f"{repo}/{file}".rstrip("/"))}
    return names | {f["ref"] for f in answer_plans.listed(root)}


def named_for(count, name):
    """Is this the name that publish() gives the file of such a count?"""
    together = f"__{TOGETHER}-at-a-time" if count["how"] == HOW_TOGETHER else ""
    full = f"__gsm8k-{ALL}" if len(count["right"]) == ALL else ""
    return re.fullmatch(re.escape(stem(count)) + rf"(__[0-9a-f]{{12}})?{together}__{count['backend']}(__\d{{6}}\.\d{{6}})?{full}\.jsonl", name)


def shared_room(context):
    return f"{context:,} tokens for the prompt and the reply together"


def cpu_release(r):
    return re.fullmatch(r["runtime"] + " " + answer_check.CPU_RELEASE, r.get("engine", ""))


@functools.lru_cache(None)
def apple_runtimes(root):
    """The runtime of each listed Core AI or MLX digest, including the weights of an MLX folder."""
    path = root / right_answers.PAGE_FILES
    kinds = {"coreai": "core-ai", "mlx": "mlx-swift"}
    if not path.is_file():
        return {}
    lines = (line for line in path.read_bytes().splitlines() if line.strip() and not line.startswith(b"#"))
    return {mark[7:]: kinds[row["kind"]] for row in map(json.loads, lines)
            if row.get("kind") in kinds for mark in [row["mark"], *row.get("also", [])] if mark.startswith("sha256:")}


def check_cpu(r, pins):
    """The digest and the full name each identify a CPU export, even under another program's name."""
    runtime, program = r["runtime"], r["engine"].split()[0]
    if any(f.get("graph") == r["sha256"] for f in pins):
        raise ValueError("an ONNX count must name the whole folder")
    if apple_runtimes(ROOT).get(r["sha256"], runtime) != runtime:
        raise ValueError("wrong runtime for the model file")
    pin = next((f for f in pins if f["sha256"] == r["sha256"] or f["repo"] + "/" + f["file"] == r["ref"]), None)
    if not pin and runtime not in answer_check.CPU_ASK and program not in answer_check.CPU_ASK:
        return
    if not pin or (runtime, r["sha256"], r["ref"]) != (pin["runtime"], pin["sha256"], pin["repo"] + "/" + pin["file"]):
        raise ValueError("unknown CPU model file")
    if (not cpu_release(r) or r.get("backend") != "cpu" or r.get("how") != HOW
            or r.get("on") != "Linux x86_64" or "sha256_of" in r):
        raise ValueError("wrong CPU program")
    if runtime == "executorch" and r.get("room") != shared_room(pin["context"]):
        raise ValueError("wrong ExecuTorch room")


def check_program(r):
    runtime, program = r["runtime"], r["engine"].split()[0]
    check_cpu(r, right_answers.cpu_files(ROOT))
    if "core-ai" in (runtime, program):
        pin = answer_plans.core_pin(ROOT, r["sha256"])
        if (runtime != "core-ai" or r["engine"] != answer_check.core_ai_engine() or r["on"] != "macOS"
                or r["how"] != HOW or "sha256_of" in r or not pin or r["ref"] != pin["ref"] or r["backend"] != pin["backend"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(r.get("bundle_sha256")))):
            raise ValueError("wrong Core AI file, program or processor")
    elif "bundle_sha256" in r:
        raise ValueError("only a Core AI count names a bundle")
    elif r["backend"] not in ("cpu", "gpu"):
        raise ValueError("wrong backend")
    if program == "mlx-vlm" and (runtime != "mlx-swift" or r["backend"] != "gpu" or r["how"] != HOW):
        raise ValueError("wrong mlx-vlm program or processor")
    if (runtime not in ASK or not re.fullmatch(r"[0-9a-f]{64}", r["reader_sha256"])
            or r["how"] not in ((HOW,) if runtime == "litert-lm" else (HOW, HOW_TOGETHER))
            or (r["prompt"], r["token_limit"], r["judged"]) != (PROMPT, LIMIT, JUDGED)):
        raise ValueError("wrong program")


def read_count(data, known):
    """Read one public count and reject unknown files and fields."""
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate key")
        return dict(pairs)

    lines = data.decode("utf-8").splitlines()
    if len(lines) != 1:
        raise ValueError("expected one line")
    r = json.loads(lines[0], object_pairs_hook=unique)
    required = set("ref runtime sha256 engine on machine backend date questions prompt how token_limit cut "
                   "cut_replies no_number judged reader_sha256 right said".split())
    if not isinstance(r, dict) or not required <= r.keys() <= required | {"days", "room", "sha256_of", "bundle_sha256"}:
        raise ValueError("unexpected or missing fields")
    for key in ("ref", "runtime", "engine", "on", "machine", "date", "sha256", "reader_sha256"):
        if not isinstance(r[key], str) or not r[key].strip() or not r[key].isprintable():
            raise ValueError(f"missing or invalid {key}")
        if key in WORDS and (len(r[key]) > 160 or not re.fullmatch(WORDS[key], r[key])):
            raise ValueError(f"unexpected words in {key}")
    if re.fullmatch(_CARD, r["machine"]) and (r["backend"] != "gpu" or r["on"] == "macOS"):
        raise ValueError("an NVIDIA card needs the GPU backend on Linux or Windows")
    digest = r"[0-9a-f]{64}"
    if not re.fullmatch(digest, r["sha256"]) or r["sha256"] not in known:
        raise ValueError("unknown model file")
    check_program(r)
    return r


def checked(data, known):
    """Repeat the scoring from the pinned questions."""
    r = read_count(data, known)
    said, cuts = r["said"], r["cut_replies"]
    n = len(said) if isinstance(said, list) else 0
    if n not in COUNTS or r["questions"] != question_info(n):
        raise ValueError("wrong questions")
    if ("room" in r and not re.fullmatch(r"[0-9][0-9,]* tokens for the prompt and the reply together", r["room"])
            or r.get("sha256_of", "model.safetensors") != "model.safetensors"):
        raise ValueError("unexpected file or token limit")
    datetime.date.fromisoformat(r["date"])
    if "days" in r:
        days = r["days"]
        if not isinstance(days, dict) or any(type(n) is not int or n < 1 for n in days.values()):
            raise ValueError("invalid daily counts")
        for day in days:
            datetime.date.fromisoformat(day)
        if sum(days.values()) != n or r["date"] not in days:
            raise ValueError("daily counts do not cover the run")
    if (type(r["no_number"]) is not int
            or said.count("") != r["no_number"] or any(x != "" and (not isinstance(x, str) or not NUMBER.fullmatch(x)) for x in said)):
        raise ValueError(f"expected {n} numbers or empty strings")
    if (not isinstance(cuts, list) or type(r["cut"]) is not int or len(cuts) != r["cut"]
            or any(type(i) is not int or i not in range(n) for i in cuts) or len(set(cuts)) != len(cuts)):
        raise ValueError("invalid list of cut replies")
    answers = numbers(n)
    cut_indices = set(cuts)
    right = "".join("01"[i not in cut_indices and value == answers[i]] for i, value in enumerate(said))
    if right != r["right"]:
        raise ValueError("the numbers do not give this score")
    believable(said, cut_indices, right)
    return r


def empty(row):
    return not row["text"].strip() and not row["full"]


def trim_silence(progress, rows, said, cuts, right):
    """Keep a good start when the program fell silent and the count was refused."""
    kept = len(rows)
    while kept and empty(rows[kept - 1]):
        kept -= 1
    if kept < 20 or len(rows) - kept < 20:
        return
    try:
        believable(said[:kept], cuts, right[:kept])
    except BrokenFile:
        return
    with progress.open("r+b") as work:
        for _ in range(kept + 1):  # the header and the replies
            work.readline()
        work.truncate()


def record(file, key, rows, numbers, progress=None):
    n = len(rows)
    info = question_info(n)
    cuts = [i for i, row in enumerate(rows) if row["full"]]
    said = [gsm8k_answer.extract(row["text"]) or "" for row in rows]
    for i, value in enumerate(said):
        if re.fullmatch(r"-?\d+(?:\.\d+)?e[+-]\d+", value):
            said[i] = format(Decimal(value), "f")
        elif value and not NUMBER.fullmatch(value):
            raise ValueError(f"question {i + 1}: the extracted answer is not a plain number")
    right = "".join("01"[not row["full"] and value == want] for row, value, want in zip(rows, said, numbers))
    if n in COUNTS:
        try:
            believable(said, set(cuts), right)
        except BrokenFile:
            if progress is not None:
                trim_silence(progress, rows, said, set(cuts), right)
            raise
    result = dict(ref=file["ref"], runtime=key["runtime"], sha256=file.get("weight_sha", key["sha256"]),
                  engine=key["engine"], on=key["on"], machine=key["machine"], backend=key["backend"],
                  date=rows[-1]["day"], questions=info, prompt=key["prompt"], how=key["how"], token_limit=key["token_limit"],
                  cut=len(cuts), cut_replies=cuts, no_number=said.count(""), judged=JUDGED,
                  reader_sha256=answer_check.sha256(Path(gsm8k_answer.__file__)), right=right, said=said)
    if "weight_sha" in file:
        result["sha256_of"] = "model.safetensors"
    if "bundle_sha256" in key:      # the graph alone does not tell two tokenizers apart
        result["bundle_sha256"] = key["bundle_sha256"]
    if key["context"] <= LIMIT:
        result["room"] = shared_room(key["context"])
    days = collections.Counter(row["day"] for row in rows)
    if len(days) > 1:
        result["days"] = dict(days)
    return result


def stem(file):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", file["runtime"] + "__" + file["ref"])[:165]


def line(result):
    return json.dumps(result, ensure_ascii=False) + "\n"


def write(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, encoding="utf-8", newline="\n") as out:
        out.write(line(result))


def name_of(file, together):
    """Counts of one file asked in the two ways have different names."""
    return stem(file) + file.get("suffix", "") + ("" if together == 1 else f"__{TOGETHER}-at-a-time")


def progress_path(file, out, together=1):
    """Two versions of one file have the same name, so the mark of the version is in it. Replies saved without it go on where they are."""
    name = name_of(file, together)
    path, old = out / f"{name}__{file['sha256'][:12]}.work", out / f"{name}.work"
    if not path.exists():
        with contextlib.suppress(FileNotFoundError, ValueError), old.open("rb") as saved:
            if json.loads(saved.readline()).get("sha256") == file["sha256"]:
                return old
    return path


def previous(path, key, report=True):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    complete, _, tail = data.rpartition(b"\n")
    if not complete:
        return []
    header, *lines = complete.split(b"\n")
    saved = json.loads(header)
    changed = [name for name, value in key.items() if saved.get(name) != value]
    if changed:
        if report:
            print(f"{path.name}: starting again because {', '.join(changed)} changed.")
        return []
    if tail and report:
        with path.open("r+b") as out:
            out.truncate(len(complete) + 1)
    return list(map(json.loads, lines))


def save_reply(path, key, row, first):
    if first:
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_write(path, encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(key) + "\n" + json.dumps(row) + "\n")
    else:
        with retry_file(path.open, "a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(row) + "\n")


def estimate(file, rows, n, together=1):
    known = rows if together > 1 else rows[:10]  # of questions asked together, the first ones carry the wait for all
    seconds = sum(r["seconds"] for r in known) / len(known) if len(rows) >= 10 else 6 * file["bytes"] / 1e9
    return max(0, n - len(rows)) * seconds


class OutOfTime(Exception):
    pass


class BrokenFile(ValueError):
    """The replies look like those of a broken file or program. A person has to look before there is a count."""


def heard(rows):
    """Refuse a file that gives every question the same reply: its chat template, or the program, can have left the question out."""
    if len(rows) >= 10 and len({row["text"] for row in rows}) == 1:
        raise BrokenFile("the same reply to every question, as if none had reached the model")


def believable(said, cuts, right):
    """Refuse a count that only a broken file or program makes. A reply that was cut can end anywhere, so its number says nothing here."""
    if "1" not in right:
        raise BrokenFile("no right answer at all")
    whole = collections.Counter(value for i, value in enumerate(said) if i not in cuts)
    if max(whole.values()) > sum(whole.values()) / 2:
        raise BrokenFile("more than half of the finished replies end with one and the same number, or with none")


class AlreadyCounting(ValueError):
    pass


@contextlib.contextmanager
def count_lock(progress):
    if fcntl is None:
        yield
        return
    progress.parent.mkdir(parents=True, exist_ok=True)
    # The empty file stays: a new one for each call would let two calls lock two files.
    with progress.with_name(f".{progress.name}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyCounting("Another run is counting this file.") from None
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.ENOLCK):
                raise
            # A file system without locks: the count goes on without one.
        yield


def measure(file, path, args, pairs, deadline):
    together = getattr(args, "together", 1)
    progress = progress_path(file, args.out, together)
    with count_lock(progress):
        return measure_locked(file, path, args, pairs, deadline, together, progress)


def measure_locked(file, path, args, pairs, deadline, together, progress):
    context = room(file, path, getattr(args, "raise_io", False))
    key = identity(file, args, context)
    print(f"Work file for replies: {progress}", flush=True)
    rows = previous(progress, key)
    written = len(rows)
    keep_empty = getattr(args, "keep_empty", False)
    buffering = not written and not keep_empty
    n = len(pairs)
    fill_missing = getattr(args, "fill_missing", False)
    results = getattr(args, "results", RESULTS)
    if n == ALL and not progress.exists() and has_prefix(file, key, results):
        print(f"{file['ref']}: a 300-question record exists, but its work file is missing. Starting at question 1.")
    if rows:
        print(f"{file['ref']}: {len(rows)} replies already saved.")

    def check_time():
        if time.monotonic() + estimate(file, rows, n, together) > deadline:
            raise OutOfTime

    def remaining():
        nonlocal started
        for pair in pairs[len(rows):]:
            if getattr(args, "stopping", None) and args.stopping():
                raise KeyboardInterrupt
            if n == ALL:
                # A night's budget can leave questions for another night.
                if time.monotonic() + estimate(file, rows, len(rows) + 1, together) > deadline:
                    raise OutOfTime
            elif not fill_missing and len(rows) >= 10:
                check_time()
            elif time.monotonic() >= deadline:
                raise OutOfTime
            if together == 1 or started is None:
                started = time.monotonic()
            yield pair

    def save_pending():
        nonlocal written, buffering
        buffering = False
        for row in rows[written:]:
            save_reply(progress, key, row, not written)
            written += 1

    def save(reply):
        nonlocal started
        now = time.monotonic()
        rows.append(dict(text=reply["text"], full=reply["full"], day=datetime.date.today().isoformat(), seconds=now - started))
        if together > 1:
            started = now  # what the next reply adds to the time of all
        if not keep_empty and len(rows) == 3 and all(map(empty, rows)):
            rows.clear()
            if written:
                retry_file(progress.unlink)
            raise ValueError("the program returned no answer")
        if not buffering or not empty(reply):
            save_pending()
        heard(rows)

    numbers = [number for _, number in pairs]
    try:
        if len(rows) < n:
            started = None
            if n != ALL and not fill_missing:
                check_time()
            elif time.monotonic() >= deadline:
                raise OutOfTime
            ask = ASK[file["runtime"]]
            try:
                ask(path, args, remaining(), LIMIT, context, save)
            finally:
                if buffering and rows:
                    save_pending()  # keep an interrupted start or a short count
        if len(rows) < n:
            raise ValueError("the program stopped before answering every question")
    except (Exception, KeyboardInterrupt):
        if n == ALL:
            saved = previous(progress, key, report=False)
            if len(saved) >= COUNT:
                kept = ALL if len(saved) >= ALL else COUNT
                with contextlib.suppress(BrokenFile):       # what ended the run is raised below
                    publish(file, args, record(file, key, saved[:kept], numbers[:kept]))
                    if kept == COUNT:
                        print("Saved the first 300 replies as a 300-question record.", flush=True)
        raise
    # A shorter count must never take later replies out of a longer run.
    result = record(file, key, rows[:n], numbers, progress if len(rows) == n else None)
    return publish(file, args, result)


def has_prefix(file, key, results):
    """Does a published prefix match a run whose local replies are missing?"""
    match = {name: key[name] for name in ("runtime", "engine", "on", "machine", "backend", "prompt", "how", "token_limit")}
    match.update(sha256=file.get("weight_sha", key["sha256"]), questions=question_info(COUNT))
    if key["context"] <= LIMIT:
        match["room"] = shared_room(key["context"])
    for path in results.glob("*/*.jsonl"):
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(r, dict) and r.get("room") == match.get("room")
                and isinstance(r.get("right"), str) and len(r["right"]) == COUNT
                and all(r.get(name) == value for name, value in match.items())):
            return True
    return False

def publish(file, args, result):
    n = len(result["right"])
    stored = n in COUNTS
    folder = getattr(args, "results", RESULTS) / result["date"] if stored else args.out
    name = f"{name_of(file, getattr(args, 'together', 1))}__{args.backend}"
    ending = f"__gsm8k-{ALL}.jsonl" if n == ALL else ".jsonl"
    target = folder / (name + ending)
    if stored and target.exists():
        data = line(result)
        for path in (target, *folder.glob(name + "__[0-9]*.*" + ending)):
            if path.read_text(encoding="utf-8") == data:
                return result
        target = folder / (name + "__" + datetime.datetime.now().strftime("%H%M%S.%f") + ending)
    write(target, result)
    return result
