#!/usr/bin/env python3
"""How far do two measurements of ONE version lie apart? scripts/data/version_moves.json, the ground of changed.py's limit.

  python3 scripts/count_moves.py [--root DIR] [--until YYYY-MM-DD]     # print the counts
  python3 scripts/count_moves.py --write                               # and write the file
  python3 scripts/count_moves.py --check                               # count again up to the file's own day; exit 1 = a difference
  python3 scripts/count_moves.py --own "My phone" --write              # and that device's counts go into version_moves.local.json, which git ignores

Two measurements are alike when the device, the runtime's version and binaries, the model file (by its content where the
records have it, else by name, quantization and commit), the task text, context, method and every recorded setting are the
same. Each is held against the next one of the same night (it began less than changed.NEW_NIGHT hours later) and against the
next one of another night (within 21 days). Per device, processor, prompt length and speed the file has the number of
comparisons and the size (changed.swing), in percent, of every one whose runs do not overlap (3 or more counted runs on each
side): with one version, every one of them is a false alarm. The nearest count with changed.MIN_PAIRS comparisons is taken: the
same night before the next one, for each runtime and for all runtimes. What the rule cannot see stands beside it: the second
measurement of each comparison made slower by 10 and by 20 percent, and how many of the comparisons the rule then calls slower on
one night (`seen`), and how many lie apart by more than each of the two nights that decide has to show (`apart`: changed.MORE_NIGHTS
percent, or the place's own limit where that is over changed.RESTLESS).

Where a side has fewer than 3 counted runs, changed.thin asks for a change that two runs of one version hardly ever show. That
limit is counted here too, for each kind of machine (changed.MACHINES), processor and each of prompt speed, reply speed and peak
memory (`thin`):
every measurement and the next one of another night, each cut down to two of its counted runs, every choice of two. A pair of
measurements counts once: with the share of its choices whose runs do not overlap and whose medians lie apart by more than the
limit. The limit is the smallest whole percent (a swing) that no more than changed.THIN_WRONG of the pairs pass, twice
changed.ONE_NIGHT at least. A kind of machine with fewer pairs than one wrong one could be counted in has no limit of its own.

Where two versions run in turns on a phone of the bench, one launch of each beside the other, the pairs of launches can say more than
the two sides as a whole. How far neighbouring launches of ONE version lie apart in one session is counted for that (neighbours), per
device, processor, runtime, prompt length and speed, and for every way of measuring by itself (lab_pairs.way): neither built a file
cache, no more than 3 hours lie between them, and neither is known to have begun below a free clock. The file does not hold these
counts and nobody has to run anything for them: a page that shows two versions counts them from the records when it is built, and
changed.turns_limit reads a limit from the nights before the session that is judged. This tool prints where they stand.

A list can run one version beside itself: every row twice, from the version's own folder and from the folder a newer release would run
in, in turns, and marked as only for the spread (list_copy.py). No table has a number of such a night and the summary has no row of it;
its records are read here from their own folder, when the job found its anchor good or no job ran it. The two lines of one row are two
measurements of one night, and their launches are each other's neighbours: that the second one stands on a beside= line and starts from
the other folder is what the night is made to compare, so neither tells the two apart here (its command is read as the first one's).

A phone of the device lab counts under its own name ("... (DDP ...)"), apart from the bench's own phone of that model: it is
another unit of the model each time.

Reads results/summary/device-runs.csv, the records of the nights it leaves out as only for the spread, the admission of the sessions and
the raw records the rows name. The counted runs are
render_leaderboard.arm_row's: each run is given to it alone (of a Windows launch of several passes the row that stands for it,
bench_common.launch_rows), so no second selection is written here. Not a CI check: the
file keeps its day while the records grow. Count again after a new device, and about once a month.
"""
import argparse
import collections
import contextlib
import csv
import datetime
import glob
import io
import itertools
import json
import math
import os
import re
import statistics
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import changed  # noqa: E402
import measured_files  # noqa: E402
import run_flags  # noqa: E402
from bench_common import drafter_of, launch_rows, in_cells  # noqa: E402
import build_summary  # noqa: E402
from build_summary import keyed_jsonl  # noqa: E402
from list_copy import SPREAD  # noqa: E402
from regression_watch import harness_of, load_admission  # noqa: E402
from render_dashboard import ctx_key  # noqa: E402
import lab_pairs  # noqa: E402
from render_leaderboard import arm_row, headline_regime, run_values  # noqa: E402

