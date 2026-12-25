#!/usr/bin/env python3
"""Compare recorded prompt lengths with the reference for each model and task.

  python3 scripts/same_question.py results/raw/<campaign> ...    # folders or JSON or JSON Lines files

Exit 1 for a different or missing count where a reference exists. A difference
can come from the chat template alone. Equal counts cannot prove equal texts.
"""
import csv
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "models" / "question-tokens.tsv"


def table():
    counts = {}
    with TABLE.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            counts.setdefault(r["model"], {})[r["task"], r["prompt_version"]] = int(r["tokens"])
    # Match the most specific name first. The 3D Coder has a different template from the base model.
    return [(re.compile(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])"), counts[key])
            for key in sorted(counts, key=len, reverse=True)]


def expected(model_id, task, version, rows=None):
    name = model_id.lower().replace("gemma4-", "gemma-4-")
    for pattern, counts in table() if rows is None else rows:
        if pattern.search(name):
            return counts.get((task, version or ""))


def check(record, rows=None):
    want = expected(record["model"]["id"], record["task"], (record.get("conditions") or {}).get("promptVersion"), rows)
    got = (record.get("metrics") or {}).get("promptTokenCount")
    if isinstance(got, str) and got.isdecimal():
        got = int(got)
    if want is None or got == want:
        return None
    return f"no count of the prompt (expected {want:,})" if not isinstance(got, int) else f"{got:,} tokens, expected {want:,}"


def records(paths):
    for path in map(Path, paths):
        for file in sorted(path.rglob("*.json*")) if path.is_dir() else [path]:
            if file.suffix not in (".json", ".jsonl") or not file.is_file():
                continue
            with file.open(encoding="utf-8") as f:
                for part in f if file.suffix == ".jsonl" else [f.read()]:
                    if not part.strip():
                        continue
                    try:
                        record = json.loads(part)
                    except json.JSONDecodeError as error:
                        print(f"{file}: skipping invalid JSON ({error})", file=sys.stderr)
                        continue
                    if (isinstance(record, dict) and record.get("runtime") and record.get("task")
                            and isinstance(record.get("model"), dict) and record["model"].get("id")):
                        yield file, record


def main(paths):
    rows, seen, found = table(), 0, {}
    for file, record in records(paths):
        seen += 1
        wrong = check(record, rows)
        if wrong:
            key = record["runtime"], record["model"]["id"], record["task"], wrong
            found.setdefault(key, []).append(file)
    for (runtime, model, task, wrong), files in sorted(found.items()):
        print(f"{runtime:22} {model:58} {task:26} {wrong}  ({len(files)} records, {files[-1].name})")
    print(f"{seen} records read, {sum(map(len, found.values()))} with a different or missing prompt count")
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or [ROOT / "results" / "raw"]))
