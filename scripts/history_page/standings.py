"""From the runs of one results folder to the tables: which number stands where, and which numbers have an order.

Nothing here decides which sitting or run counts or which number is ahead. That stays where the bench has it:
  render_leaderboard.latest_session       which sitting stands behind a number, of all with one version of the runtime
  render_leaderboard.front_file, one_set  which file stands for a runtime in a row, and which sitting gives all numbers of the row
  render_leaderboard.arm_row              which runs of a sitting count, their medians and their ranges
  render_leaderboard.order, ranks         which of two numbers is better, which number of a row is the fastest
  render_leaderboard.fastest              whether a sentence may call the first one of a row the fastest
  render_leaderboard.not_ranked           why two numbers have no order
  row_colours.row_marks, painted          which colour a number has, and which number has it

The words used here:
  line      one runtime with one model file on one device and processor, for one task: a series of points
  point     one line in one set of runs with one version of the runtime
  row       one model of a table: the lines of all runtimes for it, their numbers from one set of runs where there is one (render_leaderboard.one_set)
  subject   the runtime the page is about (--subject), or None: then the page takes no side
  last run  the sittings of the newest weekly run (its number in SESSION.json, else the newest week)
"""
import collections
import datetime
import itertools
import os
import re
import statistics

import asked
import changed
import cpu_library
import lab_pairs
import public_files
import render_leaderboard as judge
import run_flags
from colour_evidence import GREEN_NOTE
from row_colours import FILE_COLOURS, FileRowMarks
import same_way
from validate_cells import sampler_of
from bench_common import TEXT_KINDS, without_short_launches, drafter_of, launch_rows, plain_arm
from names import version_name, PIVOT, bits_label, bits_of, file_name, model_name, model_size, own_build, repo_of, runtime_of, same_version, setting_of, version_key
from regression_watch import harness_of, headline, headline_status, prompt_of, regression_value
from render_leaderboard import CPU_CAP_EXEMPT_ARMS, CPU_CAP_MAX_DROP_PCT, arm_row, cache_words, history_row, on_lab_phone, painted, reply_counted, table_note  # noqa: F401  (table_note: for the page)

WEEK = 6   # days: a sitting at most this many days older than the newest one belongs to the same weekly run
BETTER = {"decode_tps": "higher", "prefill_tps": "higher", "ttft_ms": "lower", "mem_peak_mb": "lower"}
METRICS = tuple(BETTER)
SPEEDS = ("decode_tps", "prefill_tps")
HEAD_TASK = "native-benchmark-1024x256"   # 1,024 tokens in, 256 out, in the program's own benchmark: the first table
STALE_WEEKS = 8
TASK_ORDER = (HEAD_TASK, "long-context-1024-gen256", "native-benchmark-20x128", "short-chat")
HIGHER = "the higher number"   # in a reason of order(): the side whose number is better, each runtime with its own file
NO_STEP = judge.prompt_clock.NO_STEP


# ---------------------------------------------------------------- points

def _read(rows, later, built=True):
    """-> (arm_row's result, regime, decode, spread, how many) of these rows. A lab phone's capped CPU runs count, and so do runs that built the
    engine's caches where there are no others (render_leaderboard.history_row). built: False = not even there."""
    a = dict((history_row if built else arm_row)(rows, include_cpu_capped=on_lab_phone(rows[0]), later=later), open=rows[0].get("_open") or {})
    return (a, "warm", a["warm"], a["spread"], a["warm_n"]) if later else (a, *headline(rows[0]["platform"], rows[0]["task"], a))


def systems_of(rows):
    """The versions of the system under these runs. Apple's "27.2" is the name of its betas too, so a beta is called one (same_way.beta)."""
    return sorted({r["os_version"] + same_way.beta(r.get("os_build")) for r in rows if r["os_version"]})


def make_point(sitting, engine, rows, later=False):
    """One line in one set of runs with one version, its numbers by render_leaderboard.arm_row, which also counts the builds under
    that version. The page shows the mark of a capped run with the fall beside the number. later: see later_answers."""
    first = rows[0]
    a, regime, decode, spread, n = _read(rows, later)
    point = {
        "campaign": f"{sitting}|{engine}", "sitting": sitting, "engine": engine, "captured": a["date"], "shown": True,
        "time": max(r["timestamp"] for r in rows), "began": min(instant(r["timestamp"]) for r in rows), "regime": regime, "status": headline_status(a, decode), "n": n,
        "spread_pct": spread, "prompt": prompt_of(rows), "harness": harness_of(rows), "way": same_way.way(rows, a),
        "engine_artifact": sorted({r["engine_artifact"] for r in rows}),
        "build": " / ".join(sorted({r["_build"] for r in rows} - {""})),
        "sha256": " / ".join(sorted({r["_sha256"] for r in rows} - {""})), "commit": " / ".join(sorted({r.get("_commit", "") for r in rows} - {""})),
        "known_by": sorted({r.get("_known_by", "") for r in rows} - {""}),       # what says which file it was, where that is not its own hash
        "units": sorted({r["_unit"] for r in rows} - {""}), "os": systems_of(rows),
        "decode_tps": decode, "prefill_tps": a["prefill"], "ttft_ms": a["ttft"], "mem_peak_mb": a["mem_peak"],
        "mem_apart": a["mem_apart"], "cache_words": cache_words(first["platform"], first["runtime"]) if a.get("cache_launches") else "", "bits": bits_of(rows[-1], a), "file": file_name(rows[-1]), "model_id": rows[-1]["model_id"],
        "cpu_library": cpu_library.of_rows(rows), "arm": first["runtime"], "platform": first["platform"], "device": first["device"], "task": first["task"],
        # a heading gives the lengths the programs reported, so a reply counted afterwards stays out of it
        "tokens": sorted({(r["prompt_tokens"], "" if reply_counted([r]) else r["gen_tokens"]) for r in rows}),
        "capped": (a["cpu_capped_counted_n"], a["cpu_capped_counted_max_drop"], a["cpu_capped_counted_static"]),
        "reply_note": judge.headline_reply(first["platform"], first["task"], a), "not_again": judge.not_again(rows, a), "clock_early": bool(a["prompt_clock_early_n"]), "vs_prev": dict.fromkeys(METRICS), "rows": rows, "a": a}
    point["all_runs"] = _runs(rows, regime, later, bool(point["cache_words"]))
    point["runs"] = [run for run in point["all_runs"] if run["decode_tps"]]
    point["gpu_mem"] = gpu_memory(point["all_runs"])
    point["run_values"] = {m: [run[m] for run in point["all_runs"] if run.get(m)] for m in METRICS}     # what regression_rule reads
    point["launches"] = _launches(rows, point["all_runs"])
    return point


def gpu_memory(runs):
    """(MB that the GPU held for the program, the share of it, 0 to 1, that is in the program's own number too, or None), the middle values
    of the runs that read it; None where no run did, or two counters did: they do not include the same things (methodology/android.md)."""
    held = [run["gpu"] for run in runs if run["gpu"]]
    if len({counter for counter, _, _ in held}) != 1:
        return None
    inside = [share for _, _, share in held]
    return statistics.median(peak for _, peak, _ in held), None if None in inside else statistics.median(inside)


def gpu_inside(row):
    """The share of the GPU's memory that is in the program's own number too, None = not known. The part outside was read in the state that
    the launch stayed in longest, so it is a part of that total: the peak, as a rule in the load, can be far above it."""
    outside, steady = judge.fnum(row["gpu_mem_not_resident_mb"]), row.get("_gpu_steady_mb")
    return None if outside is None or not steady else min(1, max(0, 1 - outside / steady))


def number_notes(p):
    """What stands beside the reply speed of a newest number: what its replies say of it, and why its row is not measured again."""
    return [p["reply_note"], p["not_again"], p["cache_words"], *judge.file_notes(p["platform"], p["arm"], p["a"])]


def later_answers(p):
    """A point whose speeds are those of the first answer of each launch, read from the later answers of the same launches; None
    where there are none. The tables keep the first ones, and a change of a version is read from these where both have them."""
    if "later" not in p:
        rows = [r for r in p["rows"] if r["cold_run"] == "False"]
        p["later"] = dict(make_point(p["sitting"], p["engine"], rows, later=True), night=p["night"], answer="later") if rows else None
    return p["later"]


def behind(points):
    """The one of these points, all of one version, that stands behind a number: the bench's own choice of the session and, where one
    session ran Google's package beside our build, of the program. A shorter check run never replaces a full session."""
    rows = [r for p in points for r in p["rows"]]
    chosen = {(r["campaign"], judge.program(r)) for r in judge.latest_session(rows, on_lab_phone(rows[0]))[0]}
    return max((p for p in points if (p["sitting"], judge.program(p["rows"][0])) in chosen), key=lambda p: p["time"])


def instant(stamp):
    """A record's time without the fraction of a second: Python 3.9 reads fractions of two lengths only."""
    return re.sub(r"\.\d+", "", stamp)


def _runs(rows, regime, later=False, built=False):
    """The runs behind a point's numbers, each read by the same rule: arm_row on the one run. All of them, the memory too, are of
    one kind of run, the first of a process or the later ones; a run of the other kind stands behind none. A launch that names its passes gives one number, the middle of them, and is one run here: launch_rows puts them together, as for
    the point itself, because a pass alone has no number."""
    out = []
    for row in sorted(launch_rows(without_short_launches(rows)), key=lambda r: r["timestamp"]):
        one, kind, decode, _, _ = _read([row], later, built)
        if one["n"] and decode and kind == regime:
            out.append({"decode_tps": decode, "prefill_tps": one["prefill"],
                        "ttft_ms": one["ttft"], "mem_peak_mb": one["mem_peak"], "record": row["_record"],
                        "capped": bool(one["cpu_capped_counted_n"]), "sampler": one["sampler"],
                        "gpu": (row["gpu_mem_counter"], peak, gpu_inside(row))
                        if row.get("gpu_mem_counter") and (peak := judge.fnum(row["gpu_mem_peak_mb"])) is not None else None,
                        "time": row["timestamp"]})
    return out