SETTINGS = ("engineCommand engineBuild cpuAffinity cpusAllowedList chatMode chatTemplate contextTokens contextBudget "
            "contextTokensAllocated cpuKernels cpuThreads enableYnnpack ynnpackRequested ynnpackMode ggmlDevice gpuAccelerator "
            "kvAllocation outputTokenBudget maxOutputTokens sampler thinking ubatch threads flashAttn hexagonOpPoll mlxModelClass "
            "mlxPrefillSplit instrument nativeBenchmark runs trials executionProvider providerOptions pauseBetweenRunsSeconds").split()
MOMENT = datetime.datetime(2026, 1, 1)      # one measurement alone is one night, whatever its hour
METRICS = (("prefill", "prefill_tps"), ("decode", "decode_tps"))
THIN_METRICS = (*METRICS, ("memory", "mem_peak_mb"))
Row = collections.namedtuple("Row", "campaign device arm version artifact model file task context stamp beside")


def timestamp(row):
    """The instant of a run; one without an offset is UTC. None where it cannot be read."""
    try:
        at = datetime.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=datetime.timezone.utc)


def compared(row):
    """The weekly measurements and the Windows laptop's. Out: the Windows measurements that were made to compare two settings,
    and a lab phone's run that does not say so in its device."""
    if drafter_of(row["runtime"]):
        return False
    name = os.path.basename(row["campaign"])
    return (("ddp" not in name or "(DDP" in row["device"]) and ("dashboard" in name or row["platform"] == "windows" and "gpuwait" not in name)
            and bool(row["engine_version"]) and bool(row["decode_tps"] or row["prefill_tps"]) and timestamp(row) is not None)


def beside(r):
    return "_beside" in os.path.basename(r["source"])


def cell(r):
    """One configuration at one version: what two measurements must share before their records are asked (alike). Where a version ran beside
    itself, both of its lines are that configuration."""
    return (r["platform"], r["device"], r["runtime"], r["engine_version"], r["engine_artifact"], r["model_id"], r["task"],
            ctx_key(r["context_tokens"]), r["prompt_version"], r["harness_stamp"], beside(r) and not r.get("only_spread"))


def spread_rows(root):
    """The rows of the runs whose list is only for the spread by chance, as the summary would have them, each marked `only_spread`. A run
    that the job refused is out; one by hand has no SESSION.json and is in, like every other run by hand."""
    folders = []
    for path in sorted(glob.glob(os.path.join(root, "results", "raw", "*", SPREAD))):
        try:
            with open(os.path.join(os.path.dirname(path), "SESSION.json"), encoding="utf-8") as fh:
                session = json.load(fh)
        except FileNotFoundError:
            session = {"spread_only": True}
        except ValueError:
            session = {}
        if session.get("spread_only"):
            folders.append(os.path.dirname(path))
    rows = []
    for folder in folders:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path, _ = build_summary.build_device(raw_dirs=[folder], out_dir=tmp, every=True)
            with open(path, newline="") as fh:
                found = list(csv.DictReader(fh))
        name = os.path.join("results", "raw", os.path.basename(folder))
        for r in found:
            inside = os.path.relpath(r["source"], name) if r["source"].startswith(name + os.sep) else r["source"]
            rows.append(dict(r, campaign=name, source=os.path.join(name, inside), only_spread=True))
    return rows


