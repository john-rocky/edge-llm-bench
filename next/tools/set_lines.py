"""Do the lines `another set of runs` of the list `cautions` still say what today's page asks two sets of runs for?

    python3 next/tools/set_lines.py

They are the numbers of `devices/sittings-differ.json`, and 10 percent at least. For the processors of the two phones they are what the page asks
two numbers of one row for: `devices/conditions-differ.tsv`, and a fifth more, up to the next tenth of a percent; such a line is in the list only
where it brings back an order that today's page states (`PLACED`). Both files are counted again every morning, and the choice and its check both
believe the list. It writes nothing, names every line that differs, and then ends with 1."""
import argparse
import csv
import json
import math
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEAST = 10.0        # today's APART_SITTINGS
PLACES = {"CPU": "cpu", "GPU": "gpu", "NPU": "npu", "integrated GPU": "igpu"}
REPLIES = {"counted": None, "first": "first"}
MEASURES = "decode_tps", "prefill_tps", "ttft_ms"
PHONES = {"Galaxy S26": "SM-S942Q", "iPhone 18 Pro": "iPhone19,2"}      # the names of that table
MORE = Decimal("1.2")       # today's page asks for this many times what a row differed from itself
PLACED = {("iPhone19,2", "cpu", "short-chat", "later", "decode_tps"), ("iPhone19,2", "cpu", "short-chat", "later", "ttft_ms"),
          ("SM-S942Q", "cpu", "long-context-1024-gen256", "later", "prefill_tps")}


def asked(rows, ids):
    """{(machine, processor, task, replies, measure): (percent, wide)}"""
    return {(ids.get(r["device"], r["device"]), PLACES[r["place"]], r["task"], REPLIES[r["state"]], m): tuple(v and max(v, LEAST) for v in (r[m], r["wide"].get(m)))
            for r in rows for m in MEASURES if r.get(m) is not None}


def of_phones(rows):
    """The same form, from how many times apart one row was between two sets on the processor of a phone. `every long task` is a line without a task."""
    return {(PHONES[r["device"]], "cpu", None if r["task"] == "every long task" else r["task"], None, r["number"]):
            (math.ceil((MORE * Decimal(r["times"]) - 1) * 1000) / 10, None)
            for r in rows if r["place"] == "CPU" and r["device"] in PHONES and r["task"] != "every chat task"}


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def differ(root, lists):
    """A sentence for each line that says something else than the two files, has no number there, or is missing."""
    ids = {name: line["id"] for line in lines(lists / "machines.jsonl") for name in (line["id"], line["label"], *line.get("also", ()))}
    today = asked(json.loads((root / "devices/sittings-differ.json").read_text(encoding="utf-8"))["rows"], ids)
    with open(root / "devices/conditions-differ.tsv", encoding="utf-8", newline="") as f:
        phones = of_phones(csv.DictReader(f, delimiter="\t"))
    of_a_row = {k: phones.get((*k[:3], None, k[4])) for k in PLACED}
    today.update({k: v for k, v in of_a_row.items() if v and (*k[:3], None, k[4]) not in today})
    found = {tuple(line.get(k) for k in ("machine", "processor", "task", "reply", "measure")): (line["percent"], line.get("wide"))
             for line in lines(lists / "cautions.jsonl") if line["fact"] == "set" and "machine" in line and "bytes" not in line and line["percent"] is not None}
    for k in sorted(today.keys() | found.keys(), key=str):
        if today.get(k) != found.get(k):
            said = [f"{v[0]:g} %" + (f", {v[1]:g} % for runs before a repair" if v[1] else "") if v else "nothing" for v in (found.get(k), today.get(k))]
            yield f"{' '.join(str(x) for x in k if x)}: the list says {said[0]}, the count says {said[1]}"


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--root", type=Path, default=ROOT, help="the checkout with the folder devices")
    ask.add_argument("--lists", type=Path, default=ROOT / "next/lists")
    a = ask.parse_args()
    if found := list(differ(a.root, a.lists)):
        print(*found, sep="\n")
        many = len(found) > 1
        sys.exit(f"{a.lists / 'cautions.jsonl'}: {len(found)} line{'s' * many} on another set of runs differ{'' if many else 's'} from the count")


if __name__ == "__main__":
    main()