def special_build(row):
    """llama.cpp has two builds of one release for Android, and both run on the CPU: the general one, and the one for Snapdragon, whose
    name says it. They are two programs with two speeds. On a phone with runs of both, the one for Snapdragon stands as llama.cpp and the
    other has a word (build_lines). A row on the GPU has no choice."""
    return (row["platform"], row["runtime"]) == ("android", "llama.cpp") and row["engine_version"].endswith("-snapdragon")


def _launches(rows, runs):
    """The launches of a device-lab job, or of a session in rounds on a phone of the bench, each once, as lab_pairs.py reads them, with
    their speeds: also the ones that do not count, because their pair has to go with them. [] for every other measurement, and
    where one launch stood in no round."""
    if not all(row.get("_launch") for row in rows):
        return []
    numbers, out = {run["record"]: run for run in runs}, {}
    for row in sorted(rows, key=lambda r: r["timestamp"]):
        one = out.setdefault((row["_launch"]["job"], row["_launch"]["round"], row["_launch"]["id"]), dict(row["_launch"], **{m: [] for m in SPEEDS}))
        one["built"] = one["built"] or row["_launch"]["built"]
        for m in SPEEDS:
            # no number of the launch that builds the cache counts; it has one, and that is not why its pair is out
            speed = numbers.get(row["_record"], {}).get(m) or (one["built"] and judge.fnum(row[m]))
            one[m] += [speed] if speed else []
    return lab_pairs.one_a_round(dict(one, **{m: statistics.median(one[m]) if one[m] else None for m in SPEEDS}) for one in out.values())


def not_against_itself(rows):
    """The runs of one version in one session, without those of its second line when a list ran it against itself (beside= names the
    pinned version). A version that ran only beside another one keeps its runs, also after it has become the pinned one."""
    return [r for r in rows if "__beside" not in os.path.basename(r["source"])] or rows


def build_lines(folder):
    """The runs that count -> lines, each with its points in time order. A build of one's own beside the release is a
    line of its own: it is neither newer nor older than any release. So is each of llama.cpp's two builds for Android."""
    groups = collections.defaultdict(lambda: collections.defaultdict(list))
    keyed, gone = [], []
    for r in folder.rows:
        key = (r["platform"], r["device"], r["runtime"], repo_of(r["model_id"]), file_name(r), r["task"], own_build(r["engine_version"]), special_build(r),
               sampler_of(r) == "top1" and not drafter_of(r["runtime"]))
        if r["campaign"] not in folder.rejected:
            keyed.append((key, r))
        elif r["campaign"] in folder.withdrawn:
            gone.append((key, r))
    # where no other sitting has the number, its place says why it is gone (why_empty)
    counted = {key for key, _ in keyed}
    keyed += [(key, r) for key, r in gone if key not in counted]
    answers = judge.long_answers(r for _, r in keyed if r["campaign"] not in folder.rejected)
    sizes = collections.defaultdict(set)
    for key, r in keyed:
        sizes[(key, r["campaign"])].add(r["context_tokens"])
    # a short question does not fill the context, so its size makes no line of its own, unless one sitting ran it with two sizes
    apart = {key for (key, _), found in sizes.items() if len(found) > 1}
    for key, r in keyed:
        context = r["context_tokens"] if r["task"] != "short-chat" or key in apart else ""
        # Ask after loading the whole selection, including records from a sparse checkout.
        if said := judge.long_answer([r], answers):
            r = dict(r, _open=said["open"])
            if not said["shown"]:
                r.update(text_check="FAIL:" + ",".join(said["failed"]), _answer=said["answer"])
        sitting = judge.drafter_key(r) if drafter_of(r["runtime"]) else (r["campaign"], r["engine_version"], judge.program(r))
        groups[(*key, context)][sitting].append(r)
    lines, both = [], {key[:3] for key in groups if key[7]}
    every_length = collections.defaultdict(list)       # a line's runs beside those of the same file at other context lengths (_with_other_sets)
    for (platform, device, arm, repo, name, task, own, special, top1, context), sittings in groups.items():
        setting, program = setting_of(arm)
        family, processor, variant = runtime_of(platform, program)
        general = not (own or special) and (platform, device, arm) in both and "general build"
        variant = ", ".join(filter(None, (variant, own and f"own build {own}", general, top1 and "top-1")))
        program = f"{family} ({variant})" if variant else family
        variant = ", ".join(filter(None, (variant, setting)))
        points = [make_point(sitting, engine, not_against_itself(judge.one_prompt(rows, on_lab_phone(rows[0])))) for (sitting, engine, *_), rows in sittings.items()]
        # a build under a label (a nightly, a side build) never stands in for a release (latest_session)
        if not drafter_of(arm) and any(version_key(p["engine"]) for p in points):
            points = [p for p in points if version_key(p["engine"])]
        # one point a night and build; a UTC day can hold two nights (changed.nights)
        nights, first_seen = collections.defaultdict(list), {}
        nights_of_runs = changed.nights([p["began"] for p in points])
        # Let behind() choose between a package and a local build of the same release that night.
        packaged = {(p["engine"], night) for p, night in zip(points, nights_of_runs) if p["a"]["package"]}
        for p, night in zip(points, nights_of_runs):
            p["night"] = night
            build = () if (p["engine"], night) in packaged else tuple(p["engine_artifact"])
            nights[night, p["engine"], build].append(p)
        shown = {key: behind(found) for key, found in nights.items()}
        for p in sorted(shown.values(), key=lambda p: p["time"]):
            first_seen.setdefault(p["engine"], p["captured"])
        line = {"platform": platform, "device": device, "arm": arm, "family": family, "variant": variant, "own": own, "special": special, "setting": setting, "program": program,
                "runtime": f"{family} ({variant})" if variant else family, "processor": processor, "backend": processor,
                "repo": repo, "file": name, "task": task, "context": context, "first_seen": first_seen}
        every = sorted(points, key=lambda p: p["time"])   # all sittings: a pair stays one when a later sitting has half of it
        line.update(points=list(shown.values()), every=every, every_length=every_length[platform, device, arm, repo, name, task, own, special, top1])
        line["every_length"] += every
        # the newest version, and of that the newest runs, whichever run of the bench measured them, with a number or not: what the
        # leaderboard and the dashboard show, too. latest_session does not read the numbers of llama.cpp (b13500) as versions
        newest = max(version_key(p["engine"]) or () for p in points)
        _stand(line, [p for p in points if (version_key(p["engine"]) or ()) == newest])
        mid = line["points"][-1]["model_id"]
        line["model"] = model_name(mid, name)
        if (drafter_of(arm) or task in TEXT_KINDS) and (tracked := judge.drafters.tracked_id(mid, name)):     # one name for all its files
            line["model"] = judge.drafters.tracked_models()[tracked]["name"]
        lines.append(line)
    plain = {_spot(line): line for line in lines if not line["own"] and not line["special"]}
    for line in lines:      # what a reader had here before (news.took_over)
        line["general"] = plain.get(_spot(line)) if line["special"] else None
    _tell_arms_apart(lines)
    return lines


def _spot(line):
    return tuple(line[k] for k in ("platform", "device", "arm", "repo", "file", "task", "context"))


def as_measured(line, last):
    """The line as it was before its newer versions, None where the last run has a number of the newest one or none at all: a number of an
    older version is held against its own past (news.changes), though the line stands with a newer version."""
    here = [p for p in line["every"] if p["sitting"] in last and regression_value(p, "decode_tps")]
    version = max((order_of(line, p["engine"]) for p in here), default=None)
    if version is None:
        return None
    if version != order_of(line, line["current"]["engine"]):
        return at_version(line, version)
    # A full pair on the phone can confirm or withdraw a change even when a longer session supplies the table.
    # Hold the paired releases against each other on a copy, keeping every earlier round for the count.
    if line["current"]["sitting"] not in last and len({p["engine"] for p in here}) > 1:
        fresh = at_version(line, version)
        pairs = [p for p in fresh["every"] if p["sitting"] in last and p["launches"] and judge.is_full_and_counted(p["rows"])]
        newest = [p for p in pairs if order_of(line, p["engine"]) == version and
                  any(q["sitting"] == p["sitting"] and q["engine"] != p["engine"] for q in pairs)]
        if newest:
            _stand(fresh, newest)
            return fresh
    return None


def at_version(line, version):
    """The line as it was before the versions after this one (order_of), with copies of its points: what is said of them there stays there."""
    copies = {id(p): dict(p) for p in (*line["points"], *line["every"]) if order_of(line, p["engine"]) <= version}
    older = dict(line, **{key: [copies[id(p)] for p in line[key] if id(p) in copies] for key in ("points", "every")})
    _stand(older, [p for p in older["every"] if order_of(line, p["engine"]) == version])
    return older


def _stand(line, points):
    """line["current"]: the one of these points, all of one version, that stands for the line. It is also the point of its night."""
    current = behind(points)
    same = [current[key] for key in ("night", "engine", "engine_artifact")]
    shown = [p for p in line["points"] if [p[key] for key in ("night", "engine", "engine_artifact")] != same]
    line["current"] = current
    line["points"] = sorted([*shown, current], key=lambda p: (p["night"], order_of(line, p["engine"]), p["time"]))


