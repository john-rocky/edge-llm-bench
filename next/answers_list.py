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


def counts():
    """{mark: (the count that holds for this content, its model, its bits)}. files.jsonl says the model, and which marks are one MLX
    file (a folder and its weights): their counts are shared. It keeps a file that has left the model list."""
    groups, marks, files, bits = {}, {}, {}, board._known_bits()[0]
    for raw in (HERE / "lists/files.jsonl").read_bytes().splitlines():
        file = json.loads(raw)
        files[file["mark"]] = file
        for mark in file.get("also", []):
            files.setdefault(mark, file)
    for runtime, entries in right_answers.counted(board.ROOT).items():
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
        yield mark, right_answers.newest(group), file.get("model"), bits.get(mark[7:]) or bits.get(file.get("mark", "")[7:])


def counted_lines():
    """Hold each counted file against the lightest counted MLX file of its model and size, or of any size where none of this size is counted. Only counts
    decide: an MLX file that joins or leaves the model list changes no verdict, and neither does the day on which a file was first timed."""
    found, lightest = list(counts()), {}
    for mark, record, model, entry in found:
        if record["runtime"] == "mlx-swift" and model and entry and (step := board._step_bits(entry, listed=False)):
            key = model, model_bits.size_class(entry)
            lightest[key] = min(lightest.get(key, (float("inf"),)), (step, mark, record, entry), key=lambda x: x[:2])
    for mark, record, model, entry in found:
        size, step = (model_bits.size_class(entry), board._step_bits(entry, listed=False)) if entry else (None, None)
        mlx = lightest.get((model, size)) or min((x for key, x in lightest.items() if key[0] == model), key=lambda x: x[:2], default=None)
        lighter = mlx and step and step < .99 * mlx[0] and (size != 8 or model_bits.differences(entry, mlx[3]))     # as board._lighter_file() has it
        failed = lighter and board.fewer_right(record, mlx[2]).startswith(board.FEWER_RIGHT)
        right = record["right"][:maths.COUNT].count("1")
        line = dict(mark=mark, ok=not failed, text=f"{right} of {maths.COUNT} right")
        if record["runtime"] != "mlx-swift" and not (step and (model, size) in lightest):       # no MLX file of its size counted, or no known width
            line["uncompared"] = True
        yield mark, json.dumps(line).encode("utf-8")


def main(argv=None, path=HERE / "lists/answers.jsonl"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 if the list needs updating, without writing it")
    args = parser.parse_args(argv)
    old = path.read_bytes() if path.exists() else b""
    lines = {json.loads(raw)["mark"]: raw for raw in old.splitlines()}
    lines.update(counted_lines())
    new = b"".join(raw + b"\n" for raw in lines.values())
    if args.check:
        return int(old != new)
    if old != new:
        with atomic_write(path, "wb") as out:
            out.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
