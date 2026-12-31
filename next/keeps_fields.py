"""Compare the fields written by two runs of the same scene."""

import argparse
from collections import defaultdict
import json
from pathlib import Path


KINDS = {bool: "yes or no", int: "number", float: "number",
         str: "text", list: "list", dict: "object"}


def is_record(obj):
    return (isinstance(obj, dict) and obj.get("schemaVersion") == 1
            and obj["schemaVersion"] is not True and "runtime" in obj and "metrics" in obj)


def parse(text):
    return json.loads(text, parse_int=float)      # an int of any length: only its kind counts


def records(file, faults):
    """The records of a file, known by what it holds. Runners also write .records.ndjson and .attempt1, and logs named .jsonl."""
    data, broken = file.read_bytes(), False
    if "json" not in file.name.lower() and b"schemaVersion" not in data:
        return      # a picture, a log
    try:
        text = data.decode("utf-8-sig")
    except ValueError:      # a line cut inside a letter hides no other line
        text, broken = data.decode("utf-8-sig", "replace"), True
    rows, torn = [], None
    try:
        rows.append((1, parse(text)))
    except ValueError:
        for line, raw in enumerate(text.split("\n"), 1):
            try:
                if raw.strip():
                    rows.append((line, parse(raw)))
            except ValueError:
                if raw.lstrip().startswith("{"):
                    torn = torn or line
    rows = [row for row in rows if is_record(row[1])]
    if broken and (rows or "json" in file.name.lower()):
        faults.append(f"not UTF-8 {file}")
    if torn and (rows or "json" in file.name.lower()):
        faults.append(f"cut off {file}:{torn}")
    yield from rows


def form_key(record):
    def get(obj, key):
        return obj.get(key, "not told") if isinstance(obj, dict) else "not told"

    return json.dumps([get(record.get("device"), "systemName"), record["runtime"],
                       get(record, "task"), get(record.get("provenance"), "harness"),
                       get(record.get("conditions"), "iterationIndex")], sort_keys=True)


def named(key):
    """A key as a part of a path: "#" alone is any place in a list, a dot parts two keys."""
    return key.replace("~", "~0").replace(".", "~1").replace("#", "~2").replace("\n", "~3").replace("\r", "~4")


def fields(value, path=()):
    if value is None:
        return
    if path:
        yield path, KINDS[type(value)]
    if isinstance(value, dict):
        for key, child in value.items():
            yield from fields(child, path + (named(key),))
    elif isinstance(value, list):
        for child in value:
            yield from fields(child, path + ("#",))


class Form:
    def __init__(self):
        self.kinds = defaultdict(set)
        self.rows = {}

    def add(self, source, record):
        paths = self.rows[source] = set()
        for path, kind in fields(record):
            paths.add(path)
            self.kinds[path].add(kind)


def scan(folder, faults):
    forms = defaultdict(Form)
    for file in sorted(folder.rglob("*")):
        if file.is_symlink() and file.is_dir():
            faults.append(f"a link to a folder, not read: {file}")
        elif file.is_file():
            for line, record in records(file, faults):
                forms[form_key(record)].add(f"{file}:{line}", record)
    if not forms:
        faults.append(f"no records in {folder}")
    return forms


def compare(old, new):
    if len(new.rows) < len(old.rows):
        yield f"fewer records {len(old.rows)} -> {len(new.rows)}"
    required = set.intersection(*old.rows.values())
    for source, paths in new.rows.items():
        for path in sorted(required - paths):
            yield f"missing {'.'.join(path)} in {source}"
    for path in sorted(old.kinds.keys() - required - new.kinds.keys()):
        yield f"optional field gone {'.'.join(path)}"
    for path in sorted(old.kinds.keys() & new.kinds.keys()):
        for kind in sorted(new.kinds[path] - old.kinds[path]):
            yield f"new kind {kind} at {'.'.join(path)}"


def rarer(old, new):
    """Paths that fewer records have than before: no fault, a real run can do that by itself."""
    for path in sorted(old.kinds.keys() & new.kinds.keys()):
        was, now = (sum(path in paths for paths in form.rows.values()) for form in (old, new))
        if now < was:
            yield f"{'.'.join(path)} seen in {was}, now in {now}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    args = parser.parse_args()
    faults = []
    before = scan(args.before, faults)
    after = scan(args.after, faults)
    added, fewer = [], []
    for key in sorted(before.keys() - after.keys()):
        faults.append(f"missing form {key}")
    for key, new in after.items():
        old = before.get(key, Form())
        if old.rows:
            faults.extend(f"{key} {fault}" for fault in compare(old, new))
            fewer.extend(f"{key} {line}" for line in rarer(old, new))
        for path in sorted(new.kinds.keys() - old.kinds.keys()):
            added.append(f"{key} {'.'.join(path)}")
    for fault in faults:
        print("fault", fault.replace("\n", "\\n").replace("\r", "\\r"))
    for title, lines in (("in fewer records", fewer), ("new paths", added)):
        print(f"{title}: {len(lines)}")
        for line in lines:
            print(line.replace("\n", "\\n").replace("\r", "\\r"))
    return int(bool(faults))


if __name__ == "__main__":
    raise SystemExit(main())
