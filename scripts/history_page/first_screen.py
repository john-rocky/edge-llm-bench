#!/usr/bin/env python3
"""How one runtime stands in the rows of the first screen, by one list and one count for every program that says it.

  python3 scripts/history_page/first_screen.py [--results DIR] [--subject NAME]

methodology/first-screen.tsv names the rows: one model on one processor of one device, with 1,024 tokens in and 256 out, in files of the
same bits. The list is what the numbers are out of: a row in which nothing can be compared stays in it and says why, and a record of
anything else moves nothing. A block of lines for each speed: each row read from the runtime's side by the colours of the tables, place by
place and for all rows, then the orders that are proven. At the end the names of the rows without a comparison. Nothing is compared here: the
colours come from the function that paints a row (standings.marks), the orders from the one that names an order (standings.order). ./bench page
prints the same lines for this repository's records. Stdlib only, no network.
"""
import argparse
import collections
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import digest  # noqa: E402
import names  # noqa: E402
import standings as S  # noqa: E402
from records import ROOT, read  # noqa: E402
from words import listing, plural, task_words  # noqa: E402

LIST = os.path.join("methodology", "first-screen.tsv")
COLUMNS = ("platform", "device", "processor", "model", "bits")
BITS = ("w4", "w8", "w4h8")
SPEED = {"decode_tps": "reply speed", "prefill_tps": "prompt speed"}
SHOWN = {"fastest": "fastest", "level": "level with the fastest", "behind": "behind"}
OTHER = {None: "left out of the colours", "alone": "no other runtime's number", "unusable": "no usable run", "open": "no run stored"}
NAMED = {"open": "{} has no stored run of this test for", "unusable": "{} has stored runs of this test, but no number, for",
         "alone": "No other runtime has a number in this test for"}
BIT_WORDS = {"w4": "4 bits", "w8": "8 bits", "w4h8": "4 bits with an 8-bit output layer"}


def listed(root=ROOT):
    """The rows of the list, each a dict of COLUMNS, as the page names them."""
    with open(os.path.join(root, LIST), encoding="utf-8") as fh:
        head, *rows = [line.rstrip("\n").split("\t") for line in fh if line.strip() and not line.startswith("#")]
    if tuple(head) != COLUMNS or any(len(row) != len(COLUMNS) or not all(row) for row in rows):
        raise ValueError(f"{LIST}: want the columns {', '.join(COLUMNS)}, all of them filled")
    if wrong := [row for row in rows if row[-1] not in BITS]:
        raise ValueError(f"{LIST}: {' '.join(wrong[0])}: bits are one of {', '.join(BITS)}")
    return [dict(zip(COLUMNS, row)) for row in rows]


def processor_order(processor):
    return {"CPU": 0, "GPU": 1, "NPU": 2}.get(processor, 3)


def place_key(platform, device, processor, *, rows=None, fresh=False, name=None):
    """Sort a record's place by its first appearance in the list, then the other places by device and processor.
    Pass the same fresh flag for every processor of a device measured in the last run. A page may supply its
    display name and reuse the rows returned by listed()."""
    if rows is None:
        rows = listed()
    rank = device_rank = len(rows)
    for index, row in enumerate(rows):
        if (row["platform"], row["device"]) == (platform, device):
            device_rank = min(device_rank, index)
            if row["processor"] == processor:
                rank = index
                break
    if name is None:
        name = names.device_name(device, ())[0]
    return (rank == len(rows), not fresh, rank, device_rank, name.casefold(), device, platform,
            processor_order(processor), processor)


def last_devices(data):
    """A device counts as measured if any processor ran, including a run with a helper model."""
    return {(platform, device) for tables in (data["tables"], data["pairs"])
            for (platform, device, _, _), rows in tables.items()
            if any(p["sitting"] in data["last"] for row in rows for line in row["cells"].values() for p in line["every"])}


def fits(row, bits):
    """Is a file with these bits (names.bits_of) one of this row of the list? A file with an output layer of 8 bits has a row of its own only where the
    list has one for that model ("apart", set by count)."""
    if bits["class"] == 8:
        return row["bits"] == "w8"
    if row.get("apart"):
        return row["bits"] == ("w4h8" if "output 8" in bits["text"] else "w4")
    return row["bits"] == "w4"