def rows_of(root, until=None, since=None):
    """Every row that counts here, from the day `since` up to the day `until`: the summary's of the admitted sessions, and spread_rows."""
    admitted = load_admission(root)
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="") as fh:
        for r in itertools.chain((r for r in in_cells(csv.DictReader(fh)) if admitted.get(r["campaign"], True)), spread_rows(root)):
            if compared(r) and (since or "") <= r["timestamp"][:10] <= (until or "9"):
                yield r


class Records:
    """The raw record a summary row was made from."""
    def __init__(self, root):
        self.root, self.files = root, {}

    def of(self, row):
        source = row["source"]
        if source not in self.files:
            path = os.path.join(self.root, source)
            if source.endswith((".jsonl", ".jsonl.attempt1")):
                self.files[source] = keyed_jsonl(path)
            else:
                with open(path, encoding="utf-8") as fh:
                    self.files[source] = json.load(fh)
        found = self.files[source]
        return found[row["source_record"]] if source.endswith((".jsonl", ".jsonl.attempt1")) else found


def from_own_folder(text):
    """The command of a version's second line as its first one has it: run_cell.py starts a beside= line from the release's own folder,
    <DEV_DIR>/engines/<release>, with the caches in a models folder there."""
    text = text and re.sub(r"(?:(?<=^)|(?<=\s))LD_LIBRARY_PATH=\S+ ", "", text)
    text = text and re.sub(r"(/data/local/tmp/[^/\s]+)/engines/[^/\s]+/models/", r"\1/models/", text)
    return text and re.sub(r"/data/local/tmp/[^/\s]+/engines/[^/\s]+/(?=[^/\s]+(?:\s|$))", "./", text)


def command(text):
    """A recorded command without the dated folder of the job that ran it (the Windows laptop's), which is no setting, and
    without run_cell.GUESSING_OFF's words: they name the default the runs before them had."""
    text = text and re.sub(r" (?:--speculative_decoding=off|--spec-type none)(?= |$)", "", text)
    return text and re.sub(r"\\jobs\\[^\\]+\\", r"\\jobs\\", text)


def alike(rows, records):
    """What must be the same on both sides of a comparison: every recorded setting of the runs, and their model file."""
    settings, files = set(), set()
    for r in rows:
        rec = records.of(r)
        cond, model = rec.get("conditions") or {}, rec.get("model") or {}
        d = {k: cond.get(k) for k in SETTINGS}
        said = command
        if r.get("only_spread") and beside(r):
            said = lambda text: command(from_own_folder(text))
            d["engineBuild"] = None if d["engineBuild"] == r["engine_version"] else d["engineBuild"]
            d["enableYnnpack"] = d["enableYnnpack"] or None      # said of a second line alone
        d["engineCommand"] = said(d["engineCommand"])
        d["launches"] = [said(x.get("engineCommand")) for x in cond.get("launches") or []]
        # Newer records say the number of CPU threads and who chose it, older ones of the same run say nothing or "engine
        # default". The number is left out where what sets it is compared already: the engine's own choice goes with its
        # build, the bench's with the command. It stays where nothing else holds it (a model folder's, which an overlay
        # changes; the app's rule, whose records have no command).
        by = cond.get("threadsChosenBy")
        if by == "model" and cond.get("intraOpThreads") is not None:
            d["threads"] = cond["intraOpThreads"]
        if d["threads"] == "engine default" or by == "engine" or by == "bench" and (d["engineCommand"] or d["launches"]):
            d["threads"] = None
        if isinstance(d["nativeBenchmark"], dict):          # what the run measured stands in it too
            d["nativeBenchmark"] = {k: v for k, v in d["nativeBenchmark"].items() if "easur" not in k}
        settings.add(json.dumps(d, sort_keys=True))
        files.add(measured_files.model_sha256(model.get("sha256")) or (os.path.basename(r["model_file"] or ""), r["quantization"] or "", rec.get("modelRevision") or ""))
    return tuple(sorted(settings)), tuple(sorted(map(str, files)))


def as_side(values):
    return dict(median=statistics.median(values), low=min(values), high=max(values), n=len(values)) if values else None


