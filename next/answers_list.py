"""Renew the list of checked answers from the published school maths counts."""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
import model_bits
import render_leaderboard as board
import right_answers
import school_maths as maths
from bench_common import atomic_write


def listed():
    """{mark: the line of files.jsonl that has it}. It keeps a file that has left the model list."""
    files = {}
    for raw in (HERE / "lists/files.jsonl").read_bytes().splitlines():
        file = json.loads(raw)
        files[file["mark"]] = file
        for mark in file.get("also", []):
            files.setdefault(mark, file)
    return files


def counts(stored=None):
    """{mark: (the count that holds for this content, its model, its bits)}. files.jsonl says the model, and which marks are one MLX
    file (a folder and its weights): their counts are shared."""
    groups, marks, files, bits = {}, {}, listed(), board._known_bits()[0]
    graphs = {f["sha256"]: f["graph"] for f in right_answers.cpu_files(board.ROOT) if "graph" in f}
    if stored is None:
        stored = right_answers.counted(board.ROOT, refresh=True)
    for runtime, entries in stored.items():
        for entry in entries:
            if len(entry["record"]["right"]) not in maths.COUNTS:
                continue
            sha = entry["sha256"]
            group = groups.setdefault(files.get("sha256:" + sha, {}).get("mark", sha) if runtime == "mlx-swift" else sha, [])
            group.append(entry)
            marks["sha256:" + sha] = group
    for mark in [*marks]:
        marks.setdefault(files.get(mark, {}).get("mark", mark), marks[mark])     # the table knows a file by its line's own mark
    for mark, group in sorted(marks.items()):
        file = files.get(mark, {})
        width = bits.get(mark[7:]) or bits.get(file.get("mark", "")[7:]) or bits.get(graphs.get(mark[7:]))
        yield mark, right_answers.newest(group), file.get("model"), width


def score(record):
    """What a reader sees: the right answers, and how many replies hit the length limit. Each of those counts as wrong."""
    text = f"{record['right'][:maths.COUNT].count('1')} of {maths.COUNT} right"
    cut = sum(i < maths.COUNT for i in record.get("cut_replies") or ())
    return text + (f"; {cut} {'reply hits' if cut == 1 else 'replies hit'} the length limit and count{'s' * (cut == 1)} as wrong" if cut else "")


def verdicts(stored=None, records=None):
    """Hold each counted file against the lightest counted MLX file of its model and size, or of any size where none of this size is counted. Only counts
    decide: an MLX file that joins or leaves the model list changes no verdict, and neither does the day on which a file was first timed."""
    found, lightest = list(counts(stored)), {}
    for mark, record, model, entry in found:
        if record["runtime"] == "mlx-swift" and model and entry and (step := board._step_bits(entry, listed=False)):
            key = model, model_bits.size_class(entry)
            lightest[key] = min(lightest.get(key, (float("inf"),)), (step, mark, record, entry), key=lambda x: x[:2])
    for mark, record, model, entry in found:
        # A collection can report a particular count even if the page prefers another version.
        if records is not None:
            if mark not in records:
                continue
            record = records[mark]
        size, step = (model_bits.size_class(entry), board._step_bits(entry, listed=False)) if entry else (None, None)
        mlx = lightest.get((model, size)) or min((x for key, x in lightest.items() if key[0] == model), key=lambda x: x[:2], default=None)
        lighter = mlx and step and step < .99 * mlx[0] and (size != 8 or model_bits.differences(entry, mlx[3]))     # as board._lighter_file() has it
        reason = board.fewer_right(record, mlx[2]) if lighter else ""
        failed = (reason or "").startswith(board.FEWER_RIGHT)
        line = dict(mark=mark, ok=not failed, text=score(record), count=record["path"])
        if record["runtime"] != "mlx-swift":
            if mlx and step:
                line["against"] = mlx[2]["path"]
            # no MLX file of its size counted, no known width, an MLX count that cannot judge it, or a gap that its shorter room alone could explain
            if reason != "" and not failed or not (step and (model, size) in lightest):
                line["uncompared"] = True
        yield line


class Published:
    """Keep the original evidence separate from the lines that happen to win today."""
    def __init__(self, stored=None):
        if stored is None:
            stored = right_answers.counted(board.ROOT, refresh=True)
        self.live = {line["mark"]: line for line in verdicts(stored)}
        self.files = listed()
        self.owner = {entry["record"]["path"]: (runtime, "sha256:" + entry["sha256"]) for runtime, group in stored.items() for entry in group}
        self.reported = set(getattr(stored, "bad", ()))

    def stands(self, mark, key, path):
        """Is the count at this path still that of this file, or of an MLX file of its model?"""
        runtime, owner = self.owner.get(path, (None, None))
        mine, other = (self.files.get(m, {"mark": m}) for m in (mark, owner))
        return mine["mark"] == other["mark"] if key == "count" else runtime == "mlx-swift" and mine.get("model") == other.get("model")

    def resolve(self, rows):
        lost = {row[k] for mark, row in rows.items() for k in ("count", "against") if k in row and not self.stands(mark, k, row[k])}
        for path in sorted(lost - self.reported):
            print(f"{path}: missing school maths count", file=sys.stderr)
            self.reported.add(path)
        # A missing MLX count can have many dependants. Only another count
        # of that file can replace it, even if a different MLX file now wins.
        replacements = {}
        for mark, row in rows.items():
            path = row.get("count")
            if path not in lost:
                continue
            primary = self.files.get(mark, {}).get("mark", mark)
            newer = self.live.get(mark) or self.live.get(primary)
            # The day is all that a lost count still tells of its rank.
            if newer and Path(newer["count"]).parent.name > Path(path).parent.name:
                replacements[path] = newer
        # A folder and its weights can share a count even when only one
        # of those marks was measured again.
        current = self.live.copy()
        for mark, row in rows.items():
            if newer := replacements.get(row.get("count")):
                current[mark] = dict(newer, mark=mark)
        return lost - replacements.keys(), current

    def overlay(self, rows):
        lost, current = self.resolve(rows)
        result = rows | {mark: line.copy() for mark, line in current.items()}
        for mark, old in rows.items():
            if "count" not in old:
                continue
            absent = old["count"] in lost
            if not absent and old.get("against") not in lost:
                continue
            if not old["ok"]:
                result[mark] = old
            elif absent:
                del result[mark]
            else:
                # Another baseline cannot stand in for the one that was lost.
                result[mark] = dict(result[mark], ok=True, against=old["against"], uncompared=True)
        return result


def counted_lines(stored=None, previous=None):
    published = Published(stored)
    rows = previous or {}
    lost, current = published.resolve(rows)
    for mark, line in current.items():
        old = rows.get(mark, {})
        # A renewal must not erase the evidence the page needs after a deletion.
        if old.get("count") in lost or old.get("against") in lost:
            continue
        yield mark, json.dumps(line).encode("utf-8")


def main(argv=None, path=HERE / "lists/answers.jsonl"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 if the list needs updating, without writing it")
    args = parser.parse_args(argv)
    stored = right_answers.counted(board.ROOT, refresh=True)
    if getattr(stored, "bad", None):
        return 1
    old = path.read_bytes() if path.exists() else b""
    lines, previous = {}, {}
    for raw in old.splitlines():
        row = json.loads(raw)
        lines[row["mark"]], previous[row["mark"]] = raw, row
    lines.update(counted_lines(stored, previous))
    new = b"".join(raw + b"\n" for raw in lines.values())
    if args.check:
        return int(old != new)
    if old != new:
        with atomic_write(path, "wb") as out:
            out.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
