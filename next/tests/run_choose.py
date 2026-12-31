"""Exercise the chooser directly on normalized launches. Keep watch separately for the audit."""
import argparse
import gzip
import json
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.choose import choose, read_lists


def encode(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode()


def compress_page(folder):
    raw = (folder / "view.json").read_bytes()
    path = folder / "view.json.gz"
    size = path.write_bytes(gzip.compress(raw, compresslevel=6, mtime=0))
    if gzip.decompress(path.read_bytes()) != raw:
        raise ValueError("The compressed page changed when read back")
    print(f"{path.name} {size:,} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launches", type=Path, required=True)
    parser.add_argument("--lists", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--against", choices=["row", "shown", "group"])
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--source", help="Repository and revision for the page")
    parser.add_argument("--records", type=Path, help="Original records folder for the page")
    parser.add_argument("--gzip", action="store_true", help="Also write a verified gzip copy of the page")
    args = parser.parse_args()
    start = perf_counter()
    lists = read_lists.read(*args.lists)
    if args.against:
        for spec in lists["views"].values():
            spec["against"] = args.against
    opener = gzip.open if args.launches.suffix == ".gz" else open
    with opener(args.launches, "rb") as f:
        launches = [json.loads(s) for s in f if s.strip()]
    if args.reverse:
        launches.reverse()
    loaded = perf_counter()
    view, pairs, where = choose(launches, lists, source=args.source, records=args.records)
    chosen = perf_counter()
    watch = {i: n.pop("watch") for i, n in view["numbers"].items()}
    args.out.mkdir(exist_ok=True, parents=True)
    for key, data in (("view", view), ("pairs", pairs), ("where", where), ("watch-data", watch)):
        size = (args.out / (key + ".json")).write_bytes(encode(data))
        print(f"{key}.json {size:,} bytes")
    if args.gzip:
        compress_page(args.out)
    end = perf_counter()
    print(f"{len(launches):,} launches, {len(where):,} destinations, {len(view['numbers']):,} numbers, "
          f"{len(view['rows']):,} rows, {len(pairs):,} pairs, {len(view['left_out']):,} exclusions")
    print(f"load {loaded-start:.3f} s, choose {chosen-loaded:.3f} s, write {end-chosen:.3f} s, total {end-start:.3f} s")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
