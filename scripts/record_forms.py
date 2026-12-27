#!/usr/bin/env python3
"""record_forms: the ways in which a run may be written down. What reads results/summary/device-runs.csv can then know what
may come, before it comes.

  python3 scripts/record_forms.py                  the ways of the summary's runs that the list does not have (exit 1), or none (0)
  python3 scripts/record_forms.py --columns        the table got a new column: take its name into the list, and no way of a run
  python3 scripts/record_forms.py DIR...           the same question about folders of results/raw
  python3 scripts/record_forms.py DIR... --allow   and add their ways to the list (--new-kind: also a new kind)
  --list FILE                                      another list than methodology/record-forms.tsv, for a program with a list of its own
  python3 scripts/record_forms.py --write          write a list that is not there yet, from the summary

A new model, another file of a model and a release whose name is written like the ones before need no new line. A new way is

  kind         a platform and runtime with a kind of task that they never ran
  field        a column that no run on this platform ever filled
  empty        no value where every run of this kind had one until now (in the list: "always"): what says which row it belongs to, or a number that is shown
  word         a word that never stood in a column with a few fixed words
  version      a release written in another form (v0.21.0, b13368, 0.33.0 and a commit are four); what stands in brackets does not count
  bits         a description of a file's bits in other words, part by part; what stands in brackets does not count
  flag         a mark on a run (scripts/run_flags.py) that no run had
  setting      a setting that no run named
  two at once  two releases of one runtime in one set of runs, on a platform where that never was

A column that the table got after the list was written is no way of a run: who adds one runs --columns in the same commit.

Allow a way only after `./bench page` was built with such runs, they were counted in it, and its numbers, orders and colours
were right; runs made up for that are as good. A program with a list of its own leaves out the runs that
unlisted() names, right after it has read the table, and says so (REASON). Two things stop at the door instead (stops()): the
first runs of a kind, and a run without one of the columns that say which row it belongs to (KEY, and those of KEY_OF_KIND that
every run of its kind has). The second is never allowed: repair the program that measured it. scripts/session_check.py asks for
every set of runs before it is committed (rule new-form).
"""
import argparse
import collections
import contextlib
import csv
import datetime
import io
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from run_flags import INCOMPLETE  # noqa: E402
LIST_REL, SUMMARY_REL = os.path.join("methodology", "record-forms.tsv"), os.path.join("results", "summary", "device-runs.csv")
HOLDS = False       # True: session_check.py keeps back the rows with a way that stops(); False: it only says every new way

# what says which row a run belongs to: every run of a set from KEY_SINCE on has these, and those of a kind that all its runs have
KEY = ("source", "campaign", "platform", "timestamp", "runtime", "engine_version", "model_id", "quantization", "task", "device", "os_version")
KEY_SINCE = "2026-10-08"
KEY_OF_KIND = ("engine_artifact", "model_file", "model_sha256", "harness_stamp", "context_tokens", "cpu_threads", "run_settings")
# columns with a few fixed words
WORDS = ("schema_version", "prompt_version", "thermal_initial", "thermal_final", "battery_state", "backend_registered", "mem_way", "mem_state", "pass_state", "ttft_clock", "ttft_how",
         "beside_read", "beside", "cpu_mask", "prompt_tokens_from", "gen_tokens_from", "engine_cache", "made_again")
# the numbers that pages and tables show, and how they were taken; any other column may be empty now and then (a run without a mark has no run_flags)
SHOWN = ("decode_tps", "prefill_tps", "ttft_ms", "ttft_how", "ttft_engine_ms", "reply_tps", "prompt_tokens", "gen_tokens", "prompt_version", "pass_state", "mem_resident_peak_mb",
         "mem_footprint_peak_mb")
# columns that say who, when and which file: no news about a platform
OWN = {*KEY, "os_build", "model_file", "source_record", "engine_cache_from", "engine_stamped"}

