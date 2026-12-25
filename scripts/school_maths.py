"""Ask the pinned questions and keep each answer before asking the next one."""
import collections
import datetime
import hashlib
import importlib.metadata
import json
import platform
import re
import subprocess
import time
from pathlib import Path

import answer_check
import gsm8k_answer
import litertlm_context
from bench_common import atomic_write

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evaldata/gsm8k_test.jsonl"
SHA = "3730d312f6e3440559ace48831e51066acaca737f6eabec99bccb9e4b3c39d14"
SOURCE = "https://github.com/openai/grade-school-math/blob/master/grade_school_math/data/test.jsonl"
PROMPT = ("QUESTION\n\nSolve this step by step. After your reasoning, write the final answer on its own "
          "line in the exact form:\n#### <number>")
HOW = "The most probable token each time, without a thought."
JUDGED = ('The answer is the number directly behind the last "####", or the result of a calculation there. '
          'Without one it is the number in the last \\boxed{}, and without that the last number of the reply. '
          'A reply that had not ended by itself within the room both programs had counts as wrong (cut_replies, counted from 0). '
          'Replies are not stored here, but ./bench answers asks again and keeps them on the computer that asked.')
# extract strips commas and normalizes decimals before comparing answers.
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
COUNT = 300
LIMIT = 2048
RESULTS = ROOT / "results/school-maths"


def questions(n):
    data = DATA.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA:
        raise ValueError(f"{DATA} does not match the pinned GSM8K test split")
    rows = map(json.loads, data.splitlines()[:n])
    return [(PROMPT.replace("QUESTION", row["question"]), gsm8k_answer.norm(row["answer"].split("####")[-1].strip()))
            for row in rows]


def engine(runtime, server):
    if runtime == "llama.cpp":
        version = answer_check.llama_version(server)
        if version == "unknown":
            raise ValueError(f"{server} did not report its version")
        return f"llama.cpp {version}"
    if runtime == "mlx-swift":
        return "mlx-lm {} (mlx {})".format(importlib.metadata.version("mlx-lm"), importlib.metadata.version("mlx"))
    return "litert-lm " + importlib.metadata.version("litert-lm-api")


def computer():
    if platform.system() == "Darwin":
        return "macOS", subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    if platform.system() == "Linux":
        from run_linux_cpu import cpu_name
        return "Linux " + platform.machine(), cpu_name()
    return platform.system(), platform.processor() or platform.machine()


def room(file, path):
    if file["runtime"] == "litert-lm":
        known = litertlm_context.listed().get(file["sha256"])
        if not known:
            return (litertlm_context.fixed(path) if path else None) or 4096
        if known["fixed"]:
            return known["tokens"]
        return min(4096, known["tokens"])
    return 4096


def identity(file, args, context):
    system, machine = computer()
    return dict(sha256=file["sha256"], runtime=file["runtime"], engine=args.engine, on=system, machine=machine,
                backend=args.backend, prompt=PROMPT, how=HOW, token_limit=LIMIT, context=context, data=SHA)


def record(file, key, rows, numbers):
    n = len(rows)
    info = dict(set="GSM8K, test split", source=SOURCE, sha256=SHA, lines=f"1-{n}",
                words=f"the first {n} questions of the GSM8K test set")
    cuts = [i for i, row in enumerate(rows) if row["full"]]
    said = [gsm8k_answer.extract(row["text"]) or "" for row in rows]
    for i, value in enumerate(said, 1):
        if value and not NUMBER.fullmatch(value):
            raise ValueError(f"question {i}: the extracted answer is not a plain number")
    right = "".join("01"[not row["full"] and value == want] for row, value, want in zip(rows, said, numbers))
    result = dict(ref=file["ref"], runtime=key["runtime"], sha256=file.get("weight_sha", key["sha256"]),
                  engine=key["engine"], on=key["on"], machine=key["machine"], backend=key["backend"],
                  date=rows[-1]["day"], questions=info, prompt=key["prompt"], how=key["how"], token_limit=key["token_limit"],
                  cut=len(cuts), cut_replies=cuts, no_number=said.count(""), judged=JUDGED,
                  reader_sha256=answer_check.sha256(Path(gsm8k_answer.__file__)), right=right, said=said)
    if "weight_sha" in file:
        result["sha256_of"] = "model.safetensors"
    if key["context"] <= LIMIT:
        result["room"] = f'{key["context"]:,} tokens for the prompt and the reply together'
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


def progress_path(file, out):
    return out / (stem(file) + file.get("suffix", "") + ".work")


def previous(path, key, report=True):
    if not path.exists():
        return []
    data = path.read_bytes()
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
        with path.open("a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(row) + "\n")


def estimate(file, rows, n):
    seconds = sum(r["seconds"] for r in rows[:10]) / 10 if len(rows) >= 10 else 6 * file["bytes"] / 1e9
    return max(0, n - len(rows)) * seconds


class OutOfTime(Exception):
    pass


def measure(file, path, args, pairs, deadline):
    context = room(file, path)
    key = identity(file, args, context)
    progress = progress_path(file, args.out)
    print(f"Work file for replies: {progress}", flush=True)
    rows = previous(progress, key)
    n = len(pairs)
    if rows:
        print(f"{file['ref']}: {len(rows)} replies already saved.")

    def check_time():
        if time.monotonic() + estimate(file, rows, n) > deadline:
            raise OutOfTime

    def remaining():
        nonlocal started
        for pair in pairs[len(rows):]:
            if len(rows) >= 10:
                check_time()
            elif time.monotonic() >= deadline:
                raise OutOfTime
            started = time.monotonic()
            yield pair

    def save(reply):
        if not reply["text"].strip() and not reply["full"]:
            raise ValueError("the program returned no answer")
        elapsed = time.monotonic() - started
        row = dict(text=reply["text"], full=reply["full"], day=datetime.date.today().isoformat(), seconds=elapsed)
        save_reply(progress, key, row, not rows)
        rows.append(row)

    if len(rows) < n:
        started = None
        check_time()
        if file["runtime"] == "mlx-swift":
            import mlx.core as mx
            mx.set_default_device(getattr(mx, args.backend))
        ask = answer_check.ASK[file["runtime"]]
        ask(path, args, remaining(), LIMIT, context, save)
    if len(rows) < n:
        raise ValueError("the program stopped before answering every question")
    result = record(file, key, rows[:n], [number for _, number in pairs])
    return publish(file, args, result)


def publish(file, args, result):
    full = len(result["right"]) == COUNT
    folder = RESULTS / result["date"] if full else args.out
    name = f"{stem(file)}{file.get('suffix', '')}__{args.backend}"
    target = folder / (name + ".jsonl")
    if full and target.exists():
        if target.read_text(encoding="utf-8") == line(result):
            return result
        target = folder / (name + "__" + datetime.datetime.now().strftime("%H%M%S.%f") + ".jsonl")
    write(target, result)
    return result
