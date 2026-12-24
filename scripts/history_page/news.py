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

from build_summary import record_arm
import changed
from names import RUNTIMES, file_label, file_name, listed_file, model_name, own_build, runtime_of, same_version, version_key, version_name
from records import PLATFORMS, SPEED_TASK, beside_of, file_of, list_lines, platform_of, read_json, row_of
import prompt_clock
import run_flags
import same_way
from regression_rule import SPREAD_FLAG, UNCONFIRMED, apply_verdicts, change_verdict, confirmed
from regression_watch import OTHER_FILE, compares, diff_pct, link_previous, measured_beside, regression_value, version_before
from render_leaderboard import CACHE_BUILT, NEW_ENGINE_MEMORY, first_full_pass, headline_state, on_lab_phone, same_start, slowed_start
from run_flags import told_words
from standings import BETTER, METRICS, SPEEDS, as_measured, build_lines, build_rows, last_run, later_answers, loads_apart, mark_newest, order, order_of, why_empty
from words import METRIC, limit_of, number, shorter, too_few

JUDGED = ("decode_tps", "prefill_tps", "mem_peak_mb")   # regression_watch's three; the first token follows from them
CALLED = ("slower", "faster")                            # verdicts that are a change; for memory: more, less


def compute(folder, subject=None, next_session="", run=()):
    """The whole content of the page and of the short text. subject: the runtime they are about; None = no side taken.
    next_session: the day or the time of the next one, "" when none is planned. run: the folders of the last run, where they are given."""
    lines = build_lines(folder)
    last, first_day, last_day = last_run(folder, lines, run)
    for line in lines:
        line["older"] = as_measured(line, last)
    if any(line["older"] for line in lines):       # apart, because the usual spread is counted over the lines that are given
        compare([line["older"] or line for line in lines], last)
    compare(lines, last)
    mark_newest(lines, last)
    tables = build_rows(lines, last, subject)
    return {"folder": folder, "lines": lines, "tables": tables, "last": last, "first_day": first_day, "last_day": last_day,
            "changes": changes(tables, last, subject), "missing": missing(folder, lines, last), "absent": absent(folder, last), "less": less(folder, last),
            "failed_runs": failed_runs(folder, lines, last, subject),
            "subject": subject, "next_session": next_session}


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


def as_it_stood(folder, run, subject, old, cells=""):
    """The records as they stood when the folders `run` were measured, for a text about them against the version `old`. Out go the later
    runs, whose number would take the place of this one's, and what `subject` measured in versions between `old` and the newest one that
    `run` has of that device: the rule compares a version with the one directly before it. Where that is `old` nothing goes, so the
    answer is the one that ./bench digest gives. cells: the list that was measured, so that a row without a record is seen."""
    end = max((r["timestamp"] for r in folder.rows if r["campaign"] in run), default="")
    now = versions_here(folder, run, subject)
    new = {device: newest(versions) for device, versions in now.items()}

    def between(r):
        key = version_key(r["engine_version"])
        return (key and version_key(old) and new.get(r["device"]) and r["engine_version"] not in now[r["device"]]
                and version_key(old) < key < version_key(new[r["device"]]) and runtime_of(r["platform"], r["runtime"])[0] == subject)
    folder.rows = [r for r in folder.rows if r["campaign"] in run or not (end and r["timestamp"] > end or between(r))]
    here = {r["campaign"] for r in folder.rows}
    for name in run if cells else ():
        platform = name.rsplit("-", 1)[-1]
        if name not in here:        # it left no record, and no record says which device it was
            folder.sessions.setdefault(name, {"platform": platform, "device_identifier": DEVICES.get(platform, platform)})
        folder.planned[name] = [c for c in list_lines(cells) if c["platform"] == platform and not c["exclude_on"]
                                and not any(c["opts"].get(option) for option in ("exclude", "manual"))]


# ---------------------------------------------------------------- one version against another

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
                         for m in SPEEDS if _compared(line, m)}
        line["moved"] = {m: _moved(line, release, m, last) for m in SPEEDS if line["own"] and _compared(line, m)}
        for metric, steps in line["steps"].items():
            for step in steps[:1]:
                if step["beside"]:   # one rule for one pair: the chart shows what the table says
                    step["first"]["mark"][metric] = step


def _compared(line, metric):
    """Not the prompt speed of a short question: it has too few tokens for one (prompt_clock), so no order and no change is read from it."""
    return metric != "prefill_tps" or prompt_clock.TOO_FEW not in line["current"]["a"]["prompt_words"]