HEAD = "# The ways in which a run may be written down. scripts/record_forms.py reads and writes this list; since = the day of the first set of runs written that way, or the day it was tried before."
# a commit: after main- or main@ in any length, after -g from 4 signs on, after @ from 7 on, and wherever 7 or more signs of a hash with a digit and a letter among them end a word
COMMIT = re.compile(r"(?<=\bmain[-@])[0-9a-f]{3,}|(?<=-g)[0-9a-f]{4,}\b|(?<=@)[0-9a-f]{7,}\b|(?<![0-9a-f])(?!b\d+(?![0-9a-f]))(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,64}(?![0-9A-Za-z])")
WAYS = ("kind", "field", "empty", "word", "version", "bits", "flag", "setting", "two at once")
Known = collections.namedtuple("Known", "number columns ways always")      # the list: its number, the table's columns, {way: the first day}, {kind: the columns that all its runs have}


def shape(text):
    """How a name is written: its letters and signs, 9 for every number, one word for a commit, and nothing of what stands in brackets."""
    text = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", "()", " ".join(text.split()))
    return re.sub(r"\d+", "9", COMMIT.sub("commit", text))


def bits_words(text):
    """The same for a description of bits: "body INT4 block 32, FLOAT16; embedding INT8 per channel" is body and embedding, and three forms of weights."""
    parts = [p.partition(" ") for p in shape(text).split("; ")]
    if not all(name in ("body", "embedding", "head", "ple") for name, _, _ in parts):
        return {shape(text)}
    return {name for name, _, _ in parts} | {form for _, _, forms in parts for form in re.split(r", | / ", forms)}


def kind_of(row):
    """Platform, runtime and kind of task: prompts of one kind differ in length alone."""
    task = next((kind for start, kind in (("short-chat", "chat"), ("native-benchmark", "counted tokens"), ("long-context", "text"))
                 if row["task"].startswith(start)), row["task"])
    return " ".join(f"{row['platform']} {row['runtime']} {task}".split())


def day_of(row):
    return os.path.basename(row["campaign"])[:10]


def that_count(rows):
    """Without the runs of a week on lab phones that count nowhere: their rows in the summary have no numbers."""
    return [r for r in rows if INCOMPLETE not in (r.get("run_flags") or "").split(",")]


def ways_of(row):
    """[(way, where, what)] of one run of the summary, each once."""
    out = [("kind", kind_of(row), "")]
    out += [("field", row["platform"], k) for k, v in row.items() if v and k not in OWN]
    out += [("word", k, " ".join(row[k].split())) for k in WORDS if row.get(k)]
    out += [("flag", "", shape(f)) for f in (row.get("run_flags") or "").split(",") if f]
    out += [("setting", "", " ".join(s.partition("=")[0].split())) for s in re.split(r"; (?![^(]*\))", row.get("run_settings") or "") if s]
    if row.get("engine_version"):
        out.append(("version", " ".join(row["runtime"].split()), shape(row["engine_version"])))
    if row.get("quantization"):
        out += [("bits", "", words) for words in sorted(bits_words(row["quantization"]))]
    return list(dict.fromkeys(out))


def ways(rows):
    """{(way, where, what): the runs written that way}."""
    out, together = collections.defaultdict(list), collections.defaultdict(list)
    for r in that_count(rows):
        for way in ways_of(r):
            out[way].append(r)
        if r.get("engine_version"):
            together[tuple(r[k] for k in ("campaign", "device", "platform", "runtime", "model_id", "model_file", "task", "context_tokens"))].append(r)
    for (_, _, platform, runtime, *_), runs in together.items():
        if len({r["engine_version"] for r in runs}) > 1:
            out["two at once", platform, runtime] += [r for r in runs if "_beside" in os.path.basename(r["source"])] or runs
    return out


def days(rows):
    """{way: the day of the first set of runs written that way}."""
    return {way: min(map(day_of, runs)) for way, runs in ways(rows).items()}


def always(rows):
    """{kind: the columns that every run of the kind has, of those that say which row it belongs to and of SHOWN}."""
    out = {}
    for r in that_count(rows):
        has = {k for k in KEY_OF_KIND + SHOWN if r.get(k)}
        out[kind_of(r)] = out.get(kind_of(r), has) & has
    return out


def listed(top=ROOT):
    """The list of a checkout (Known), None without one."""
    return read(os.path.join(top, LIST_REL))