def side(rows):
    """{speed or memory: dict(median, low, high, n) of the counted runs, or None}, and the runs themselves ("runs"). Which run
    counts is render_leaderboard's (run_values); the regime is the one the whole measurement headlines. Nothing where llama.cpp
    loaded another build's CPU library in one of them: that is no measurement of this version."""
    if run_flags.parts_words(map(run_flags.row_flags, rows)):
        return dict(dict.fromkeys(metric for metric, _ in THIN_METRICS), runs={metric: [] for metric, _ in THIN_METRICS})
    whole = arm_row(rows)
    regime = headline_regime(rows[0]["platform"], rows[0]["task"], whole)
    values = run_values(rows, regime)
    out = {}
    for (metric, column), key in zip(THIN_METRICS, ("prefill", "warm" if regime == "warm" else "cold_median", "mem_peak")):
        found = values[column]
        # the number is the middle one of its launches, each the middle of its passes: not always the median of all runs
        if not (min(found) <= whole[key] <= max(found) if found and whole[key] else not found and not whole[key]):
            raise ValueError(f"{rows[0]['campaign']} {rows[0]['model_id']}: the counted runs do not give arm_row's {metric}")
        out[metric] = dict(as_side(found), median=whole[key]) if found else None
    return dict(out, runs={metric: values[column] for metric, column in THIN_METRICS})


def measurements(root, until=None, sources=None):
    """(configuration at one version, its measurements, oldest first), for every configuration measured more than once."""
    records, groups = Records(root), collections.defaultdict(lambda: collections.defaultdict(list))
    for r in rows_of(root, until):
        groups[cell(r)][r["campaign"], bool(r.get("only_spread") and beside(r))].append(r)      # a second line is a measurement of its own
    for key, by_campaign in groups.items():
        if len(by_campaign) > 1:
            found = [dict(at=min(map(timestamp, rows)), alike=alike(rows, records), side=side(rows)) for rows in by_campaign.values()]
            if sources is not None:
                for m, (campaign, _) in zip(found, by_campaign):
                    for metric, values in m["side"]["runs"].items():
                        name = os.path.basename(campaign)
                        sources[id(values)] = f"{name} {values}"
                        if m["side"][metric]:
                            sources[id(m["side"][metric])] = f"{name} {m['side'][metric]['median']:g}"
            yield key, sorted(found, key=lambda m: m["at"])


def count(every):
    """measurements() -> (device, processor, runtime or None, prompt, speed) -> {when: [(older side, newer side)]}"""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for (platform, device, arm, _, _, _, task, *_), found in every:
        for speed, _ in METRICS:
            counted = [m for m in found if m["side"][speed] and m["side"][speed]["n"] >= changed.MIN_RUNS]
            for i, a in enumerate(counted):
                later = [(m, (m["at"] - a["at"]).total_seconds() / 3600) for m in counted[i + 1:] if m["alike"] == a["alike"]]
                for when, low, high in (("one night", 0, changed.NEW_NIGHT), ("next night", changed.NEW_NIGHT, 24 * 21)):
                    b = next((m for m, hours in later if low <= hours < high), None)
                    for who in (changed.runtime(arm), None) if b else ():
                        out[device, changed.processor(platform, arm), who, changed.prompt(task), speed][when].append((a["side"][speed], b["side"][speed]))
    return out


def thin_pairs(every):
    """measurements() -> (kind of machine, processor, metric) -> [(older runs, newer runs)] of each measurement and the next one of
    another night"""
    out = collections.defaultdict(list)
    for (platform, _, arm, *_), found in every:
        for metric, _ in THIN_METRICS:
            counted = [m for m in found if len(m["side"]["runs"][metric]) >= changed.THIN_RUNS]
            for i, a in enumerate(counted):
                later = (m for m in counted[i + 1:] if m["alike"] == a["alike"]
                         and changed.NEW_NIGHT <= (m["at"] - a["at"]).total_seconds() / 3600 < 24 * 21)
                b = next(later, None)
                if b:
                    where = changed.MACHINES[platform], changed.processor(platform, arm), metric
                    out[where].append((a["side"]["runs"][metric], b["side"]["runs"][metric]))
    return out