def order_of(line, engine):
    """Newer versions sort later: by number where the name has one, else by the day this line first measured them."""
    return (version_key(engine) or (), line["first_seen"].get(engine, ""))


def _tell_arms_apart(lines):
    """Two arms that would share a column (the app and the command line of one runtime) get their arm id as a note."""
    arms = collections.defaultdict(set)
    for line in lines:
        arms[(line["device"], line["processor"], line["runtime"])].add(line["arm"])
    for line in lines:
        same = arms[(line["device"], line["processor"], line["runtime"])]
        if len(same) > 1 and line["arm"] != min(same, key=len):
            line["variant"] = line["arm"]
            line["runtime"] = f"{line['runtime']} ({line['arm']})"


def day_of(captured):
    return datetime.date.fromisoformat(captured)


def _column(line):
    return tuple(line[k] for k in ("platform", "device", "processor", "runtime")) + (_in_pairs(line),)


def _in_pairs(line):
    """Does the line stand in the tables with and without a helper model (build_pairs)?"""
    return bool(drafter_of(line["arm"])) or line["task"] in TEXT_KINDS


def mark_standing(lines):
    """line["stands"]: the line with the version whose number the tables show for it (now), None where that is the line as it is. It is the
    newest version that has a number in exactly this row: this model file, task, processor and setting. So a runtime keeps its number
    where a new version has not run yet, or gave none.

    A release newer than the pinned one (render_leaderboard.newer_than_pin) is measured beside it: line["beside"] names these versions.
    Such a number takes the pinned one's place when the pin moves, and before that only where no other version has one. A folder of
    one's own may have no pin that moves: there the newer release has the place from the first night on which it ran and no older release
    of the runtime did on that device, on any processor and in any of its builds."""
    runtimes, left = collections.defaultdict(list), set()
    for line in lines:
        if not line["own"]:
            runtimes[line["platform"], line["device"], line["family"], _in_pairs(line)] += [(_column(line), p) for p in line["every"]]
    for found in runtimes.values():
        newer = [judge.newer_than_pin(p["rows"][0]) for _, p in found]
        if not any(newer):
            continue
        # A phone's GPU build has no pin. It is no older release where it is of the one that is tried on the CPU.
        tried, last, older = {version_key(p["engine"]) for (_, p), new in zip(found, newer) if new}, {}, -1
        for (column, p), new, night in zip(found, newer, changed.nights([p["began"] for _, p in found])):
            if new:
                last[column] = max(night, last.get(column, night))
            elif version_key(p["engine"]) not in tried:
                older = max(night, older)
        left |= {column for column, night in last.items() if night > older}
    for line in lines:
        line["beside"] = set() if line["own"] or _column(line) in left else {p["engine"] for p in line["every"] if judge.newer_than_pin(p["rows"][0])}
        have = pinned_first(line, [p for p in line["every"] if regression_value(p, "decode_tps")])
        version = max((order_of(line, p["engine"]) for p in have), default=None)
        same = line["own"] or version is None or version == order_of(line, line["current"]["engine"])
        line["stands"] = None if same else at_version(line, version)


def pinned_first(line, points):
    """These points of a line without those of a release that is only measured beside the pinned one, where there are others."""
    return [p for p in points if p["engine"] not in line["beside"]] or points


def mark_newest(lines, last):
    """line["newest"]: is the number that stands for it (mark_standing) of the version that the runtime has on that device and processor, with
    any model and task: the newest one the last run has a number of there, or, where it has none, the newest one with a number? The runs with
    and without a helper model have a newest one of their own: they can run another program, as llama-server on a Mac. A build of
    one's own has no newer one: was it measured in the last run? line["old"]: is that number of an older version
    and more than STALE_WEEKS weeks older than the last run?"""
    end = max((p["captured"] for line in lines for p in line["every"] if p["sitting"] in last), default=None)
    def place(line):
        p = (line["stands"] or line)["current"]
        return _column(line), (p["sitting"] in last, version_key(p["engine"]) or (), p["time"])
    newest, most = {}, collections.defaultdict(tuple)
    for line in lines:
        column, order = place(line)
        shown = (line["stands"] or line)["current"]
        if shown["decode_tps"] and (column not in newest or order > newest[column][0]):
            newest[column] = order, shown["engine"]
        if shown["decode_tps"] and not line["own"]:
            family = line["device"], line["family"], _in_pairs(line)
            most[family] = max(most[family], order[1])
    for line in lines:
        column, order = place(line)
        found, shown = newest.get(column), line["stands"] or line
        line["newest"] = shown["newest"] = (shown["current"]["sitting"] in last if line["own"] else
                                            not found or order > found[0] or same_version(shown["current"]["engine"], found[1]))
        shown["fallback"] = shown is not line and not line["current"]["decode_tps"] and line["current"]["engine"] not in line["beside"]
        line["outdated"] = shown["outdated"] = not line["own"] and (order[1] < most[line["device"], line["family"], _in_pairs(line)] if order[1] else not line["newest"])
        line["old"] = shown["old"] = not line["newest"] and bool(end) and (day_of(end) - day_of(shown["current"]["captured"])).days > 7 * STALE_WEEKS


# ---------------------------------------------------------------- the last run

def _began(folder, name):
    """The day on which a session began, "" where its SESSION.json does not say it."""
    day = str(folder.sessions.get(name, {}).get("started") or "")[:10]
    return day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else ""


def last_run(folder, lines, run=()):
    """-> (sittings of the last run, its first day, its last day). The last run is the one that began last: all sittings with
    its number in SESSION.json, or every sitting of its week where it has none. The number says nothing about the order: a
    run that a new release started has a name, not the next number. A sitting that does not count is no part of
    it. run: the folders that are it, where the caller knows them."""
    if run:
        days = ([r["timestamp"][:10] for r in folder.rows if r["campaign"] in run] or [day for name in run if (day := _began(folder, name))]
                or [datetime.date.today().isoformat()])
        return set(run), min(days), max(days)
    days = {}
    for line in lines:
        for p in line["points"]:
            if p["sitting"] not in folder.rejected:
                days[p["sitting"]] = max(days.get(p["sitting"], ""), p["captured"])
    for name in folder.sessions:
        if name not in days and name not in folder.rejected and _began(folder, name):
            days[name] = _began(folder, name)
    if not days:
        return set(), None, None
    newest = max(days, key=lambda n: (str(folder.sessions.get(n, {}).get("started") or days[n]), n))
    numbers = {n: str(s["run"]) for n, s in folder.sessions.items() if s.get("run") and n in days}
    if newest in numbers:
        last = {n for n, number in numbers.items() if number == numbers[newest]}
    else:
        day = datetime.date.fromisoformat(max(days.values()))
        last = {n for n, d in days.items() if (day - datetime.date.fromisoformat(d)).days <= WEEK}
    return last, min(days[n] for n in last), max(days[n] for n in last)


# ---------------------------------------------------------------- which number is ahead

def _asked(point):
    """A number in the form the judge reads."""
    return point["arm"], point["a"]


def printed(point, metric):
    """-> (the number that a table prints large, the range (from, to) that it may lie in, or None). It is the one that the colour of the cell goes by
    (row_colours.painted). A prompt speed therefore counts up to the first output token, one step longer than LiteRT-LM's own clock. Where nobody timed that
    step the number is an estimate with the usual first step of such a run (prompt_clock.up_to_first_token), and the engine's own number is the
    upper end of its range. An end that nobody knows is None. What changed between two versions is read from the engine's own number on both sides (news.changes)."""
    if metric == "mem_peak_mb" or regression_value(point, metric) is None:
        return regression_value(point, metric), None
    a, where = point["a"], (point["platform"], point["task"])
    if metric == "prefill_tps" and a.get("first_step") == judge.prompt_clock.ONE_CLOCK:       # a clock read all of it
        return a["prefill_printed"], None
    value, words = painted(*where, _asked(point), metric), {"prefill_tps": a["prompt_words"], "ttft_ms": a["ttft_words"]}.get(metric, [])
    if metric == "ttft_ms" and (open_time := a.get("ttft_open")):
        return value, open_time
    if metric == "prefill_tps" and (open_speed := a.get("prefill_open")):
        return value, open_speed
    if NO_STEP in words and a["prompt_tokens"] and a["prefill"]:
        reading = a["prompt_tokens"] / a["prefill"]     # seconds
        if metric == "ttft_ms":
            return value, (reading * 1e3, None)
        return a.get("prefill_printed") or a["prompt_tokens"] / (reading + 1 / point["decode_tps"]), (None, a["prefill"])
    ends = a["prompt_ends" if metric == "prefill_tps" else "ttft_ends"] if words else None
    low, high = sorted(end for end, _ in ends[:2]) if ends else (None, None)
    return value, (min(low, value), max(high, value)) if low != high else None     # the engine's own time may be rounded to 10 ms


def decimals(points, metric):
    """How many decimals the page shows of these numbers: a difference it does not show is none."""
    return 0 if metric == "ttft_ms" or min((value for p in points if (value := printed(p, metric)[0])), default=0) >= 100 else 1


def number_decimals(metric, value):
    """The precision of an individual printed number or clock endpoint."""
    return 0 if metric in ("ttft_ms", "mem_peak_mb") or value >= 100 else 1


def older(line):
    """A release shown because a newer one has no number for this row."""
    return line.get("fallback") or not line.get("newest", True) and not line["own"]