def read(path):
    """A list (Known), None where there is none. ValueError: it cannot be read, or a line of it is broken."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln.rstrip("\n").split("\t") for ln in fh if ln.strip() and not ln.startswith("#")]
        number, columns, _, *lines = lines
        for name, where, what, since in lines:
            if name not in ("always", *WAYS) or not (where or what) or name in ("always", "kind") and len(where.split()) < 3:
                raise ValueError
        return Known(int(number[1]), set(columns[1].split()), {tuple(x[:3]): x[3] for x in lines if x[0] != "always"}, {x[1]: set(x[2].split()) for x in lines if x[0] == "always"})
    except FileNotFoundError:
        return None
    except (OSError, ValueError, IndexError):
        raise ValueError(f"{os.path.basename(path)} is damaged: take it from git again") from None


def unlisted(rows, known):
    """{(way, where, what): the runs} of these runs that the list does not have. known: listed() or read(); without a list nothing is
    asked. Of two releases side by side it names the runs of the one beside: without them the set is an ordinary one."""
    if known is None:
        return {}
    platforms = {where.split()[0] for name, where, _ in known.ways if name == "kind"}

    def tells(way):
        """Not of a column that the list does not know, and of the first runs on a platform the kinds say enough: each of their columns is a first there."""
        name, where, what = way
        return where in known.columns if name == "word" else what in known.columns and where in platforms if name == "field" else True
    out = {way: runs for way, runs in ways(rows).items() if way not in known.ways and tells(way)}
    for r in that_count(rows):
        for k in {*(KEY if day_of(r) >= KEY_SINCE else ()), *known.always.get(kind_of(r), ())}:
            if r.get(k) == "":          # a column that the table lost is no news about a run
                out.setdefault(("empty", kind_of(r), k), []).append(r)
    return dict(sorted(out.items()))


def never(way):
    """Is this a way that nobody allows: a run that does not say which row it belongs to?"""
    return way[0] == "empty" and way[2] in KEY + KEY_OF_KIND


def stops(way):
    """Does a set of runs with this way wait before the commit? Any other new way goes in, and a program that was not tried with it leaves the runs out."""
    return never(way) or way[0] == "kind"


# the reason in a few fixed words, without a name or a number: for a table that leaves the runs out
REASON = {"kind": "the first runs of their kind", "field": "a value that no run on this platform had", "empty": "a value is missing that every such run had",
          "word": "a condition in words that no run had", "version": "a release named in another form", "bits": "bits described in another form",
          "flag": "a mark that no run had", "setting": "a setting that no run had", "two at once": "two releases side by side for the first time here"}


def sentence(way):
    """One line for a person."""
    name, where, what = way
    return {"kind": f"the first runs of their kind: {where}",
            "field": f"no run on {where} had a value in {what} before",
            "empty": f"{where}: {what} is empty, and " + ("without it nobody knows which row the run belongs to" if never(way) else "every run of this kind had it"),
            "word": f"a new word in {where}: {what}",
            "version": f"{where}: a release named in another form ({what})",
            "bits": f"a file's bits described in another form: {what}",
            "flag": f"a mark that no run had: {what}",
            "setting": f"a setting that no run named: {what}",
            "two at once": f"two releases of {what} side by side, for the first time on {where}"}[name]


def joined(known, rows):
    """The list with the ways of these runs, tried today at the latest. A list never loses a way."""
    first_days, must, today = dict(known.ways), dict(known.always), str(datetime.date.today())
    for way, day in days(rows).items():
        first_days[way] = min(day, today, first_days.get(way, day))
    for kind, columns in always(rows).items():
        must[kind] = must.get(kind, columns) & columns
    return Known(known.number, known.columns.union(*rows[:1]), first_days, must)


def write(path, new):
    """Write the list, its number one higher when a line changed. -> (number, how many lines)"""
    old = read(path)
    number = old.number + (old[1:] != new[1:]) if old else 1
    lines = sorted((*way, day) for way, day in new.ways.items()) + [("always", kind, " ".join(sorted(columns)), "") for kind, columns in sorted(new.always.items())]
    with open(path + ".new", "w", encoding="utf-8") as fh:
        fh.write("\n".join([HEAD, f"number\t{number}", "columns\t" + " ".join(sorted(new.columns)), "way\twhere\twhat\tsince", *("\t".join(x) for x in lines)]) + "\n")
    os.replace(path + ".new", path)         # whole or not at all
    return number, len(lines)


def summary(top=ROOT):
    with open(os.path.join(top, SUMMARY_REL), newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def own_path(folder, name, source):
    """The file of a run in its own folder; the summary writes it behind the name of the folder, with the computer's own sign between the names."""
    return os.path.join(folder, *source.replace("\\", "/").partition(f"{name}/")[2].split("/"))