def thin_moves(older, newer):
    """[(the swing of a choice of two runs a side whose runs do not overlap, its part of the pair)]"""
    a, b = ([as_side(c) for c in itertools.combinations(runs, changed.THIN_RUNS)] for runs in (older, newer))
    return [(changed.swing(x, y), 1 / (len(a) * len(b))) for x in a for y in b if changed.apart(x, y, changed.THIN_RUNS)]


def thin_limits(pairs_of, sources=None):
    out = []
    for (machine, processor, metric), pairs in sorted(pairs_of.items()):
        if len(pairs) * changed.THIN_WRONG < 1:
            continue
        moves = sorted(((move, i) for i, pair in enumerate(pairs) for move in thin_moves(*pair)), reverse=True)
        passed, limit = 0.0, 2 * changed.ONE_NIGHT
        for (size, part), i in moves:
            passed += part
            if passed > changed.THIN_WRONG * len(pairs) + 1e-9:
                limit = max(limit, math.ceil(round(size, 6)))
                if sources is not None:
                    print("SOURCE", json.dumps([machine, processor, metric, " and ".join(sources[id(x)] for x in pairs[i])]))
                break
        out.append(dict(machine=machine, processor=processor, metric=metric, pairs=len(pairs), limit=int(limit)))
    return out


def begun(*launches):
    return [lab_pairs.free(x["starts"]) for x in launches]


def phone_rows(root, until=None, since=None):
    """[(what a row is, its launches, oldest first)] for every row in every session of a phone of the bench. A launch's number is the middle
    one of its counted runs."""
    if not os.path.exists(os.path.join(root, "results", "summary", "device-runs.csv")):
        return []
    records, cells, out = Records(root), collections.defaultdict(dict), []
    for r in rows_of(root, until, since):
        if r["platform"] == "android" and "(DDP" not in r["device"] and changed.runtime(r["runtime"]):
            key = Row(r["campaign"], r["device"], r["runtime"], r["engine_version"], r["engine_artifact"], r["model_id"], r["model_file"],
                      r["task"], ctx_key(r["context_tokens"]), harness_of([r]), beside(r) and not r.get("only_spread"))
            try:
                started = (records.of(r).get("conditions") or {}).get("launchID") or r["timestamp"]
            except (OSError, ValueError, KeyError):      # a record that is cut off or not there: it is left out here, too
                continue
            cells[key].setdefault(started, []).append(r)
    for key, launches in cells.items():
        regime = headline_regime("android", key.task, arm_row([r for rows in launches.values() for r in rows]))
        ran = []
        for rows in sorted(launches.values(), key=lambda rows: min(map(timestamp, rows))):
            raw = [records.of(r) for r in rows]
            one = raw[0]
            ran.append(dict(at=min(map(timestamp, rows)), way=lab_pairs.way(one), reply=lab_pairs.reply(one), own_folder=lab_pairs.own_folder(one),
                            round=((one.get("conditions") or {}).get("roundPlace") or {}).get("round"),
                            starts=lab_pairs.starts(one), built=any(map(lab_pairs.built_cache, raw)),
                            **{speed: v and statistics.median(v) for speed, v in run_values(rows, regime).items()}))
        out.append((key, ran))
    return out


def follow(a, b):
    """Are these two launches of one row neighbours that can be held against each other?"""
    return a["way"] == b["way"] and not a["built"] and not b["built"] and False not in begun(a, b) and (b["at"] - a["at"]).total_seconds() <= 3 * 3600


