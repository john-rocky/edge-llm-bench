#!/usr/bin/env python3
"""Build a self-contained results page next to the supplied data."""

import argparse
import html
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import check_words
from contract import faults, read


HERE = Path(__file__).resolve().parent


def asset(name):
    return (HERE / name).read_text(encoding="utf-8")


def inline(value):
    # A script end tag terminates even a non-executable JSON script.
    return json.dumps(value, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def folded(view):
    """The view as the page carries it: a value that many numbers or cells share stands there once. `unfolded` in page.js reads it back."""
    def share(table, value):
        return table.setdefault(json.dumps(value), len(table))

    def written(table):
        return [json.loads(text) for text in table]

    numbers = list(view["numbers"].values())
    fields = {}
    for field in sorted({k for n in numbers for k in n}):          # as view.json has them: a page lists some of them by name
        table = {}
        places = [share(table, n[field]) if field in n else -1 for n in numbers]
        fields[field] = [written(table), places]
    table = {}
    rows = [{**row, "cells": {runtime: {**cell, "beside": {v: share(table, notes) for v, notes in cell["beside"].items()}} if cell.get("beside") else cell
                              for runtime, cell in row["cells"].items()}} for row in view["rows"]]
    return {**view, "numbers": {"ids": list(view["numbers"]), "fields": fields}, "rows": rows, "beside": written(table)}


def first_tables(view, words):
    """What a screen shows first, drawn by page.js. Without a Node that can, the page draws it itself, once it has read its data."""
    node = os.environ.get("NODE") or shutil.which("node")
    if not node:
        return ""
    script = """let text = ""; process.stdin.on("data", part => { text += part; }).on("end", () => {
        const { view, words } = JSON.parse(text); process.stdout.write(require(process.argv[1]).first(view, words)); });"""
    for _ in range(2):          # a Node that dies once would leave a page that its check refuses
        try:
            done = subprocess.run([node, "-e", script, str(HERE / "page.js")], input=json.dumps(dict(view=view, words=words)).encode(), stdout=subprocess.PIPE)
        except OSError:
            return ""
        if not done.returncode:
            return done.stdout.decode()
    return ""


def check_pairs(view, path, folders):
    # The list reader lives one directory above this standalone script.
    sys.path.insert(0, str(HERE.parent))
    import read_lists

    pairs = json.loads(path.read_bytes())
    if not isinstance(pairs, list):
        raise ValueError(f"{path}: expected a list of pairs")
    tables = read_lists.read(*folders, broken="keep")
    skipped = {error for _, _, error in getattr(tables, "bad_standards", ())}
    skipped.update(getattr(tables, "bad_forms", ()))
    if broken := [error for error in getattr(tables, "broken", ()) if error not in skipped]:
        raise read_lists.BrokenList("\n".join(broken))
    words = list(tables.get("words", {}).values())
    for text in check_words.unknown(view, words):
        print(f"Unlisted word {text!r}.")
    for text in check_words.unknown_reasons(view, pairs, words):
        print(f"Unlisted reason {text!r}.")
    return check_words.faults(view, pairs, words)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--pairs", type=Path)
    parser.add_argument("--lists", type=Path, action="append", default=[])
    parser.add_argument("--findings", action="store_true", help="return the private check results as JSON")
    args = parser.parse_args()
    raw = args.view.read_bytes()
    try:
        view, errors = read(io.StringIO(raw.decode()))
    except ValueError as error:
        parser.error(str(error))

    if isinstance(view, dict) and "differs" in view:
        del view["differs"]
        raw = json.dumps(view, ensure_ascii=False).encode()
    found = []
    if args.findings and isinstance(view, dict):
        found.extend(faults(view, located=True))
    else:
        errors.extend(faults(view))
    if not args.pairs:
        print("Words were not checked. Supply --pairs to check them.")
    elif not errors:
        try:
            found.extend(check_pairs(view, args.pairs, args.lists))
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f"Cannot check words with {args.pairs}: {error}")
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        return 2
    if args.findings:
        print(json.dumps(dict(ran=True, findings=found)))
    elif found:
        print(*(d["text"] for d in found[:40]), sep="\n", file=sys.stderr)

    words = json.loads(asset("words.json"))
    page = f"""<!doctype html>
<html lang="en" data-theme="light" data-early>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(view.get('title') or words['title'])}</title>
<style>{asset('page.css')}</style>
</head>
<body>
<main>{first_tables(view, words)}</main>
<script>{asset('page.js')}</script>
<script type="application/json" id="view">{inline(folded(view))}</script>
<script type="application/json" id="words">{inline(words)}</script>
</body>
</html>
"""
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "index.html").write_bytes(page.encode())          # as text its lines would end in another way on some systems, and the check compares every letter
    (args.out / "view.json").write_bytes(raw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
