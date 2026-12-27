"""What the last run changed: each runtime's newest version against its older ones, the distance between the runtimes,
and the rows without a number.

Whether a version changed a number is said by the bench's own two rules:
  side by side     both versions were measured in one set of runs, in turns: changed.py
  different days   regression_rule.py: past 5 % and past what repeats of one version usually differ on this row; and it has to
                   hold in the runs and against every day of the older version (_between_days)
  one version      against its own earlier runs: only a fall, and only from its second run on (_same_version)
A speed of the first answer after the program starts (render_leaderboard.first_full_pass) is compared with another first answer only,
side by side, and it takes two nights; where both versions gave later answers too, those are compared. Between two days it calls
nothing. On a phone's CPU no rule calls a change of a speed from a slowed start (render_leaderboard.slowed_start), and nowhere one
between two points of which one had other programs beside it and the other had not (standings.loads_apart).
No rule compares two numbers that were measured in different ways (same_way): there the history has a break, and says what changed.

A step is one such comparison: the newest version of a line against an older one, for one metric.
"""
import collections
import datetime
import glob
import os
import re
import statistics

from build_summary import made_again, record_arm
import changed
import count_moves
import lab_pairs
import list_copy
from names import RUNTIMES, file_label, file_name, listed_file, model_name, own_build, runtime_of, same_version, version_key, version_name
import measured_files
from reasons import reason_text  # noqa: E402
from bench_common import matches_prompt, text_prompt
from records import PLATFORMS, SPEED_TASK, beside_of, file_of, list_lines, matches_sampler, platform_of, read_json, row_of, sampler_of
import prompt_clock
import run_flags
import same_way
from regression_rule import SPREAD_FLAG, THIN_METRIC, apply_verdicts, change_verdict, confirmed, numbers_by_night, unconfirmed
from regression_watch import OTHER_FILE, compares, diff_pct, link_previous, measured_beside, regression_value, version_before
from render_leaderboard import CACHE_BUILT, NEW_ENGINE_MEMORY, first_full_pass, headline_state, on_lab_phone, same_start, slowed_start
from run_flags import told_words
from standings import BETTER, METRICS, SPEEDS, all_files, as_measured, at_version, build_lines, build_pairs, build_rows, last_run, later_answers, loads_apart, mark_newest, mark_standing, order, order_of, own_number, why_empty
from words import METRIC, day, limit_of, number, shorter, size_of, too_few

JUDGED = ("decode_tps", "prefill_tps", "mem_peak_mb")   # regression_watch's three; the first token follows from them
CALLED = ("slower", "faster")                            # verdicts that are a change; for memory: more, less
# Percent: how far the memory of one version has moved by itself between two weekly sessions with one file, at most (LiteRT-LM v0.19.0 and
# newer, counted on 2026-12-23). A row with three such sessions uses its own. Not in the table: nobody knows it yet
MEMORY_SPREAD = {("SM-S942Q", "CPU"): 2.2, ("SM-S942Q", "GPU"): 17.3, ("SM-S942U1 (DDP m1q-36)", "CPU"): 3.0, ("SM-S942U1 (DDP m1q-36)", "GPU"): 7.4}
MEMORY_SESSIONS = 3     # so many of one version make a spread, and a middle value


def compute(folder, subject=None, next_session="", run=(), next_of=None):
    """The whole content of the page and of the short text. subject: the runtime they are about; None = no side taken.
    next_session: the day or the time of the next one, "" when none is planned; next_of: {sitting: the same for its numbers}. run: the
    folders of the last run, where they are given."""
    lines, last, first_day, last_day = judged_lines(folder, run)
    mark_newest(lines, last)
    tables = build_rows(lines, last, subject)
    return {"folder": folder, "lines": lines, "tables": tables, "pairs": build_pairs(lines, last, subject), "last": last, "first_day": first_day, "last_day": last_day,
            "changes": changes(tables, last, subject), "missing": missing(folder, lines, last), "absent": absent(folder, last), "less": less(folder, last),
            "failed_runs": failed_runs(folder, lines, last, subject),
            "subject": subject, "next_session": next_session, "next_of": next_of or {}}


def judged_lines(folder, run=()):
    """-> (the lines of these records with what is said of each of their numbers, the folders of the last run, its first day, its last day)"""
    lines = build_lines(folder)
    changed.learn(*count_moves.learnt(os.path.dirname(folder.results)))
    last, first_day, last_day = last_run(folder, lines, run)
    for line in lines:
        line["older"] = as_measured(line, last)
    if any(line["older"] for line in lines):       # apart, because the usual spread is counted over the lines that are given
        compare([line["older"] or line for line in lines], last)
    _older_too(lines, last)
    mark_standing(lines)
    if any(line["stands"] for line in lines):      # what is said of a number in a table is said of the version that stands there
        compare([line["stands"] or line for line in lines], last)
    compare(lines, last)
    return lines, last, first_day, last_day


def verdict_on(line, point, metric, older):
    """What the page and the short text say of one number of a line, where another tool compares it with one of the version `older`: a step
    for the number that stands for the line, the mark of the chart for one before it. None where they do not compare the two."""
    if not _compared(line, metric):
        return {"verdict": "unlike", "why": [prompt_clock.TOO_FEW], "never": True}
    held = line["older"]        # the version that the last run measured, where a newer one is on record: it has steps of its own
    if held and (held["current"]["sitting"], held["current"]["engine"]) == (point["sitting"], point["engine"]):
        line, point = held, held["current"]
    if point is not line["current"]:
        return point.get("mark", {}).get(metric)
    if same_version(older, point["engine"]):
        return line["again"].get(metric)
    return next((step for step in line["steps"][metric] if same_version(step["prev_engine"], older)), next(iter(line["steps"][metric]), None))


def newest(versions):
    return max((v for v in versions if version_key(v)), key=version_key, default=None)


def versions_here(folder, run, subject):
    """{device: the versions of `subject` that the folders `run` have a record of}"""
    found = collections.defaultdict(set)
    for r in folder.rows:
        if r["campaign"] in run and runtime_of(r["platform"], r["runtime"])[0] == subject:
            found[r["device"]].add(r["engine_version"])
    return found


def older_version(folder, run, subject, baseline):
    """(the version that `baseline` names, why there is none). baseline: engine:<beginning of a version> or campaign:<part of a folder
    name>, the newest version in there."""
    kind, _, value = baseline.partition(":")
    mine = [r for r in folder.rows if runtime_of(r["platform"], r["runtime"])[0] == subject]
    if kind == "engine":
        named = {r["engine_version"] for r in mine if r["engine_version"].startswith(value)}
    else:
        named = {r["engine_version"] for r in mine if value in r["campaign"] and r["campaign"] not in run}
    if not named:
        return None, f"no stored run of {subject} fits --baseline {baseline}; ./bench digest without --baseline compares with the version directly before"
    old, last = newest(named), newest(set().union(*versions_here(folder, run, subject).values()))
    if old and last and version_key(old) > version_key(last):
        return None, f"--baseline {baseline} is {old}, and this run measured {last}: name an older version"
    return old or max(named), ""


DEVICES = {"mac": "Mac", "ios": "iPhone", "android": "Android phone"}


def up_to(folder, run):
    """The records as they stood when the folders `run` were measured: out go the later ones, whose numbers would take the place of these."""
    end = (max((r["timestamp"] for r in folder.rows if r["campaign"] in run), default="")
           or max((str(folder.sessions.get(name, {}).get("started") or "") for name in run), default=""))       # it left no record
    folder.rows = [r for r in folder.rows if r["campaign"] in run or not end or r["timestamp"] <= end]


def as_it_stood(folder, run, subject, old, cells=""):
    """The records up to the folders `run` (up_to), for a text about them against the version `old`. Out goes also what `subject` measured
    in versions between `old` and the newest one that `run` has of that device: the rule compares a version with the one directly before
    it. Where that is `old` nothing goes, so the answer is the one that ./bench digest gives. cells: the list that was measured, so that a
    row without a record is seen."""
    up_to(folder, run)
    now = versions_here(folder, run, subject)
    new = {device: newest(versions) for device, versions in now.items()}

    def between(r):
        key = version_key(r["engine_version"])
        return (key and version_key(old) and new.get(r["device"]) and r["engine_version"] not in now[r["device"]]
                and version_key(old) < key < version_key(new[r["device"]]) and runtime_of(r["platform"], r["runtime"])[0] == subject)
    folder.rows = [r for r in folder.rows if r["campaign"] in run or not between(r)]
    here = {r["campaign"] for r in folder.rows}
    for name in run if cells else ():
        platform = name.rsplit("-", 1)[-1]
        if name not in here:        # it left no record, and no record says which device it was
            folder.sessions.setdefault(name, {"platform": platform, "device_identifier": DEVICES.get(platform, platform)})
        folder.planned[name] = [c for c in list_lines(cells) if c["platform"] == platform and not c["exclude_on"]
                                and not any(c["opts"].get(option) for option in ("exclude", "manual"))]


# ---------------------------------------------------------------- one version against another

def _older_too(lines, last):
    """line["too"]: the line as it was before its newer versions, for each older version that the last run measured besides the one it is told of
    (line, line["older"]). Two versions in turns are held against each other, and that does not say that the older one fell against its own
    past: so it is asked here, and nothing else of these lines is."""
    for line in lines:
        told = order_of(line, (line["older"] or line)["current"]["engine"])
        ran = {order_of(line, p["engine"]) for p in line["every"] if p["sitting"] in last and any(regression_value(p, metric) for metric in SPEEDS)}
        line["too"] = [] if line["own"] else [at_version(line, version) for version in sorted(ran) if version < told]
    for n in range(max((len(line["too"]) for line in lines), default=0)):
        compare([line["too"][n] if n < len(line["too"]) else line for line in lines], last)
    for line in lines:
        for older in line["too"]:
            older.update(steps={metric: () for metric in JUDGED}, files={}, moved={})


def compare(lines, last):
    """Every point gets its mark for the charts, every line its steps: {metric: [step]}, the version directly before
    first, then every other version that was measured side by side with the newest one."""
    for line in lines:
        _link(line, None)
    apply_verdicts(lines, JUDGED)
    for line in lines:
        for p in line["points"]:
            p["mark"] = {m: _mark(line, p, m, vp) for m, vp in p["vs_prev"].items() if vp}
    for line in lines:
        for metric in METRICS:
            if (took := took_over(line, metric)) and (mark := took[0]["mark"].get(metric)):
                mark["way_changed"] = same_way.changes(took[1], took[0], metric)
    for line in lines:
        _link(line, line["current"])
    apply_verdicts(lines, JUDGED)
    releases = {_place(line): line for line in lines if not line["own"]}
    beside = collections.defaultdict(list)
    for line in lines:
        beside[_place(line)[:-1], line["own"]].append(line)
    for line in lines:
        files = None if line["own"] else _files(line, beside[_place(line)[:-1], line["own"]], last)
        line["files"] = {m: _file_step(files, m, last) for m in JUDGED if files and _compared(line, m)}
        release = releases.get(_place(line)) if line["own"] else None
        line["steps"] = {m: () if not _compared(line, m) else _own_steps(line, release, m, last) if line["own"] else _steps(line, m, last)
                         for m in JUDGED}
        line["again"] = {m: _same_version(line, m, last, [over for step in line["steps"][m] for over in step.get("over", ())])
                         or _before_cut(line, m, lambda then: _same_version(then, m, set()))
                         for m in SPEEDS if _compared(line, m)}
        line["moved"] = {m: _moved(line, release, m, last) for m in SPEEDS if line["own"] and _compared(line, m)}
        for metric, steps in line["steps"].items():
            for step in steps[:1]:
                if step["beside"]:   # one rule for one pair: the chart shows what the table says
                    step["first"]["mark"][metric] = step


def _compared(line, metric):
    """Not the prompt speed of a short question: it has too few tokens for one (prompt_clock), so no order and no change is read from it."""
    return metric != "prefill_tps" or prompt_clock.TOO_FEW not in line["current"]["a"]["prompt_words"]


def _unjudged_moved(line, last):
    """Did the prompt speed of a short question move by more than SPREAD_FLAG percent since the number before it? Nobody judges it, so the text names it."""
    here = [p for p in line["every"] if regression_value(p, "prefill_tps")]
    return (not _compared(line, "prefill_tps") and len(here) > 1 and here[-1]["sitting"] in last
            and abs(diff_pct(here[-1]["prefill_tps"], here[-2]["prefill_tps"], True)) > SPREAD_FLAG)


def _mark(line, point, metric, vp):
    """What the chart says of a point: its vs_prev, with the verdict that the tables would give the two."""
    old = next((p for p in line["points"] if p["campaign"] == vp["prev_campaign"]), None)
    verdict, why = change_verdict(vp) if _compared(line, metric) else "small", []
    if old and verdict in CALLED:
        verdict, why = _between_days(line, old, point, metric, verdict)
    return dict(vp, verdict=verdict, why=why)


def _place(line):
    return tuple(line[k] for k in ("platform", "device", "arm", "repo", "task", "context", "file"))


OLDER_FILE = re.compile(r"_at-[0-9a-f]{7,40}(?=\.|$)")      # the older file of one name runs beside the newer one as name_at-<its commit>


def _files(line, lines, last):
    """The line with its model files in the place of its versions, None where one file is all there is: on the newest version, or where that
    one has met one file only, on a release that ran beside it. A file is often made anew when a release comes."""
    new = line["current"]
    beside = [p for p in line["every"] if p["sitting"] == new["sitting"] and not same_version(p["engine"], new["engine"])]
    beside = sorted(beside, key=lambda p: order_of(line, p["engine"]), reverse=True)
    return next(filter(None, (_files_of(line, lines, last, p) for p in (new, *beside))), None)


def _files_of(line, lines, last, new):
    """_files for the version of one point: every set of runs that it made here (lines) with a file of this name, or of the one name with the
    same bits that the run before had in its place. A file is as old as its first session here."""
    name, first = OLDER_FILE.sub("", line["file"]), {}
    found = sorted(((p["began"], p["sitting"], OLDER_FILE.sub("", other["file"]), p) for other in lines for p in other["every"] if p["sha256"] and " / " not in p["sha256"]
                    and same_version(p["engine"], new["engine"]) and (other is line or p["bits"]["class"] == new["bits"]["class"])), key=lambda x: x[:3])
    earlier = [x for x in found if x[1] not in last]
    before = {x[2] for x in earlier if x[1] == earlier[-1][1]}
    names = {name, *before} if len(before) == 1 and {x[2] for x in found if x[1] in last} == {name} and new["bits"]["class"] else {name}
    points = [(p, called if len(names) > 1 else p["sha256"][:8]) for _, _, called, p in found if called in names]
    # what is read from the later answers is made again: it has the name of the runtime's version
    tagged = [{**{k: v for k, v in p.items() if k != "later"}, "engine": f"file {called}", "ran": p["engine"], "of": p["sha256"], "sha256": "", "commit": "the files are compared"} for p, called in points]
    for p in tagged:
        first.setdefault(p["engine"], p["began"])
    current = next((copy for (p, _), copy in zip(points, tagged) if p is new), None)
    return dict(line, points=tagged, every=tagged, current=current, first_seen=first) if current and len(first) > 1 else None