def _mark(line, point, metric, vp):
    """What the chart says of a point: its vs_prev, with the verdict that the tables would give the two."""
    old = next((p for p in line["points"] if p["campaign"] == vp["prev_campaign"]), None)
    verdict = change_verdict(vp) if _compared(line, metric) else "small"
    return dict(vp, verdict=_between_days(line, old, point, metric, verdict)[0] if old and verdict in CALLED else verdict)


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
    tagged = [{**{k: v for k, v in p.items() if k != "later"}, "engine": f"file {called}", "ran": p["engine"], "of": p["sha256"], "sha256": ""} for p, called in points]
    for p in tagged:
        first.setdefault(p["engine"], p["began"])
    current = next((copy for (p, _), copy in zip(points, tagged) if p is new), None)
    return dict(line, points=tagged, every=tagged, current=current, first_seen=first) if current and len(first) > 1 else None


def _file_step(line, metric, last):
    """The file of such a line (_files) against the one directly before it, or None: side by side it is judged as a version is. Without that it
    is said once, in the run that has another file than the run before, and nothing is called: the two ran on two days."""
    older, new, before = older_versions(line), line["current"], before_run(line, last)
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


def _steps(line, metric, last):
    found = [_side_by_side(line, engine, metric, last) for engine in older_versions(line)]
    out = [step for step in found if step]
    if not found or found[0]:
        return out
    before = _different_days(line, metric, last)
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
    limit = changed.ONE_NIGHT if ratio else min(place, THIRD)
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
    return {"metric": metric, "same": False, "past": False, "prev": old, "point": new, "prev_engine": old["engine"], "value": value, "prev_value": before,
            "pct": diff_pct(value, before, BETTER[metric] == "higher"), "why": [], "spread": None,
            "runs": tuple(len(_runs(p, metric)) for p in (old, new)),
            "answer": _answer(old, new, metric), **more}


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
    """The newest version against `engine` in every session that measured both, or None. changed.py forms the nights from the
    start of the first run of each pair. What one session said, the next one answers: it is confirmed, or it did not come back, and
    then the sessions after that one are judged anew."""
    both = [(old, new) for old, new in measured_beside(line["every"], engine, line["current"]["engine"], metric)
            if all(regression_value(p, metric) and compares(p, metric) for p in (old, new))]
    pairs = [_answers(old, new, metric) for old, new in both]
    if not pairs:
        return None
    alike = [(old, new) for old, new in pairs if not _not_judged(line, old, new, metric)]
    place, known = (changed.place_limit(*_where(line, metric)), changed.known(*_where(line, metric))) if metric in SPEEDS else (changed.ONE_NIGHT, True)

    # such a phone slows its processor down while it runs, not by the same amount every time: one session there decides nothing, whatever the size
    lab = metric in SPEEDS and line["processor"] == "CPU" and on_lab_phone(line["current"]["rows"][0])

    def judge(some):
        found = changed.verdict([(min(a["began"], b["began"]), _side(a, metric), _side(b, metric)) for a, b in some], place,
                                first=metric in SPEEDS and any(answer_of(b) for _, b in some))
        return dict(found, alone=True, sign=0, one_night=False) if lab and found["one_night"] else dict(found, alone=False)

    def one_order(some):     # an iPhone starts each version once in a run, and can be slower in the second of two starts
        return line["platform"] == "ios" and len({a["began"] < b["began"] for a, b in some}) < 2

    def heard(some):
        """What the last of these sessions told somebody: the sign of a change, "fall" where only the next one can decide,
        "large" where any other machine would call it, or 0."""
        said = judge(some)
        if said["alone"]:
            return "large"
        if said["sign"] and not one_order(some):
            return said["sign"]
        return "fall" if (said["sign"] or said["under"] is not None) and _step(*some[-1], metric)["pct"] < -SPREAD_FLAG else 0

    def told(some):
        """(the sessions among these that are judged together, the falls before them that were taken back). Together: with enough
        runs, on the same answer after the start as the last of them, and after the last one that took back what was said before it."""
        some = [(a, b) for a, b in some if changed.tells(_side(a, metric), _side(b, metric))]
        some = [(a, b) for a, b in some if metric not in SPEEDS or bool(answer_of(b)) == bool(answer_of(some[-1][1]))]
        begin, over = 0, []
        for n in range(1, len(some)):
            if heard(some[begin:n]) and not heard(some[begin:n + 1]):
                if _step(*some[n - 1], metric)["pct"] < 0:
                    over.append(_over([b for _, b in some[begin:n]], some[n][1], _step(*some[n], metric)["pct"]))
                begin = n + 1 if n + 1 < len(some) else begin
        return some[begin:], over

    def first_only():
        """The later answers speak for the versions here, and have not fallen. Where the first ones have, in every session, on two nights or
        more and each time by more than one night needs on that place: that fall, which calls nothing. Else None."""
        some = told([(a, b) for a, b in both if answer_of(a) and answer_of(b) and not _not_judged(line, a, b, metric)])[0]
        seen, sizes = judge(some), [(_side(a, metric), _side(b, metric)) for a, b in some]
        if (seen["sign"] >= 0 or one_order(some) or some[-1][1]["sitting"] != new["sitting"]       # one night has no sign here
                or any(changed.swing(*sides) <= place for sides in sizes)):
            return None
        falls = sorted(abs(changed.percent(*sides)) for sides in sizes)
        return _step(*some[-1], metric, beside=True, times=seen["nights"], sessions=len(some), falls=(falls[0], falls[-1]), verdict="first only",
                     limit=changed.least(place, -1), tell=False)
    (telling, over), (earlier, _) = told(alike), told([(a, b) for a, b in alike if b["sitting"] not in last])
    old, new = (telling or alike or pairs)[-1]
    first = (telling or pairs)[0][1]     # the chart has one point a night
    first = next((p for p in line["points"] if (p["night"], p["engine"]) == (first["night"], first["engine"])), first)
    # past: the older version is not in the run any more that the line's number comes from
    run = last if line["current"]["sitting"] in last else {line["current"]["sitting"]}
    step = _step(old, new, metric, beside=True, first=first, times=1, past=new["sitting"] not in run)
    here = next(((a, b) for a, b in reversed(alike) if b["sitting"] in run), None)       # both versions ran in this run, and it may say nothing
    step["few"] = _too_few(*here, metric, changed.MIN_RUNS, beside=True) if here else None
    if not alike:
        return dict(step, verdict="open", news=new["sitting"] in last, limit=None, judged=False, why=[_not_judged(line, old, new, metric)])
    now, before, nights, up = judge(telling), heard(earlier), judge(earlier)["nights"], 1 if BETTER[metric] == "higher" else -1
    if not heard(telling):      # else the last thing that these two said is a change, and it stands
        step["over"] = over
    elif over and step["pct"] < 0:
        step["recovered"] = over[-1]["recovered"]
    verdict = "faster" if now["sign"] * up > 0 else "slower" if now["sign"] else "small"
    step["times"] = max(now["nights"], 1)
    # what the number had to pass: a loss is the same move as the gain it is the other way round, and a smaller percent
    limit = (changed.MORE_NIGHTS if step["times"] > 1 else None if now["open"] or now["first"] or now["alone"] else
             changed.least(place, changed.percent(_side(old, metric), _side(new, metric))))
    if verdict in CALLED and one_order(telling):      # the run with the other order decides
        verdict, step["waits"] = "open", len({b["sitting"] for _, b in telling})
        step["why"] = [f"{version_name(min(telling[-1], key=lambda p: p['began'])['engine'])} ran first; the other order is not measured yet"]
    elif now["alone"]:      # told in both directions and for every runtime: everywhere else a change of this size is called
        verdict, step["why"] = "open", [changed.ONE_NIGHT_WORDS]
        step["waits"], step["large"] = len({b["sitting"] for _, b in telling}), True
    elif verdict == "small" and abs(step["pct"]) > SPREAD_FLAG:       # not called, and not equal either
        verdict, step["why"] = "open", [too_few(step["runs"], changed.MIN_RUNS) if now["few"] else changed.words(now, known) or _disagree(telling, metric)]
        # the runs lie apart, only the second night is missing: in how many sessions it was seen
        step["waits"] = len({b["sitting"] for _, b in telling}) if now["under"] is not None else 0
    if verdict not in CALLED and not step.get("waits") and before:
        step["back"] = _was(*earlier[-1], metric, called=before in (1, -1), times=nights)
        step["heard"] = before == "large"
    if verdict in CALLED and before == now["sign"] and nights == 1 and now["nights"] > 1:
        step["confirmed"] = _was(*earlier[-1], metric, called=True, times=1)
    if step["past"]:        # no later run decides it
        step["waits"] = 0
    elif step["answer"] == "later" and verdict != "slower" and step["pct"] >= -SPREAD_FLAG and (first := first_only()):
        step["first_only"] = first
    return dict(step, verdict=verdict, limit=limit, news=now["sign"] != before if verdict in CALLED else new["sitting"] in last)


