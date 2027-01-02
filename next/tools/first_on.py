#!/usr/bin/env python3
"""Make a run that names no file take, at each place, the files that the list of tracked models runs there.

    python3 next/tools/first_on.py [--dry-run]

What that list runs is what scripts/model_list.py's pick() answers for models/tracked-models.json: on Macs, iPhones and Android phones.
Where all of these take the same files on a processor, Linux and Windows machines take them too, so that one file gives numbers everywhere.
This writes `first_on` into lines of next/lists/files.jsonl and puts a line before the others of its model and kind where the order alone is
enough. Keep manual selections for individual machines, Linux, Windows and particular runtimes. One exception: where Macs, iPhones and Android
phones took different files and now take the same again, Linux and Windows follow them, and each place that changes its file is named.
A file that its own page names for another processor (`made_for`) is left out there. One that its page names for this processor alone, and that a run
takes now, stays, unless it failed its check in next/lists/answers.jsonl. Both are named, and are no difference. It ends with 0 when every place agrees,
with 1 when some do not, which it names."""
import argparse
import collections
import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "scripts")]
import read_lists       # noqa: E402
import run              # noqa: E402

PLATFORMS = {"Mac": "mac", "iPhone": "ios", "Android": "android"}
OTHERS = ("Linux", "Windows")       # the list of tracked models has no word for them
PROCESSORS = ("cpu", "gpu")


def tracked(files):
    """{(model, kind of file, width): {(kind of machine, processor, runtime): ids}}, and the files that no line has."""
    import model_files
    import model_list
    lines = {}
    for f in files:
        if not f.get("with"):
            for name in (f.get("mark"), f["from"].rstrip("/")):
                lines.setdefault(name, f)
    wanted, missing = collections.defaultdict(lambda: collections.defaultdict(set)), []
    runtimes = model_files.RUNTIMES + model_files.EXTRA_RUNTIMES
    for m, s, runtime, (kind, platform), cpu in itertools.product(model_list.load()["models"], model_files.SETS, runtimes, PLATFORMS.items(), PROCESSORS):
        if f := model_list.pick(m, s, runtime, cpu, platform):
            place = "hf:" + model_list.ref_of(f).rstrip("/")
            if line := lines.get(f"sha256:{f['sha256']}") or lines.get(place):     # one content can lie in several repositories
                wanted[line["model"], line["kind"], line.get("facts", {}).get("bits")][kind, cpu, runtime].add(line["id"])
            elif place not in missing:
                missing.append(place)
    return wanted, missing


def checks(row, answers):
    return [answers[mark] for mark in (row.get("mark"), *row.get("also", [])) if mark in answers]


def fitting(files, wanted, answers=()):
    """What is wanted without the files that their own pages name for another processor there, and with those that a run takes because their pages
    name them for this one alone. A sentence for each of them."""
    files, alike, fit, kept, out = {f["id"]: f for f in files}, collections.defaultdict(list), {}, {}, []
    for f in files.values():
        if not f.get("with"):
            alike[f["model"], f["kind"], f.get("facts", {}).get("bits")].append(f)
    def alone(name, cpu):
        return {p.get("processor") for p in files[name].get("made_for", [])} == {cpu}
    for key, places in wanted.items():
        for place, ids in places.items():
            kind, cpu = place[:2]
            taken = {name for name in run.first_of_each(alike[key], "", *place) if not read_lists.stands_beside(files[name], "", *place)}
            stay = {name for name in taken if all(c["ok"] for c in checks(files[name], answers))}
            if stay and all(alone(name, cpu) for name in taken) and not any(alone(name, cpu) for name in ids):
                fit.setdefault(key, {})[place] = stay
                for name in stay:
                    kept.setdefault((name, cpu), []).append(kind)
                continue
            for name in sorted(ids):
                if instead := read_lists.left_out(files[name], "", *place):
                    out.append(f"{key[0]} {key[1]} {key[2] or 'no width'} on {kind} {cpu}: {name} is left out, its page names it for the "
                               f"{' or the '.join(instead)}.")
                else:
                    fit.setdefault(key, {}).setdefault(place, set()).add(name)
    for (name, cpu), kinds in kept.items():
        told = [c["text"].split(";")[0] for c in checks(files[name], answers)]
        out.append(f"{name} stays on {', '.join(dict.fromkeys(kinds))} {cpu}, it is made for the {cpu} alone. "
                   + (f"Its answers: {told[0]}." if told else "Nobody has checked its answers."))
    return fit, out


