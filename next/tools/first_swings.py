"""Write the lines of `swings` that say how far the numbers of a place move by themselves, from the count that ./bench digest reads.

    python3 next/tools/first_swings.py
    python3 next/tools/first_swings.py --moves scripts/data/version_moves.local.json --lists mine/lists     your own devices

One line for each machine, processor, length of the prompt, runtime (*: every one) and speed, and one for each kind of machine,
processor and measure where few runs were measured. It replaces its own lines and leaves the others as they are, so it can run
again after each new count. A line of yours with the id of one of these stands in its place. --check writes nothing and ends with 1 where the lines are older than the count."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "scripts")]
import changed          # noqa: E402
import read_lists       # noqa: E402


KINDS = {"phone": ["Android", "iPhone"], "Mac": ["Mac"], "PC": ["Windows"], "Linux": ["Linux"]}
MEASURES = {"decode": "decode_tps", "prefill": "prefill_tps", "memory": "memory_mb"}


def thin(moves):
    limits = {}
    for line in json.loads(moves.read_text(encoding="utf-8")).get("thin", []):
        at = line["processor"].lower(), MEASURES[line["metric"]]
        for kind in KINDS.get(line["machine"], []):
            limits[("kind:" + kind, *at)] = line["limit"]
            limits[("*", *at)] = max(line["limit"], limits.get(("*", *at), 0))
    for (machine, processor, measure), percent in sorted(limits.items()):
        yield {"id": f"{machine} {processor} {measure}", "machine": machine, "processor": processor, "measure": measure, "percent": percent}


def lines(moves):
    yield from thin(moves)
    names = {line["label"]: key for key, line in read_lists.read(ROOT / "next/lists")["runtimes"].items()}
    for place in json.loads(moves.read_text(encoding="utf-8"))["places"]:
        runtime = names.get(place["runtime"]) if place["runtime"] else "*"
        if not runtime:
            sys.exit(f"{place['runtime']} has no line. Add it: python3 next/add.py runtime {place['runtime']}")
        at = {"machine": place["device"], "processor": place["processor"].lower(), "task": place["prompt"], "runtime": runtime,
              "measure": place["metric"] + "_tps"}
        yield {"id": " ".join(["place", *at.values()]), "use": "place", **at, "percent": changed.move_limit(place["pairs"], place["sizes"])}


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--moves", type=Path, default=changed.MOVES)
    ask.add_argument("--lists", type=Path, default=ROOT / "next/lists")
    ask.add_argument("--check", action="store_true")
    a = ask.parse_args()
    path = a.lists / "swings.jsonl"
    before = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    def made(x):
        """Whether this program wrote the line: just its own fields, with the id that they make. Any other is a person's."""
        place = ["use"] if x.get("use") == "place" else []
        names = ["machine", "processor", *(["task", "runtime"] if place else []), "measure"]
        return (x.keys() == {"id", "percent", *place, *names} and x["id"] == " ".join([*(["place"] if place else []), *(str(x[k]) for k in names)])
                and bool(place or x["machine"] == "*" or x["machine"].startswith("kind:")))
    kept = [line for line in before if not line.strip() or not made(json.loads(line))]
    theirs = {json.loads(line)["id"] for line in kept if line.strip()}
    new = [json.dumps(line, ensure_ascii=False, separators=(",", ":")) for line in lines(a.moves) if line["id"] not in theirs]
    if a.check:
        if older := {line for line in before if line not in kept} ^ set(new):
            sys.exit(f"{path}: {len(older)} lines differ from the count. Run: python3 next/tools/first_swings.py")
        return
    a.lists.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in kept + new), encoding="utf-8")
    print(f"{path}: {len(new)} lines of the count, {len(kept)} other lines")


if __name__ == "__main__":
    main()