OVERLAP = "the runs of the two versions overlap"
OTHER_ANSWER = "the two versions were not timed on the same answer after the start"


def _disagree(pairs, metric):
    """Why sessions with enough runs call nothing although the numbers of the last one lie more than SPREAD_FLAG apart."""
    lapped = sum(1 for old, new in pairs if not changed.apart(_side(old, metric), _side(new, metric)))
    if not lapped:
        return f"the {len(pairs)} sessions do not agree"
    return OVERLAP + (f" in {lapped} of {len(pairs)} sessions" if len(pairs) > 1 else "")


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
            {"decode_tps": "decode", "prefill_tps": "prefill"}[metric])


THIRD = 50.0      # percent, a swing (changed.py): on the 2,011 stored runs of a version after itself this limit gives 7 first words, as many as a halving


def own_sessions(line, metric):
    """The sessions of a line's newest version whose numbers can be held against the one that stands for it, that one among them."""
    new = line["current"]
    return [p for p in line["points"] if p["engine"] == new["engine"] and regression_value(p, metric) and (p is new or not why_unlike(line, p, new, metric))]


def _same_version(line, metric, last, over=()):
    """The newest version against its own earlier sessions, or None. The last sessions in a row have fallen when each lies below more
    than half of the ones before them. For two in a row half is enough where the session right before them is one of these: a version that
    fell, was back and is down again. One such session is said, and nobody hears of it. Below: two launches a side or more and none of them overlapping, and further down than one version
    moves on that place by itself (changed.place_limit; a loss of a THIRD is enough where that is more). The first such session decides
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
    limit = min(changed.place_limit(*_where(line, metric)), THIRD)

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
        return len(some) > 1 and changed.verdict([(p["began"], _side(base, metric), _side(p, metric)) for p in some], limit)["sign"] < 0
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
        said, why = _between_days(line, prev, new, metric, "small" if abs(pct) <= limit else "open" if vp["spread"] is None else "slower" if pct < 0 else "faster")
        past = [p for p in line["points"] if p["time"] <= new["time"]]
        if said in CALLED and (note := same_way.step_note(prev, new, metric)) and note["kind"] in same_way.WAITS:
            return "open", [same_way.said_of(note)]
        if said in CALLED and not confirmed(past, prev, new, metric, pct, limit, lambda q, p, m: bool(why_unlike(line, q, p, m))):
            return "open", [f"{UNCONFIRMED}: {prev['captured']} and {new['captured']}"]
        return said, why
    verdict, why = judge(line["current"])
    earlier = [p for p in line["points"] if p["engine"] == engine and p["sitting"] not in last and regression_value(p, metric)
               and same_start(line["platform"], line["arm"], prev["a"], p["a"])]
    held = any(verdict == "open" or judge(p)[0] != "open" for p in earlier)     # an earlier run could decide it
    said = sum(1 for p in earlier if judge(p)[0] in CALLED) if verdict == "small" and earlier and judge(earlier[-1])[0] in CALLED else 0
    back = {"back": _was(prev, earlier[-1], metric, called=True, times=said)} if said else {}
    low, over = [], []
    for p in earlier:       # past 5 % or not: today's spread holds the swings of later days too
        pct = diff_pct(regression_value(p, metric), regression_value(prev, metric), BETTER[metric] == "higher")
        if pct >= -SPREAD_FLAG:
            over, low = [*over, _over(low, p, pct)] if low else over, []
        elif _between_days(line, prev, p, metric, "slower")[0] == "slower":
            low.append(p)
    again = {"recovered": over[-1]["recovered"]} if over and not low and verdict == "slower" else {}
    return dict(_step(prev, line["current"], metric, beside=False, times=1, verdict=verdict, news=not held or bool(again), limit=limit),
                spread=vp["spread"], why=why, over=over, **back, **again,
                few=_too_few(prev, line["current"], metric, changed.MIN_RUNS, beside=False))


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


def _not_judged(line, old, new, metric):
    """Why nobody can say whether a version changed a speed between two points of one session, or ''."""
    states = {answer_of(p) for p in (old, new)} if metric in SPEEDS else {""}
    return OTHER_ANSWER if len(states) > 1 or " / " in "".join(states) else _start(line, old, new, metric, beside=True)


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
    if min(len(_runs(p, metric)) for p in (old, new)) < changed.MIN_RUNS:
        return "open", [too_few([len(_runs(p, metric)) for p in (old, new)], changed.MIN_RUNS)]
    if not changed.apart(_side(old, metric), _side(new, metric)):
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
    once = why.startswith((OTHER_FILE, NEW_WAY, f"with {version_name(prev['engine'])} "))
    return _step(prev, new, metric, beside=False, times=1, verdict="unlike", limit=None, why=[why],
                 news=new["sitting"] in last and (is_fresh(line, last) or not once))


NEW_WAY = "measured in a new way: "


def why_unlike(line, old, new, metric="decode_tps"):
    """What keeps the numbers of two versions apart, whatever their size, or ''."""
    if old["sha256"] and new["sha256"] and old["sha256"] != new["sha256"]:
        return OTHER_FILE
    if found := same_way.changes(old, new, metric):
        return ("" if same_way.only_unknown(found) else NEW_WAY) + ". ".join(found)
    if found := same_way.reply_changes(old, new):
        return " and ".join(f"with {version_name(p['engine'])} {told_words(p['rows']) or words}" for p, words in ((new, found[1]), (old, found[0])) if words)
    if same_start(line["platform"], line["arm"], old["a"], new["a"]):
        return ""
    then, now = (p["a"]["cpu_start_drops"] for p in (old, new))
    if not (then and now):
        return "the phone's CPU clock was not recorded"
    if now[1] == then[1]:
        return "the phone's CPU clock moved from run to run in both sessions"
    return f"the phone's CPU clock stood {'lower' if now[1] > then[1] else 'higher'}"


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
    return None if same_way.only_unknown(found) else {"metric": metric, "since": alike[0]["captured"], "found": found, "line": line}


def is_fresh(line, last):
    """The newest version of a line was measured for the first time in the last run."""
    engine = line["current"]["engine"]
    return next(p["sitting"] for p in line["points"] if p["engine"] == engine) in last


# ---------------------------------------------------------------- what the last run changed

def changes(tables, last, subject=None):
    """-> {'new', 'still', 'back', 'open', 'unlike', 'ways', 'gaps': lists, 'versions': {(runtime, new): {before}}, 'compared', 'again', 'checked': n}.

    new    the last run shows that a version's number is lower or higher than an older one's, or than its own of earlier runs ("same")
    still  a number that got worse, of whichever runtime, as an earlier run showed already, and no newer version is out. past: this
           run did not measure the two versions side by side, so it cannot say that it is still so, nor that it is over
           tell: a fall that an earlier run called after one night, and the last run is the second night that shows it
    back   what an earlier run told and the last one does not show any more. tell: it was a fall, and whoever heard of it hears its end
    open   past 5 %, but nothing may be said: why says what is missing, in every run until it is decided. tell: a number fell in one
           session, every run of the new version below every run of the old one, and only the second night is missing: whoever reads
           the text hears of it in the run that saw it first. On a lab phone's processor also a rise, and another runtime's move, that one
           session would call anywhere else
    moved  a build of one's own that lies further from the one of the same label in the run before than one version moves by itself, where
           the release beside it says nothing of it. tell: it fell
    first_only  the later answers of a pair of versions have not fallen, and the first ones after the start have, night after night. It is no
           change, and nobody is told
    files  the model file is another one than before, and new, still, back and open do not have it: both numbers. Files that ran side by side
           are judged as versions are, and stand there. tell: another day, and it fell as far as `moved` asks
    few    two numbers that say nothing: too few runs to tell that one changed, or that it did not. A pair more than 5 % apart is in open
    unlike the newest version cannot be compared with the one before it at all, whatever the numbers: why says what differs
    ways   the last run measured a number of the same version in a new way for the first time: since when, and what changed (new_way)
    gaps   the distance between two runtimes, where a new change moved it
    worse  (of an item) the number got worse; with a subject: worse for it, so also another runtime that got faster
    A build of one's own is in new, still, back and open; it is no version, and no comparison of two.
    compared, again: how many numbers met one of an older version, and one of an earlier run of the same version, with runs enough. checked: both, for
    the subject alone (without one, for every runtime): at 0 nobody can say that nothing changed.
    """
    out = {"new": [], "still": [], "back": [], "open": [], "moved": [], "first_only": [], "files": [], "few": [], "unlike": [], "ways": [], "gaps": [], "compared": 0, "again": 0, "checked": 0,
           "versions": new_versions(tables, last)}
    seen = set()
    for rows in tables.values():
        for row in rows:
            # a line of which the last run measured an older version only: what that version did is told, too
            for runtime, line in [(runtime, line["older"] or line) for runtime, line in row["cells"].items()]:
                current, own = line["current"], subject is None or line["family"] == subject
                if id(line) in seen:
                    continue
                seen.add(id(line))
                if current["sitting"] not in last:
                    out["few"] += [{**step, "row": row, "runtime": runtime, "line": line, "worse": step["pct"] < 0, "tell": False}
                                   for step in (_short_run(line, metric, last) for metric in (JUDGED if own else SPEEDS)) if step]
                    continue
                for metric in JUDGED if own else SPEEDS:   # another runtime's memory is no news for the subject
                    if (way := new_way(line, metric, last)) and way["found"]:
                        out["ways"].append({**way, "row": row, "runtime": runtime})
                    fall = line["again"].get(metric) if own else None      # a fall of another runtime's speed is none for the worse
                    before = [p for p in own_sessions(line, metric) if p is not current] if own and not line["own"] and metric in line["again"] else []
                    short = None if fall or not before else _too_few(max(before, key=lambda p: len(_runs(p, metric))), current, metric, FALL_RUNS, beside=False, same=True)
                    again = bool(before) and not short
                    if short:
                        out["few"].append({**short, "row": row, "runtime": runtime, "line": line, "worse": short["pct"] < 0, "tell": False})
                    out["again"], out["checked"] = out["again"] + again, out["checked"] + again
                    falls = bool(fall) and "back" not in fall and fall["news"] and (fall["verdict"] in CALLED or bool(fall["waits"]))
                    file = line["files"].get(metric)
                    for step in [*line["steps"][metric], *filter(None, [fall, file if file and file["beside"] else None])]:
                        waits = bool(step.get("waits")) and step["news"] and (step["pct"] < 0 and own or step.get("large", False))
                        ends = "back" in step and (own or step["back"]["called"] or step.get("heard", False))      # somebody was told of it
                        gone = ends and (step.get("heard", False) or diff_pct(step["back"]["value"], step["back"]["prev_value"], BETTER[metric] == "higher") < 0)
                        sure = "confirmed" in step and step["pct"] < 0 and own
                        item = {**step, "row": row, "runtime": runtime, "line": line, "worse": (step["pct"] < 0) == own,
                                "tell": waits or sure or gone}
                        if own and step.get("first_only"):
                            out["first_only"].append({**step["first_only"], "row": row, "runtime": runtime, "line": line, "worse": True})
                        if step["verdict"] == "unlike":
                            out["unlike"].append(item)
                            continue
                        met = not line["own"] and step is not fall and step is not file and step.get("judged", True) and not step["past"] and not step.get("few")
                        if (few := step.get("few")) and not (step is file and file["fresh"]) and (step["past"] or step["verdict"] == "small"):
                            far = few["beside"] and abs(few["pct"]) > SPREAD_FLAG and step["verdict"] not in CALLED      # an earlier run found them level
                            out["open" if far else "few"].append({**few, "verdict": "open" if far else "small", "row": row, "runtime": runtime, "line": line,
                                                                  "worse": (few["pct"] < 0) == own, "tell": False})
                        out["compared"], out["checked"] = out["compared"] + met, out["checked"] + (met and own)
                        if falls and step is not fall and not step["beside"] and step["verdict"] in CALLED and step["pct"] < 0:
                            continue        # it fell in this run: not "still" lower than on another day, and not told twice
                        if ends:
                            out["back"].append(item)
                        elif step["verdict"] in CALLED and step["news"]:
                            out["new"].append(item)
                        elif step["verdict"] in CALLED and step["pct"] < 0:
                            out["still"].append(item)
                        elif step["verdict"] == "open" and abs(step["pct"]) > SPREAD_FLAG:
                            out["open"].append(item)
                    if file and file["fresh"] and not (file["beside"] and (file["verdict"] in CALLED or abs(file["pct"]) > SPREAD_FLAG)):
                        few = file.get("few") or {}
                        out["files"].append({**file, "why": [*few.get("why", ()), *file["why"]], "need": few.get("need"), "row": row, "runtime": runtime, "line": line,
                                             "worse": (file["pct"] < 0) == own,
                                             "tell": own and not file["beside"] and bool(file.get("waits")) and file["pct"] < 0})
                    step = line["moved"].get(metric) if own else None
                    if step and not any(s["news"] and (s["verdict"] in CALLED or s.get("waits")) and (s["pct"] < 0) == (step["pct"] < 0)
                                        for s in (*line["steps"][metric], *([fall] if fall and fall.get("recovered") else []))):
                        out["moved"].append({**step, "row": row, "runtime": runtime, "line": line, "worse": step["pct"] < 0,
                                             "tell": bool(step["waits"]) and step["pct"] < 0})
            if any(line["current"]["sitting"] in last for line in row["cells"].values()):
                out["gaps"] += _gaps(row, subject)
    for key in ("new", "still", "back", "open", "moved", "first_only", "files", "few"):
        out[key].sort(key=lambda c: (not c["worse"], c["runtime"] != subject, JUDGED.index(c["metric"]), -abs(c["pct"])))
    out["gaps"].sort(key=lambda g: (not g["grew"], g["metric"], -abs(g["now_pct"] - g["before_pct"])))
    return out


def new_versions(tables, last):
    """{(runtime, its new version): {the newest one before it}}: new = a device measured it for the first time in the last run, and
    had an older one before, whichever models the two ran. Devices may have had different ones before, and may write one version in
    two ways. A development build, which has no version number, is not the version before a release."""
    seen = collections.defaultdict(list)       # (device, runtime) -> [(line, point)]
    for rows in tables.values():
        for row in rows:
            for line in [*row["cells"].values(), *row["older"]]:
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
            if older:
                name = next((new for rt, new in out if rt == runtime and same_version(new, p["engine"])), version_name(p["engine"]))
                out[runtime, name].add(version_name(max(older, key=lambda e: (version_key(e) or (), first[e]))))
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
                        "moved": [rt for rt in (one, other) if rt in moved]})
    return out


def _nearest(line, other, metric):
    """The point of a line measured closest to another runtime's point: in its sitting, else on the nearest day."""
    points = [p for p in line["points"] if regression_value(p, metric)]
    return min(points, key=lambda p: (p["sitting"] != other["sitting"], abs(_days(p["captured"], other["captured"]))))