def _file_step(line, metric, last):
    """The file of such a line (_files) against the one directly before it, or None: side by side it is judged as a version is. Without that it
    is said once, in the run that has another file than the run before, and nothing is called: the two ran on two days."""
    older, new, before = older_versions(line), line["current"], before_run(line, last, metric)
    fresh = new["sitting"] in last and bool(before) and new["engine"] not in {p["engine"] for p in before if p["sitting"] == before[-1]["sitting"]}
    step = _side_by_side(line, older[0], metric, last) if older else None
    if not step and fresh and metric in SPEEDS and regression_value(new, metric):
        old = next((p for p in reversed(before) if regression_value(p, metric)), new)
        step = old.get("of") != new["of"] and (_moved(line, None, metric, last)
                                                   or _step(old, new, metric, beside=False, times=1, verdict="small", news=True, limit=None))
        step = step and dict(step, why=[*step["why"], "the two files were not measured side by side"], few=_too_few(old, new, metric, FALL_RUNS, beside=False))
    return dict(step, file=True, fresh=fresh) if step else None


def _link(line, current):
    """Set vs_prev of a line's points (regression_watch). current: the point that is compared with another version only. A point
    meets its own version or the one directly before it, never an older one: where those two cannot be compared, _unlike says so."""
    def older(q, p):
        return order_of(line, q["engine"]) < order_of(line, p["engine"])

    def eligible(p, earlier):
        before = max((q["engine"] for q in earlier if older(q, p)), key=lambda e: order_of(line, e), default=None)
        alike = [q for q in earlier if q["engine"] in (p["engine"], before) and same_start(line["platform"], line["arm"], q["a"], p["a"])]
        return version_before(p, alike, older, other_version=p is current)

    for p in line["points"]:
        p["vs_prev"] = dict.fromkeys(METRICS)
    link_previous(line["points"], METRICS, BETTER, eligible)
    if current is not None and line["points"][-1] is not current:
        # an old version was measured again after the newest one: the newest one still meets every other point
        others = [p for p in line["points"] if p is not current]
        kept = {id(p): p["vs_prev"] for p in others}
        link_previous(others + [current], METRICS, BETTER, eligible)
        for p in others:
            p["vs_prev"] = kept[id(p)]


def older_versions(line):
    """The versions of a line before its newest one, the newest of them first."""
    newest = order_of(line, line["current"]["engine"])
    return sorted((e for e in line["first_seen"] if order_of(line, e) < newest), key=lambda e: order_of(line, e), reverse=True)


def _one_place(old, new):
    """Whether the memory of two sessions can be compared: the same content of the model file, the same machine and version of its system,
    the same task and way of reading. What a record does not say is not the same."""
    def alike(key):
        found = [{r.get(key) or "" for r in p["rows"]} for p in (old, new)]
        return found[0] == found[1] and len(found[0]) == 1 and (found[0] != {""} or key == "_unit" and not on_lab_phone(new["rows"][0]))
    return bool(old["sha256"] and old["sha256"] == new["sha256"] and alike("_unit") and alike("os_version")
                and not same_way.apart(old, new, "mem_peak_mb", but=same_way.NOTED))


def _own_spread(line):
    """How far the memory of one version has moved by itself in this row, in percent; None with fewer than MEMORY_SESSIONS sessions of one."""
    groups = collections.defaultdict(list)
    for p in line["points"]:
        if p["mem_peak_mb"] and p["sha256"]:
            unit, system = (str(sorted({r.get(key) or "" for r in p["rows"]})) for key in ("_unit", "os_version"))
            groups[p["engine"], str(p["sha256"]), unit, system].append(p["mem_peak_mb"])
    own = [(max(some) / min(some) - 1) * 100 for some in groups.values() if len(some) >= MEMORY_SESSIONS]
    return max(own) if own else None


def _memory_says(line, old, newer):
    """The memory of a newer version, in its sessions `newer`, against that of the older one in `old` and in its sessions like that: -> (word,
    the percent that one version moves by itself, or None). higher: past the larger of SPREAD_FLAG and that percent. back: within half
    of this line, so that a number at the line does not come and go. between: neither. "": nobody can say it. Where one version moves
    by more than SPREAD_FLAG, one session says nothing, and the middle values of MEMORY_SESSIONS on both sides are compared."""
    own = _own_spread(line)
    spread = MEMORY_SPREAD.get((line["device"], line["processor"])) if own is None else own
    olds, news = [old], [p for p in newer if _one_place(old, p)]
    if not news:
        return "", spread
    if (spread or 0) > SPREAD_FLAG:
        olds = [p for p in line["points"] if p["engine"] == old["engine"] and p["mem_peak_mb"] and _one_place(p, old)]
        if min(len(olds), len(news)) < MEMORY_SESSIONS:
            return "", spread
        was, now = (statistics.median(p["mem_peak_mb"] for p in some) for some in (olds, news))
    else:
        was, now = old["mem_peak_mb"], news[-1]["mem_peak_mb"]
    more, limit = (now / was - 1) * 100, max(SPREAD_FLAG, spread or 0)
    return "higher" if more > limit else "" if spread is None else "back" if more <= limit / 2 else "between", spread


def _ends_alone(line, old, new, later, metric):
    """Whether the sessions `later` of the newer version, without the older one beside them, end the loss that the session `new` showed: never
    for a speed. The memory of one file hardly moves from day to day, so there they can (_memory_says). Where the two sessions
    that showed it could not be compared strictly, it was never more than a number of another day, and ends as one: within SPREAD_FLAG."""
    if metric in SPEEDS or not later:
        return False
    if not _one_place(old, new):
        return (later[-1]["mem_peak_mb"] / old["mem_peak_mb"] - 1) * 100 <= SPREAD_FLAG
    # the middle value of several sessions may be back while the newest one reads as high as before: that day ends nothing
    return _memory_says(line, old, later)[0] == "back" and (later[-1]["mem_peak_mb"] / old["mem_peak_mb"] - 1) * 100 <= SPREAD_FLAG


def _since(line, step, metric, last):
    """The memory of the newest version after a session with both that showed more than before: there the later sessions of the newer version
    alone can end it (_ends_alone). A speed is never ended so. One session in which it is back proves as little as the one in which
    it fell, because only a session with both versions says which of the two was the exception: "past" says what was measured last."""
    if metric in SPEEDS or not step or step["pct"] > 0 or not (step["verdict"] in CALLED or step.get("undecided")):
        return step
    old, new = step["prev"], step["point"]
    beside = {b["sitting"] for _, b in measured_beside(line["every"], old["engine"], new["engine"], metric)}      # _side_by_side has heard these
    alone = [p for p in own_sessions(line, metric) if p["began"] > new["began"] and p["sitting"] not in beside and not why_unlike(line, new, p, metric)
             and same_start(line["platform"], line["arm"], old["a"], p["a"]) and changed.tells(_side(old, metric), _side(p, metric))]
    if not _ends_alone(line, old, new, alone, metric):
        return step
    told = _ends_alone(line, old, new, [p for p in alone if p["sitting"] not in last], metric)
    return {**step, **_step(old, alone[-1], metric), "verdict": "small", "waits": 0, "news": not told, "past": False,
            **({} if told else {"back": _was(old, new, metric, called=step["verdict"] in CALLED, times=step["times"])})}


def _other_way(line, old, new, metric):
    """Whether two numbers of a line were measured in two ways, or nobody wrote down that they were not (same_way)."""
    return not why_unlike(line, old, new, metric).startswith((OTHER_FILE, measured_files.UNKNOWN_FILE)) and bool(same_way.changes(old, new, metric))


def _whole(line, point):
    """The full session behind a point that may contain only later answers."""
    return next((p for p in line["every"] if (p["sitting"], p["engine"]) == (point["sitting"], point["engine"])), point)


def _cut(line, before, metric):
    """The day on which the newest version of a line was measured in another way for the first time after the session `before` of it, or None:
    a number of the new way cannot be held against one of the old way."""
    new = line["current"]
    before = _whole(line, before)
    if before["began"] >= new["began"] or not _other_way(line, before, new, metric):
        return None
    return next(p["captured"] for p in line["points"] if p["engine"] == new["engine"] and p["began"] > before["began"] and _other_way(line, before, p, metric))


def _before_cut(line, metric, judge):
    """The loss, called or not decided, that the newest version showed before it was measured in another way, as `judge` read it from the line as it
    stood then, or None.
    The numbers of the new way do not answer it: that takes both versions in the new way, or a newer version. cut: the day of the new way."""
    new = line["current"]
    old = [p for p in line["points"] if p["engine"] == new["engine"] and p["began"] < new["began"] and regression_value(p, metric) and _cut(line, p, metric)]
    step = judge(_as_of(line, old[-1])) if old else None
    if not step or step["pct"] > 0 or step["verdict"] not in ("slower", "open"):
        return None
    return dict({k: v for k, v in step.items() if k != "back"}, past=True, waits=0, news=False, cut=_cut(line, old[-1], metric))


def _alone(line, step, metric):
    """The sessions of the newest version without the older one in them, after the one that showed the loss `step`: measured in its way, each
    with the number of the same answer."""
    newest, fell = line["current"]["engine"], _whole(line, step["point"])
    both = {p["sitting"] for p in line["every"] if p["engine"] == step["prev_engine"]}      # also where it was measured in another way
    found = [p for p in line["points"] if p["engine"] == newest and p["began"] > fell["began"] and p["sitting"] not in both and not why_unlike(line, fell, p, metric)]
    return [p for p in (later_answers(p) if step["answer"] == "later" else p for p in found) if p and regression_value(p, metric)]


def _back_since(step, alone, metric):
    """The first of the sessions `alone` from which on, up to the newest one, the speed is back within SPREAD_FLAG of the older version's, or None.
    It ends nothing: only a session with both versions says which of the two was the exception. A memory can end so (_ends_alone)."""
    old, back = step["prev"], None
    for p in reversed(alone if metric in SPEEDS else []):
        if not changed.tells(_side(old, metric), _side(p, metric)) or _step(old, p, metric)["pct"] < -SPREAD_FLAG:
            break
        back = p
    return back


def _lost(step):
    """Does this step say that a version lost something, be it called or not decided yet?"""
    return not step["cut"] and step["pct"] < 0 and (step["verdict"] in CALLED or bool(step.get("undecided")))


def _last_back(step, alone, metric):
    """The newest of the sessions `alone` that read the old speed again, None where a later one lies nearer to the loss `step` than to the old speed:
    what they said last. A session in between, or one with too few runs, says nothing."""
    back = None
    for p in alone:
        pct = _step(step["prev"], p, metric)["pct"]
        if changed.tells(_side(step["prev"], metric), _side(p, metric)):
            back = p if pct >= -SPREAD_FLAG else None if 2 * pct <= step["pct"] else back
    return back


def _said_back(line, step, metric, last):
    """_last_back as the runs before the last one left it: what was heard last of this loss. None = the loss itself, or nothing."""
    mine = [p for p in line["points"] if p["engine"] == line["current"]["engine"] and p["sitting"] not in last]
    if not mine:
        return None
    then = dict(_as_of(line, mine[-1]), every=[p for p in line["every"] if p["sitting"] not in last])
    was = next((s for s in _against_older(then, metric, {mine[-1]["sitting"]}) if s["prev_engine"] == step["prev_engine"]), None)
    return _last_back(was, _alone(then, was, metric), metric) if was and _lost(was) else None


def _told_alone(line, step, metric, last):
    """A loss of a speed, and what the newer version reads without the older one. It settles nothing, and it is told: whoever heard of the loss hears that
    the old speed is back, and whoever heard that hears that it is gone again, each time once.
    alone: the last run did not measure both, and the newer one is back at the old speed: that number, held against the one of the older version. since: its
    first such day in a row; tell: the loss is what was heard last. down: that old speed (was) is what was heard last, and the last run shows the loss
    again, beside the older version or alone: the number that shows it."""
    if metric not in SPEEDS or not _lost(step):
        return step
    heard, alone = _said_back(line, step, metric, last), _alone(line, step, metric) if step["past"] else []
    if since := _back_since(step, alone, metric):
        was = dict(_was(step["prev"], step["point"], metric, called=step["verdict"] in CALLED, times=step["times"]), ratio=step["ratio"])
        return dict(step, alone=dict(_step(step["prev"], alone[-1], metric, beside=False, times=1, verdict="small", limit=None), since=since["captured"],
                                     paired=step["beside"], back=was, tell=not heard))
    now = alone[-1] if alone else step["point"]
    if not heard or now["sitting"] not in last or _last_back(step, alone, metric):
        return step
    was = {"day": heard["captured"], "value": regression_value(heard, metric)}
    return dict(step, down=dict(_step(step["prev"], now, metric, beside=not alone, times=1, verdict="small" if alone else step["verdict"], limit=None), was=was, tell=True))


def _steps(line, metric, last):
    return [_told_alone(line, step, metric, last) for step in _against_older(line, metric, last)]


def _against_older(line, metric, last):
    found = [_since(line, _side_by_side(line, engine, metric, last), metric, last) for engine in older_versions(line)]
    found = [step and dict(step, cut=_cut(line, step["point"], metric)) if step and step["past"] else step for step in found]
    out = [step for step in found if step]
    if not found or found[0]:
        return out
    before = _different_days(line, metric, last)
    if not before or before["verdict"] in ("unlike", "open"):
        was = _before_cut(line, metric, lambda then: _different_days(then, metric, set()))
        if was and not (before and before["verdict"] == was["verdict"]):        # both versions in the new way, undecided as well: that is the newer word
            before = was
    if before and before["prev_engine"] not in {step["prev_engine"] for step in out}:
        out.insert(0, before)
    return out


def _own_steps(line, release, metric, last):
    """A build of one's own against the newest release measured beside it."""
    if not release:
        return []
    both = dict(line, **{k: release[k] + line[k] for k in ("points", "every")})
    found = [_side_by_side(both, engine, metric, last) for engine in (release["current"]["engine"], *older_versions(release))]
    return [step for step in found if step][:1]


def before_run(line, last, metric="decode_tps"):
    """The sessions of a line before the last run whose numbers can be held against the one that stands for it."""
    new = line["current"]
    return [p for p in line["points"] if p["sitting"] not in last and p["began"] < new["began"] and not why_unlike(line, p, new, metric)]