def on_page(data, row, who, metric):
    """The page's row for one of the list, read from the side of this runtime, None where it has no number. It holds the numbers in files with the bits of
    the list's row, whatever their version, and of another runtime with two forms or files both, as the table that is painted. Where a second build of
    this runtime alone has a number, as one of its main branch, the row is read from that one."""
    found = []
    for r in data["tables"].get((row["platform"], row["device"], row["processor"], S.HEAD_TASK), []):
        if r["model"] != row["model"]:
            continue
        cells = {rt: line for rt, line in r["cells"].items() if fits(row, line["current"]["bits"]) and S.regression_value(line["current"], metric) is not None}
        for mine in (rt for rt, line in cells.items() if line["family"] == who and not line["own"]):
            read = dict(r, subject=who, against=mine)
            found.append(dict(read, cells={rt: line for rt, line in cells.items() if rt == mine or S.compared(read, line)}))
    # the released build before another one, the file that the comparison reads, the others with theirs, then the one with the faster reply
    return max(found, default=None, key=lambda r: (r["against"] == who, not unread(r["cells"][r["against"]]), -sum(map(unread, r["cells"].values())),
                                                   r["cells"][r["against"]]["current"]["decode_tps"] or 0))


def unread(line):
    """Is this a number in a file, or of a form, that the comparison does not read?"""
    return bool(line["current"]["a"].get("other_file"))


def program(line):
    """The runtime of a number, one name for its two forms (MLX in Swift and in Python)."""
    return S.judge.SECOND_FORMS.get(line["arm"], line["arm"])


def one_form(row):
    """The row as the orders read it: of a runtime with two forms or files only the one that the comparison reads (render_leaderboard.read_files), where
    that one stands in the row."""
    read = {program(line) for line in row["cells"].values() if not unread(line)}
    return dict(row, cells={rt: line for rt, line in row["cells"].items() if rt == row["against"] or not (unread(line) and program(line) in read)})


def ran(data, row, who):
    """Is any run of this runtime stored for a row of the list, whatever became of its number?"""
    return any(r["task"] == S.HEAD_TASK and (r["platform"], r["device"]) == (row["platform"], row["device"])
               and names.runtime_of(r["platform"], r["runtime"])[:2] == (who, row["processor"])
               and names.model_name(r["model_id"], names.file_name(r)) == row["model"] and fits(row, names.bits_of(r)) for r in data["folder"].rows)


def shown(row, metric):
    """(what the table of one row says of the runtime it is read from: 'fastest', 'level' or 'behind', None = its number is out of the colours; does a ※ there
    say that an order is not proven). The colours decide. A number without a colour, between the green ones and the red ones, is behind."""
    who = row["against"]
    best, marked = digest.green(row, metric, who)
    return ("fastest" if best == [who] else "level" if who in best else "behind") if best else None, marked


def proven(row, metric):
    """What can be said of the runtime a row is read from against every other one: 'behind' where one of them is ahead, 'ahead' or 'level' where
    each of them has an answer; None = not proven. An order between files of different bits is one of the files, not of the runtimes: 'files'. An
    older version, or a build between two, proves nothing of a runtime."""
    answers = []
    for rt, line in row["cells"].items():
        if not S.compared(row, line):
            continue
        if any(side["outdated"] or S.judge.release_mark(side["current"]) for side in (line, row["cells"][row["against"]])):
            answers.append(None)
            continue
        way, why = S.stands(row, rt, metric)
        answers.append(way or ("files" if any(S.HIGHER in reason[1:] for reason in why) else None))
    for said in ("behind", None, "files", "level"):
        if said in answers:
            return said
    return "ahead" if answers else None


def count(data, who, metric, root=ROOT, *, rows=None):
    """[(row of the list, the page's row for it or None, shown() or why there is nothing to compare, is it marked, proven() or 'open')], as long as
    the list. 'alone': no other runtime has a number; 'unusable': runs are stored and none gives a number; 'open': no run of this test is stored."""
    out = []
    if rows is None:
        rows = listed(root)
    for row in rows:
        row["apart"] = any(r["bits"] == "w4h8" and all(r[k] == row[k] for k in COLUMNS[:-1]) for r in rows)
        found = on_page(data, row, who, metric)
        if found and len(found["cells"]) > 1:
            out.append((row, found, *shown(found, metric), proven(one_form(found), metric)))
        else:
            out.append((row, None, "alone" if found else "unusable" if ran(data, row, who) else "open", False, "open"))
    return out