def neighbours(root, until=None, rows=None):
    """(device, processor, runtime, prompt, speed, the way of measuring: lab_pairs.way) -> [(when the first one began, size, whether both
    are known to have begun at a free clock)] of every two launches of one version that ran one after the other in one session of a
    phone of the bench. rows: phone_rows(), where they are at hand."""
    out = collections.defaultdict(list)
    for key, ran in phone_rows(root, until) if rows is None else rows:
        for speed, column in METRICS:
            for a, b in zip(ran, ran[1:]):
                if a[column] and b[column] and follow(a, b):
                    size = changed.swing(dict(median=a[column]), dict(median=b[column]))
                    out[key.device, changed.processor("android", key.arm), changed.runtime(key.arm), changed.prompt(key.task), speed, a["way"]].append(
                        (a["at"], size, begun(a, b) == [True, True]))
    return dict(out)


def directions(rows):
    """(device, the reply that counts) -> {speed: [(when the first one began, 1 where the second one was the faster, -1 the slower, 0 neither)]} of
    launches of one version that ran one after the other, each in one pair only: do they point one way by themselves (changed.leans)?"""
    out = {}
    for key, ran in rows:
        for speed, column in METRICS:
            first = None
            for x in ran:
                if not x[column]:
                    first = None
                elif first and follow(first, x):
                    out.setdefault((key.device, x["reply"]), {s: [] for s, _ in METRICS})[speed].append(
                        (first["at"], (x[column] > first[column]) - (x[column] < first[column])))
                    first = None
                else:
                    first = None if x["built"] else x
    return out


def folders(rows):
    """(device, processor, runtime, the reply that counts) -> {speed: [(when, how many times as fast from a folder of its own as from
    beside the tools)]} of one version that ran from both in turns: does the place it starts from make a difference (changed.folders_alike)?"""
    sides, out = collections.defaultdict(list), {}
    for key, ran in rows:
        # what two rows of one version have in common that differ in nothing but the folder
        sides[key._replace(beside=None)] += [x for x in ran if x["round"] and x["own_folder"] is not None]
    for key, ran in sides.items():
        if len({x["own_folder"] for x in ran}) < 2 or len({x["way"] for x in ran}) > 1:
            continue
        for speed, column in METRICS:
            launches = lab_pairs.one_a_round(dict(x, side=int(x["own_folder"]), job=key.campaign, value=x[column]) for x in ran)
            out.setdefault((key.device, changed.processor("android", key.arm), changed.runtime(key.arm), ran[0]["reply"]),
                           {s: [] for s, _ in METRICS})[speed] += [(at, ratio) for at, ratio, _ in changed.pairs_that_count(launches)]
    return out


def learnt(root, until=None):
    """What changed.learn() asks for, from one reading of the records."""
    rows = phone_rows(root, until)
    return neighbours(root, rows=rows), directions(rows), folders(rows)


def slowed(one, percent):
    return dict(one, **{k: one[k] * (1 - percent / 100) for k in ("median", "low", "high")})