def _days(a, b):
    return (datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days


# ---------------------------------------------------------------- what has no number

REASONS = {   # the reasons a sitting writes as one word, in plain words; any other one is shown as it is written
    "runtime-not-wired-on-ddp": "this runtime was not started on the cloud phone",
    "side-build-not-wired-on-ddp": "this build was not started on the cloud phone",
    "warm-regime-not-supported": "this row needs a second run in one process, which the runtime cannot do here",
    "model-file-not-staged": "the model file was not on the machine",
    "inputs-not-staged": "the model file was not on the machine",
    "app-killed-at-model-load-sigkill": "the system stopped the app while it loaded the model",
}
QUIET_REASONS = ("no-session-anchor-on-ddp",)   # a row that only checks the device, not a result
# rows that a device can never run: the page has them with the reason, and the short text does not repeat them every week
NEVER = ("llama.cpp's GPU build runs on Adreno GPUs only, this phone has none", "llama.cpp opencl needs an adreno gpu")


def less(folder, last):
    """What the last run says it did not do although it was asked to, in whole sentences: "less" of its SESSION.json files, each once."""
    said = [folder.sessions.get(sitting, {}).get("less") for sitting in sorted(last)]
    return list(dict.fromkeys(str(words) for some in said if isinstance(some, list) for words in some if words))


def reason_text(reason):
    reason = re.sub(r"\s*\(.*\)$", "", reason.strip())
    return REASONS.get(reason) or (reason.replace("-", " ").replace("_", " ") if " " not in reason else reason)


def _device_of(folder, sitting):
    """The device of a sitting as its records name it. A night that measured nothing has none: then as the records of the other nights of
    this device do, or its rows would stand there as those of a second device. Where those name two (two Macs that write into one folder
    are both "this-mac"), nobody knows whose night it was."""
    session = folder.sessions.get(sitting, {})
    named = session.get("device_identifier") or next((r["device"] for r in folder.rows if r["campaign"] == sitting), "")
    if named:
        return named
    nights = {name for name, other in folder.sessions.items() if other.get("device") and other["device"] == session.get("device")}
    found = {r["device"] for r in folder.rows if r["campaign"] in nights}
    return found.pop() if len(found) == 1 else session.get("device") or ""


def missing(folder, lines, last):
    """Rows that gave no number in the last run: [{device, runtime, processor, model, label, file, task, version, why, never}]. A row that failed or
    was skipped is none of them where the run has a number of the same version for it. Where only another version has one, the
    entry names its version: a new release that stops beside the old one must not pass as if all went well. Where no version has
    one, a release is named only if it alone was asked for that row, and a build of one's own always. A row that left no record and no
    reason is one too: nobody would see that it is gone. So is a version whose every run ended early or failed the text check. never: the
    device cannot run it at all, or its list leaves the row out and says why (exclude=), the same every week; where such a row names no file
    and no processor, it speaks of the runtime alone and so of every task (listed). A row that failed stands before such a note. cut: the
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

    def add(sitting, arm, model_id, file, task, why, beside=None, line="", listed=False, second=False, never=False):
        platform, ident, arms = place(sitting, arm, model_id, task, line)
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
                if key not in seen or seen[key]["never"] and not (never or listed or why in NEVER):      # a failure stands before a note
                    seen[key] = dict(zip(("device", "runtime", "processor", "model", "task", "version", "label"), key), family=family, why=why,
                                     sitting=sitting, never=never or listed or why in NEVER, listed=listed, second=second, cut=limit_of(why), file=os.path.basename(file),
                                     skipped=line == "SKIPPED.txt")
                if not named:
                    asked.setdefault(key, set()).add(version if release else "")

    lost = []
    for sitting in sorted(last):
        for entry in folder.sessions.get(sitting, {}).get("rows_without_number") or []:
            text = str(entry.get("row") or "") if isinstance(entry, dict) else ""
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
        if s["sitting"] in last and s["reason"] not in QUIET_REASONS:
            lost.append((s["sitting"], s["arm"], s["model_id"], s["file"], s["task"], reason_text(s["reason"] or "no reason given"), s["beside"], "SKIPPED.txt"))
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
    for row in lost:
        add(*row)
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
    without a number come and go. The run before is the newest one that shares a device and list, for a first try has its own list."""
    runs = collections.defaultdict(dict)       # number -> {(device, list): SESSION.json}
    for session in folder.sessions.values():
        if str(session.get("run") or "").isdigit() and session.get("device") and session.get("started") and list_of(session)[0]:
            runs[str(session["run"])][session["device"], list_of(session)[0]] = session
    began = {run: min(str(s["started"]) for s in found.values()) for run, found in runs.items()}
    here = {str(folder.sessions.get(name, {}).get("run") or "") for name in last}
    number = here.pop() if len(here) == 1 else ""
    now = runs.get(number, {})
    before = [run for run, found in runs.items() if now and began[run] < began[number] and found.keys() & now.keys()]
    old = max(before, key=began.get, default="")
    return [(session.get("device_identifier") or device, listed, old, str(session["started"])[:10], device not in {one for one, _ in now})
            for (device, listed), session in sorted(runs.get(old, {}).items()) if (device, listed) not in now]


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


def _vanished(folder, sitting):
    """The rows without a record in a sitting that had to run them: by its own list where that is known for certain, else by the
    sitting before it with the same list on the same device. None where the list is not the sitting's own copy and as many rows
    are here as its SESSION.json expected: it may have run a part of the list, and the list may be another one today.
    [(arm, model id, file, task, beside, why)]"""
    def ran(name):
        return {(r["runtime"], r["model_id"], r["task"], os.path.basename(file_name(r)), r["engine_version"])
                for r in folder.rows if r["campaign"] == name}

    here, expected = ran(sitting), folder.sessions.get(sitting, {}).get("cells_expected")
    if sitting not in folder.copied and expected is not None and len({(*row[:3], row[4]) for row in here}) >= expected:
        return []
    if sitting in folder.planned:
        rows = [(c["arm"], c["model_id"], os.path.basename(c["opts"].get("file", "")), c["task"], c["opts"].get("beside", PINNED))
                for c in folder.planned[sitting] if not c["opts"].get("exclude")]      # a note of the list is never run
        why = "no record of it was found, although it was in the list"
    else:
        sessions = folder.sessions
        started = {n: str(s.get("started") or "") for n, s in sessions.items()}
        before = [n for n in sessions if sitting in sessions and all(list_of(sessions[sitting])) and list_of(sessions[n]) == list_of(sessions[sitting])
                  and started[n] < started[sitting] and n not in folder.rejected]
        if not before:
            return []
        rows = sorted({(arm, model_id, file, task, None) for arm, model_id, task, file, _ in ran(max(before, key=started.get))})
        why = "no record of it was found, although the run before had it"
    files, versions = collections.defaultdict(set), collections.defaultdict(set)
    for arm, model_id, file, task, beside in rows:
        files[arm, model_id, task].add(file)
        versions[arm, model_id, file, task].add(beside)

    def left(arm, model_id, file, task, beside):    # the file, and then the version, tells two rows apart where a list has both
        engines = {row[4] for row in here if row[:3] == (arm, model_id, task) and (len(files[row[:3]]) < 2 or row[3] == file)}
        both = versions[arm, model_id, file, task]
        return bool(engines) if len(both) < 2 or len(engines) >= len(both) else any(_is_row(beside, engine, both) for engine in engines)
    gone = [row for row in rows if SPEED_TASK.match(row[3]) and not left(*row)]
    aside = _set_aside(folder, sitting) if gone else []
    return [(*row, next((words for arm, model_id, task, engine, words in aside if (arm, model_id, task) == (row[0], row[1], row[3])
                         and _is_row(row[4], engine, versions[row[:4]])), why)) for row in gone]


def _is_row(beside, engine, both):
    """Does a record of this version belong to the row that runs `beside`? both: what the rows that differ in nothing else run."""
    return same_version(beside, engine) if beside else not any(same_version(other, engine) for other in both if other)


def list_row(folder, line, point):
    """The line of its list that made a point: {"list": the name the sitting gives, "line": counted from 1 in the sitting's own copy where
    it keeps one, "row": the text}. None where that is not certain: the list may be another one today, or several lines fit."""
    rows = [c for c in folder.planned.get(point["sitting"], ()) if (c["arm"], c["model_id"], c["task"]) == (point["arm"], point["model_id"], point["task"])
            and os.path.basename(c["opts"].get("file") or point["file"]) == os.path.basename(point["file"])
            and c["opts"].get("context-tokens", line["context"]) == line["context"]]
    versions = {c["opts"].get("beside", PINNED) for c in rows}
    fit = [c for c in rows if _is_row(c["opts"].get("beside", PINNED), point["engine"], versions)]
    return {"list": fit[0]["file"], "line": fit[0]["number"], "row": fit[0]["line"]} if len(fit) == 1 else None


def list_of(session):
    """(the list a sitting ran, its device)"""
    listed = session.get("list")
    return session.get("cells") or (listed.get("file") if isinstance(listed, dict) else None), session.get("device_identifier") or session.get("device")


def _set_aside(folder, sitting):
    """[(arm, model id, task, version, why)] of the records that lie in a folder of their own inside a sitting, where build_summary
    reads no number from: runs with a flag, a round that was cut short."""
    out = []
    for path in sorted(glob.glob(os.path.join(glob.escape(os.path.join(folder.raw, sitting)), "*", "*.json"))):
        place, record = os.path.basename(os.path.dirname(path)), read_json(path)
        if not place.startswith("app-path") and place != "device-jsonl" and isinstance(record, dict) and isinstance(record.get("model"), dict):
            out.append((record_arm(record), record["model"].get("id"), record.get("task"), str(record.get("engineVersion") or ""),
                        f"its runs were set aside in the folder {place}"))
    return out