def _moved(line, release, metric, last):
    """A build of one's own against the one of the same label in the run before, or None. Both are judged beside the release (_own_steps),
    and there a build that lost what it had won looks as if nothing had happened. So it is said, with what the release beside it read:
    no run of the two overlaps, and the release did not move with them. Without a release beside both they have to lie further apart
    than one version moves there by itself. It calls nothing, for the two ran on two days."""
    new, place = line["current"], changed.place_limit(*_where(line, metric))
    old = next((p for p in reversed(before_run(line, last, metric)) if regression_value(p, metric)), None)
    if not old or new["sitting"] not in last or not regression_value(new, metric):
        return None
    was, now = _side(old, metric), _side(new, metric)
    reads = [{p["engine"]: regression_value(p, metric) for p in (release["every"] if release else ()) if p["sitting"] == one["sitting"]} for one in (old, new)]
    # around a release two versions run beside the build, or another one than before: the newest of those that ran beside both
    same = max((e for e, value in reads[0].items() if value and reads[1].get(e)), key=lambda e: order_of(release, e), default=None)
    then, today = (read.get(same) for read in reads)
    ratio = (now["median"] / was["median"]) / (today / then) if same else None
    limit = changed.ONE_NIGHT if ratio else changed.own_limit(*_where(line, metric))
    if min(was["n"], now["n"]) < FALL_RUNS or not (now["high"] < was["low"] or now["low"] > was["high"]) or changed.swing(was, now) <= limit:
        return None
    if ratio and (max(ratio, 1 / ratio) - 1) * 100 <= limit:
        return None
    beside = (f"the release beside it, {version_name(same)}, read {number(metric, today)}" + (" both times" if number(metric, then) == number(metric, today) else
              f", and {number(metric, then)} then") if same else "no release was measured beside both" if line["own"] else "")
    first = FIRST_ANSWERS if answer_of(old) or answer_of(new) else _start(line, old, new, metric)
    return _step(old, new, metric, beside=False, times=1, verdict="open", news=True, limit=changed.least(limit, 1 if now["median"] > was["median"] else -1),
                 why=[*filter(None, [first, beside]), *(["one version can move as far there from one night to the next"] if changed.swing(was, now) < place else [])],
                 waits=int(not first))


def _runs(point, metric):
    return [run[metric] for run in point["runs"] if run[metric]]


def _step(old, new, metric, **more):
    value, before = regression_value(new, metric), regression_value(old, metric)
    return {"metric": metric, "same": False, "past": False, "cut": None, "prev": old, "point": new, "prev_engine": old["engine"], "value": value, "prev_value": before,
            "pct": diff_pct(value, before, BETTER[metric] == "higher"), "why": [], "spread": None, "ratio": None, "pairs": None,
            "runs": tuple(len(_runs(p, metric)) for p in (old, new)),
            "answer": _answer(old, new, metric), "other_file": other_file(old, new)[1], **more}


def _answer(old, new, metric):
    """What a speed of two points was timed on, where a reader has to know it: "first" after the start, or the "later" ones, else ""."""
    return "" if metric not in SPEEDS else new.get("answer") or ("first" if answer_of(old) and answer_of(new) else "")


def _side(point, metric):
    """One version in one set of runs, as changed.py reads it: the median, the lowest and highest run, their number. A number whose
    single runs are not known has none of them, which is too few to say anything."""
    values = _runs(point, metric)
    return {"median": point[metric], "low": min(values, default=point[metric]), "high": max(values, default=point[metric]), "n": len(values)}


FALL_RUNS = 2        # launches a side from which a fall of one version is told, or of a build of one's own from one run to the next


def _too_few(old, new, metric, need, **more):
    """The step of two numbers that say nothing, for one of them has fewer runs than the rule needs, else None."""
    runs = tuple(len(_runs(p, metric)) for p in (old, new))
    return None if min(runs) >= need else _step(old, new, metric, times=1, verdict="small", news=True, limit=None, need=need, why=[too_few(runs, need)], **more)


def _short_run(line, metric, last):
    """The step of a line whose last run was too short to give its number, so that an earlier one still does (standings.behind), else None."""
    old = line["current"]
    new = max((p for p in line["every"] if p["sitting"] in last and p["engine"] == old["engine"] and regression_value(p, metric)), key=lambda p: p["time"], default=None)
    return _too_few(old, new, metric, changed.MIN_RUNS, beside=False, same=True) if new and old["sitting"] not in last and regression_value(old, metric) else None


def _side_by_side(line, engine, metric, last):
    """The newest version against `engine` in every session that measured both, or None. What one session said, a later one answers
    (_answered), also where the later one was measured in another way."""
    both = [(old, new) for old, new in measured_beside(line["every"], engine, line["current"]["engine"], metric)
            if all(regression_value(p, metric) and compares(p, metric) for p in (old, new))]
    pairs = [_answers(old, new, metric) for old, new in both]
    if not pairs:
        return None
    first, earlier = _first_seen(line, pairs), [two for two in pairs if two[1]["sitting"] not in last]
    step = _answered(_read(line, pairs, metric, first), _read(line, earlier, metric, first) if earlier else None, metric, last)
    over = _taken_back(line, pairs, metric, first)
    if step["pct"] > 0 or step["verdict"] not in CALLED and not step.get("waits"):      # else the last thing that these two said is a loss, and it stands
        step["over"] = over
    elif over and step["pct"] < 0:
        step["recovered"] = over[-1]["recovered"]
    # past: the older version is not in the run any more that the line's number comes from, so no later run decides it. A newer session
    # with both of them and too few launches for a number is not the past
    step["undecided"], newest, current = bool(step.get("waits")), pairs[-1][1], line["current"]
    run = last if current["sitting"] in last else {current["sitting"]}
    here = next(((old, new) for old, new in reversed(pairs) if new["sitting"] in run and not _not_judged(line, old, new, metric)), None)
    step["few"] = _too_few(*here, metric, changed.MIN_RUNS, beside=True) if here else None      # both versions ran in this run, and it may say nothing
    if newest["sitting"] not in run and newest["began"] < current["began"]:
        step.update(past=True, waits=0)
    elif step["answer"] == "later" and step["verdict"] != "slower" and step["pct"] >= -SPREAD_FLAG and (low := _first_only(line, both, metric)):
        step["first_only"] = low
    return step


def _taken_back(line, pairs, metric, first):
    """The losses among these sessions that somebody was told of and that a later one did not show any more (_over)."""
    low, out = [], []
    for n in range(1, len(pairs) + 1):
        step = _read(line, pairs[:n], metric, first)
        if step["pct"] < 0 and (step["verdict"] in CALLED or step.get("waits")):
            low += [pairs[n - 1][1]] if step["point"]["sitting"] == pairs[n - 1][1]["sitting"] else []
        elif low and changed.moment(step["said"]) > max(changed.moment(p["began"]) for p in pairs[n - 2]):      # it is this session that says so
            low, out = [], [*out, _over(low, pairs[n - 1][1], step["pct"])]
    return out


def _first_only(line, both, metric):
    """The later answers speak for the versions here, and have not fallen. Where the first ones have, in two sessions or more, on two
    nights and each time by more than one night needs on that place: that fall, which calls nothing. Else None."""
    some = [(a, b) for a, b in both if answer_of(a) and answer_of(b) and not _not_judged(line, a, b, metric) and changed.tells(_side(a, metric), _side(b, metric))]
    place, low = changed.place_limit(*_where(line, metric)), []
    for old, new in reversed(some):
        sides = _side(old, metric), _side(new, metric)
        if changed.apart(*sides) >= 0 or changed.swing(*sides) <= place:
            break
        low.insert(0, (old, new))
    nights = len(set(changed.nights([min(a["began"], b["began"]) for a, b in low]))) if low else 0
    if nights < 2 or low[-1][1]["sitting"] != both[-1][1]["sitting"] or line["platform"] == "ios" and len({a["began"] < b["began"] for a, b in low}) < 2:
        return None
    falls = sorted(abs(changed.percent(_side(a, metric), _side(b, metric))) for a, b in low)
    return _step(*low[-1], metric, beside=True, times=nights, sessions=len(low), falls=(falls[0], falls[-1]), verdict="first only",
                 limit=changed.least(place, -1), tell=False)


def _read(line, pairs, metric, first):
    """What these sessions say together: what they say one by one (_one_by_one), or on a phone of the bench the directions of all their pairs of
    launches (_directions). A change that either of them calls is called; where both do, the one with the newer session shows it. What the
    directions have called stands until they take it back themselves, for their pairs prove more than one session does; only a call from before a
    new way of measuring ends with the first session that says another word. Where nothing is called, the newer word stands."""
    now, signs = _one_by_one(line, pairs, metric, first), _directions(line, pairs, metric, first)
    if not signs:
        return now
    later = now["word"] is not None and changed.moment(now["said"]) > changed.moment(signs["said"])
    if signs["verdict"] in CALLED:
        return now if later and (now["verdict"] in CALLED or signs["before"] and now["word"] != signs["word"]) else signs
    return now if later or now["verdict"] in CALLED else signs


def _directions(line, pairs, metric, first):
    """What the directions of all pairs of launches of these sessions say on a phone of the bench (changed.by_signs), or None."""
    if metric not in SPEEDS or line["platform"] != "android" or on_lab_phone(line):
        return None
    turned = [(old, new) for old, new in pairs if old["launches"] and new["launches"] and not _other_answer(old, new, metric)]
    found = changed.by_signs([_launches(*two, metric) for two in turned], *_where(line, metric)) if turned else None
    return dict(_pairs_step(line, turned, metric, first, found), before=found["before"]) if found else None


def _one_by_one(line, pairs, metric, first):
    """Every session says its own word. Launches in turns are read pair by pair, other runs by their medians, and a first answer after
    the start is not held against a later one. So the sessions of one way are added up by themselves, and the way of the newest session
    that says anything has the word: one that says nothing takes nothing back. A change that was called stands while the sessions of
    another way say the same and are too few to call it themselves."""
    ways = {}
    for old, new in pairs:
        ways.setdefault((_in_turns(line, old, new, metric), metric in SPEEDS and bool(answer_of(new))), []).append((old, new))
    steps = [(_pair_by_pair if turns else _run_by_run)(line, some, metric, first) for (turns, _), some in ways.items()]
    now = max([s for s in steps if s["word"] is not None] or steps, key=lambda s: changed.moment(s["said"]))
    if len(ways) > 1 and now["word"] and now["verdict"] not in CALLED:
        before = _one_by_one(line, pairs[:-1], metric, first)
        if before["verdict"] in CALLED and before["word"] == now["word"]:
            return before
    return now


def _run_by_run(line, pairs, metric, first):
    """_read for the sessions whose runs count one by one. changed.py forms the nights from the start of the first run of each pair, and
    the two newest sessions that say anything decide. The numbers are those of the newest one that says it: one that is passed over is
    not shown."""
    some = [(old, new) for old, new in pairs if not _not_judged(line, old, new, metric)]
    if not some:
        old, new = pairs[-1]
        return _step(old, new, metric, beside=True, first=first, times=1, verdict="open", word=None, said=min(old["began"], new["began"]), limit=None,
                     judged=False, why=[_not_judged(line, old, new, metric)])
    up, lab = 1 if BETTER[metric] == "higher" else -1, _lab_processor(line, metric)
    telling = [(a, b) for a, b in some if changed.tells(_side(a, metric), _side(b, metric))]
    starts, sides = [min(a["began"], b["began"]) for a, b in some], [(_side(a, metric), _side(b, metric)) for a, b in some]
    found = changed.verdict([(at, *two) for at, two in zip(starts, sides)], line["platform"], _where(line, metric),
                            first=metric in SPEEDS and bool(answer_of(some[-1][1])))       # _read hands over sessions of one kind of answer
    word, who = found["word"], found["alike"]
    said = starts[who[0]] if who else max(starts, key=changed.moment)
    who = [some[i] for i in who] if word else telling or some[-1:]
    old, new = who[0] if word else who[-1]
    sign, seen = found["sign"], len({b["sitting"] for _, b in who})
    out = _step(old, new, metric, beside=True, first=first, times=max(found["nights"], 1), word=word, said=said, one_night=found["one_night"],
                told=min(b["captured"] for _, b in who) if word else new["captured"],
                verdict="faster" if sign * up > 0 else "slower" if sign else "small")
    # what the number had to pass: a loss is the same move as the gain it is the other way round, and a smaller percent
    out["limit"] = (changed.night_least(found["each"], sign) if sign and not found["one_night"] else
                    None if found["open"] or found["first"] or lab and found["one_night"] else
                    changed.least(found["limit"], changed.percent(_side(old, metric), _side(new, metric)), 2 * changed.ONE_NIGHT if sign and found["few"] else changed.ONE_NIGHT))
    if sign and metric in SPEEDS and line["platform"] == "ios" and len({a["began"] < b["began"] for a, b in who}) < 2:
        # an iPhone starts each version once in a run, and can be slower in the second of two starts: the run with the other order decides
        before = version_name(min((old, new), key=lambda p: p["began"])["engine"])
        return dict(out, verdict="open", waits=seen, why=[f"{before} ran first; the other order is not measured yet"])
    if lab and found["one_night"]:      # everywhere else a change of this size is called
        return dict(out, verdict="open", waits=seen, why=[changed.ONE_NIGHT_WORDS])
    if not sign and abs(out["pct"]) > SPREAD_FLAG:       # not called, and not equal either
        why = too_few(out["runs"], changed.MIN_RUNS) if found["few"] else changed.undecided_words(found, [(at, *two) for at, two in zip(starts, sides)])
        why = ". ".join(filter(None, [why, _pairs_missing(line, some, metric)]))
        # the runs lie apart, and only the second night is missing. Where a second one said no more than the place does by itself, no
        # further night is waited for. quiet: the session says nothing, because the place moves as far by itself
        return dict(out, verdict="open", why=[why], waits=seen if found["under"] is not None and not found["restless"] else 0, quiet=not word)
    return out


def _lab_processor(line, metric):
    """Whether this is a speed of the processor of a phone in a device lab. Such a phone slows its processor down while it runs, not by the
    same amount every time: one session there decides nothing, whatever the size."""
    return metric in SPEEDS and line["processor"] == "CPU" and on_lab_phone(line["current"]["rows"][0])


def _answered(now, before, metric, last):
    """The step `now`, with what an earlier run said (before: the same without the last run) and this one answers: confirmed, where one
    night had called it, or back, where the newest session that says anything says something else. A session that says nothing answers
    nothing. A gain that is called has no such word for an earlier gain, and it has one for a loss."""
    fresh, back = now["point"]["sitting"] in last, {}
    # directions of pairs that only wait for a proof keep the word of a change that is not called any more: it ends all the same
    ended = before and before["verdict"] in CALLED and "one_way" in (now["pairs"] or {})
    if before and (before["verdict"] in CALLED or before.get("waits")) and (now["word"] != before["word"] or ended):
        was = _was(before["prev"], before["point"], metric, called=before["verdict"] in CALLED, times=before["times"])
        back = {"before": before, "back": dict(was, ratio=before["ratio"]) if before["ratio"] else was}
    if now["verdict"] in CALLED:
        same = before and before["verdict"] == now["verdict"]
        sure = {"confirmed": _was(before["prev"], before["point"], metric, called=True, times=1)} if same and before["one_night"] and not now["one_night"] else {}
        return dict(now, news=not same, **sure, **(back if back and before["pct"] < 0 < now["pct"] else {}))
    if before and now.get("waits") and now["word"] and before["word"] == -now["word"] and before["answer"] == now["answer"]:
        now = dict(now, why=[*now["why"], "an earlier session showed the opposite"])
    return dict(now, news=fresh, **back)


