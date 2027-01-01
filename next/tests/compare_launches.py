"""Run from each checkout with the same scratch directory, baseline first.

python3 -B ../work/next/tests/compare_launches.py ../snapshot --save
python3 -B next/tests/compare_launches.py ../snapshot
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
import random
import sys

sys.path.insert(0, str(Path.cwd()))
from next import read, read_lists
from next.choose import choose

AT = "2027-01-01T00:00:00Z"


def snapshot(folder, directory, save, name):
    lists = read_lists.read()
    xs, ledger = read.read(folder, lists, **({} if save else dict(made_at=AT)))
    print(name, len(xs), Counter(x.get("kind") for x in xs), flush=True)
    view, pairs, where = choose(xs, lists, made=dict(at=AT, source="records"))
    with (directory / (name + ".jsonl")).open("w" if save else "r", encoding="utf-8") as f:
        def check(data, label):
            line = json.dumps(data, sort_keys=True, allow_nan=False) + "\n"
            if save:
                f.write(line)
            else:
                expected = f.readline()
                if line != expected:
                    old = json.loads(expected)
                    fields = [k for k in old.keys() | data.keys() if old.get(k) != data.get(k)] if isinstance(data, dict) else []
                    raise AssertionError((name, label, fields))
        for x in xs:
            check({k:v for k,v in x.items() if k != "recorded_start"}, x["id"])
        for key, n in view["numbers"].items():
            check(n, key)
        check(view["rows"], "rows")
        check(pairs, "pairs")
        check(read.went(ledger, where), "destinations")
        if not save:
            assert not f.readline()
    print(name, len(view["numbers"]), "numbers", len(view["rows"]), "rows", flush=True)
    return xs


def form_one(xs, folder, count=300):
    """Use measurements from real launches. The raw tree predates form 1."""
    pool = defaultdict(list)
    for x in xs:
        pool[x.get("kind")].append(x)
    rng = random.Random(20270101)
    folder.mkdir(exist_ok=True)
    fields = ("id set start machine unit system kind processor model task runtime program release "
              "order file conditions context settings passes broken purpose").split()
    with (folder / "sample.jsonl").open("w", encoding="utf-8") as f:
        for group in pool.values():
            rng.shuffle(group)
            group.sort(key=lambda x: bool(x.get("broken")))
            for x in group[:count]:
                d = {k:x[k] for k in fields if k in x}
                d.update(form=1, asked_replies=len(x["passes"]))
                print(json.dumps(d, allow_nan=False), file=f)


def saved_launches(directory):
    with (directory / "legacy.jsonl").open(encoding="utf-8") as f:
        for line in f:
            x = json.loads(line)
            if "passes" not in x or not isinstance(x["passes"], list):
                break
            yield x


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--all-current", action="store_true",
                        help="also replay the entire saved launch list as form 1, without rereading legacy records")
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True)
    if args.all_current:
        current = args.directory / "all-form1"
        if args.save:
            form_one(saved_launches(args.directory), current, None)
        snapshot(current, args.directory, args.save, "all-current")
        return
    raw = Path("results/raw")
    current = args.directory / "form1"
    xs = snapshot(raw, args.directory, args.save, "legacy")
    if args.save:
        form_one(xs, current)
    del xs
    snapshot(current, args.directory, args.save, "current")


if __name__ == "__main__":
    main()