def reference(row):
    """The runtime that the other numbers of a row are held against: the page's subject. Without one it comes from the largest
    group of runtimes whose files can be ranked together: the fastest in decode there of those that
    run as they come, without a special setting."""
    if row["subject"]:
        return next((rt for rt in (row["subject"], f"{row['subject']} (general build)") if rt in row["cells"]), None)
    numbers = {rt: line for rt, line in row["cells"].items() if line["current"]["decode_tps"]}

    numbers = {rt: line for rt, line in numbers.items() if not older(line)} or numbers

    def key(rt):
        alike = {line["family"] for line in numbers.values() if judge.rankable_files(line["current"]["a"], numbers[rt]["current"]["a"])}
        return len(alike), not numbers[rt]["variant"], numbers[rt]["current"]["decode_tps"], rt
    return max(numbers, default=None, key=key)


def compared(row, line):
    """Is this line held against the row's reference? With a subject only another runtime is, for a second setting of the
    subject is not one. Without a subject every column stands for itself. A build of one's own never is: it is no release."""
    mine = row["cells"].get(row["against"])
    return bool(mine) and line is not mine and not line["own"] and (not row["subject"] or line["family"] != mine["family"])


def settled(row):
    """{runtime: point} of a row, as its orders are read (render_leaderboard.settled): whether the replies of every runtime
    repeat themselves is said by the whole row, not by two of its numbers."""
    points = {rt: line["current"] for rt, line in row["cells"].items()}
    judged = judge.settled(row["platform"], row["task"], {rt: _asked(p) for rt, p in points.items() if p["decode_tps"] and not older(row["cells"][rt])})
    return {rt: dict(p, a=judged[rt][1]) if rt in judged else p for rt, p in points.items()}


def matching_file(row):
    """Does a rival with a number have the reference file's bits? None if the widths leave that open."""
    mine = row["cells"][row["against"]]["current"]["a"]
    others = [line["current"]["a"] for _, line in rivals(row) if compared(row, line)]
    differences = [judge.bits_apart(mine, a) for a in others]
    if [] in differences or any(judge.rank_files(mine, a) for a in others):
        return True
    return False if differences and None not in differences else None


def equals(row):
    """The reference and the numbers that can share its rank, including a Mac week's own files."""
    mine, points = row["cells"].get(row["against"]), settled(row)
    return {rt: points[rt] for rt, line in row["cells"].items()
            if mine and not older(mine) and not older(line) and (line is mine or (compared(row, line) and judge.rankable_files(line["current"]["a"], mine["current"]["a"])))}


def ranking(row, metric, colours=False):
    """{runtime: 'best'} of the numbers of one row (render_leaderboard.ranks). Memory has no order here: the
    programs do not hold their files in the same kind of memory (methodology/memory.md)."""
    return _of_the_line(judge.ranks, row, metric, colours) or {}


def fastest(row, metric):
    """(the best runtime of `ranking` or None, {a runtime whose number is as high or higher: [why it is in no order]}). Only where the
    second part is empty does a sentence or a count call the first one the fastest (render_leaderboard.fastest)."""
    return _of_the_line(judge.fastest, row, metric) or (None, {})


def _visible(row, runtimes):
    return {rt: line for rt, line in row["cells"].items() if (runtimes is None or rt in runtimes) and not line.get("fallback")}


def _forms(row, visible):
    return judge.colour_forms(row["platform"], row["task"], {rt: _asked(cell["current"]) for rt, cell in visible.items()},
                              {rt for rt, cell in visible.items() if older(cell) or cell["outdated"]})


def marks(row, metric, runtimes=None, *, evidence=True):
    """The colours of a row's numbers and the notes beside them (row_colours.row_marks), by the names of row["cells"]. runtimes: the columns that the table
    shows, None = all of them. Older versions and builds outside releases keep their colour. Memory has no order and
    no colour here, because the programs do not hold their files in the same kind of memory (methodology/memory.md): it is grey where it is known to be
    wrong, else it has notes only."""
    visible = _visible(row, runtimes)
    cells = {rt: line for rt, line in visible.items() if printed(line["current"], metric)[0]}
    points, where = settled(row), (row["platform"], row["task"])
    line, shown = {rt: _asked(points[rt]) for rt in cells}, {rt: printed(points[rt], metric) for rt in cells}
    if metric == "mem_peak_mb":
        why = {rt: reason for rt, one in line.items() if (reason := judge.known_wrong(*where, *one, metric))}
        notes = {rt: [note] for rt, one in line.items() if rt not in why and (note := judge.memory_note(row["platform"], *one))}
        return judge.RowMarks(dict.fromkeys(why, "grey"), why, notes, None, {}, None)
    affected = file_colours(row, metric, cells)
    found = judge.row_marks(*where, line, metric, decimals((points[rt] for rt in cells), metric), forms=_forms(row, visible),
                            file_places=affected,
                            display_digits=lambda value: number_decimals(metric, value),
                            spans={rt: span for rt, (_, span) in shown.items() if span}, evidence=evidence,
                            estimate={rt: value for rt, (value, span) in shown.items() if span and None in span},
                            unlike={rt: f"older version {version_name(x['current']['engine'])}" for rt, x in cells.items()
                                    if x["outdated"] and not judge.release_mark(x["current"]["a"])})
    if not affected:
        return found
    by_column = {rt: judge.place(row["platform"], line["arm"]) for rt, line in cells.items()}
    places = affected.keys() & by_column.values()
    if not places:
        return found
    kept = {rt for rt, place in by_column.items() if place not in places}
    ranks = {rt: rank for rt, rank in found.marks.items() if rank == "grey" or rt in kept}
    wide = marks(row, metric, kept, evidence=evidence).wide if found.wide and kept else None
    return FileRowMarks(*found._replace(marks=ranks, wide=wide), (FILE_COLOURS, "; ".join(affected[place]["note"] for place in sorted(places))))


def record_doubts(point, metric, said):
    """Short notes for limitations of the records that gave this particular number."""
    platform, arm, a = point["platform"], point["arm"], point["a"]
    engine = judge._engine(arm)
    launches = a["launch_records"][metric]
    keys = {key for launch in launches for key in launch}
    runs = [r for r in point["rows"] if (r.get("source") or "", r.get("source_record") or "") in keys]
    count = sum(map(len, launches))
    if 0 < count < 3 <= len(point["runs"]) and not re.search(r"too few (runs|starts)|fewer than \d+ (launches|counted passes)", said):
        yield "Fewer than three runs timed this number"
    if metric in ("prefill_tps", "ttft_ms") and engine in ("mlx-swift", "mlx-lm"):
        ways = {judge._mlx_way(r) for r in runs}
        app_steps = any(kind == 2 or kind == 3 and "+mlx-step-" in stamp for kind, stamp in ways)
        if app_steps and "prompt step" not in said and "steps set by the test app" not in said:
            yield "The test app chose MLX's prompt step size"
        if "MLX_SDPA_D512_MIN_KL" not in said and any(
                (expected := judge.mlx_variable(r["model_id"])) and expected not in (r.get("harness_stamp") or "")
                for r in runs):
            yield "MLX ran without today's attention setting"
    if (engine, platform, metric) == ("onnxruntime-genai", "mac", "ttft_ms") and "clock started late" not in said:
        if any(judge.prompt_clock.clock_of(r) == "prompt pass and first pick"
               and (at := r.get("timestamp")) and at < "2026-12-23" for r in runs):
            yield "The first-token clock started after setup"
    if platform == "ios" and engine in ("onnxruntime-genai", "executorch") and judge.place(platform, arm) == "CPU":
        if (a["slowed"] or max(a["fall"].values(), default=1) > 1) and not re.search(
                r"slowed down|lost speed from pass to pass|did not hold its speed", said):
            yield "Successive passes on this CPU lost speed"
    if engine == "litert-lm" and judge._asked_length(a) == 2048 and judge.own_length(platform, (arm, a)) == 4096:
        if "file is built for that length" not in said and "file for one length" not in said:
            yield "This file needs a 4,096-token context"
    if (engine, platform, metric) == ("llama.cpp", "ios", "ttft_ms") and "whole cache" not in said:
        if any(judge.prompt_clock.as_the_test_app(r) and judge.prompt_clock.clock_of(r) == judge.prompt_clock.FIRST_TEXT
               and "+llama-clear-cells" not in (r.get("harness_stamp") or "") for r in runs):
            yield "The first-token clock included clearing the whole cache"


def visible_marks(row, metric, runtimes=None):
    """Keep the colours and order. The file sizes are in the entry and the folded rows."""
    found = marks(row, metric, runtimes)
    original = marks(dict(row, other_files=None), metric, runtimes) if found.files and not found.marks else found
    days = _two_sets(row, metric, original, runtimes)
    if days and found.note and found.note[0] == "measured in different sets of runs":     # one mark for both: the days say more
        found, days = found._replace(note=(days[0], found.note[1]), reasons=(days[0], *found.reasons)), None
    note, notes = found.note, dict(found.notes)
    if found.files:
        # The file note already explains the missing greens on that processor.
        affected = file_colours(row, metric, runtimes)
        for rt, values in list(notes.items()):
            if found.marks and judge.place(row["platform"], row["cells"][rt]["arm"]) not in affected:
                continue
            notes[rt] = [pair for pair in values if not GREEN_NOTE.search(pair[0])]
            if not notes[rt]:
                del notes[rt]
    if metric in judge.SPEEDS:
        green = {rt for rt, rank in found.marks.items() if rank == "best"}
        # Pairs are bidirectional, within one processor and speed. They include alternative builds.
        rivals = {rt for rt, other in found.pairs if other in green} - green
        if rivals:
            rivals.difference_update(_forms(row, _visible(row, runtimes)))
        for rt in row["cells"]:
            if rt not in green and rt not in rivals:
                continue
            point = row["cells"][rt]["current"]
            existing = notes.get(rt, [])
            said = " ".join(itertools.chain(*existing))
            if words := list(record_doubts(point, metric, said)):
                notes[rt] = [*existing, *((word, word) for word in words)]
    if "eligible" in row:
        if note and note[0] == "files of different bits":
            note = None
        notes = {rt: rest for rt, values in notes.items() if (rest := [pair for pair in values if pair[0] != "other bits"])}
    return found._replace(note=note, notes=notes, days=days)