def _first_seen(line, pairs):
    """The first point of the newer version beside the older one; the chart has one point a night."""
    first = pairs[0][1]
    return next((p for p in line["points"] if (p["night"], p["engine"]) == (first["night"], first["engine"])), first)


def _in_turns(line, old, new, metric):
    """Whether two points of one session are launches in turns that are read pair by pair: on the processor of a device-lab phone, and on
    a phone of the bench where the place had a limit for pairs before that session (changed.pairs_limit)."""
    if metric not in SPEEDS or line["platform"] != "android" or not old["launches"] or not new["launches"]:
        return False
    return line["processor"] == "CPU" if on_lab_phone(line) else changed.pairs_limit(_launches(old, new, metric), *_where(line, metric)) is not None


def _pairs_missing(line, pairs, metric):
    """What the pairs of launches still need, where the runs decide on a phone of the bench although its versions ran in turns; else ""."""
    turned = [_launches(old, new, metric) for old, new in pairs if old["launches"] and new["launches"]]
    if metric not in SPEEDS or line["platform"] != "android" or on_lab_phone(line) or not turned:
        return ""
    return changed.turns_missing(turned, *_where(line, metric)).rstrip(".")


def _launches(old, new, metric):
    """The launches of both sides as changed.in_turns reads them."""
    return [dict(x, side=side, value=x[metric], engine=version_name(p["engine"])) for side, p in enumerate((old, new)) for x in p["launches"]]


def _in_pairs(line, turns, metric):
    """What changed.py says of launches in turns, with the `limit` of the session it shows."""
    sessions = [_launches(*two, metric) for two in turns]
    return dict(changed.in_turns(sessions), limit=lab_pairs.APART) if on_lab_phone(line) else changed.own_turns(sessions, *_where(line, metric))


def _pair_by_pair(line, turns, metric, first):
    """_read for two versions that ran in turns on the processor of a device-lab phone, or on a phone of the bench where the pairs of
    launches see more than the runs do. No start needs a word here, because each launch is held only against the one beside it that started
    at the same clocks."""
    some = [(old, new) for old, new in turns if not _other_answer(old, new, metric)]
    if not some:
        old, new = turns[-1]
        return _step(old, new, metric, beside=True, first=first, times=1, verdict="open", word=None, said=min(old["began"], new["began"]), limit=None,
                     judged=False, why=[OTHER_ANSWER])
    return _pairs_step(line, some, metric, first, _in_pairs(line, some, metric))


def _pairs_step(line, some, metric, first, found):
    """The step for what pairs of launches of these sessions say. found: changed.in_turns', or by_signs' with the directions of all pairs."""
    up, signs = 1 if BETTER[metric] == "higher" else -1, found.get("signs")
    old, new = some[found["shown"]]
    seen, sign, way = found["last"], found["sign"], found["way"]
    out = _step(old, new, metric, beside=True, first=first, times=max(found["nights"], 1), word=found["word"], said=found["said"], one_night=False, told=new["captured"],
                pairs={"counted": seen.counted, "formed": seen.formed, "left_out": {str(n): why for n, why in sorted(seen.left_out.items())},
                                                     **({"cache_built_between": sorted(seen.across)} if seen.across else {}), **({"one_way": signs["ahead"]} if signs else {})},
                verdict="faster" if sign * up > 0 else "slower" if sign else "small",
                limit=None if not sign else found["limit"] if signs else changed.least(found["limit"], sign))
    if seen.ratio:
        out.update(ratio=seen.ratio, pct=diff_pct(seen.ratio, 1, BETTER[metric] == "higher"))
    lab, said = on_lab_phone(line), changed.turns_words(found).rstrip(".")
    if signs and not sign:      # what waits for the phone and not for one more session is not told at once
        far = max(abs(out["pct"]), 100 * abs(signs["middle"] - 1)) > SPREAD_FLAG       # the session shown, or the middle one of all pairs
        return dict(out, far=far, verdict="open" if way or far else "small", why=[said[0].lower() + said[1:]] if way or far or signs["gone"] else [])
    if way:
        return dict(out, verdict="open", waits=found["sessions"], why=[f"{seen.counted} of {seen.counted} pairs the same way, {changed.ONE_NIGHT_WORDS}" if lab else said])
    if not sign and abs(out["pct"]) > SPREAD_FLAG:
        return dict(out, verdict="open", why=[found["why"] if lab else said])
    return out


OVERLAP = changed.OVERLAP_WORDS
OTHER_ANSWER = "the two versions were not timed on the same answer after the start"


def _over(low, back, pct):
    """A fall that was told and taken back: low = the version's sessions that showed it, back = the one that did not, pct = how far that
    one still was from where the number had been. recovered: its day, None where more than SPREAD_FLAG percent of a loss was left."""
    return {"low": {p["sitting"] for p in low}, "began": back["began"], "recovered": back["captured"] if pct >= -SPREAD_FLAG else None}


def _was(old, new, metric, called, times):
    """What an earlier run said, for the run that takes it back. called: as a change, not as a fall that is not decided yet; times: on
    how many nights, or runs of one version, it stood."""
    return {"day": new["captured"], "value": regression_value(new, metric), "prev_value": regression_value(old, metric), "called": called, "times": times,
            "answer": _answer(old, new, metric) or None}


def _where(line, metric):
    """The place whose own moves changed.py has counted."""
    return (line["device"], changed.processor(line["platform"], line["arm"]), changed.runtime(line["arm"]), line["task"],
            THIN_METRIC[metric])


def own_sessions(line, metric):
    """The sessions of a line's newest version whose numbers can be held against the one that stands for it, that one among them."""
    new = line["current"]
    return [p for p in line["points"] if p["engine"] == new["engine"] and regression_value(p, metric) and (p is new or not why_unlike(line, p, new, metric))]


def _same_version(line, metric, last, over=()):
    """The newest version against its own earlier sessions, or None. The last sessions in a row have fallen when each lies below more
    than half of the ones before them. For two in a row half is enough where the session right before them is one of these: a version that
    fell, was back and is down again. One such session is said, and nobody hears of it. Below: two launches a side or more and none of them overlapping, and further down than one version
    moves on that place by itself (changed.own_limit). The first such session decides
    nothing, and somebody hears of it; from the second one on changed.py judges, night by night. A fall that somebody heard of and
    that the last session does not show any more is taken back. over: the falls that a comparison with an older version told and took
    back (_over): what comes after a recovery is held against the level, so a fall that comes again is a new one."""
    new, points = line["current"], own_sessions(line, metric)
    if len(points) < 2 or points[-1] is not new:
        return None
    fall, earlier = _fallen_again(line, points, metric, last, over), [p for p in points if p["sitting"] not in last]
    was = _fallen_again(line, earlier, metric, last, over) if not fall and len(earlier) < len(points) else None
    if was and (was["verdict"] in CALLED or was["waits"]):
        return _step(was["prev"], new, metric, beside=False, same=True, times=1, verdict="small", news=True, limit=None,
                     back=_was(was["prev"], was["point"], metric, called=was["verdict"] in CALLED, times=was["times"]))
    return fall


def _fallen_again(line, points, metric, last, over):
    """_fallen, session after session: those of a fall that was told and taken back are no level for the ones after it. With the day
    of the last recovery under "recovered"."""
    fall, told, gone, day, known = None, [], set(), None, {}
    for n, p in enumerate(points, 1):
        kept = [q for q in points[:n] if q["sitting"] not in gone]
        before, fall = fall, _fallen(line, kept, metric, last, known) if len(kept) > 1 else None
        found = [_over(told, p, _step(before["prev"], p, metric)["pct"])] if told and not fall else []
        told = kept[-fall["times"]:] if fall and (told or fall["waits"] or fall["verdict"] in CALLED) else []
        for back in (*found, *(o for o in over if o["began"] <= p["began"] and not o["low"] <= gone)):
            gone, day = gone | back["low"], back["recovered"]
    return dict(fall, recovered=day) if fall and day else fall


def _fallen(line, points, metric, last, known):
    """The step of the last of these sessions where they have fallen, else None. known: which session lies below which, kept from call to
    call, for a version that is measured every day has hundreds of them."""
    limit = changed.own_limit(*_where(line, metric))

    def below(p, base):
        key = id(p), id(base)
        if key not in known:
            old, now = _side(base, metric), _side(p, metric)
            known[key] = min(old["n"], now["n"]) >= FALL_RUNS and now["high"] < old["low"] and changed.swing(old, now) >= limit
        return known[key]
    if not any(below(points[-1], base) for base in points[:-1]):
        return None

    def fell(count, half):
        found = ([below(p, base) for base in points[:-count]] for p in points[-count:])      # one after the other: the first that is not lower ends it
        return all(2 * sum(lower) > len(lower) or (half and lower[-1] and 2 * sum(lower) == len(lower)) for lower in found)
    count = next((n for n in range(len(points) - 1, 0, -1) if fell(n, half=n > 1)), 0)
    split = not count and len(points) > 1 and fell(1, half=True)
    if not count and not split:
        return None
    count = max(count, 1)
    new = points[-1]
    base = next(p for p in reversed(points[:-count]) if below(new, p))

    def called(some):
        return len(some) > 1 and changed.against_itself([(p["began"], _side(base, metric), _side(p, metric)) for p in some], _where(line, metric))["sign"] < 0
    low, first = points[-count:], bool(answer_of(base) or answer_of(new))
    why = FIRST_ANSWERS if first else next(filter(None, (_start(line, base, p, metric) for p in low)), "")
    if split and not why:
        why = f"{(len(points) - 1) // 2} of {len(points) - 1} earlier sessions read about as low"
    sure = called(low) and not why
    return _step(base, new, metric, beside=False, same=True, times=count, waits=int(count == 1 and not why), limit=changed.least(limit, -1),
                 verdict="slower" if sure else "open", news=not called([p for p in low if p["sitting"] not in last]) if sure else True,
                 why=[] if sure else [f"{count} session{'' if count == 1 else 's'} so far", *filter(None, [why])])


def _different_days(line, metric, last):
    """The newest version against the version directly before it, each from its own day, or None."""
    vp = line["current"]["vs_prev"].get(metric)
    if not vp or vp["pct"] is None or not vp["engine_changed"]:
        return (_unlike(line, metric, last) if vp else None) or _set_apart(line, metric, last)
    prev = next(p for p in line["points"] if p["campaign"] == vp["prev_campaign"])
    engine, limit = line["current"]["engine"], max(SPREAD_FLAG, vp["spread"] or 0)

    def judge(new):
        """The verdict on one sitting of the newest version, as if it were the last."""
        pct = diff_pct(regression_value(new, metric), regression_value(prev, metric), BETTER[metric] == "higher")
        found = _between_days(line, prev, new, metric, "small" if abs(pct) <= limit else "open" if vp["spread"] is None else "slower" if pct < 0 else "faster")
        if found[0] in CALLED and (note := same_way.step_note(prev, new, metric)) and note["kind"] in same_way.WAITS:
            return "open", [same_way.said_of(note)], True
        if metric not in SPEEDS and found[0] in CALLED and _one_place(prev, new):
            word, spread = _memory_says(line, prev, [p for p in line["points"] if p["engine"] == engine and p["mem_peak_mb"] and p["began"] <= new["began"]])
            if word in ("between", "back") and found[0] == "slower":
                return "small", []
            if not word and spread:
                return "open", [f"the memory of one version has moved by {spread:.0f} % by itself here, so it takes {MEMORY_SESSIONS} sessions of each"], False
        past = [p for p in line["points"] if p["time"] <= new["time"]]
        unlike = lambda q, p, m: bool(why_unlike(line, q, p, m))      # noqa: E731
        if found[0] in CALLED and not confirmed(past, prev, new, metric, pct, limit, unlike):
            words = unconfirmed([len(numbers_by_night(past, side, metric, unlike)) for side in (prev, new)])
            return "open", [f"{words}: {' and '.join(dict.fromkeys((prev['captured'], new['captured'])))}"], True
        return found
    # more: True = past every limit, and only a session with both versions, or a second night of each, can say whose it is; False = more
    # sessions of each decide it, and one with both does not
    verdict, why, *more = judge(line["current"])
    earlier = [p for p in line["points"] if p["engine"] == engine and p["sitting"] not in last and regression_value(p, metric)
               and not why_unlike(line, prev, p, metric)]
    held = any(verdict == "open" or judge(p)[0] != "open" for p in earlier)     # an earlier run could decide it
    # low, over: past 5 % or not, for today's spread holds the swings of later days too; lower: the sessions that read lower, since the last
    # one that ended it
    low, over, lower = [], [], []
    for p in earlier:
        pct = diff_pct(regression_value(p, metric), regression_value(prev, metric), BETTER[metric] == "higher")
        if pct >= -SPREAD_FLAG:
            over, low = [*over, _over(low, p, pct)] if low else over, []
        elif _between_days(line, prev, p, metric, "slower")[0] == "slower":
            low.append(p)
        if judge(p)[0] == "slower":
            lower.append(p)
        elif lower and _ends_alone(line, prev, lower[-1], [q for q in earlier if lower[-1]["began"] < q["began"] <= p["began"]], metric):
            lower = []
    again = {"recovered": over[-1]["recovered"]} if over and not low and verdict == "slower" else {}
    current, back = line["current"], {}

    def since(p):
        """The first of the low sessions in a row that p ends: a change between two days is called after two nights of each version."""
        return _first_lower(line, {"point": p, "prev_value": regression_value(prev, metric)}, metric)
    if lower and verdict != "slower":
        later = [q for q in earlier if q["began"] > lower[-1]["began"] and q is not current] + [current]
        if not _ends_alone(line, prev, lower[-1], later, metric):      # as in _since: it stands as it was measured
            return dict(_step(prev, lower[-1], metric, beside=False, times=1, verdict="slower", news=False, limit=limit), spread=vp["spread"],
                        told=since(lower[-1]), over=over, past=True)
        verdict, why, back = "small", [], {"back": _was(prev, lower[-1], metric, called=True, times=len(lower))}
    elif verdict == "small" and earlier and judge(earlier[-1])[0] == "faster":
        back = {"back": _was(prev, earlier[-1], metric, called=True, times=sum(1 for p in earlier if judge(p)[0] in CALLED))}
    return dict(_step(prev, current, metric, beside=False, times=1, verdict=verdict, news=not held or bool(again), limit=limit), spread=vp["spread"], why=why,
                told=since((lower or [current])[-1]), over=over, **back, **again, few=_too_few(prev, current, metric, changed.MIN_RUNS, beside=False),
                undecided=any(more), pair=False not in more)


FIRST_ANSWERS = "these are first answers after the start, and between two days a first answer decides nothing"


def answer_of(point):
    """The judge's word for the answer that a point's speeds come from where that is a first one after the start, else ''."""
    where = point["platform"], point["task"], point["a"]
    return headline_state(*where) if first_full_pass(*where) else ""