def in_words(found):
    """'fastest 1, level with the fastest 0, behind 2, no usable run 1, no run stored 3'; the first three only where something could be compared, and of the
    others those that occur."""
    n, compared = collections.Counter(found), any(said in SHOWN for said in found)
    return ", ".join([f"{words} {n[key]}" for key, words in SHOWN.items() if compared] + [f"{words} {n[key]}" for key, words in OTHER.items() if n[key]])


def row_names(data, rows, every):
    """'MiniCPM5 2B on the GPU of the Galaxy S26 and iPhone 18 Pro; Qwen 3 0.6B in 8 bits on the GPU of the Mac Studio (M4 Max)': rows of the list by their
    models, with the processor, because the same test may have numbers on another one of that device, and with the bits where the list, `every`, has the
    model with others in that place too."""
    models = collections.defaultdict(list)
    for row in rows:
        several = sum(all(r[k] == row[k] for k in COLUMNS[:-1]) for r in every) > 1
        bits = "4 bits without an 8-bit output layer" if row["bits"] == "w4" and row["apart"] else BIT_WORDS[row["bits"]]
        models[row["model"] + (f" in {bits}" if several else ""), row["processor"]].append(digest.device(data, row["device"]))
    return "; ".join(f"{model} on the {processor} of the {listing(dict.fromkeys(devices))}" for (model, processor), devices in models.items())


def lines(data, root=ROOT):
    """The count in words: a block for each speed, then the names of the rows without a comparison. No speed itself stands in them."""
    who, out, without = data["subject"] or names.PIVOT, [], collections.defaultdict(list)
    every, fresh = listed(root), last_devices(data)

    def by_place(row):
        device = row["platform"], row["device"]
        return place_key(*device, row["processor"], rows=every, fresh=device in fresh)

    for metric in S.SPEEDS:
        rows, places = count(data, who, metric, rows=every), collections.defaultdict(list)
        for row, _, said, _, _ in sorted(rows, key=lambda item: by_place(item[0])):
            places[row["platform"], row["device"], row["processor"]].append(said)
            if said in NAMED and row not in without[said]:
                without[said].append(row)
        orders, lost = collections.Counter(order for *_, order in rows), [one_form(found) for _, found, _, _, order in rows if order is None]
        out.append(f"{who}, {SPEED[metric]}, {task_words(S.HEAD_TASK)[0]}. Each row is read by the rule that colours the tables:")
        out += [f"  {digest.device(data, device)}, {processor}, {plural(len(found), 'row')}: {in_words(found)}" for (_, device, processor), found in places.items()]
        out.append(f"  All {plural(len(rows), 'row')}: {in_words([said for _, _, said, _, _ in rows])}")
        out.append(f"  Rows in which a note (※) says that an order is not proven: {sum(mark for *_, mark, _ in rows)}")
        out.append(f"  Proven orders only, against every other runtime of a row: ahead in {orders['ahead']}, behind in {orders['behind']}, about the same in {orders['level']}")
        if orders["files"]:
            out.append(f"  Rows in which the order is one of the files, which have not the same bits: {orders['files']}")
        if lost:
            out.append(f"  Most frequent reason why an order is not proven: {digest.common_reason(lost, (metric,))}")
    out.append("These lines count the runs stored in this repository.")
    for said, text in NAMED.items():
        if without[said]:
            out.append(f"  {text.format(who)}: {row_names(data, sorted(without[said], key=by_place), every)}.")
    return out


def main(argv=None):
    import news
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", metavar="DIR", default=os.path.join(ROOT, "results"), help="the folder that holds raw/ (default: this checkout's results/)")
    ap.add_argument("--subject", metavar="NAME", help=f"from the side of another runtime than {names.PIVOT}, for example llama.cpp")
    args = ap.parse_args(argv)
    subject = names.runtime_named(args.subject) if args.subject else None
    if args.subject and not subject:
        ap.error(f"--subject {args.subject}: give one of {', '.join(name for _, name in names.RUNTIMES)}")
    if not os.path.isdir(os.path.join(args.results, "raw")):
        ap.error(f"{args.results} has no raw/ folder")
    print("\n".join(lines(news.compute(read(args.results), subject))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