def two_days(row, metric, runtimes=None):
    """The runtimes whose numbers of this metric a table shows in this row, where two of these numbers are of two days, else []. It asks every number: an old build has a colour, too.
    One set of runs that goes on past midnight is no two days."""
    shown = {rt: line["current"] for rt, line in row["cells"].items() if (runtimes is None or rt in runtimes) and printed(line["current"], metric)[0]}
    return list(shown) if any(a["captured"] != b["captured"] and a["sitting"] != b["sitting"] for a, b in itertools.combinations(shown.values(), 2)) else []


def _two_sets(row, metric, found, runtimes=None):
    """The note of a row whose numbers are of two days, or, without an order between them, of two sets of runs of one day: (a few words, the whole reason), None = there is none, or another
    note of the row says it."""
    if metric not in SPEEDS and metric != "ttft_ms" or not found.marks:
        return None
    days, apart = two_days(row, metric, runtimes), {frozenset(pair[:2]): pair[2] for pair in row.get("apart", ())}
    if not days and not any(pair in apart and kind != "order" for pair, kind in ((frozenset(names), kind) for names, kind in found.pairs.items())):
        return None
    words = "measured on different days" if days else "measured in different sets of runs"
    if found.note and found.note[0] == words:
        return None
    asked_of = {rt: row["cells"][rt]["current"] for rt in days or {rt for pair in found.pairs for rt in pair}}
    between = {frozenset(pair) for pair in itertools.combinations(asked_of, 2) if asked_of[pair[0]]["sitting"] != asked_of[pair[1]]["sitting"]}
    return words, words + (f", and no set of runs of the last {STALE_WEEKS} weeks has both numbers" if between and all(apart.get(pair) is False for pair in between) else "")


def _of_the_line(rule, row, metric, colours=False):
    points = {rt: p for rt, p in equals(row).items() if regression_value(p, metric)}
    if metric == "mem_peak_mb" or len(points) < 2:
        return None
    line = {rt: _asked(p) for rt, p in points.items()}
    if colours:  # Paint the measured speeds. Only a stated order allows for drawing a token.
        line = {rt: (arm, dict(a, sampler="")) if a.get("sampler") else (arm, a) for rt, (arm, a) in line.items()}
    return rule(row["platform"], row["task"], line, metric, decimals(points.values(), metric))


def faster_form(point):
    """The faster public form of its runtime that a point's numbers were not measured in, or None (render_leaderboard.faster_form)."""
    if "faster_form" not in point:
        point["faster_form"] = judge.faster_form(point["platform"], point["task"], point["arm"], point["a"])
    return point["faster_form"]


def order(one, other, metric):
    """-> ('ahead' / 'behind' / 'level' of `one` against `other`, []), or (None, reasons) where neither runtime may be called
    faster, or (None, []) when one of them has no number. A reason is (why, the words of one, the words of the other). An order
    of the judge's second kind (AS_PUBLISHED) says which number is better, each runtime with its own file, and nothing about the
    runtimes: it colours and counts nothing, and its reason has HIGHER on the side of that number.
    The judge has more orders than these (render_leaderboard.order): two numbers timed in unlike states, say, whose lead is beyond the line of that
    difference. They need words beside them. The colours, the first tables, the digests and the counts of proven orders have no place for
    words, so none of them has such an order. The card of a row has the place and says it (order_with_words)."""
    if not regression_value(one, metric) or not regression_value(other, metric):
        return None, []
    pair = one["platform"], one["task"], _asked(one), _asked(other), metric
    digits = decimals((one, other), metric)
    better = judge.own_order(*pair, digits)
    if better and (better[1] == judge.SAME_BITS or judge.rank_files(one["a"], other["a"])):
        return ("ahead", "behind")[better[0]], []
    unalike = judge.unlike(*pair)      # these come with the words of each side, which not_ranked adds in brackets
    why = [next((found for found in unalike if words == found[0] or words.startswith(found[0] + " (")), (words, "", ""))
           for words in judge.not_ranked(*pair, digits, plain=True)]
    if better:
        why = [(words, *(HIGHER if side == better[0] else "" for side in (0, 1))) for words, _, _ in why]
    return (None, why) if why else ("level", [])


def against_fastest(row, metric):
    """The row's reference against the fastest other runtime it can be ranked with: 'ahead', 'behind',
    'level', or None where no order may be named."""
    points = equals(row)
    others = [p for rt, p in points.items() if rt != row["against"] and not judge.release_mark(p["a"]) and regression_value(p, metric)]
    return order(points[row["against"]], max(others, key=lambda p: printed(p, metric)[0]), metric)[0] if others else None


def higher_unranked(row, metric, stands):
    """{runtime: why} of the numbers that no order counts because of the bits of their file, and that are higher than the subject's
    or, without a subject, than the fastest one's. stands: digest.place; where it names no order, nothing is said to be ahead."""
    leader = stands and row["cells"][row["against"] if row["subject"] else stands]["current"]
    alike, out = equals(row), {}
    for rt, line in row["cells"].items() if leader else ():
        value = printed(line["current"], metric)[0]
        if rt not in alike and compared(row, line) and value and value > printed(leader, metric)[0]:
            apart = judge.bits_apart(leader["a"], line["current"]["a"])
            out[rt] = "the model files are not known to have the same bits" if apart is None else "the model files have different bits"
    return out


def stands(row, runtime, metric):
    """order() of the row's reference and this runtime, with the replies as the whole row settles them."""
    if any(older(row["cells"][rt]) for rt in (row["against"], runtime)):
        return None, []
    points = settled(row)
    return order(points[row["against"]], points[runtime], metric)


def no_order(row, runtime, metric):
    """Why the reference's number and this runtime's have no order: [(why, the reference's words, the other's)]; [] =
    they have one, or there is nothing to compare."""
    return stands(row, runtime, metric)[1] if compared(row, row["cells"][runtime]) else []


def _with_other_sets(line, point):
    """A number in the form the judge reads, with the other sets of runs of its line, at every context length: from one where both sides ran an order can come
    (render_leaderboard.read_from). Which lengths count beside the shown one is the judge's to say, as in the list of orders (pair_orders.with_sets)."""
    every = [r for p in line["every_length"] for r in p["rows"]]
    return point["arm"], dict(point["a"], set_rows={}, other_sets=judge.other_sets(point["rows"], every, on_lab_phone(point["rows"][0])))


def order_with_words(row, runtime, metric):
    """The order of the reference's number and this runtime's that `order` leaves out because it needs words beside it: (the runtime ahead, the other, "" or
    "each with its own file", the words). None = there is none."""
    if not no_order(row, runtime, metric):
        return None
    points, names = settled(row), (row["against"], runtime)
    one, other = (points[name] for name in names)
    pair = one["platform"], one["task"], *(_with_other_sets(row["cells"][name], points[name]) for name in names), metric
    found = judge.order(*pair, decimals((one, other), metric))
    if not found or judge.own_order(*pair, decimals((one, other), metric)):
        return None
    words = judge.order_notes(*pair, names)
    return (names[found[0]], names[1 - found[0]], "" if found[1] == judge.SAME_BITS else "each with its own file", "; ".join(words)) if words else None


# ---------------------------------------------------------------- rows and tables

def build_pairs(lines, last, subject=None):
    """The rows of build_rows for the runs with and without a helper model (drafter=). They get tables of their own: beside the plain rows
    they would give every other model two empty columns."""
    return _rows([line for line in lines if _in_pairs(line)], last, subject)


def pair_cells(row):
    """The runs of one row of build_pairs: {(program, model, file, an ordinary run of that question?): {half: {drafter_key: point}}}.
    A fixed release can have just one half, so the pairs are looked for before a release is chosen (judge.drafter_pairs)."""
    cells, current = collections.defaultdict(dict), now(row)
    plain = [line for line in current["cells"].values() if not drafter_of(line["arm"])] if current else []
    for line in (*(line for line in (*row["cells"].values(), *row["older"]) if drafter_of(line["arm"])), *plain):
        half = drafter_of(line["arm"])
        for point in line["every"] if half else [line["current"]]:
            points = cells[judge.plain_arm(line["arm"]), point["model_id"], point["file"], half is None].setdefault(half, {})
            points[judge.drafter_key(point["rows"][0]) if half else None] = dict(point, line=line)
    return cells


def build_rows(lines, last, subject=None):
    """Lines -> {(platform, device, processor, task): [row]}. Each model has one row. Other files go below it. Without the runs of build_pairs."""
    return _rows([line for line in lines if not _in_pairs(line)], last, subject)


def file_title(line):
    """MLX uses a whole repository. Its file field can be a revision."""
    if line.get("arm") in ("mlx-swift", "mlx-lm"):
        return line["repo"]
    return line["file"] or line["repo"]


TRIAL_SHORTER = 0.05      # from this share on, the line of a trial says that it took less time


def task_seconds(point):
    """The time of the whole task: the prompt, then the reply. None without both speeds."""
    prompt, reply = point["a"]["prompt_tokens"], point["a"]["gen_tokens"]
    return prompt / point["prefill_tps"] + reply / point["decode_tps"] if prompt and reply and point["prefill_tps"] and point["decode_tps"] else None