def _answers(old, new, metric):
    """The two points of one session as a speed of them is compared: where the table has the first answer of each launch and both
    versions gave later ones too, those. The memory is that of the whole run."""
    if metric in SPEEDS and answer_of(old) and answer_of(new):
        later = [later_answers(p) for p in (old, new)]
        if all(p and regression_value(p, metric) for p in later):
            return tuple(later)
    return old, new


def _start(line, old, new, metric, beside=False):
    """What the starts of two points, or what ran beside them, say against calling a change of a speed, or ''. beside: they are of one session."""
    if metric not in SPEEDS:
        return ""
    return shorter(slowed_start(line["platform"], line["arm"], old["a"], new["a"], one_job=beside)) or loads_apart(old, new)


def _other_answer(old, new, metric):
    """Whether a speed of these two points was not timed on the same answer after the start."""
    states = {answer_of(p) for p in (old, new)} if metric in SPEEDS else {""}
    return len(states) > 1 or " / " in "".join(states)


def _not_judged(line, old, new, metric):
    """Why nobody can say whether a version changed a speed between two points of one session, or ''."""
    return OTHER_ANSWER if _other_answer(old, new, metric) else _start(line, old, new, metric, beside=True)


def not_counted(line, last):
    """[(metric, the point of the newest version, why)] of the speeds that the last run read from two versions side by side and that say
    nothing about a change: the starts of the two were not alike, or a side has too few runs."""
    out = []
    for engine in () if line["own"] else older_versions(line):
        for metric in SPEEDS:
            for old, new in measured_beside(line["every"], engine, line["current"]["engine"], metric):
                one, other = _answers(old, new, metric)
                if new["sitting"] in last and regression_value(one, metric) and regression_value(other, metric) and _compared(line, metric):
                    few = "" if changed.tells(_side(one, metric), _side(other, metric)) else changed.FEW_WORDS
                    out += [(metric, new, why)] if (why := _not_judged(line, one, other, metric) or few) else []
    return out


def _between_days(line, old, new, metric, verdict):
    """-> (verdict, [why it is open]) for two versions of different days, from what regression_rule.py says of the two numbers. A
    speed or memory counts as changed only where the runs that count lie apart, enough of them on both sides, and where the new
    number is past the limit against every day of the older version: one bad day of it is no change. Where that holds against no
    more than half of its days, the number is where the older version had been before: "small"."""
    if verdict not in (*CALLED, "open"):
        return verdict, []
    if metric in SPEEDS and (answer_of(old) or answer_of(new)):
        return "open", [FIRST_ANSWERS]
    if why := _start(line, old, new, metric):
        return "open", [why]
    days = [regression_value(p, metric) for p in line["points"] if p["engine"] == old["engine"] and regression_value(p, metric) and compares(p, metric)
            and (p is old or not why_unlike(line, p, new, metric))]
    up, value = regression_value(new, metric) > regression_value(old, metric), regression_value(new, metric)
    past = sum(1 for one in days if abs(value / one - 1) * 100 > SPREAD_FLAG and (value > one) == up)
    if 2 * past <= len(days):
        return "small", []
    sides = _side(old, metric), _side(new, metric)
    large = changed.thin(*sides, changed.thin_limit(line["platform"], line["processor"], THIN_METRIC[metric], line["device"]))      # with few runs, only a much larger one
    if not large and not changed.tells(*sides):
        return "open", [too_few([len(_runs(p, metric)) for p in (old, new)], changed.MIN_RUNS)]
    if not large and not changed.apart(*sides):
        return "open", [OVERLAP]
    if past < len(days):
        return "open", [f"the older version alone gave {number(metric, min(days))} to {number(metric, max(days))} on its {len(days)} days"]
    return verdict, ["too few repeats of one version to know how much this row varies"] if verdict == "open" else []


SET_APART = {NEW_ENGINE_MEMORY: "with {} a new engine was opened for each run, and the later ones often use less memory than the first",
             CACHE_BUILT: "with {} each launch prepared the model's weights anew, and that can stay in its memory"}


def _set_apart(line, metric, last):
    """The step of a memory that is held against no other (regression_watch.compares), of the newest version or of the one before it: it
    has no change, and it is named with the reason all the same. None where one of the two has no memory, or none that is set apart."""
    new = line["current"]
    older = [p for p in line["points"] if order_of(line, p["engine"]) < order_of(line, new["engine"]) and regression_value(p, metric)]
    if not older or not regression_value(new, metric):
        return None
    prev = max(older, key=lambda p: (order_of(line, p["engine"]), p["time"]))
    before = [p for p in older if order_of(line, p["engine"]) == order_of(line, prev["engine"])]
    if compares(new, metric) and any(compares(p, metric) for p in before):
        return None
    if new["cache_words"] or prev["cache_words"]:       # why_unlike says it, of every number
        return _step(prev, new, metric, beside=False, times=1, verdict="unlike", limit=None, news=new["sitting"] in last and is_fresh(line, last),
                     why=[why_unlike(line, prev, new, metric)])
    mark, version = (new["mem_apart"], new["engine"]) if not compares(new, metric) else (prev["mem_apart"], prev["engine"])
    both = new["mem_apart"] == prev["mem_apart"]
    why = "" if both else why_unlike(line, prev, new, metric)
    why = why or SET_APART.get(mark, mark).format("both versions" if both else version_name(version))
    return _step(prev, new, metric, beside=False, times=1, verdict="unlike", limit=None, news=new["sitting"] in last and is_fresh(line, last),
                 why=[f"the {METRIC[metric][0].lower()}{', ' if why.startswith(NEW_WAY) else ': '}{why}"])


def _unlike(line, metric, last):
    """The newest version and the one directly before it where their numbers say nothing about the versions: a step with the
    verdict "unlike" and the reason. None without an older number, or where an earlier run could compare the two."""
    new = line["current"]
    older = [p for p in line["points"] if order_of(line, p["engine"]) < order_of(line, new["engine"]) and regression_value(p, metric)]
    if not older:
        return None
    newest = max(order_of(line, p["engine"]) for p in older)
    before = [p for p in older if order_of(line, p["engine"]) == newest]
    mine = [p for p in line["points"] if p["engine"] == new["engine"] and regression_value(p, metric)]
    if any(not why_unlike(line, a, b, metric) for a in before for b in mine):
        return None
    prev = max(before, key=lambda p: p["time"])
    why = why_unlike(line, prev, new, metric)
    # another file or way of measuring, or what only the older version replied, stays: said once. The clock may be another one next time, and
    # a new version that replies like this is named in every run that shows it
    once = why.startswith((OTHER_FILE, measured_files.UNKNOWN_FILE, NEW_WAY, f"with {version_name(prev['engine'])} "))
    return _step(prev, new, metric, beside=False, times=1, verdict="unlike", limit=None, why=[why], pair=not why.startswith((OTHER_FILE, measured_files.UNKNOWN_FILE)) and not same_way.reply_changes(prev, new),
                 news=new["sitting"] in last and (is_fresh(line, last) or not once))


NEW_WAY = "measured in a new way: "


def _run_reason(old, new, found):
    """What the runs tell us when the stamp gives no details about a change of app or pass."""
    if found == ["the task is run in another way"] and all("-protocol-r" in (p.get("harness") or "") for p in (old, new)):
        return "the test app was changed, and it measures in another way now"
    if found == ["another pass of a launch counts"]:
        return ("this time only first runs after a start gave a number" if new["regime"] == "cold" else "earlier only first runs after a start gave a number")
    return ""


def _unlike_runs(line, metric, last):
    """The newest version against its own earlier runs, none of which was measured as the last one was (own_sessions holds sessions of `last` only):
    a step from the last of them, with the verdict "unlike" and what changed since. None without an earlier number, or without one now."""
    new = line["current"]
    before = [p for p in line["points"] if p["engine"] == new["engine"] and p["sitting"] not in last and regression_value(p, metric)]
    if not before or not regression_value(new, metric):
        return None
    old = before[-1]
    why = why_unlike(line, old, new, metric)
    return _step(old, new, metric, beside=False, same=True, times=1, verdict="unlike", limit=None, why=[why], news=True)


def why_unlike(line, old, new, metric="decode_tps"):
    """What keeps the numbers of two runs or versions apart, whatever their size, or ''."""
    if said := [f"with {version_name(p['engine'])} {p['cache_words']}" for p in (new, old) if p.get("cache_words")]:
        return f"with both versions {new['cache_words']}" if len(said) > 1 else said[0]
    if (file := other_file(old, new))[0]:
        return file[0]
    if found := same_way.changes(old, new, metric):
        if old["engine"] == new["engine"] and (why := _run_reason(old, new, found)):
            return why
        return ("" if same_way.only_unknown(found) else NEW_WAY) + ". ".join(found)
    if found := same_way.reply_changes(old, new):
        names = (("in the last run,", f"in the run of {day(old['captured'], short=True)},") if old["engine"] == new["engine"] else
                 (f"with {version_name(p['engine'])}" for p in (new, old)))
        replies = (told_words(p["rows"]) or stamp for p, stamp in ((new, found[1]), (old, found[0])))
        return " and ".join(f"{name} {words}" for name, words in zip(names, replies) if words)
    if same_start(line["platform"], line["arm"], old["a"], new["a"]):
        return ""
    then, now = (p["a"]["cpu_start_drops"] for p in (old, new))
    if not (then and now):
        return "the phone's CPU clock was not recorded"
    if now[1] == then[1]:
        return "the phone's CPU clock moved from run to run in both sessions"
    return f"the phone's CPU clock stood {'lower' if now[1] > then[1] else 'higher'}"


def other_file(old, new):
    """What two model files say of a comparison of two points -> (why they are not compared, what stands at the number where they are all the same)."""
    return measured_files.compared(old, new)[1:]


def unknown_files(data):
    """(how many model files of the page nobody can name, how many comparisons of two versions are not made for that reason)."""
    files = {(r["model_id"], file_name(r)) for line in data["lines"] for p in line["every"] for r in p["rows"] if not (r["_sha256"] or r.get("_commit") or r.get("_known_by"))}
    return len(files), sum(step["why"] == [measured_files.UNKNOWN_FILE] for line in data["lines"] for steps in line["steps"].values() for step in steps if step["verdict"] == "unlike")


def took_over(line, metric):
    """(the first number of llama.cpp's build for Snapdragon, the last one of the general build before it) where the one took the place of the
    other: two programs of one release, and we chose which one runs. None elsewhere, and where both went on."""
    general, mine = line["general"], [p for p in line["points"] if regression_value(p, metric)]
    theirs = [p for p in general["points"] if regression_value(p, metric)] if general else []
    return (mine[0], theirs[-1]) if mine and theirs and max(p["time"] for p in general["every"]) < mine[0]["time"] else None


def new_way(line, metric, last):
    """What the bench changed in how it measures the newest version of a line since its last number of the same version, told in the
    run that measured it so for the first time: {since, found, ...}, or None. Nothing is said of the numbers themselves."""
    new = line["current"]
    mine = [p for p in line["points"] if p["engine"] == new["engine"] and regression_value(p, metric)]
    if new not in mine or line["own"]:
        return None
    alike = [p for p in mine if p is new or not same_way.changes(p, new, metric)]
    before = [p for p in mine if p["time"] < alike[0]["time"]]
    if (took := took_over(line, metric)) and took[0] is alike[0]:
        before = [took[1]]
    if not before or any(p["sitting"] not in last for p in alike):
        return None
    found = same_way.changes(before[-1], new, metric)
    if before[-1]["engine"] == new["engine"] and _run_reason(before[-1], new, found):
        return None
    # across an update of the device's system alone both numbers are told (digest.ways_line)
    step = _step(before[-1], new, metric, beside=False, times=1, verdict="open", limit=None) if same_way.only_updated(found) else None
    return None if same_way.only_unknown(found) else {"metric": metric, "since": alike[0]["captured"], "found": found, "line": line, "step": step}


def since_update(line, metric, last):
    """The last number of the newest version from before an update of the device's system, against the one that stands for it now: a step with
    "since", the day of the first session after the update, or None. The sessions since then are compared with each other alone, so "nothing
    changed" is said of them alone; whether the update or the version moved the number nobody can say."""
    new = line["current"]
    mine = [p for p in line["points"] if p["engine"] == new["engine"] and regression_value(p, metric)]
    before = [p for p in mine if p["began"] < new["began"] and same_way.only_updated(same_way.changes(p, new, metric))]
    if line["own"] or new["sitting"] not in last or new not in mine or not before:
        return None
    since = next(p for p in mine if p["began"] > before[-1]["began"])
    return None if since["sitting"] in last else dict(_step(before[-1], new, metric, beside=False, times=1, verdict="open", limit=None), since=since["captured"])


def is_fresh(line, last):
    """The newest version of a line was measured for the first time in the last run."""
    engine = line["current"]["engine"]
    return next(p["sitting"] for p in line["points"] if p["engine"] == engine) in last


def _told_now(step, own):
    """Does somebody hear at once of what only a second night can decide? This is about when a person is called and never about what
    the tables say: a verdict is the same for every runtime and both directions. A fall of the subject is told from SPREAD_FLAG on,
    because a week is long for it; everything else from changed.JUMP on, because it comes four times as often without any change, and
    only when it is more than the place does by itself ("quiet": the session says nothing)."""
    if own and step["pct"] < 0:
        return bool(step.get("waits"))
    return bool(step.get("waits")) and abs(step["pct"]) > changed.JUMP and not step.get("quiet")


# ---------------------------------------------------------------- what is still open

def open_falls(data):
    """The losses of the subject that nothing has settled yet, of every row and not only of those that ran last. Side by side: one that somebody
    was told of, and the first session with both versions told it, so it takes a second one. Between two days: every number more than SPREAD_FLAG
    percent worse than the older version's, also where nobody is told of it and where the way of measuring changed in between (_wants_a_pair);
    a gain asks for nothing. A loss is settled when a later session with both versions says anything, the same or another word; a higher memory also by
    sessions of the newer one alone (_ends_alone). -> a list of
      row, line, metric    where
      older, newer         the engines as the records write them: the last version before the loss, and the newest one, which can be a later
                           one than the version that fell. These two have to run in one session
      point                the newest session of newer: its list, line and file
      told                 the day of the first session that showed the loss
      step                 the comparison that shows it: "prev" and "point", the two sessions, "pct", and "why", what keeps it from being called
      pairs                in how many sessions both were measured so far
      alone                {"value", "day", "back"} of the newest session of newer without older after it, measured in the way of the loss, or
                           None. back: the day from which it has been at the old speed again without a break, None where it is not
      cut                  the day from which newer was measured in another way, or None: until both have run in the new way, or side by side
                           again, nothing answers the loss"""
    out, seen = [], set()
    for row in (row for rows in data["tables"].values() for row in all_files(rows)):
        for line in map(own_number, row["cells"].values()):
            if line.get("unavailable") or id(line) in seen or line["own"] or data["subject"] and line["family"] != data["subject"]:
                continue
            seen.add(id(line))
            for metric in JUDGED:
                if _compared(line, metric) and (fall := _open_fall(line, metric)):
                    out.append({"row": row, "line": line, "metric": metric, **fall})
    return out