def folder_rows(folders):
    """{folder: its runs as the summary has them}. The summary reads some columns off the runs of a whole table, so the folders are read as one."""
    import build_summary
    names = {os.path.basename(os.path.abspath(f)): f for f in folders}
    with tempfile.TemporaryDirectory(prefix="record-forms-") as tmp:
        raw = os.path.join(tmp, "raw")
        os.mkdir(raw)
        for name, folder in names.items():
            try:
                os.symlink(os.path.abspath(folder), os.path.join(raw, name))
            except OSError:         # an account on Windows may not make links
                shutil.copytree(folder, os.path.join(raw, name))
        with contextlib.redirect_stdout(io.StringIO()):     # what it says of flags the checker says itself
            path, n = build_summary.build_device(raw_dirs=[raw], out_dir=os.path.join(tmp, "summary"))
        with open(path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh)) if n else []
    out = {folder: [] for folder in folders}
    for r in rows:
        name = os.path.basename(r["campaign"])
        r["source"] = own_path(names[name], name, r["source"])
        out[names[name]].append(r)
    return out


def allow(sets, known, new_kind=False):
    """The list with the ways of these sets of runs -> (the list, [the ways that stay out])."""
    out, new = set(), known
    for rows in sets.values():
        stays = {way for way in unlisted(rows, known) if never(way) or way[0] == "kind" and not new_kind}
        out |= stays
        new = new if stays else joined(new, rows)       # a set with such a run is an example of nothing
    return new, sorted(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="*", metavar="DIR", help="folders of results/raw; without one: the whole summary")
    ap.add_argument("--write", action="store_true", help="write a list that is not there yet, from the summary")
    ap.add_argument("--columns", action="store_true", help="the table got a new column: take its name into the list")
    ap.add_argument("--allow", action="store_true", help="add the ways of these folders to the list")
    ap.add_argument("--new-kind", action="store_true", help="with --allow: a platform and runtime may run a kind of task that they never ran")
    ap.add_argument("--list", metavar="FILE", default=os.path.join(ROOT, LIST_REL), help=f"another list than {LIST_REL}")
    args = ap.parse_args(argv)
    if (args.write or args.columns) and (args.folders or args.allow or args.write and args.columns) or args.allow and not args.folders or args.new_kind and not args.allow:
        ap.error("--write and --columns go alone, --allow needs folders, --new-kind needs --allow")
    if gone := [f for f in args.folders if not os.path.isdir(f)]:
        ap.error(f"no such folder: {', '.join(gone)}")
    name = os.path.basename(args.list)
    if args.write:
        if os.path.exists(args.list):
            ap.error(f"{name} is there: a new way comes in by DIR... --allow, a new column of the table by --columns")
        rows = summary()
        print(f"{name}: number {{}}, {{}} lines, {len(rows)} runs".format(*write(args.list, joined(Known(0, set(), {}, {}), rows))))
        return 0
    try:
        known, new = read(args.list), collections.defaultdict(list)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if known is None:
        print(f"no {name}: write it with --write", file=sys.stderr)
        return 2
    if args.columns:
        print(f"{name}: number {write(args.list, known._replace(columns=known.columns.union(*summary()[:1])))[0]}")
        return 0
    sets = folder_rows(args.folders) if args.folders else {SUMMARY_REL: summary()}
    for folder, rows in sets.items():
        for way in unlisted(rows, known):
            new[way].append(os.path.basename(folder.rstrip("/")))
    for way, names in new.items():
        print(f"{sentence(way)} ({names[0]}{f' and {len(names) - 1} more' if len(names) > 1 else ''})")
    if not new:
        print(f"every way of {sum(map(len, sets.values()))} runs is in the list")
    if not new or not args.allow:
        return 1 if new else 0
    with_these, out = allow(sets, known, args.new_kind)
    for way in out:
        print(f"NOT ADDED: {sentence(way)}")
    print(f"{name}: number {write(args.list, with_these)[0]}, {len(set(with_these.ways) - set(known.ways))} ways added")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main())