def named(at, every):
    """The places in as few words as say them."""
    if at == every:
        return [{"machine": "*"}]
    words, left = [], set(at)
    for cpu in PROCESSORS:
        if (whole := {p for p in every if p[1] == cpu}) and whole <= at:
            words.append({"processor": cpu})
            left -= whole
    for kind in (*PLATFORMS, *OTHERS):
        here = [cpu for cpu in PROCESSORS if (kind, cpu) in left]
        words += [{"machine": f"kind:{kind}"}] if len(here) == len(PROCESSORS) else [{"machine": f"kind:{kind}", "processor": cpu} for cpu in here]
    return words


def arranged(rows, bits, wanted):
    """The lines of one model and kind, changed so that each place takes the files that are wanted there. wanted: of the files of one width."""
    if not any(disagreements(rows, {(rows[0]["model"], rows[0]["kind"], bits): wanted})):
        return rows
    # The tracked list supplies the general places. Choices for one program are written by hand.
    general = collections.defaultdict(set)
    for place, ids in wanted.items():
        general[place[:2]].update(ids)
    wanted = general
    # Where the tracked kinds of machine take different files, their list says nothing of Linux and Windows: these keep what they take today.
    alike = [r for r in rows if r.get("facts", {}).get("bits") == bits and not r.get("with")]
    def first(kind, cpu):       # a file that only stands beside another one takes no place
        taken = [r for r in alike if r["id"] in run.first_of_each(alike, "", kind, cpu, None)]
        return {r["id"] for r in taken if not read_lists.stands_beside(r, "", kind, cpu)} or {r["id"] for r in taken}
    again = set()       # processors where the tracked kinds take one file again: the words that kept the others apart go
    for cpu in PROCESSORS:
        kinds = [kind for kind, c in general if c == cpu]
        if any(general[kind, cpu] != general[kinds[0], cpu] for kind in kinds):
            wanted = {**wanted, **{(kind, cpu): today for kind in OTHERS if (today := first(kind, cpu))}}
        elif any(first(kind, cpu) != first(kinds[0], cpu) for kind in kinds):
            again.add(cpu)
    at = {key: {place for place, ids in wanted.items() if key in ids} for key in set().union(*wanted.values())}
    def by_hand(row):       # places that the list of tracked models knows nothing of
        kept = []
        for p in row.get("first_on", []):
            machine, cpu = p.get("machine", "*"), p.get("processor", "*")
            if "runtime" in p or machine not in ("*", *(f"kind:{kind}" for kind in (*PLATFORMS, *OTHERS))) or cpu not in ("*", *PROCESSORS):
                kept.append(p)
            elif machine[5:] in OTHERS:
                left = [c for c in PROCESSORS if cpu in ("*", c) and (machine[5:], c) not in wanted and c not in again]
                kept += [p] if len(left) == len(PROCESSORS) else [{"machine": machine, "processor": c} for c in left]
        return kept
    alone = collections.Counter(min(ids) for ids in wanted.values() if len(ids) == 1)
    # The file that most places take needs no word, unless it stands beside another one somewhere.
    quiet = next((key for key, n in alone.most_common() if n == len(at[key])
                  and all(run.unassigned(by_hand(r)) and not r.get("beside_on") for r in rows if r["id"] == key)), None)
    result = []
    for row in rows:
        if row.get("facts", {}).get("bits") == bits and not row.get("with"):
            places = by_hand(row) + (named(at[row["id"]], set(wanted)) if row["id"] in at and row["id"] != quiet else [])
            if len(places) != len(row.get("first_on", [])) or any(p not in places for p in row.get("first_on", [])):
                row = {k: v for k, v in row.items() if k != "first_on"}
                row.update({"first_on": places} if places else {})
        result.append(row)
    if quiet:
        free = [r for r in result if r.get("facts", {}).get("bits") == bits and not r.get("with") and run.unassigned(r.get("first_on", []))]
        line = next(r for r in free if r["id"] == quiet)
        if any(run.first_of_each([line, *free], "", *place) != {quiet} for place in at[quiet]):
            result[result.index(line)] = dict(line, first_on=by_hand(line) + named(at[quiet], set(wanted)))
        elif free[0] is not line:
            result = [line, *(r for r in result if r is not line)]
    return result