def nights_of(line, engine, metric):
    """On how many nights this version has a number in the line."""
    return len(set(changed.nights([p["began"] for p in line["points"] if p["engine"] == engine and regression_value(p, metric)])))


def _as_of(line, last):
    """The line as it stood when the session `last` was the newest one of its newest version, with the comparison of that time."""
    points = [dict(p) for p in line["points"] if order_of(line, p["engine"]) < order_of(line, last["engine"])
              or p["engine"] == last["engine"] and p["began"] <= last["began"]]
    current = next(p for p in reversed(points) if p["engine"] == last["engine"])
    then = dict(line, points=points, current=current)
    _link(then, current)
    apply_verdicts([then], JUDGED)
    return then


def speed_before_fall(change):
    """The earlier version whose speed this gain returns to, if the intervening version had fallen from it."""
    line, metric = change["line"], change["metric"]
    older = at_version(line, order_of(line, change["prev_engine"]))
    then = _as_of(older, older["current"])
    for fall in _steps(then, metric, set()):
        if (fall["verdict"] == "slower"
                and not why_unlike(line, fall["prev"], change["point"], metric)
                and abs(diff_pct(change["value"], fall["prev_value"], True)) <= SPREAD_FLAG):
            return fall["prev_engine"]
    return None


def _lower_between_days(line, engine, metric):
    """_different_days for `engine`, as its last session says that shows a loss; None where it shows none, or where changed.NIGHTS_EACH nights
    after that one say that there is none. One such night settles as little as one low night calls. A file that was replaced since then settles
    nothing, and neither does a number that is not lower and was measured in another way."""
    level = set()
    for p in reversed([p for p in line["points"] if p["engine"] == engine and regression_value(p, metric)]):
        step = _different_days(line if p is line["current"] else _as_of(line, p), metric, set())
        if step and _wants_a_pair(step):
            return step
        level |= {p["night"]} if step and step["verdict"] in ("small", *CALLED) else set()
        if len(level) == changed.NIGHTS_EACH:
            return None
    return None


def _wants_a_pair(step):
    """Whether two numbers from two days leave a loss that a session with both versions can settle: more than SPREAD_FLAG, whatever keeps it from
    being called, another way of measuring too. Not where the model file or the reply is another one: that session would read the two again."""
    return step["pct"] < -SPREAD_FLAG and (step["verdict"] == "slower" or step["verdict"] in ("open", "unlike") and step["pair"])


def _first_lower(line, step, metric):
    """The day of the first of the sessions in a row, up to the one of `step`, in which the newer version read as much lower, measured as there."""
    day, new = step["point"]["captured"], step["point"]
    for p in reversed([p for p in line["points"] if p["engine"] == new["engine"] and p["began"] < new["began"] and regression_value(p, metric)]):
        if why_unlike(line, p, new, metric):
            continue
        if diff_pct(regression_value(p, metric), step["prev_value"], BETTER[metric] == "higher") >= -SPREAD_FLAG:
            break
        day = p["captured"]
    return day


def _open_fall(line, metric):
    """open_falls for one number: the loss of the newest version that has one, against the nearest older version."""
    versions = [line["current"]["engine"], *older_versions(line)]
    for n, engine in enumerate(versions[:-1]):
        ends = {one: [p for p in line["points"] if p["engine"] == one][-1] for one in versions[:n + 1]}
        then = line if not n else _as_of(line, ends[engine])
        if not regression_value(then["current"], metric):
            continue
        beside = [step for older in versions[n + 1:] if (step := _since(then, _side_by_side(then, older, metric, set()), metric, set()))]
        heard = {step["prev_engine"] for step in beside if step["word"] is not None}
        between = _lower_between_days(line, engine, metric)
        found = [step for step in beside if step["pct"] < 0 and (step["undecided"] or step["verdict"] == "slower" and step["one_night"])]
        found += [dict(step, told=_first_lower(line, step, metric)) for step in [between] if step and _wants_a_pair(step) and step["prev_engine"] not in heard]
        for step in sorted(found, key=lambda s: versions.index(s["prev_engine"])):
            older, old = step["prev_engine"], step["prev"]
            later = [p for p in line["points"] if p["began"] > step["point"]["began"] and regression_value(p, metric)
                     and p["engine"] in versions[:n + 1] and not why_unlike(line, step["point"], p, metric)]
            if any((said := _side_by_side(_as_of(line, ends[one]), older, metric, set())) and said["word"] is not None for one in versions[:n]):
                continue
            # the memory of two files, or of a file that nobody named, is not one number
            named = _one_place(old, step["point"]) if step["beside"] else old["sha256"] and old["sha256"] == step["point"]["sha256"]
            if metric not in SPEEDS and not named or _ends_alone(line, old, step["point"], later, metric):
                continue
            pairs = {b["sitting"] for _, b in measured_beside(line["every"], older, versions[0], metric)}
            alone = _alone(line, step, metric)
            back = _back_since(step, alone, metric)
            return {"older": older, "newer": versions[0], "point": line["current"], "told": step["told"], "pairs": len(pairs), "step": step,
                    "alone": {"value": regression_value(alone[-1], metric), "day": alone[-1]["captured"], "back": back and back["captured"]} if alone else None, "cut": _cut(line, step["point"], metric)}
    return None


# ---------------------------------------------------------------- what the last run changed

def changes(tables, last, subject=None):
    """-> {'new', 'still', 'back', 'open', 'unlike', 'ways', 'gaps': lists, 'versions': {(runtime, new): {before}}, 'compared', 'again', 'checked': n}.

    new    the last run shows that a version's number is lower or higher than an older one's, or than its own of earlier runs ("same")
    still  a number that got worse, of whichever runtime, as an earlier run showed already, and no newer version is out. past: this
           run did not measure the two versions side by side, so it cannot say that it is still so, nor that it is over
           tell: a fall that an earlier run called after one night, and the last run is the second night that shows it
    back   what an earlier run told and the last one does not show any more. tell: it was a fall, and whoever heard of it hears its end
    alone  the newer version reached the old speed alone, leaving the loss open
    down   it fell again after that, alone or with the older version
    open   past 5 %, but nothing may be said: why says what is missing, in every run until it is decided. tell: a number moved in one
           session, every run or every pair the same way, and only the second night is missing: whoever reads the text hears of it in the
           run that saw it first (_told_now)
    moved  a build of one's own that lies further from the one of the same label in the run before than one version moves by itself, where
           the release beside it says nothing of it. tell: it fell
    first_only  the later answers of a pair of versions have not fallen, and the first ones after the start have, night after night. It is no
           change, and nobody is told
    files  the model file is another one than before, and new, still, back and open do not have it: both numbers. Files that ran side by side
           are judged as versions are, and stand there. tell: another day, and it fell as far as `moved` asks
    few    two numbers that say nothing: too few runs to tell that one changed, or that it did not. A pair more than 5 % apart is in open
    unlike the newest version cannot be compared with the one before it at all, whatever the numbers: why says what differs. same: no earlier run of
           the version itself was measured as the last one was (_unlike_runs), and the last run holds the number against nothing else either
    ways   the last run measured a number of the same version in a new way for the first time: since when, and what changed (new_way)
    updates  numbers whose version ran before an update of the device's system, too, and is compared with its runs since then only (since_update)
    gaps   the distance between two runtimes, where a new change moved it
    worse  (of an item) the number got worse; with a subject: worse for it, so also another runtime that got faster
    A build of one's own is in new, still, back and open; it is no version, and no comparison of two.
    compared, again: how many numbers met one of an older version, and one of an earlier run of the same version, with runs enough. checked: both, for
    the subject alone (without one, for every runtime): at 0 nobody can say that nothing changed.
    """
    out = {"new": [], "still": [], "back": [], "alone": [], "down": [], "open": [], "moved": [], "first_only": [], "files": [], "few": [], "unlike": [], "ways": [], "updates": [], "gaps": [], "unjudged": 0, "unsure": 0, "compared": 0, "again": 0, "checked": 0,
           "versions": new_versions(tables, last)}
    seen = set()
    for rows in tables.values():
        for row in all_files(rows):
            # a line of which the last run measured an older version only: what that version did is told, too
            # and what an older version did that ran beside the newer one is told of its own past alone
            for runtime, line, too in [*((runtime, line["older"] or own_number(line), False) for runtime, line in row["cells"].items()),
                                       *((runtime, older, True) for runtime, line in row["cells"].items() for older in line["too"])]:
                current, own = line["current"], subject is None or line["family"] == subject
                if line.get("unavailable") or id(line) in seen:
                    continue
                seen.add(id(line))
                if current["sitting"] not in last:
                    out["few"] += [] if too else [{**step, "row": row, "runtime": runtime, "line": line, "worse": step["pct"] < 0, "tell": False}
                                   for step in (_short_run(line, metric, last) for metric in (JUDGED if own else SPEEDS)) if step]
                    continue
                out["unjudged"] += own and not too and _unjudged_moved(line, last)
                for metric in JUDGED if own else SPEEDS:   # another runtime's memory is no news for the subject
                    fall = line["again"].get(metric) if own else None      # a fall of another runtime's speed is none for the worse
                    way = None if too or (fall and not fall["past"]) else new_way(line, metric, last)
                    update = since_update(line, metric, last) if own and not too and not way and _compared(line, metric) else None
                    if way:
                        out["ways"].append({**way, "row": row, "runtime": runtime})
                    elif update:
                        out["updates"].append({**update, "row": row, "runtime": runtime, "line": line})
                    held = own and not line["own"] and metric in line["again"] and regression_value(current, metric)     # None: its runs do not count
                    before = [p for p in own_sessions(line, metric) if p is not current] if held else []
                    short = None if fall or not before else _too_few(max(before, key=lambda p: len(_runs(p, metric))), current, metric, FALL_RUNS, beside=False, same=True)
                    # Two sessions of this run alone cannot tell us whether a number changed since the previous run.
                    earlier = any(p["sitting"] not in last for p in before)
                    again = bool(before) and not short and (earlier or not (way or update))
                    if short:
                        out["few"].append({**short, "row": row, "runtime": runtime, "line": line, "worse": short["pct"] < 0, "tell": False})
                    out["again"], out["checked"] = out["again"] + again, out["checked"] + again
                    falls = bool(fall) and "back" not in fall and fall["news"] and (fall["verdict"] in CALLED or bool(fall["waits"]))
                    file = line["files"].get(metric)
                    alone = held and not earlier and not fall and not file
                    for step in [*line["steps"][metric], *filter(None, [fall, file if file and file["beside"] else None])]:
                        waits = step["news"] and _told_now(step, own)
                        # an earlier run told somebody of it. What is told now in its place has the word, but the end of a loss is told besides
                        ends = "back" in step and (step["back"]["called"] or (_told_now(step["before"], own) if "before" in step else own))
                        lost = ends and diff_pct(*size_of(step["back"])[::-1], BETTER[metric] == "higher") < 0
                        ends = ends and (lost or not waits)
                        gone, risen = ends and (not step["back"]["called"] or lost), waits or step["verdict"] in CALLED
                        sure = "confirmed" in step and step["pct"] < 0 and own
                        item = {**{k: v for k, v in step.items() if k != "back" or ends}, "row": row, "runtime": runtime, "line": line, "worse": (step["pct"] < 0) == own,
                                "tell": waits or sure or gone and not risen}
                        for kind in ("alone", "down"):
                            if own and step.get(kind):
                                out[kind].append({**step[kind], "row": row, "runtime": runtime, "line": line, "worse": kind == "down"})
                        if own and step.get("first_only"):
                            out["first_only"].append({**step["first_only"], "row": row, "runtime": runtime, "line": line, "worse": True})
                        if step["verdict"] == "unlike":
                            if not way and not update:
                                out["unlike"].append(item)
                            alone = False
                            continue
                        met = not line["own"] and step is not fall and step is not file and step.get("judged", True) and not step["past"] and not step.get("few")
                        if (few := step.get("few")) and not (step is file and file["fresh"]) and (step["past"] or step["verdict"] == "small"):
                            far = few["beside"] and abs(few["pct"]) > SPREAD_FLAG and step["verdict"] not in CALLED      # an earlier run found them level
                            out["open" if far else "few"].append({**few, "verdict": "open" if far else "small", "row": row, "runtime": runtime, "line": line,
                                                                  "worse": (few["pct"] < 0) == own, "tell": False})
                        out["compared"], out["checked"] = out["compared"] + met, out["checked"] + (met and own)
                        alone = alone and not met and not few
                        if falls and step is not fall and not step["beside"] and step["verdict"] in CALLED and step["pct"] < 0:
                            continue        # it fell in this run: not "still" lower than on another day, and not told twice
                        if ends:
                            out["back"].append(dict(item, tell=gone))
                            item = {k: v for k, v in item.items() if k != "back"}
                        if ends and not risen:
                            continue
                        if step["verdict"] in CALLED and step["news"]:
                            out["new"].append(item)
                        elif step["verdict"] in CALLED and step["pct"] < 0:
                            out["still"].append(item)
                        elif step["verdict"] == "open" and (abs(step["pct"]) > SPREAD_FLAG or step.get("far")):
                            out["open"].append(item)
                        elif step["verdict"] == "open" and "one_way" in (step["pairs"] or {}):
                            out["unsure"] += own
                    if file and file["fresh"] and not (file["beside"] and (file["verdict"] in CALLED or abs(file["pct"]) > SPREAD_FLAG)):
                        few = file.get("few") or {}
                        out["files"].append({**file, "why": [*few.get("why", ()), *file["why"]], "need": few.get("need"), "row": row, "runtime": runtime, "line": line,
                                             "worse": (file["pct"] < 0) == own,
                                             "tell": own and not file["beside"] and bool(file.get("waits")) and file["pct"] < 0})
                    if alone and not way and not update and (step := _unlike_runs(line, metric, last)):
                        out["unlike"].append({**step, "row": row, "runtime": runtime, "line": line, "worse": step["pct"] < 0, "tell": False})
                        out["again"], out["checked"] = out["again"] - again, out["checked"] - again      # it met a session of the same run only
                    step = line["moved"].get(metric) if own else None
                    if step and not any(s["news"] and (s["verdict"] in CALLED or s.get("waits")) and (s["pct"] < 0) == (step["pct"] < 0)
                                        for s in (*line["steps"][metric], *([fall] if fall and fall.get("recovered") else []))):
                        out["moved"].append({**step, "row": row, "runtime": runtime, "line": line, "worse": step["pct"] < 0,
                                             "tell": bool(step["waits"]) and step["pct"] < 0})
            if any(line["current"]["sitting"] in last for line in row["cells"].values()):
                out["gaps"] += _gaps(row, subject)
    for key in ("new", "still", "back", "alone", "down", "open", "moved", "first_only", "files", "few"):
        out[key].sort(key=lambda c: (not c["worse"], c["runtime"] != subject, JUDGED.index(c["metric"]), -abs(c["pct"])))
    out["gaps"].sort(key=lambda g: (not g["grew"], g["metric"], -abs(g["now_pct"] - g["before_pct"])))
    return out