def _trial(line, columns, cells):
    """A run with another setting than the program's present one, for the fold: the line, its seconds for the whole task, the runs of the same program, file and
    test with the present setting (of the same set of runs where there are some, else the newest), the share of their time that it saved, and whether the
    front row ran the maker's package and the trial did not. It has no colour and is in no order."""
    now, front = line["current"], cells[line["program"]]
    same = [p for x in columns.get(line["program"], ()) if all(x[k] == line[k] for k in ("repo", "file", "context")) for p in x["every"]
            if (p["engine"], p["engine_artifact"]) == (now["engine"], now["engine_artifact"]) and task_seconds(p)]
    than, seconds = max(same, key=lambda p: (p["sitting"] == now["sitting"], p["time"]), default=None), task_seconds(now)
    return {"line": line, "seconds": seconds, "than": than, "shorter": 1 - seconds / task_seconds(than) if than and seconds else None,
            "no_package": bool((front["stands"] or front)["current"]["a"]["package"]) and not now["a"]["package"]}


def _no_number(line, why="Only a test file ran here. See Other files of these models."):
    """Keep a link to the folded files, or to the folded trial, without putting the speed of one in the front row."""
    point = dict(line["current"], **dict.fromkeys(METRICS), gpu_mem=None, unavailable=why, status="unavailable", not_again=why)
    return dict(line, current=point, points=[], every=[], stands=None, steps={}, files={}, again={}, unavailable=True)


def _beside_a_week(found, former, ran, stays):
    """The cell of a runtime that a week measured, where no number may lead: the week's own number with its note, else the one of another file with
    checked answers (stays: mac_times.week_fronts). Without any the place is empty, with the reason of the week's own file if it has one."""
    def content(line):
        return asked.identity(line["stands"] or line)

    def number(line):
        return (line["stands"] or line)["current"]["decode_tps"]
    lines = [x for x in (*former, *found) if not public_files.test_file(x["current"]["model_id"])]
    own = sorted((x for x in lines if content(x) in ran), key=lambda x: ran.index(content(x)))
    return (next((x for x in (*own, *lines) if number(x) and content(x) in stays), None) or next((x for x in own if not number(x)), None)
            or _no_number(found[0], "No file with checked answers has a number here. See Other files of these models."))


def _rows(lines, last, subject):
    tables = collections.defaultdict(list)
    slots, runs, failed = collections.defaultdict(lambda: collections.defaultdict(list)), collections.defaultdict(str), collections.defaultdict(set)
    for line in lines:
        if line["current"]["a"]["text_fail_n"]:
            failed[line["platform"], line["device"]].add((line["arm"], judge.file_of(line["current"]["a"])))
        key = line["platform"], line["arm"], judge.file_of(line["current"]["a"])
        runs[key] = max(runs[key], *(p["captured"] for p in line["points"]))
        slots[(line["platform"], line["device"], line["processor"], line["task"], line["model"])][line["runtime"]].append(line)
    # On a Mac with a week of its own that week says which file is in front, in the rows of its tasks.
    fronts = {}
    if any(judge.weekly_mac(p["a"]) for line in lines if line["platform"] == "mac" for p in line["every"]):
        import mac_times        # it reads this module
        fronts = mac_times.week_fronts(lines, last, collections.defaultdict(set, {device: files for (platform, device), files in failed.items() if platform == "mac"}))
    # the page calls a row old by the same number of weeks (page.stale)
    end = max((p["captured"] for line in lines for p in line["every"]), default="")
    since = (day_of(end) - datetime.timedelta(weeks=STALE_WEEKS)).isoformat() if end else ""
    for key, columns in slots.items():
        platform, device, processor, task, model = key
        base = dict(platform=platform, device=device, processor=processor, task=task, model=model, subject=subject)
        for found in columns.values():
            found.sort(key=lambda x: x["current"]["time"], reverse=True)
        tried = [x for _, found in sorted(columns.items()) for x in found if x["setting"]]
        columns = {rt: found for rt, found in columns.items() if not found[0]["setting"]}
        previous_rows = _fold(base, columns, last, failed[platform, device], runs) if columns else []
        cells, waiting, eligible = {}, {}, set()
        week = {rt: fronts[spot] for rt, found in columns.items() if platform == "mac" and not found[0]["variant"]
                and (spot := (device, task, model, found[0]["arm"])) in fronts}
        for runtime, found in columns.items():
            if runtime in week:
                chosen, waits = week[runtime][:2]
            else:
                chosen, waits = judge.front_file(platform, task, found, failed[platform, device], asked.identity, last)
            if chosen:
                eligible.add(runtime)
            else:
                # Keep the first former number, with its own notes, even when it cannot lead.
                former = [x for row in previous_rows if (x := row["cells"].get(runtime)) and not public_files.test_file(x["current"]["model_id"])]
                if runtime in week:
                    chosen = _beside_a_week(found, former, *week[runtime][3:])
                else:
                    chosen = next((x for x in former if (x["stands"] or x)["current"]["decode_tps"]), None)
                    if not chosen:
                        chosen = former[0] if former else _no_number(found[0])
            cells[runtime] = chosen
            if waits:
                waiting[runtime] = waits
        # The week has chosen its file already: no other file of that runtime takes the order from it.
        _mark_other_files(platform, task, {rt: [cells[rt]] if rt in eligible and rt in week else found for rt, found in columns.items()},
                          cells, last, failed[platform, device], runs)
        for rt in eligible & week.keys():
            if asked.identity(cells[rt]["stands"] or cells[rt]) not in week[rt][3]:
                cells[rt] = _without_order(cells[rt], NO_WEEK_YET)
        # The front row can show the week's content of a file whose newest number is that of another content: that one is a file of its own then.
        other_rows = [x for rt, found in columns.items() for x in found if x["every"] is not cells[rt]["every"]
                      or rt in eligible & week.keys() and asked.identity(x["stands"] or x) != asked.identity(cells[rt]["stands"] or cells[rt])]
        # The files are chosen. Now one set of runs gives their numbers. A file that waits for its first week has no order with the others, so no older set of it moves them.
        apart = _take_one_set(platform, task, cells, {rt for rt in eligible if (cells[rt]["stands"] or cells[rt])["current"]["a"].get("other_file") != NO_WEEK_YET}, since)
        row = dict(base, label="", cells=cells, older=other_rows, waiting=waiting, eligible=eligible, apart=apart, week={rt: found[2:4] for rt, found in week.items()})
        row["fold"] = [old for old in previous_rows if old["cells"].keys() != cells.keys()
                       or any(x["every"] is not cells[rt]["every"] for rt, x in old["cells"].items())]
        for old in row["fold"]:     # their numbers stand side by side, too
            old["apart"] = _take_one_set(platform, task, old["cells"], old["cells"].keys(), since)
            old["against"] = reference(old)
        for line in tried:
            cells.setdefault(line["program"], _no_number(line, "Only a trial of a setting ran here. See Trials of a setting."))
        row["trials"] = [_trial(line, columns, cells) for line in tried]
        row["against"] = reference(row)
        others = {rt: [x for x in judge.may_lead(platform, task, columns[rt], failed[platform, device], asked.identity, last) if not x["own"]
                       and asked.identity(x) != asked.identity(cells[rt]["stands"] or cells[rt]) and (rt not in week or asked.identity(x) in week[rt][3])]
                  for rt in sorted(eligible) if len(columns[rt]) > 1}
        if any(others.values()):
            row["other_files"] = others, since, frozenset(_with_number(now(row))), {}
        # A file may occur in several old rows. Give its news one home.
        row["files"] = []
        for line in (*other_rows, *tried):
            label = ", ".join(filter(None, (line["setting"], bits_label(line["current"]["bits"]["class"]))))
            name = file_title(line)
            other = dict(base, label=f"{label}, {name}", cells={line["runtime"]: line}, older=[])
            other["against"] = reference(other)
            row["files"].append(other)
        tables[key[:4]].append(row)
    for rows in tables.values():
        rows.sort(key=lambda r: (model_size(r["model"]), r["model"]))
    return dict(tables)


def _mark_other_files(platform, task, columns, cells, last, failed, runs):
    """Read the whole comparison, including the alternatives behind the front row.
    A front number for another file keeps its reason and proves no order, even at equal bits."""
    numbers, tried = {}, set()
    for rt, found in columns.items():
        for line in judge.newest_files(found, asked.identity, last):
            point, key = (line["stands"] or line)["current"], (rt, asked.identity(line["stands"] or line))
            if point["decode_tps"]:
                numbers[key] = _asked(point)
                tried |= {key} if judge.only_tried(line) else set()
    read = judge.read_files(platform, task, numbers, failed, runs, tried)
    for rt, line in cells.items():
        shown = line["stands"] or line
        point = shown["current"]
        if not point["decode_tps"]:
            continue
        _, a = read.get((rt, asked.identity(shown)), _asked(point))
        if a.get("other_file"):
            cells[rt] = _without_order(line, a["other_file"])


NO_WEEK_YET = "a file that the newest week did not run beside the others"


def _without_order(line, why):
    """The line for a front row where its number is in no order. Give only this row the stricter mark. The fold still has the original comparison."""
    shown = line["stands"] or line
    marked = dict(shown, current=dict(shown["current"], a=dict(shown["current"]["a"], other_file=why, replaced=True)))
    return dict(line, stands=marked) if line["stands"] else marked