def turned(before, after, bits):
    """The places on Linux and Windows that take another file now, in words."""
    for place in itertools.product(OTHERS, PROCESSORS):
        was, now = ({f["id"] for f in rows if f["id"] in run.first_of_each(rows, "", *place, None)} for rows in
                    ([f for f in some if f.get("facts", {}).get("bits") == bits and not f.get("with")] for some in (before, after)))
        if was != now:
            yield f"{' '.join(place)} takes another file now: {', '.join(sorted(now))} instead of {', '.join(sorted(was))}"


def disagreements(files, wanted):
    for (model, kind, bits), places in wanted.items():
        some = [f for f in files if (f["model"], f["kind"], f.get("facts", {}).get("bits")) == (model, kind, bits) and not f.get("with")]
        asked = dict(places)
        for way in dict.fromkeys(p[1:] for p in places):
            there = [ids for place, ids in places.items() if place[1:] == way]
            if there and all(ids == there[0] for ids in there):
                asked.update({(kind_of, *way): there[0] for kind_of in OTHERS
                              if not any(p.get("machine") == f"kind:{kind_of}" and read_lists.is_here(p, "", kind_of, *way)
                                         for f in some for p in f.get("first_on", []))
                              and not any(read_lists.left_out(f, "", kind_of, *way) for f in some if f["id"] in there[0])})
        for place, ids in asked.items():
            machine, cpu = place[:2]
            # What only stands beside them for a while (`beside_on`) is no difference. Once it is the one that is wanted, it is.
            beside = {f["id"] for f in some if f["id"] not in ids and read_lists.stands_beside(f, "", *place)}
            if (taken := run.first_of_each(some, "", *place) - beside) != ids:
                yield f"{model} {kind} {bits or 'no width'} on {machine} {cpu}: a run takes {sorted(taken)}, the tracked models {sorted(ids)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="say what would change and write nothing")
    dry = parser.parse_args().dry_run
    folder = ROOT / "next/lists"
    path = folder / "files.jsonl"
    with read_lists._locked(folder):
        book = read_lists.read(folder)
        wanted, missing = tracked(book["files"].values())
        wanted, out = fitting(book["files"].values(), wanted, book.get("answers", {}))
        raw = path.read_bytes().splitlines(keepends=True)
        slots, groups = {key: int(book.where("files", key).rsplit(":", 1)[1]) - 1 for key in book["files"]}, collections.defaultdict(list)
        for f in book["files"].values():
            groups[f["model"], f["kind"]].append(f)
        new, changed, moved, told = list(raw), [], [], []
        for (model, kind), rows in groups.items():
            after = rows
            for (m, k, bits), places in wanted.items():
                if (m, k) == (model, kind):
                    before, after = after, arranged(after, bits, places)
                    told += turned(before, after, bits)
            for old, row in zip(rows, after):
                line = raw[slots[row["id"]]]
                if row != book["files"][row["id"]]:
                    changed.append(row["id"])
                    line = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                new[slots[old["id"]]] = line.rstrip(b"\r\n") + b"\n"
            moved += [b["id"] for a, b in zip(rows, after) if a["id"] != b["id"] and rows.index(book["files"][b["id"]]) > after.index(b)]
        data = b"".join(new)
        wrong = list(disagreements(read_lists.read(folder, _changes={path: data})["files"].values(), wanted))
        if data != path.read_bytes() and not dry:
            read_lists._replace(path, data)
    for key in changed:
        print("first_on:", key)
    for key in moved:
        print("goes first now:", key)
    print(*told, *out, *wrong, *(f"{place} has no line. Add it: python3 next/add.py file {place} --shared" for place in missing), sep="\n")
    print(f"{sum(map(len, wanted.values()))} places of {len(wanted)} models and widths, {len(wrong) + len(missing)} do not agree. "
          f"{len(changed)} lines changed, {len(moved)} moved{'. Nothing written' if dry else ''}.")
    return int(bool(wrong or missing))


if __name__ == "__main__":
    sys.exit(main())