def _one_name(one, other):
    """May a list of versions give two names as one? The laptop has a program of its own for each kind of processor, and each keeps its name."""
    return one == other or same_version(one, other) and "-win-" not in one + other


def new_versions(tables, last):
    """{(runtime, its new version): {the newest one before it}}: new = a device measured it for the first time in the last run, and
    had an older one before, whichever models the two ran: the one before it on the same processor, where there was one, for a runtime can
    have another file there. Devices may have had different ones before, and may write one version in
    two ways. A development build, which has no version number, is not the version before a release."""
    seen = collections.defaultdict(list)       # (device, runtime) -> [(line, point)]
    for rows in tables.values():
        for row in rows:
            for line in [*map(own_number, row["cells"].values()), *row["older"]]:
                if not line["own"]:
                    seen[line["device"], line["runtime"]] += [(line, p) for p in line["every"]]
    out = collections.defaultdict(set)
    for (_, runtime), points in seen.items():
        earlier = {p["engine"] for _, p in points if p["sitting"] not in last}
        for line, p in points:
            if p is not line["current"] or p["sitting"] not in last or any(same_version(p["engine"], e) for e in earlier):
                continue
            first = {q["engine"]: other["first_seen"].get(q["engine"], q["captured"]) for other, q in points}
            older = [e for e in first if (version_key(e) or (), first[e]) < (version_key(p["engine"]) or (), first[p["engine"]])
                     and bool(version_key(e)) == bool(version_key(p["engine"])) and not same_version(e, p["engine"])]
            older = [e for e in older if any(q["engine"] == e and other["arm"] == line["arm"] for other, q in points)] or older
            if older:
                name = next((new for rt, new in out if rt == runtime and _one_name(new, p["engine"])), version_name(p["engine"]))
                before = version_name(max(older, key=lambda e: (version_key(e) or (), first[e])))
                if not any(_one_name(before, other) for other in out[runtime, name]):
                    out[runtime, name].add(before)
    return out


def _gaps(row, subject):
    """Where a new change moved the distance between two runtimes, seen from the first one: [{one, other, was, is, ...}].
    With a subject: the subject against each runtime that moved, and against the fastest one when it moved itself. Without
    one: each runtime that moved against the fastest other one, where another of the two is ahead now. Before = the
    numbers around the older version's day; both distances need an order (standings.order)."""
    out = []
    for metric in SPEEDS:
        have = {rt: line for rt, line in row["cells"].items() if regression_value(line["current"], metric) and not line["own"]}
        moved = {rt: step for rt, line in have.items() for step in line["steps"][metric][:1] if step["verdict"] in CALLED and step["news"]}

        def others(one):
            found = [rt for rt in have if have[rt]["family"] != have[one]["family"]]
            return sorted(found, key=lambda rt: have[rt]["current"][metric], reverse=True)
        if subject is None:
            pairs = [(one, other) for one in moved for other in others(one)[:1]]
        else:
            pairs = [(subject, other) for i, other in enumerate(others(subject)) if other in moved or (subject in moved and i == 0)] \
                if subject in have else []
        done = set()
        for one, other in pairs:
            if frozenset((one, other)) in done:
                continue
            done.add(frozenset((one, other)))
            then = moved[one if one in moved else other]["prev"]
            old = [moved[rt]["prev"] if rt in moved else _nearest(have[rt], then, metric) for rt in (one, other)]
            now = [have[rt]["current"] for rt in (one, other)]
            was, stands = order(*old, metric)[0], order(*now, metric)[0]
            if not was or not stands or (subject is None and was == stands):
                continue
            before_pct, now_pct = (diff_pct(a[metric], b[metric], True) for a, b in (old, now))
            out.append({"row": row, "one": one, "other": other, "metric": metric, "was": was, "is": stands, "before_pct": before_pct,
                        "now_pct": now_pct, "before": old, "now": now, "grew": now_pct < before_pct,
                        "steps": {rt: moved[rt] for rt in (one, other) if rt in moved}})
    return out


def _nearest(line, other, metric):
    """The point of a line measured closest to another runtime's point: in its sitting, else on the nearest day."""
    points = [p for p in line["points"] if regression_value(p, metric)]
    return min(points, key=lambda p: (p["sitting"] != other["sitting"], abs(_days(p["captured"], other["captured"]))))