def _take_one_set(platform, task, cells, among, since):
    """Give the cells of a row the numbers of one set of runs (render_leaderboard.one_set). among: the columns it may ask, with their front files.
    A cell with another number than its line has now names the line (own_number) and the number that left the row (`left`). -> the pairs whose numbers are of two sets, as one_set gives them."""
    shown = {rt: line["stands"] or line for rt, line in cells.items() if rt in among}
    found = judge.one_set(platform, task, {rt: (x["current"], x["every"]) for rt, x in shown.items() if x["current"]["decode_tps"] and not x["own"]}, since)
    for rt, point in found.points.items():
        line, left = shown[rt], shown[rt]["current"]
        if point is left:
            continue
        # The set was judged to have the file in front, also where its records do not hold the checksum. The words about that file stay with it.
        point = dict(point, sha256=point["sha256"] or left["sha256"], a={**point["a"], **{k: left["a"][k] for k in ("other_file", "replaced") if k in left["a"]}})
        # What is said of the number that left is no word about this one
        moved = dict(line, current=point, left=left, why_left=found.why[rt], again={}, files={},
                     steps={m: [x for x in steps if x["point"]["sitting"] == point["sitting"] or x["past"] and x["point"]["time"] < point["time"]] for m, steps in line.get("steps", {}).items()})
        cells[rt] = {**(dict(cells[rt], stands=moved) if cells[rt]["stands"] else moved), "measured": cells[rt]}
    return found.apart


def _with_number(row):
    """{column: its number} of the columns whose colours can depend on the file."""
    return {rt: line["current"] for rt, line in row["cells"].items() if not line.get("fallback") and line["current"]["decode_tps"]} if row else {}


def file_colours(row, metric, columns=None):
    """{processor: why the green numbers for this speed depend on the file there}. columns: the ones that a table shows, None = all: the colours of a table that leaves one out
    are asked for the others alone. A copy of the row with other_files=None keeps every colour, as in the tables of all files."""
    if not row.get("other_files"):
        return {}
    others, since, numbered, known = row["other_files"]
    shown = numbered.intersection(row["cells"] if columns is None else columns)
    if shown not in known:
        cells = {rt: line for rt, line in row["cells"].items() if rt in shown}
        known[shown] = _file_colours(dict(row, cells=cells, other_files=None), {rt: found for rt, found in others.items() if rt in shown}, since)
    return known[shown].get(metric, {})


def _file_colours(row, others, since):
    """Ask which speeds depend on the files."""
    from words import METRIC, number

    shown = now(row)
    if not shown:
        return {}
    cells, front = shown["cells"], _with_number(shown)
    candidates = {rt: [(line["current"], line["every"]) for line in found] for rt, found in others.items()}

    def figure(point, metric):
        value, _ = printed(point, metric)
        return round(value, decimals((point,), metric)) if value is not None else None

    def colours(metric, swaps):
        lines = {rt: dict(others[rt][index], current=point) for rt, (index, point) in swaps.items()}
        return marks(dict(shown, cells={**cells, **lines}), metric, evidence=False)

    found = judge.file_colours(row["platform"], row["task"], front, candidates, (*SPEEDS, "ttft_ms"), figure, colours, since)
    out = {}
    mixed = len({judge.place(row["platform"], point["arm"]) for point in front.values()}) > 1
    for metric, places in found.items():
        speed = {"decode_tps": "the reply speed", "prefill_tps": "the prompt speed", "ttft_ms": "the time to the first token"}[metric]
        for processor, result in places.items():
            faster = {rt: (others[rt][index], point) for rt, (index, point) in result.faster.items()}
            used = sorted({rt for swap in result.swaps for rt in swap})
            files = []
            for rt in used:
                line, point = faster[rt]
                name = re.sub(r"\.(?:gguf|litertlm|pte|onnx|zip)$", "", file_title(line).rstrip("/").split("/")[-1])
                files.append(f"{rt} with {name}, {number(metric, printed(point, metric)[0])} {METRIC[metric][2]}")
            where = f" on the {processor}" if mixed else ""
            note = f"no green for {speed}{where}: another public file changes which numbers are green ({'; '.join(files)})"
            out.setdefault(metric, {})[processor] = dict(faster=faster, swaps=result.swaps, before=result.before, note=note)
    return out


def file_colours_at(row, metric, runtime, columns=None):
    """file_colours at the processor of this column. None where the table does not show it, or where its number is grey whatever the file."""
    line = (now(row) or row)["cells"].get(runtime)
    if not line or columns is not None and runtime not in columns or printed(line["current"], metric)[0] is None:
        return None
    found = file_colours(row, metric, columns).get(judge.place(row["platform"], row["cells"][runtime]["arm"]))
    return found if found and marks(row, metric, columns).marks.get(runtime) != "grey" else None


def own_number(line):
    """The line of a cell with its own newest number: what the last run did is told of it, also where the row shows a number of another set of runs."""
    return line.get("measured") or line


def ran_beside(shown, line):
    """The other runtimes of a row in the set of runs that gives a line's number: those that show their number of it, else those that ran in it and show one of the row's base set."""
    sitting = line["current"]["sitting"]
    there = [o for o, x in sorted(shown.items()) if judge.runtime_name(x["arm"]) != judge.runtime_name(line["arm"]) and any(p["sitting"] == sitting for p in x["every"])]
    return [o for o in there if shown[o]["current"]["sitting"] == sitting] or there


def apart(data):
    """What a run of two files in turns has to settle: (platform, device, processor, task), row, (column, line), (column, line), why. First the two numbers of a row that have no set of runs in
    common, then a number of a row and the one of its own file that left the row and lies further from it than a verdict allows. There the second line is that of the fastest other runtime in the
    row's set. Every pair of files once."""
    for group in ("tables", "pairs"):
        for key, rows in sorted(data[group].items()):
            for row in rows:
                shown = {rt: line["stands"] or line for rt, line in row["cells"].items()}
                for one, other, common in row.get("apart", ()):
                    if not common:
                        yield key, row, (one, shown[one]), (other, shown[other]), NO_COMMON_SET
                for rt, line in sorted(shown.items()):
                    if far_metrics(line):
                        if beside := ran_beside(shown, line):
                            yield key, row, (rt, line), max(((o, shown[o]) for o in beside), key=lambda x: x[1]["current"]["decode_tps"]), FAR_FROM_ITSELF


NO_COMMON_SET, FAR_FROM_ITSELF = "no set of runs that the page still takes has both", "another set of runs gave one of them a number that is too far away"


def far_metrics(line):
    """The speeds in which the number that left a row lies further from the row's number than a verdict allows (render_leaderboard.far_apart)."""
    if not line.get("left"):
        return []
    now, left = line["current"], line["left"]
    return [m for m in SPEEDS if judge.far_apart(now["platform"], now["task"], _asked(now), _asked(left), m)]


def previous(lines, last, subject):
    """The same front rows before the last post. Reuse its points without reading any records again."""
    earlier = []
    for line in lines:
        points = [p for p in line["every"] if p["sitting"] not in last]
        if not points:
            continue
        old = dict(line, every=points, points=[p for p in line["points"] if p["sitting"] not in last])
        newest = max(version_key(p["engine"]) or () for p in points)
        _stand(old, [p for p in points if (version_key(p["engine"]) or ()) == newest])
        earlier.append(old)
    mark_standing(earlier)
    mark_newest(earlier, set())
    return build_rows(earlier, set(), subject)


def _fold(base, columns, last, failed, runs):
    """Keep the former comparisons and their colours. Their file notes belong to them alone."""
    live = {}
    for runtime, found in columns.items():
        live[runtime] = []
        for size in sorted({x["current"]["bits"]["class"] for x in found}, key=str):
            same = [x for x in found if x["current"]["bits"]["class"] == size]
            ordinary = [x for x in same if not public_files.test_file(x["current"]["model_id"])]
            live[runtime] += [x for x in ordinary if x["current"]["sitting"] in last] or ordinary[:1]
            live[runtime] += [x for x in same if public_files.test_file(x["current"]["model_id"])]
    shown = [x for found in live.values() for x in found]
    read = judge.read_files(base["platform"], base["task"], {id(x): _asked(x["current"]) for x in shown if x["current"]["decode_tps"]},
                            failed, runs, {id(x) for x in shown if x["current"]["engine"] in x.get("beside", ())})

    def marked(line):
        point = line["current"]
        if id(line) in read and point["a"] is not read[id(line)][1]:
            return dict(line, current=dict(point, a=read[id(line)][1]))
        return dict(line)

    copies = {rt: [marked(x) for x in found] for rt, found in live.items()}
    split = _split(copies, base["subject"] or PIVOT)
    used = {id(x) for _, cells, _ in split for x in cells.values()}
    for rt, found in copies.items():
        for x in found:
            if id(x) not in used:
                split.append((bits_label(x["current"]["bits"]["class"]), {rt: x}, []))
    out = []
    for label, cells, _ in sorted(split, key=lambda part: part[0]):
        row = dict(base, label=label, cells=cells, older=[], folded=True)
        row["against"] = reference(row)
        out.append(row)
    return out


def all_files(rows):
    """Each line once, with the front numbers together and the rest named by file."""
    for row in rows:
        yield row
        yield from row.get("files", ())