def places(counted, sources=None):
    out = []
    for (device, on, who, prompt, speed), by_when in sorted(counted.items(), key=lambda x: tuple(map(str, x[0]))):
        for when in ("one night", "next night"):
            pairs = by_when.get(when, [])
            if len(pairs) >= changed.MIN_PAIRS:
                swings = [(math.ceil(changed.swing(x, y) * 10) / 10, x, y) for x, y in pairs if changed.apart(x, y)]
                fell = sorted((s for s, _, _ in swings), reverse=True)
                limit = changed.move_limit(len(pairs), fell)
                if limit and sources is not None:
                    a, b = next((x, y) for s, x, y in swings if s == limit)
                    print("SOURCE", json.dumps([device, on, who or "", prompt, speed, f"{sources[id(a)]} and {sources[id(b)]}"]))
                each = limit if limit > changed.RESTLESS else changed.MORE_NIGHTS
                seen, lie = {}, {}
                for loss in (10, 20):
                    slower = [(x, slowed(y, loss)) for x, y in pairs]
                    seen[str(loss)] = sum(changed.judged([(MOMENT, x, y)], limit)["sign"] < 0 for x, y in slower)
                    lie[str(loss)] = sum((changed.says(x, y, each) or 0) < 0 for x, y in slower)
                out.append(dict(device=device, processor=on, runtime=who, prompt=prompt, metric=speed, counted=when,
                                pairs=len(pairs), sizes=fell, seen=seen, apart=lie))
                break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help="the checkout whose records are counted (default: this one)")
    ap.add_argument("--until", help="the last day (UTC) to count; without it the newest record's")
    ap.add_argument("--sources", action="store_true", help="name the pairs that set the lines")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--own", action="append", default=[], metavar="DEVICE", help="a device of your own, as the summary names it (repeat for more): it counts in no "
                    "limit of the shared file")
    args = ap.parse_args()
    kept = json.loads(changed.MOVES.read_text(encoding="utf-8")) if args.check else None
    until = kept["until"] if kept else args.until
    if not until:
        with open(os.path.join(args.root, "results", "summary", "device-runs.csv"), newline="") as fh:
            until = max(r["timestamp"][:10] for r in itertools.chain(in_cells(csv.DictReader(fh)), spread_rows(args.root)))
    sources = {} if args.sources else None
    every = list(measurements(args.root, until, sources))
    mine, every = ([m for m in every if (m[0][1] in args.own) is own] for own in (True, False))
    found, thin = places(count(every), sources), thin_limits(thin_pairs(every), sources)
    print("device, processor, runtime, prompt, speed: comparisons (counted), runs apart, over 1 %, over 5 %, limit of one night | "
          "a real loss of 10 and of 20 % is called on one night in; of 20 % on two nights in about")
    for p in found:
        limit = max(changed.ONE_NIGHT, changed.move_limit(p["pairs"], p["sizes"]))
        print(f"{p['device']}, {p['processor']}, {p['runtime'] or 'all'}, {p['prompt']}, {p['metric']}: {p['pairs']} ({p['counted']}), "
              f"{len(p['sizes'])}, {sum(s > 1 for s in p['sizes'])}, {sum(s > 5 for s in p['sizes'])}, {limit:g} % | "
              + ", ".join(f"{100 * n / p['pairs']:.0f} %" for n in p["seen"].values()) + f"; {100 * (p['apart']['20'] / p['pairs']) ** 2:.0f} %")
    print("fewer than 3 counted runs on a side: kind of machine, processor, what: pairs, limit | a loss past")
    for p in thin:
        print(f"{p['machine']}, {p['processor']}, {p['metric']}: {p['pairs']}, {p['limit']:g} % | "
              f"{changed.least(p['limit'], -1, 2 * changed.ONE_NIGHT):.1f} %")
    changed.learn(*learnt(args.root, until))
    print("neighbouring launches of one version: place, way of measuring: differences from nights (how they began), limit for pairs | between sessions")
    for (*where, way), found_there in sorted(changed.LAUNCHES.items()):
        p, task = changed.turns_known(found_there), {"short": "short-chat"}.get(where[3], "long")
        print(f"{', '.join(where)} ({way}): {p['differences']} from {p['nights']} ({p['starts']}), "
              + (f"{p['limit']:g} %" if p["limit"] else "too few") + f" | {changed.night_limit(*where[:3], task, where[4]):g} %")
    print("does the direction of all pairs decide (changed.by_signs)? phone, the reply that counts | from which folder")
    print("\n".join(changed.signs_lines()) or "no phone has launches for it")
    if args.check:
        same = (found, thin) == (kept["places"], kept["thin"])
        print("PASS" if same else "FAIL the file does not hold what the records give")
        return 0 if same else 1
    if args.write:
        lines, few = (",\n".join("  " + json.dumps(p) for p in entries) for entries in (found, thin))
        changed.MOVES.write_text(f'{{\n "schema": 1,\n "until": {json.dumps(until)},\n "thin": [\n{few}\n ],\n "places": [\n{lines}\n ]\n}}\n',
                                 encoding="utf-8")
        if args.own:
            lines = ",\n".join("  " + json.dumps(p) for p in places(count(mine)))
            changed.own_moves().write_text(f'{{\n "schema": 1,\n "until": {json.dumps(until)},\n "places": [\n{lines}\n ]\n}}\n', encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