def _days(a, b):
    return (datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days


# ---------------------------------------------------------------- what has no number

QUIET_REASONS = ("no-session-anchor-on-ddp",)   # a row that only checks the device, not a result
# rows that a device cannot run: the page has them with the reason, and the short text does not repeat them every week
NEVER = ("llama.cpp's GPU build runs on Adreno GPUs only, this phone has none", "llama.cpp opencl needs an adreno gpu",
         "MLX's Python package is not set up on this Mac, see docs/weekly-on-your-mac.md")
LEFT_TO_THE_WEEK = ("the first night saw no change in it", "no new build beside it")      # by a first look: cloud_week/first_look.py


def less(folder, last):
    """What the last run says it did not do although it was asked to, in whole sentences: "less" of its SESSION.json files, each once."""
    said = [folder.sessions.get(sitting, {}).get("less") for sitting in sorted(last)]
    return list(dict.fromkeys(str(words) for some in said if isinstance(some, list) for words in some if words))


def _device_of(folder, sitting):
    """The device of a sitting as its records name it. A night that measured nothing has none: then as the records of the other nights of
    this device do, or its rows would stand there as those of a second device. Where those name two (two Macs that write into one folder
    are both "this-mac"), nobody knows whose night it was."""
    session = folder.sessions.get(sitting, {})
    named = session.get("device_identifier") or next((r["device"] for r in folder.rows if r["campaign"] == sitting), "")
    if named:
        return named
    nights = {name for name, other in folder.sessions.items()
              if name not in folder.rejected and other.get("device") and other["device"] == session.get("device")}
    found = {r["device"] for r in folder.rows if r["campaign"] in nights}
    return found.pop() if len(found) == 1 else session.get("device") or ""


def missing(folder, lines, last):
    """Rows that gave no number in the last run: [{device, runtime, processor, model, label, file, task, version, why, never}]. A row that failed or
    was skipped is none of them where the run has a number of the same version for it. Where only another version has one, the
    entry names its version: a new release that stops beside the old one must not pass as if all went well. Where no version has
    one, a release is named only if it alone was asked for that row, and a build of one's own always. A row that left no record and no
    reason is one too: nobody would see that it is gone. So is a version whose every run ended early or failed the text check. never: the
    device cannot run it at all, or its list leaves the row out and says why (exclude=), the same every week; where such a row names no file
    and no processor, the default processor of that test applies (listed). A row that failed stands before such a note. cut: the
    limit that left it out, of money or of a Mac's week, else "". skipped: it was not started, for its model file is not there for example. second: it belongs to a model's second
    job, with each runtime's own file. label: "4-bit", or "(name of the file)", where the model has a number from another file in this run,
    or another file of the same job gave none, either."""
    seen, asked, counted, files, fell = {}, {}, collections.defaultdict(list), collections.defaultdict(dict), collections.defaultdict(dict)
    gone = {sitting: _vanished(folder, sitting) for sitting in sorted(last)}
    for line in lines:
        for p in line["every"]:
            if p["sitting"] in last and p["decode_tps"]:
                counted[line["device"], line["arm"], p["model_id"], line["task"]].append(p)
                files[line["device"], line["family"], line["processor"], model_name(p["model_id"], p["file"])][p["file"]] = p["bits"]["class"]

    def place(sitting, arm, model_id, task, line):
        """-> (platform, device, the arms) of a row; line: the file beside the records that names it, "" where the run's own list does."""
        session = folder.sessions.get(sitting, {})
        platform = platform_of(session)
        if not platform:
            platform = next((r["platform"] for r in folder.rows if r["campaign"] == sitting), "")
        return platform, _device_of(folder, sitting), _arms(folder, sitting, platform, arm, model_id, task, line == "FAILURES.txt", gone[sitting]) if line else [arm]

    def add(sitting, arm, model_id, file, task, why, beside=None, line="", listed=False, second=False, never=False, *, inferred=False):
        platform, ident, arms = place(sitting, arm, model_id, task, line)
        never = never or listed or why in NEVER or why in LEFT_TO_THE_WEEK
        failed = line == "FAILURES.txt"
        for one in arms:
            numbers = [p for p in counted.get((ident, one, model_id, task), ())
                       if not file or os.path.basename(p["file"]) == os.path.basename(file)]
            without = _without_number(folder, sitting, one or arm, model_id, task, beside, failed, numbers)
            family, processor, variant = runtime_of(platform, one or arm)
            model = model_name(model_id, file)
            label = file_label(model_id, file, {**fell.get((ident, family, processor, model, second), {}), **files.get((ident, family, processor, model), {})}) if one else ""
            for version, release in without:
                named = numbers or own_build(version)
                key = (ident, f"{family} ({variant})" if variant else family, processor if one else "", model, task,
                       named and version or "", label, "" if one else why, second)    # each reason is a row of its own where the row is not known
                if key not in seen or seen[key]["never"] and not (inferred or never):      # a failure stands before a note
                    seen[key] = dict(zip(("device", "runtime", "processor", "model", "task", "version", "label"), key), family=family, why=why,
                                     sitting=sitting, never=never, listed=listed, second=second, cut=limit_of(why), file=os.path.basename(file),
                                     skipped=line == "SKIPPED.txt")
                if not named:
                    asked.setdefault(key, set()).add(version if release else "")

    lost = []
    for sitting in sorted(last):
        session = folder.sessions.get(sitting, {})
        retried = set()
        if session.get("interrupted"):
            # A row of a cut model takes its reason from the night that finished it, where that one counts.
            retried = {row for name, other in folder.sessions.items() if name not in folder.rejected and other.get("run") == session["run"]
                       and other.get("device") == session["device"] and (other.get("started") or "") > session["started"]
                       for job in other.get("jobs", ()) if job["state"] in ("complete", "skipped", "failed")
                       for row in job["rows"]}
        for entry in session.get("rows_without_number") or []:
            text = str(entry.get("row") or "") if isinstance(entry, dict) else ""
            if text in retried:
                continue
            if not text.startswith(tuple(f"{platform} " for platform in PLATFORMS)):
                text = f"{platform_of(folder.sessions[sitting])} {text}"
            if row := row_of(text):
                arm, model_id, task = row
                lost.append((sitting, arm, model_id, file_of(text), task, reason_text(str(entry.get("reason") or "no reason given")), beside_of(text) or PINNED, "",
                             " exclude=" in text and " backend=" not in text and " file=" not in text, bool(re.search(r" turns=\S+-own(\s|$)", text)),
                             " exclude=" in text))      # the list itself leaves it out: the same every week
    for f in folder.failed:
        if f["sitting"] in last:
            lost.append((f["sitting"], f["arm"], f["model_id"], f["file"], f["task"], f["why"], f["beside"], "FAILURES.txt"))
    for s in folder.skipped:
        if s["sitting"] in last and s["reason"] not in QUIET_REASONS and not _left_the_list(folder, s["sitting"], s["model_id"]):
            lost.append((s["sitting"], s["arm"], s["model_id"], s["file"], s["task"], reason_text(s["reason"] or "no reason given"), s["beside"], "SKIPPED.txt"))
    explained = len(lost)      # the rows inferred below cannot replace a reason the session gave
    quiet = {(s["sitting"], s["arm"], s["model_id"], s["task"]) for s in folder.skipped if s["reason"] in QUIET_REASONS}
    for sitting in sorted(last):
        for arm, model_id, file, task, beside, why in gone[sitting]:
            if (sitting, arm, model_id, task) not in quiet:
                lost.append((sitting, arm, model_id, file, task, why, beside))
    for sitting, arm, model_id, file, task, _, _, *more in lost:      # two files that both fell are two rows; a second job has words of its own
        platform, ident, arms = place(sitting, arm, model_id, task, *more[:1] or [""])
        name, bits = listed_file(model_id, file)
        for family, processor, _ in [runtime_of(platform, one) for one in arms if one and name]:
            fell[ident, family, processor, model_name(model_id, file), bool(more[2:] and more[2])][name] = bits
    for index, row in enumerate(lost):
        add(*row, inferred=index >= explained)
    for key, versions in asked.items():
        if len(versions) == 1:
            seen[key]["version"] = versions.pop()
    # a version whose runs left records and no number, because they ended early or their answers failed the text check. The other reasons
    # (only a first run was made, the phone lowered its clock) are no fault of the version: the page has them in the row's cell
    known = {(m["device"], m["runtime"], m["processor"], m["model"], m["task"]): m for m in seen.values()}
    ran = [((line["device"], line["runtime"], line["processor"], model_name(p["model_id"], p["file"]), line["task"]), p, line)
           for line in lines for p in line["every"] if p["sitting"] in last]
    good = [(row, p["engine"]) for row, p, _ in ran if p["decode_tps"] or p["prefill_tps"]]     # with any file of the model
    for row, p, line in ran:
        if (not p["status"].startswith(("text-fail", "run-ended")) or any(row == other and same_version(engine, p["engine"]) for other, engine in good)
                or (row in known and (not known[row]["version"] or same_version(known[row]["version"], p["engine"])))):
            continue
        known[row] = dict(zip(("device", "runtime", "processor", "model", "task"), row), version=p["engine"], family=line["family"], label="", file=p["file"],
                          why=why_empty(p, "decode_tps"), sitting=p["sitting"], never=False, listed=False, second=False, cut="", skipped=False)
        seen[(*row, p["engine"], "records")] = known[row]
    return list(seen.values())


CRASHED = re.compile(r"engine-exit-(-?\d+|None)|(engine-)?timeout|(run|warm-up) raised|two-pass-launch-failed")      # of run_flags.TABLE: how a run ended
SIGNAL = 128     # an exit code from here on is the runtime's own end; a smaller one, or none, in FAILURES.txt can be the bench's (records._stopped)


def failed_runs(folder, lines, last, subject=None):
    """A version with a number in the last run of which some runs ended with an error: [{device, runtime, processor, model, task, version,
    family, runs, failed, codes, sitting, tell}], the most telling first. The number hides them, for it is that of the other runs; a version
    without any is in missing(). A run that left no record counts where FAILURES.txt has the signal that ended it. tell: a signal ended one, and
    no earlier run of this version on this row had such an end: whoever reads the text hears of it once."""
    out, here = [], collections.defaultdict(set)      # here: (sitting, arm, model id, task) -> {(file, version, context size)}
    for r in folder.rows:
        here[r["campaign"], r["runtime"], r["model_id"], r["task"]].add(_what_ran(r))
    for line in lines:
        versions = []       # [points of one version], which may be written in two ways
        for p in line["every"]:
            same = next((found for found in versions if same_version(found[0]["engine"], p["engine"])), None)
            versions.append([p]) if same is None else same.append(p)
        for points in versions:
            now, before = ([p for p in points if (p["sitting"] in last) is here] for here in (True, False))
            counts = [_failed(folder, line, p, here) for p in now]
            failed = sum(n for n, _, _ in counts)
            if not failed or not any(p["decode_tps"] or p["prefill_tps"] for p in now):
                continue
            codes = sorted({code for _, _, found in counts for code in found})
            told = any(_failed(folder, line, p, here)[0] for p in before)
            out.append({**{k: line[k] for k in ("device", "runtime", "processor", "task", "family")}, "version": now[-1]["engine"],
                        "model": model_name(now[-1]["model_id"], now[-1]["file"]), "runs": sum(n for _, n, _ in counts), "failed": failed, "codes": codes,
                        "sitting": next(p["sitting"] for p, (n, _, _) in reversed(list(zip(now, counts))) if n),
                        "tell": not told and line["family"] == (subject or line["family"]) and any(code >= SIGNAL or code < 0 for code in codes)})
    return sorted(out, key=lambda m: (not m["tell"], m["family"] != subject, -m["failed"] / m["runs"], m["runtime"], m["model"]))


def _what_ran(row):
    return os.path.basename(file_name(row)), row["engine_version"], row["context_tokens"]


def _failed(folder, line, point, here):
    """(how many runs of a point ended with an error, of how many, their exit codes). A line of FAILURES.txt counts where the file, the version,
    the context size and the processor that it names, or does not name, leave this point alone; the line of a release that ran beside the
    pinned one names it, so a line without a version is about the pinned one."""
    beside = _beside(folder, point["sitting"], line["arm"])

    def means(f):
        if any(not matches_prompt(f, r) for r in point["rows"]):
            return False
        if f.get("sampler") and any(sampler_of(r) != f["sampler"] for r in point["rows"]):
            return False
        fit = {(file, engine, context) for file, engine, context in here[point["sitting"], line["arm"], point["model_id"], line["task"]]
               if (not f["file"] or os.path.basename(f["file"]) == file) and f["context"] in ("", context)
               and (same_version(f["beside"], engine) if f["beside"] else not any(same_version(other, engine) for other in beside))}
        arms = [f["arm"]] if f["arm"] == line["arm"] else _arms(folder, f["sitting"], line["platform"], f["arm"], f["model_id"], f["task"], True, ())
        return arms == [line["arm"]] and fit == set(map(_what_ran, point["rows"]))
    ends = [found for r in point["rows"] for flag in run_flags.row_flags(r) if (found := CRASHED.fullmatch(flag))]
    broken = [r for r in point["rows"] if any(CRASHED.fullmatch(flag) for flag in run_flags.row_flags(r))]
    noted = [f for f in folder.failed if (f["sitting"], f["model_id"], f["task"]) == (point["sitting"], point["model_id"], line["task"])
             and f["code"] and int(f["code"]) >= SIGNAL and means(f)]
    count = max(len(broken), sum(f["times"] for f in noted))        # the same runs, where both name them
    codes = {int(found[1]) for found in ends if found[1] not in (None, "None")} or {int(f["code"]) for f in noted}
    return count, len(point["rows"]) + count - len(broken), codes


def absent(folder, last):
    """What the run before measured and the last run has no sitting of: [(device, its list, that run, its day, whether nothing else
    of the device is here)]. Only between numbered runs: a run for a new release has a name and measures a part, and sittings
    without a number come and go. The run before is the newest one that shares a device and list, for a first try has its own list,
    and a sitting that does not count is no part of it."""
    runs, lists = collections.defaultdict(dict), lists_of(folder)       # number -> {(device, list): SESSION.json}
    here = {str(folder.sessions.get(name, {}).get("run") or "") for name in last}
    number = here.pop() if len(here) == 1 else ""
    for name, session in folder.sessions.items():
        run = str(session.get("run") or "")
        if run.isdigit() and session.get("device") and session.get("started") and lists[name][0] and (run == number or name not in folder.rejected):
            runs[run][session["device"], lists[name][0]] = session
    began = {run: min(str(s["started"]) for s in found.values()) for run, found in runs.items()}
    now = runs.get(number, {})
    before = [run for run, found in runs.items() if now and began[run] < began[number] and found.keys() & now.keys()]
    old = max(before, key=began.get, default="")
    # a copy is known by its rows alone: one with other rows may be the list of the run before with a row more, so no copy is missing then
    copied = {listed for found in (now, runs.get(old, {})) for _, listed in found if os.path.basename(str(listed)) == list_copy.COPY}
    other_rows = {device for device, listed in now if listed in copied and (device, listed) not in runs.get(old, {})}
    return [(session.get("device_identifier") or device, session.get("cells") or listed, old, str(session["started"])[:10], device not in {one for one, _ in now})
            for (device, listed), session in sorted(runs.get(old, {}).items())
            if (device, listed) not in now and not (listed in copied and device in other_rows)]


PINNED = ""   # beside of a line that is known to run the version the bench is pinned to; None = the line does not say which


def _arms(folder, sitting, platform, arm, model_id, task, failed, gone):
    """The rows that a line of FAILURES.txt (failed) or SKIPPED.txt can mean, for it may name the runtime without its processor
    (android/bench/run_campaign.py). The sitting's list tells them, a skipped one by its exclude=; without a list what is gone since
    the run before (_vanished). A row with records is meant only where every row of the sitting has some: the row that failed may be
    the one that has none, and a skipped one never has any. [None] = nothing tells the processor."""
    if arm not in dict(RUNTIMES) or platform in ("mac", "ios") and arm not in ("executorch", "onnxruntime-genai"):
        return [arm]        # a bare name on a Mac or an iPhone is a row of its own (render_dashboard.arm_of)

    def rows(arms):
        return {one for one in arms if one == arm or one.startswith(f"{arm}-")}
    session, here = folder.sessions.get(sitting, {}), (model_id, task)
    listed = [c for c in folder.commands.get(sitting, ()) if (c["platform"], c["model_id"], c["task"]) == (platform, *here)]
    skipped = rows(c["arm"] for c in listed if c["opts"].get("exclude") or c["opts"].get("manual"))
    ran = rows(r["runtime"] for r in folder.rows if (r["campaign"], r["model_id"], r["task"]) == (sitting, *here))
    known, lost = rows(c["arm"] for c in listed), rows(row[0] for row in gone if (row[1], row[3]) == here)
    if skipped and not failed:
        return sorted(skipped)
    if failed and arm in known | ran:
        return [arm]
    if known or lost:
        return sorted(known | ran if known else lost)
    every = session.get("cells_expected") and session.get("cells_with_records") == session["cells_expected"]
    return sorted(ran) if failed and every and ran else [None]


def _beside(folder, sitting, arm):
    """The versions that a sitting ran beside the pinned one, as its list and its SESSION.json say."""
    found = {c["opts"]["beside"] for c in folder.planned.get(sitting, ()) if c["arm"] == arm and c["opts"].get("beside")}
    said = folder.sessions.get(sitting, {}).get("beside")
    return found | {str(version) for runtime, version in (said if isinstance(said, dict) else {}).items() if arm.startswith(runtime)}


def _without_number(folder, sitting, arm, model_id, task, beside, stopped, numbers):
    """[(version, whether the line or the list names it as a release beside the pinned one)] of a row that the sitting had to run and
    `numbers` has none of; None stands for a version whose name is written nowhere. stopped: the row was started and gave an error."""
    session, rows = folder.sessions.get(sitting, {}), [c for c in folder.planned.get(sitting, ()) if c["arm"] == arm]
    extra = _beside(folder, sitting, arm)
    ran = {r["engine_version"] for r in folder.rows if r["campaign"] == sitting and r["runtime"] == arm}
    rest = [version for version in ran if not any(same_version(version, other) for other in extra)]
    pinned = rest[0] if len(rest) == 1 else None
    if beside is not None:
        asked = [(beside or pinned, bool(beside))]
    else:       # the list knows which versions this row had, unless the records show one more; else each that ran of this runtime
        named = {c["opts"].get("beside", PINNED) for c in rows if (c["model_id"], c["task"]) == (model_id, task)}
        asked = ([(version or pinned, bool(version)) for version in sorted(named)] if named and len(rest) < 2
                 else [(version, False) for version in sorted(ran) or [None]])

    def began(name):
        return str(folder.sessions.get(name, {}).get("started") or "")

    def repairs(p, version):
        if version:
            return same_version(version, p["engine"]) or version in p["build"].split(" / ")
        # a week of sittings without a run number may hold two versions: an earlier number says nothing about a later error
        earlier = stopped and not session.get("run") and began(p["sitting"]) < began(sitting)
        return not earlier and not any(same_version(p["engine"], other) for other in extra)
    return [(version, release) for version, release in asked if not any(repairs(p, version) for p in numbers)]


def _left_the_list(folder, sitting, model_id):
    """Is a model of a sitting in no row of its list any more? A row that the sitting skipped then has no place that waits for a number.
    A sitting with a copy of its own list is judged by that one, and one without any list by nothing."""
    rows = folder.commands.get(sitting)
    return bool(rows) and sitting not in folder.copied and all(c["model_id"] != model_id for c in rows)


def _vanished(folder, sitting):
    """The rows without a record in a sitting that had to run them: by its own list where that is known for certain, else by the
    sitting before it with the same list on the same device. None where the list is not the sitting's own copy and as many rows
    are here as its SESSION.json expected: it may have run a part of the list, and the list may be another one today.
    [(arm, model id, file, task, beside, why)]"""
    def ran(name):
        return {(r["runtime"], r["model_id"], r["task"], os.path.basename(file_name(r)), r["engine_version"], sampler_of(r), text_prompt(r))
                for r in folder.rows if r["campaign"] == name}

    here, expected = ran(sitting), folder.sessions.get(sitting, {}).get("cells_expected")
    if sitting not in folder.copied and expected is not None and len({(*row[:3], row[4], row[6]) for row in here}) >= expected:
        return []
    if sitting in folder.planned:
        rows = [(c["arm"], c["model_id"], os.path.basename(c["opts"].get("file", "")), c["task"], c["opts"].get("beside", PINNED), c["opts"].get("sampler"),
                 c["opts"].get("native-prompt") == "text")
                for c in folder.planned[sitting] if not c["opts"].get("exclude")]      # a note of the list is never run
        why = "no record of it was found, although it was in the list"
    else:
        sessions, lists = folder.sessions, lists_of(folder)
        started = {n: str(s.get("started") or "") for n, s in sessions.items()}
        before = [n for n in sessions if sitting in sessions and all(lists[sitting]) and lists[n] == lists[sitting]
                  and started[n] < started[sitting] and n not in folder.rejected]
        if not before:
            return []
        rows = sorted({(arm, model_id, file, task, None, None, text) for arm, model_id, task, file, _, _, text in ran(max(before, key=started.get))})
        why = "no record of it was found, although the run before had it"
    files, versions = collections.defaultdict(set), collections.defaultdict(set)
    for arm, model_id, file, task, beside, _, text in rows:
        files[arm, model_id, task].add(file)
        versions[arm, model_id, file, task, text].add(beside)

    def left(arm, model_id, file, task, beside, pick, text):    # the file, and then the version, tells two rows apart where a list has both
        engines = {row[4] for row in here if row[:3] == (arm, model_id, task) and (len(files[row[:3]]) < 2 or row[3] == file)
                   and row[6] == text and (not pick or row[5] == pick)}
        both = versions[arm, model_id, file, task, text]
        return bool(engines) if len(both) < 2 or len(engines) >= len(both) else any(_is_row(beside, engine, both) for engine in engines)
    gone = [row for row in rows if SPEED_TASK.match(row[3]) and not left(*row)]
    aside = _set_aside(folder, sitting) if gone else []
    return [(*row[:5], next((words for arm, model_id, task, engine, words in aside if (arm, model_id, task) == (row[0], row[1], row[3])
                         and _is_row(row[4], engine, versions[row[:4] + (row[6],)])), why + (f" (sampler={row[5]})" if row[5] else "")
                         + (" (native-prompt=text)" if row[6] else ""))) for row in gone]


def _is_row(beside, engine, both):
    """Does a record of this version belong to the row that runs `beside`? both: what the rows that differ in nothing else run."""
    return same_version(beside, engine) if beside else not any(same_version(other, engine) for other in both if other)


def list_row(folder, line, point):
    """The line of its list that made a point: {"list": the name the sitting gives, "line": counted from 1 in the sitting's own copy where
    it keeps one, "row": the text}. None where that is not certain: the list may be another one today, or several lines fit."""
    rows = [c for c in folder.planned.get(point["sitting"], ()) if (c["arm"], c["model_id"], c["task"]) == (point["arm"], point["model_id"], point["task"])
            and os.path.basename(c["opts"].get("file") or point["file"]) == os.path.basename(point["file"])
            and matches_sampler(c, point)
            and (c["opts"].get("context-tokens", line["context"]) == line["context"]
                 or (c["opts"].get("sampler") or c["opts"].get("native-prompt")) and not line["context"]
                 and c["opts"].get("context-tokens") == point["rows"][-1]["context_tokens"])]
    versions = {c["opts"].get("beside", PINNED) for c in rows}
    fit = [c for c in rows if _is_row(c["opts"].get("beside", PINNED), point["engine"], versions)]
    return {"list": fit[0]["file"], "line": fit[0]["number"], "row": fit[0]["line"]} if len(fit) == 1 else None


def lists_of(folder):
    """{sitting: (the list it ran, its device)}. A copy of the list beside the records (scripts/list_copy.py) has a name of its own
    in every sitting, or the same one for different lists: the first copy with the same rows stands for all of them."""
    out, copies = {}, []
    for name, session in sorted(folder.sessions.items()):
        listed = session.get("list")
        cells = session.get("cells") or (listed.get("file") if isinstance(listed, dict) else None)
        if isinstance(cells, str) and os.path.basename(cells) == list_copy.COPY:
            own = os.path.join(name, list_copy.COPY)
            cells = next((one for one in copies if list_copy.same(one, own, folder.raw)), own)
            copies += [own] if cells == own else []
        out[name] = cells, session.get("device_identifier") or session.get("device")
    return out


def _set_aside(folder, sitting):
    """Explain exclusions in known runner folders. Never inspect unrelated subdirectories."""
    out = []
    root = glob.escape(os.path.join(folder.raw, sitting))
    paths = (path for place in ("device-jsonl-flagged", "incomplete-round[0-9]*")
             for path in glob.glob(os.path.join(root, place, "*.json")))
    for path in sorted(paths):
        place, record = os.path.basename(os.path.dirname(path)), read_json(path)
        if not made_again(path) and isinstance(record, dict) and isinstance(record.get("model"), dict):
            out.append((record_arm(record), record["model"].get("id"), record.get("task"), str(record.get("engineVersion") or ""),
                        f"its runs were set aside in the folder {place}"))
    return out