def _split(live, pivot):
    """The live lines of one model -> [(label, {runtime: line}, lines left over)]. Where a runtime ran several files, they
    are laid out around those of `pivot`."""
    classes = {line["current"]["bits"]["class"] for found in live.values() for line in found}
    if all(len(found) == 1 for found in live.values()):
        return [("", {runtime: found[0] for runtime, found in live.items()}, [])]
    out = []
    for cls in sorted(classes, key=str):
        part = {rt: [x for x in found if x["current"]["bits"]["class"] == cls] for rt, found in live.items()}
        part = {rt: found for rt, found in part.items() if found}
        label = bits_label(cls)
        mains = part.get(pivot) or [None]
        contexts = {main["context"] for main in mains if main}
        for number, main in enumerate(mains):
            cells = {rt: _closest(found, main) for rt, found in part.items() if rt != pivot}
            if main:
                cells[pivot] = main
            used = {id(x) for x in cells.values()} | {id(x) for x in part.get(pivot) or []}
            name = f"{label}, {file_title(main)}" if number and file_title(main) != file_title(mains[0]) else label
            if len(contexts) > 1:
                name += f", context of {int(main['context']):,} tokens" if main["context"] else ", context not recorded"
            out.append((name, cells, [x for found in part.values() for x in found if id(x) not in used] if not number else []))
    # one size only the pivot has and one it has not: the same model at the nearest size, shown side by side
    alone = [x for x in out if set(x[1]) == {pivot}]
    without = [x for x in out if pivot not in x[1]]
    if len(alone) == 1 and len(without) == 1:
        out = [x for x in out if x is not alone[0] and x is not without[0]]
        out.append((alone[0][0], {**without[0][1], **alone[0][1]}, alone[0][2] + without[0][2]))
    return out


def _closest(found, main):
    """The other runtime's line for the pivot's: one with the bits of its file, then the file that the comparison reads, then one with its context
    size, then the newest."""
    return min(found, key=lambda line: (bool(main) and not judge.same_bits(line["current"]["a"], main["current"]["a"]), bool(line["current"]["a"].get("other_file")),
                                        bool(main) and line["context"] != main["context"]))


def rivals(row):
    """The other runtimes of a row, beside its reference, that have a decode number now."""
    mine = row["cells"].get(row["against"])
    return [(rt, line) for rt, line in row["cells"].items()
            if (not mine or line["family"] != mine["family"]) and line["current"]["decode_tps"]]


def named(row):
    """The runtimes a sentence about a row names: its reference, then every number held against it, the fastest first."""
    held = [rt for rt, line in row["cells"].items() if compared(row, line) and line["current"]["decode_tps"]]
    return [row["against"], *sorted(held, key=lambda rt: -row["cells"][rt]["current"]["decode_tps"])]


def shows(row):
    """Has the runtime this row is read from a decode number: the subject, or without one any runtime?"""
    mine = row["cells"].get(row["against"])
    return bool(mine and mine["current"]["decode_tps"])


def now(row):
    """The row as the tables show it: each runtime with the version that stands for it in exactly this row (mark_standing), a build of
    one's own only where the last run measured it. None where nothing is left."""
    cells = {rt: line.get("stands") or line for rt, line in row["cells"].items() if line.get("newest", True) or not line["own"]}
    if len(cells) == len(row["cells"]) and all(line is row["cells"][rt] for rt, line in cells.items()):
        return row
    part = {**row, "cells": cells}
    part["against"] = reference(part)
    return part if cells else None


def pairs(rows):
    """The rows in which the runtime they are read from has a number beside another runtime's, each in the version that stands there."""
    return [row for row in map(now, rows) if row and shows(row) and rivals(row)]


def side_by_side(rows):
    """Those of pairs() with two such numbers that are of a newest version or of the last STALE_WEEKS weeks."""
    return [row for row in pairs(rows) if not row["cells"][row["against"]]["old"] and not all(line["old"] for _, line in rivals(row))]


def head_task(tables, platform, device, processor):
    """The task of the first table on a device: the first of TASK_ORDER with a number of two runtimes, both in their newest versions where a
    task has that."""
    found = [(task, side_by_side(tables.get((platform, device, processor, task), []))) for task in TASK_ORDER]
    both = [task for task, rows in found if any(row["cells"][row["against"]]["newest"] and any(line["newest"] for _, line in rivals(row)) for row in rows)]
    return next(iter(both), next((task for task, rows in found if rows), None))


# ---------------------------------------------------------------- numbers that are not there, and the clock mark

HELPER_FLAGS = {"drafter-did-not-run": "no helper model was at work", "drafter-ran-unasked": "a helper model was at work"}


def why_empty(point, metric):
    """Why a point has no number for a metric, in words."""
    if point.get("unavailable"):
        return point["unavailable"]
    if gone := next((r["_withdrawn"] for r in point["rows"] if r.get("_withdrawn")), ""):
        return gone
    kind, _, detail = point["status"].partition(":")
    lost = [r for r in point["rows"] if run_flags.lost_question(r)]
    if kind == "text-fail" and (answer := point["rows"][0].get("_answer")):
        return f"the answer at this length failed the text check ({answer.removeprefix('answer failed: ')})"
    if kind == "text-fail" and lost:
        read = " or ".join(str(n) for n in sorted({int(float(r["prompt_tokens"])) for r in lost}))
        return f"the question did not reach the model, which read {read} tokens ({len(lost)} of {len(point['rows'])} runs)"
    if kind == "text-fail":
        return f"the answers failed the text check ({detail.split(': ', 1)[-1]})"
    if kind == "cpu-capped":
        return f"the phone lowered its CPU clock by more than {CPU_CAP_MAX_DROP_PCT:g} % during the runs"
    if metric == "ttft_ms" and point["decode_tps"]:
        if point["a"].get("ttft_left_out"):
            return point["a"]["ttft_left_out"]
        if (point["platform"] == "android" and point["arm"].startswith("llama.cpp")
                and point["task"].startswith("native-benchmark-") and not any(r.get("ttft_ms") for r in point["rows"])):
            return "this llama.cpp test does not report time to the first token"
    if kind == "run-ended" or (not point["decode_tps"] and point["a"].get("run_ended_n")):
        flags = point["a"].get("run_ended_flags")
        if flags in HELPER_FLAGS:       # these runs did not end early
            return detail.strip().replace(flags, HELPER_FLAGS[flags]) or HELPER_FLAGS[flags]
        return f"the runs ended early ({detail or flags})"
    if metric == "prefill_tps" and point["clock_early"]:
        return "the test app measured this number wrongly until 5 December 2026"
    return run_kind_words(point["rows"], metric, point["regime"]) or "the records do not have this number"


def run_kind_words(rows, metric, regime):
    """Why no run that holds this number stands behind it: none of them counts, or all are of the kind it is not read from (regime:
    warm = later runs, cold = the first one after a start). '' where no run holds one."""
    names = ("mem_footprint_peak_mb", "mem_resident_peak_mb") if metric == "mem_peak_mb" else (metric,)
    held = [r for r in rows if any(judge.fnum(r.get(name)) for name in names)]
    whys = [judge.why_not_counted(r, on_lab_phone(r)) for r in held]
    if not held:
        return ""
    if all(whys):
        return (f"the only run with a number does not count: {whys[0]}" if len(held) == 1 else
                f"none of the {len(held)} runs with a number counts (the first of them: {whys[0]})")
    return ("only a first run after a start gave a number, and the page reads it from later runs here" if regime == "warm" else
            "only later runs gave a number, and the page reads it from the first run after a start here")


def load_beside(point):
    """How many cores other programs kept busy beside a number's launches, from as many on as take an order from it in every table
    (render_leaderboard.held_back), else None."""
    cores = point["a"].get("beside_cores")
    return cores if cores is not None and cores >= _load_line(point) else None


def _load_line(point):
    return judge.cores_beside(point["platform"], judge.place(point["platform"], point["arm"]), point["a"].get("beside_read"))


def loads_apart(old, new):
    """Why other programs, and no version, may have moved a number between two points, or ''. A load beside both, as a service that
    always runs, moves neither against the other; one that is not on record says nothing."""
    if shared := [name for name, p in (("newer", new), ("older", old)) if judge.gpu_shared(p["platform"], p["arm"], p["a"])]:
        return f"{judge.GPU_SHARED} beside the {shared[0]} number"
    if judge.unlike_loads(old["a"], new["a"]) or any(p["a"].get("load_unread") for p in (old, new)):
        return judge.LOAD_UNKNOWN
    cores = [p["a"].get("beside_cores") for p in (old, new)]
    if None in cores or abs(cores[0] - cores[1]) < _load_line(new):
        return ""
    more = max(cores)
    return f"other programs kept {more:.1f} processor cores busy beside the {'older' if more == cores[0] else 'newer'} number"


SECOND_LOWER = re.compile(r"second-program-clock-(\d+)-percent-lower")


def start_texts(point):
    """What stands beside a number on a phone's CPU whose counted runs began on a lower clock than they should, in sentences."""
    counted = {run["record"] for run in point["runs"]}
    flags = [(r.get("run_flags") or "").split(",") for r in point["rows"] if r["_record"] in counted]
    of = f"{len(flags)} counted run{'s' * (len(flags) != 1)}"
    late = sum("clock-not-back-at-start" in names for names in flags)
    lower = [int(found[1]) for names in flags for name in names if (found := SECOND_LOWER.fullmatch(name))]
    return [*([f"Before {late} of {of} the phone was still too warm for its usual CPU clock when the wait of up to two minutes ended."] if late else []),
            *([f"One program times the prompt, and a second one right after it the reply: in {len(lower)} of {of} the second began with the "
               f"CPU clock up to {max(lower)} % lower."] if lower else [])]


def cap_text(point):
    """The mark of a number that includes runs under a lowered CPU clock, in words, or ''."""
    count, drop, static = point["capped"]
    if not count:
        return ""
    held = sum(run["capped"] for run in point["runs"])      # 0: only runs that gave no speed were held down
    how = f"up to {drop:.0f} % below its maximum" if drop is not None else "below its maximum"
    side = " The model ran on another processor; the CPU only feeds it." if plain_arm(point["arm"]) in CPU_CAP_EXEMPT_ARMS else ""
    return (f"The phone held its CPU clock {how}" + (" from the start" if static else "")
            + (f" in {held} of {len(point['runs'])} counted run{'s' * (len(point['runs']) != 1)}." if held else ".") + side)
