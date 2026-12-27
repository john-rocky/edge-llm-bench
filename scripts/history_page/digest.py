"""The short text for a chat (at most five lines) and changes.json, the same content for a program.

Only changed.py says "slower" or "faster", of two versions that ran side by side. Every other number is "lower" or "higher", also one
that fell from run to run with the same version, with what is missing."""
import collections
import itertools

import cpu_library
import render_leaderboard as judge
import same_way
import standings as S
import steps
from engine_bisect_lib import digest_falls
from changed import MIN_RUNS
from names import device_name, model_name, own_build, runtime_of, same_version, shown_model, version_key, version_name
from news import CALLED, FIRST_ANSWERS, before_run, list_row, newest, nights_of, not_counted, open_falls, speed_before_fall, unknown_files, versions_here
from records import lines_behind
from regression_rule import SPREAD_FLAG
from run_flags import told_words
from words import (ANSWERS, METRIC, change_words, day, days, down_words, few_runs, how_measured, listing, lower, natural_change, not_decided_yet, number, plural, recovered, sentence, sessions,
                   shorter, size_of, speed_name, standing_words, task_name, task_words, why_no_order, processor_of, with_version, cut_name, who)

LINES = 5
FEW = 2   # so many cases at most are told with their numbers, more are counted


def text(data, link="", at=""):
    """at = changes.json as a person types its address: with it, the command that searches for the change stands under what is called slower.
    At most five lines. What changed comes first, then where the runtimes stand; one line when nothing changed, no version is new and
    no build of one's own has something to say."""
    if not data["lines"]:
        return _with_link(_joined(empty_reason(data), missing_words(data, data["missing"]), cut_line(data)), link) + "\n"
    found, own = data["changes"], own_lines(data)
    said = {c["line"]["own"] for c in (*found["new"], *found["moved"])} | {own_build(m["version"]) for m in data["missing"]}
    switches = front_changes(data)
    archives = _joined(*switches.values(), archives_line(data, said))        # the others stand in the line of their build
    files, heard = file_line(data, switches), any(c["tell"] for c in found["files"] if id(c["line"]) not in switches)
    own, archives = own + [files] * heard, _joined(archives, "" if heard else files)
    released, step = [c for c in found["new"] if not c["line"]["own"]], step_line(data, at) if at else ""
    if not released and not found["versions"]:
        sure, failed = _joined(confirmed_line(data), down_line(data), alone_line(data)), failed_line(data, True)
        sure, failed = (_joined(sure, failed), "") if step else (sure, failed)
        first = list(filter(None, (sure, step, failed, " ".join(own))))
        quiet = _joined(quiet_line(data), archives)
        return "\n".join(filter(None, (*first, quiet, link))) + "\n" if first else _with_link(quiet, link) + "\n"
    worse, better = ([c for c in released if (c["pct"] < 0) is side] for side in (True, False))
    changes_ = [_joined(change_line(data, worse, "worse"), confirmed_line(data), down_line(data), failed_line(data, True)), change_line(data, better, "better")]
    waits, back = told(data), _joined(back_line(data), alone_line(data))
    open_, rest = _joined(open_line(data), few_line(data), first_line(data), still_line(data, short=True)), [_joined(ways_line(data), unlike_line(data), archives), versions(data), _joined(load_line(data), unlike_line(data, True), not_run(data), failed_line(data, False))]
    standing = _joined(f"{opening(data)}. {headline(data)}", "" if released else sentence(_joined(*state(data))))

    def lines():
        # whoever was told of a fall hears first that it is over, then what is told in its place
        news = [changes_[0], step, back, open_ if waits else "", *changes_[1:], *own]
        return list(filter(None, [*news, standing, "" if waits else open_, *rest, link]))
    if len(lines()) > LINES:        # what is open for another reason than a second night is counted only: the page has it
        open_ = _joined(open_line(data, short=True), few_line(data, short=True), first_line(data, short=True), still_line(data, short=True))
    if len(lines()) > LINES and all(changes_):      # the good news shares the line of the bad news
        changes_ = [f"{changes_[0]} {plural(numbers(better), 'number')} got better ({by_runtime(data, better)})."]
    own = [" ".join(own)] if len(lines()) > LINES else own
    for first in (1, 0):
        if len(lines()) > LINES:
            rest[first:] = [" ".join(filter(None, rest[first:]))]
    if len(lines()) > LINES:
        open_, back, own = _joined(back, open_, *own), "", []
    if len(lines()) > LINES:        # the command keeps a line of its own, to be copied
        standing, rest = _joined(standing, *rest), []
    return "\n".join(lines()) + "\n"


def _with_link(line, link):
    return f"{line} {link}" if link else line


def quiet_line(data):
    """A run without a new version and without a new change."""
    words, basis = state(data)
    numbered = any(measured(data, line) for line in data["lines"]
                   if line["family"] == (data["subject"] or line["family"]))
    line = (f"{opening(data)}." if told(data) else f"{opening(data)}. {headline(data)} {sentence(words)}" if not basis and numbered else
            f"{opening(data)}: {_joined(words, basis)}.")
    return _joined(line, load_line(data), back_line(data), open_line(data), few_line(data), first_line(data), ways_line(data), still_line(data), unlike_line(data), unlike_line(data, True), not_run(data),
                   failed_line(data, False))


# ---------------------------------------------------------------- the lines

FIRST_RUN = "there is no older version to compare with yet"


def state(data):
    """What the last run says of the versions where nothing new is certain, in the words that the text and the page share: (words, what they
    rest on). "Nothing changed" takes numbers that were compared, and every one of them came out equal. Where some had no earlier run to
    compare with, it says so. What is open, still worse or back is named after these words."""
    found, whose = data["changes"], f" of {data['subject']}" if data["subject"] else ""
    if not found["checked"] and not found["few"]:
        earlier = any(p["sitting"] not in data["last"] for line in data["lines"] for p in line["points"])
        return f"no number{whose} could be compared with an earlier one" if earlier else FIRST_RUN, ""
    older = f"{plural(found['compared'], 'comparison')} with an older version" if found["compared"] else ""
    again = f"{found['again']} with earlier runs of the same version" if older else f"{plural(found['again'], 'comparison')} with earlier runs of the same version"
    known, sure, undecided = found["still"] or found["back"], confirmed(data) or down_again(data) or told_alone(data), found["open"] or found["unsure"]
    yet = " yet" if any(c.get("waits") for c in found["open"]) else ""        # only where a later night can decide it
    nothing = "no number changed" if data["failed_runs"] else "nothing changed"
    words = f"{'nothing else' if sure else 'nothing new' if known else 'no change'} is certain{yet}" if undecided else (
        "nothing else is new" if sure else "nothing new" if known else "nothing else changed" if found["new"] or found["moved"] or any(c["tell"] for c in found["files"]) else nothing)
    but = ["first answers"] * bool(found["first_only"]) + ["model files"] * (bool(found["files"]) and not any(c["tell"] for c in found["files"]))
    uncertain = found["few"] or any(c["news"] and not c["same"] for c in found["unlike"])
    if uncertain and not undecided:
        other = found["new"] or found["moved"] or any(c["tell"] for c in found["files"])
        words = f"{'nothing else' if sure or other else 'nothing new' if known else 'no change'} is certain"
    basis = ", ".join(filter(None, (older, again if found["again"] else "")))
    since, before = update_words(data)
    if found.get("unjudged") and words.endswith("changed"):
        basis += f"; not judged: {plural(found['unjudged'], 'prompt speed')} of a short question that moved by more than {SPREAD_FLAG:g} %"
    if words.endswith("changed"):
        if found["ways"] or found["unlike"]:
            words += " among the numbers that could be compared"
        if since and found["again"] and not but:
            return words + since, f"({basis}){before}"
    words += f" except {listing(but)}" if but and not undecided and not uncertain else ""
    return words, f"({basis})" if basis else ""


def update_words(data):
    """(' since the system update of 24 Dec', '; before it: 100 tokens per second (LiteRT-LM decode with ...), now 70.0') where the versions of the last run ran
    before an update of the device's system, too, ("", "") elsewhere. The numbers are named where they lie more than SPREAD_FLAG percent apart."""
    items = data["changes"]["updates"]
    if not items:
        return "", ""
    c = _largest(data, items)
    since = f" since the system update of {day(max(x['since'] for x in items), short=True)}"
    far = numbers([x for x in items if abs(x["pct"]) > SPREAD_FLAG])
    if abs(c["pct"]) <= SPREAD_FLAG:
        return since, ""
    return since, (f"; before it: {number(c['metric'], c['prev_value'])} {METRIC[c['metric']][1]}, now {number(c['metric'], c['value'])} ({c['runtime']} {speed_name(c).lower()} "
                   f"{_row_where(data, c['row'])}{f', and {far - 1} more numbers that moved with it' if far > 1 else ''})")


def few_line(data, short=False):
    """What nobody can tell, for too few runs were counted: neither that it changed nor that it did not."""
    items = data["changes"]["few"]
    if not items or short:
        return f"Cannot tell for {plural(numbers(items), 'number')}: too few runs." if items else ""
    c = max(items, key=lambda c: (c["line"]["family"] == data["subject"], c["need"], min(c["runs"])))
    same = [x for x in items if (id(x["line"]), x["why"]) == (id(c["line"]), c["why"])]
    more = numbers(others(items, same))
    what, where = c["runtime"] if c["line"]["own"] else f"{c['runtime']} {version_name(c['point']['engine'])}", _row_where(data, c["row"])
    if "of" in c["point"]:      # two model files, on one version (news._files)
        what, where = f"{c['runtime']} with {c['point']['engine']}", _row_where(data, c["row"], c["row"]["label"].replace(f", {c['line']['file']}", "")).replace("with ", "for ", 1)
    return (f"Cannot tell for {plural(numbers(same), 'number')} of {what} {where}: {c['why'][0].removeprefix('cannot tell: ')}."
            + (f" Too few runs for {plural(more, 'more number')}." if more else ""))


def _joined(*parts):
    return " ".join(filter(None, parts))


def opening(data):
    """'LiteRT-LM v0.21.0 (before: v0.20.2) on Galaxy S26 and v0.20.1 on iPhone 17 Pro, 19 to 23 December 2026': the devices with a
    number of the subject in the last run, each with its version. A device whose numbers are of more than one version is named without
    one: there the version stands beside each number (case_words). Without a subject the names of all runtimes and devices with a number."""
    fresh = [line for line in data["lines"] if measured(data, line)]
    if data["subject"]:
        said = f"{data['subject']} {_versions_on_devices(data)}"
    elif fresh:
        said = f"{listing(sorted({line['family'] for line in fresh}))} on {listing(dict.fromkeys(device(data, line['device']) for line in fresh))}"
    else:
        said = "No number"
    return f"{said}, {days(data['first_day'], data['last_day'])}"


def measured(data, line):
    """The newest version of a line that the last run has a number of, None without one: the pinned one where a newer release ran beside it.
    The line itself stands with its newest version, which an earlier run may have measured."""
    return max(S.pinned_first(line, [p for p in line["every"] if p["sitting"] in data["last"] and S.regression_value(p, "decode_tps")]),
               key=lambda p: (S.order_of(line, p["engine"]), p["time"]), default=None)


def _engines(data):
    """{device: the versions of the subject that the last run has a number of there}, without the builds of one's own."""
    engines = collections.defaultdict(set)
    for line in data["lines"]:
        if line["family"] == data["subject"] and not line["own"] and measured(data, line):
            engines[line["device"]].add(measured(data, line)["engine"])
    return engines


def several_versions(data):
    """The devices whose numbers of the subject in the last run are of more than one version: a new release came for one processor only."""
    return {ident for ident, found in _engines(data).items() if len({version_key(e) or e for e in found}) > 1}


def with_versions(data):
    """{(device, runtime)}: whose version stands beside each of its numbers in the text. They are not all of one version there, or a newer
    release ran beside the one that they are of."""
    found = collections.defaultdict(set)
    for line in data["lines"]:
        if not line["own"]:
            found[line["device"], line["family"]] |= {p["engine"] for p in line["every"] if p["sitting"] in data["last"] and S.regression_value(p, "decode_tps")}
    for row in cases(data):
        for line in row["cells"].values():
            if line["current"]["decode_tps"] and not line["own"]:
                found[line["device"], line["family"]].add(line["current"]["engine"])
    return {place for place, engines in found.items() if len({version_key(e) or e for e in engines}) > 1}


def _versions_on_devices(data):
    where, mixed = collections.defaultdict(list), several_versions(data)       # one version may be written in two ways: the names of all devices tell the one to show
    for ident, found in _engines(data).items():
        newest = max(found, key=lambda e: (version_key(e) or (), e))
        if ident not in mixed:
            where[version_key(newest) or newest].append((device(data, ident), version_name(newest)))
    parts = []
    for _, found in sorted(where.items(), key=lambda kv: (isinstance(kv[0], tuple), kv[0]), reverse=True):
        version = max(name for _, name in found)
        before = next((old for (rt, new), old in data["changes"]["versions"].items() if rt == data["subject"] and same_version(new, version)), ())
        parts.append(f"{version}{f' (before: {listing(_in_order(before))})' if before else ''} on {listing(name for name, _ in found)}")
    if mixed:
        parts.append(f"on {listing(sorted(device(data, ident) for ident in mixed))} in more than one version")
    return listing(parts) if parts else "(no new number)"


def device(data, ident):
    name, note = device_name(ident, data["folder"].named())
    return f"{name} (cloud)" if note.startswith("cloud") else name


def cases(data):
    """The rows of the head task of the last run in which two runtimes can be held against each other, each in the
    version that stands there (standings.mark_standing)."""
    return [row for (_, _, _, task), rows in data["tables"].items() if task == S.HEAD_TASK for row in S.side_by_side(rows)
            if row["cells"][row["against"]]["current"]["sitting"] in data["last"]]


def headline(data):
    """Where the runtimes stand in the head task: the numbers of a few cases, or how many cases each way."""
    rows, subject, task = cases(data), data["subject"], task_words(S.HEAD_TASK)[0]
    if not rows:
        older = any((line["stands"] or line)["current"]["sitting"] not in data["last"] and measured(data, line) for line in data["lines"])
        return (f"With {task}, the last run has no number of {subject}{' in its newest version' if older else ''} that stands beside another runtime's."
                if subject else f"With {task}, the last run has no two runtimes side by side{' in their newest versions' if older else ''}.")
    if len(rows) <= FEW:
        return f"With {task}: {' '.join(case_words(data, row) + '.' for row in rows)}"
    groups = collections.defaultdict(list)
    for row in rows:
        counted = dict(row, cells=releases(row))
        counted["against"] = S.reference(counted)
        if S.shows(counted) and S.rivals(counted):
            groups[S.matching_file(counted)].append(counted)
    same = groups[True]
    week = [row for row in same if judge.weekly_mac(row["cells"][row["against"]]["current"]["a"])]
    others = [row for row in same if all(row is not x for x in week)]
    counts = [_count_cases(data, others, subject, task, who_counts(subject))] if others else []
    if week:
        counts.append(_count_cases(data, week, subject, f"{task} in the Mac's week (each runtime with its own file)",
                                   f"{subject} against the fastest other runtime" if subject else "the fastest runtime"))
    text = (" ".join(counts) if same else
            f"With {task}, no case had two runtimes with files of the same bits." if not groups[None] else
            f"With {task}, no case had two runtimes known to use the same bits.")
    if other := len(groups[False]):
        text += f" In {plural(other, 'more case' if same else 'case')}, only files with different bits ran."
    if unknown := len(groups[None]):
        text += f" In {plural(unknown, 'case')}, the files are not known to have the same bits."
    return text


def _count_cases(data, rows, subject, task, who):
    places = {m: [place(row, m) for row in rows] for m in S.SPEEDS}
    if not any(filter(None, places["decode_tps"] + places["prefill_tps"])):
        # Two numbers can have a proven order even when the row has no proven fastest number.
        some = any(S.order(one, other, metric)[0] in ("ahead", "behind")
                   for row in rows for one, other in itertools.combinations(S.equals(row).values(), 2) for metric in S.SPEEDS)
        nobody = (" the runtimes cannot be ranked" if not some else f", {subject} cannot be ranked against the fastest other runtime" if subject else
                  ", no runtime can be called the fastest")
        return (f"With {task}{nobody} in any of {plural(len(rows), 'case')} (model and processor), "
                f"most often for this reason: {common_reason(rows)}.{in_the_way(data, rows)}")
    parts = []
    for metric, found in places.items():
        count = collections.Counter(found)
        named = ([(key, word) for key, word in (("ahead", "faster in"), ("behind", "slower in"), ("level", "level in")) if count[key]] if subject
                 else [(rt, rt) for rt in sorted(filter(None, count), key=lambda rt: (-count[rt], rt))])
        words = [f"{word} {count[key]}" for key, word in named] + ([f"not ranked in {count[None]}"] if count[None] else [])
        parts.append(f"{METRIC[metric][0].lower()} {', '.join(words)}")
    return f"With {task}, {who} in {plural(len(rows), 'case')} (model and processor): {'; '.join(parts)}.{left_out(rows)}{in_the_way(data, rows)}{_faster_count(rows)}"


def who_counts(subject):
    """What a count of cases outside the Mac week is about."""
    return f"{subject} against the fastest other runtime with a file of the same bits" if subject else "the fastest runtime among files of the same bits"


def left_out(rows):
    """' ExecuTorch's decode number is higher in 3 of them, but it is not ranked: ...': the runtimes that a count leaves out because of
    the bits of their file, where their number is higher than the one the count calls ahead, or than the subject's."""
    found = collections.defaultdict(list)
    for row in rows:
        for metric in S.SPEEDS:
            for rt, why in S.higher_unranked(row, metric, place(row, metric)).items():
                found[rt, metric].append(why)
    out = ""
    for (rt, metric), whys in sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        why = listing(dict.fromkeys(map(shorter, whys))).replace(" and the files", ", or")
        out += f" {rt}'s {METRIC[metric][0].lower()} number is higher in {len(whys)} of them, but it is not ranked: {why}."
    return out


def in_the_way(data, rows):
    """' LFM3 1.7B on the iPhone 16 Pro, GPU: prompt speed LiteRT-LM 601 and llama.cpp 557 tokens per second, LiteRT-LM not ranked: its first
    output token was not timed.': where a number in no order is as high as the best of the others, so that the count names nobody."""
    words, count = "", collections.Counter()
    for row in [] if data["subject"] else rows:
        for metric in S.SPEEDS:
            best, above = S.fastest(row, metric)
            if not above:
                continue
            what, speeds = METRIC[metric][0].lower(), _speeds(row, metric, [best, *above])
            why = {rt: listing(dict.fromkeys(map(shorter, found))).replace(f"{rt}'s ", "its ") for rt, found in above.items()}
            both = listing(f"{rt} {_number(row, rt, metric)}" for rt in sorted(speeds, key=lambda rt: -speeds[rt]))
            words += f" {case_name(data, row)}: {what} {both} tokens per second, {'; '.join(f'{rt} not ranked: {why[rt]}' for rt in above)}."
            first = max(above, key=speeds.get)
            count[first, "has" if speeds[first] >= speeds.get(best, 0) else "may have", what, why[first]] += 1       # "about 990" beside 995 may be 1,000
    if sum(count.values()) <= FEW:
        return words
    return "".join(f" {rt} {has} the highest {what} number in {n} of them, but it is not ranked: {why}." for (rt, has, what, why), n in count.most_common())


def _speeds(row, metric, names):
    """{runtime: its number as the tables print it}, without the runtimes that have none."""
    found = ((rt, S.printed(row["cells"][rt]["current"], metric)[0]) for rt in names)
    return {rt: value for rt, value in found if value}


def _number(row, runtime, metric):
    """That number in words: "about 990" where it is an estimate (standings.printed)."""
    value, span = S.printed(row["cells"][runtime]["current"], metric)
    return f"{'about ' if span else ''}{number(metric, value)}"


def releases(row, runtimes=None):
    """Only numbered releases can contribute to a comparison count."""
    return {rt: line for rt, line in row["cells"].items()
            if (runtimes is None or rt in runtimes) and not judge.release_mark(line["current"]["a"])}


def green(row, metric, mine=None, runtimes=None):
    """(the runtimes whose number is green in a row, does the row carry a ※), by the function that paints it (standings.marks). mine: the runtime that the
    row is read from; no runtime is named where its number is held against no other, for a number alone has no colour and a grey one is left out."""
    found = S.visible_marks(row, metric, releases(row, runtimes))
    held = not mine or any(mine in pair for pair in found.pairs)
    return [rt for rt, rank in found.marks.items() if rank == "best" and held], bool(found.note or found.wide or found.notes)


def painted(rows, subject, runtimes=None):
    """'In decode, LiteRT-LM is the fastest in 12 rows, level with the fastest in 9 and behind in 7; 20 of these 28 rows carry ※.': what the colours of
    these rows add up to, counted by the function that paints them (standings.marks), "" = they have none. Only numbered releases enter the count. Which
    runtime is faster is another question, and only the rows with an order answer it (who_counts)."""
    out = []
    for metric in S.SPEEDS:
        count, noted, by_file = collections.Counter(), 0, 0
        for row in rows:
            mine = row["against"]
            best, marked = green(row, metric, mine if subject else None, runtimes)
            by_file += bool(S.file_colours_at(row, metric, mine, releases(row, runtimes)) if subject else S.file_colours(row, metric, releases(row, runtimes)))
            if not best:
                continue
            count[("ahead" if best == [mine] else "level" if mine in best else "behind") if subject else best[0] if len(best) == 1 else "level"] += 1
            noted += marked
        if not count and not by_file:
            continue
        every, level = sum(count.values()), 0 if subject else count.pop("level", 0)
        named = [(words, count[key]) for key, words in (("ahead", "the fastest in"), ("level", "level with the fastest in"), ("behind", "behind in")) if count[key]] if subject else [
            (f"{rt} in", n) for rt, n in sorted(count.items(), key=lambda found: (-found[1], found[0]))]
        said = [f"{words} {n if at else plural(n, 'row')}" for at, (words, n) in enumerate(named)]
        said = [f"{subject} is {listing(said)}" if subject else f"the fastest is {listing(said)}"] if said else []
        said += [f"several are level in {level if said else plural(level, 'row')}"] if level else []
        said += ["it carries ※" if every == 1 else "all of them carry ※" if noted == every else f"{noted} of these {every} rows carr{'ies' if noted == 1 else 'y'} ※"] if noted else []
        said += [f"in {plural(by_file, 'other row' if every else 'row')} the colours depend on the file"] if by_file else []
        out.append(f"In {METRIC[metric][0].lower()}, {'; '.join(said)}.")
    return " ".join(out)


def place(row, metric):
    """Where the subject stands against the fastest other runtime; without a subject, which runtime is the fastest, and none where a number
    in no order is as high."""
    if row["subject"]:
        return S.against_fastest(row, metric)
    best, above = S.fastest(row, metric)
    return None if above else best


def case_name(data, row):
    return f"{(shown_model(row['model']) + ' ' + row['label']).strip()} on the {device(data, row['device'])}, {row['processor']}"


def case_words(data, row):
    """'Qwen 3 0.6B on the Galaxy S26, GPU: LiteRT-LM is ahead of llama.cpp in decode (40.0 to 30.0 tokens per second) and prompt speed
    (1,000 to 800)'. Where the judge does not order them all one way, the numbers and what he says of them: 'decode LiteRT-LM 40.0 and
    llama.cpp 30.0 tokens per second, prompt speed 1,000 and 800; not ranked: files of different bits'. One reason is enough here, the
    page has them all."""
    names, several, first, unit = S.named(row), with_versions(data), row["against"], "\0"        # the unit stands once, behind the numbers that come first in the end
    verdicts, before, listed, reasons, turned = [], None, [], [], False

    def name(rt):
        line = row["cells"][rt]
        if line["own"] or (row["device"], line["family"]) not in several:
            return rt
        when = "" if line["current"]["sitting"] in data["last"] else f" ({day(line['current']['captured'], short=True)})"
        return f"{rt} {version_name(line['current']['engine'])}{when}"
    for metric in S.SPEEDS:
        speeds = _speeds(row, metric, names)
        if not speeds:
            continue
        what, others = METRIC[metric][0].lower(), [rt for rt in speeds if rt != first]
        ways = {rt: S.stands(row, rt, metric)[0] for rt in others}
        if set(ways.values()) in ({"ahead"}, {"behind"}):
            one, way, rest = first, ways[others[0]], others
            if way == "behind" and not (row["subject"] or verdicts or others[1:]):      # told from no side: the one that is ahead comes first
                one, way, rest = others[0], "ahead", [first]
            what += f" ({_number(row, one, metric)} to {listing(_number(row, rt, metric) for rt in rest)}{unit})"
            if before and before[1] == rest:
                verdicts[-1] += f" and {what if before[0] == way else f'{way} in {what}'}"
            else:
                verdicts.append(f"{name(one)} is {WAYS[way]} {listing(name(rt) for rt in rest)} in {what}")
            before = way, rest
        else:
            named = not listed or len(speeds) < len(names)
            listed.append(f"{what} {listing((f'{name(rt)} ' if named else '') + _number(row, rt, metric) for rt in speeds)}{unit}")
            reasons.append(_judged(row, metric, others))
    once = f"; {reasons[0]}" if not verdicts and len(set(reasons)) == 1 and reasons[0] else ""
    listed = ", ".join(part if once or not why else f"{part} ({why})" for part, why in zip(listed, reasons))
    said = "; ".join(filter(None, (*verdicts, listed))).replace(unit, " tokens per second", 1).replace(unit, "") + once
    drop = max((line["current"]["capped"][1] or 0 for line in row["cells"].values() if row["processor"] == "CPU"), default=0)
    return f"{case_name(data, row)}{f' (clock up to {drop:.0f} % down)' if drop else ''}: {said}{_faster_words(row)}"


def not_fastest(row):
    """The runtimes a sentence about a row names whose number was not measured in a faster public form of the runtime that is known."""
    return [rt for rt in S.named(row) if (form := S.faster_form(row["cells"][rt]["current"])) and set(form.gains) & set(S.SPEEDS)]


def _faster_words(row):
    """'; a faster public form of llama.cpp is known', '' where there is none."""
    names = not_fastest(row)
    return f"; a faster public form of {listing(names)} is known" if names else ""


def _faster_count(rows):
    """The same for rows that are only counted: ' In 3 of them a faster public form of a runtime is known: llama.cpp in 3 and MLX in 1.'"""
    found = [not_fastest(row) for row in rows]
    count = collections.Counter(rt for names in found for rt in names)
    if not count:
        return ""
    named = listing(f"{rt} in {n}" for rt, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0])))
    return f" In {sum(map(bool, found))} of them a faster public form of a runtime is known: {named}."


def _judged(row, metric, others):
    """What the judge says of the row's reference and these runtimes, where it does not stand one way to them all: 'no clear difference',
    'not ranked: ...', 'LiteRT-LM is ahead of llama.cpp; ExecuTorch not ranked: ...'."""
    first, points, held = row["against"], S.settled(row), {rt: S.stands(row, rt, metric) for rt in others}
    ways, unranked = {way for way, _ in held.values()}, _unranked(first, held)
    if unranked and ways == {None}:       # the others may have an order among themselves
        head = max(others, key=lambda rt: points[rt][metric])
        among = {rt: S.order(points[head], points[rt], metric) for rt in others if rt != head}
        if "ahead" in {way for way, _ in among.values()}:
            return f"{first} not ranked: {next(iter(unranked))}; {_stood(head, among)}"
        if len(unranked) == 1:
            return f"not ranked: {next(iter(unranked))}"
    return (NO_DIFFERENCE if others else "") if ways <= {"level"} else _stood(first, held)


def _stood(one, held):
    """held: {runtime: standings.order of `one` against it}. A word for each of them: 'LiteRT-LM is ahead of llama.cpp; no clear difference to MLX;
    ExecuTorch not ranked: ...'."""
    names = {way: [rt for rt, (found, _) in held.items() if found == way] for way in (*WAYS, "level")}
    stood = " and ".join(f"{word} {listing(names[way])}" for way, word in WAYS.items() if names[way])
    return "; ".join(filter(None, (f"{one} is {stood}" if stood else "", f"{NO_DIFFERENCE} to {listing(names['level'])}" if names["level"] else "",
                                   *(f"{listing(rts)} not ranked: {why}" for why, rts in _unranked(one, held).items()))))


def _unranked(one, held):
    """{the first reason against an order with `one`, in short words: [the runtimes that it holds for]}: said once, also where it names both sides."""
    alike, out = collections.defaultdict(list), collections.defaultdict(list)
    for rt, (way, why) in held.items():
        if why and not way:
            alike[(why[0][0], *("" if side == S.HIGHER else side for side in why[0][1:]))].append(rt)
    for why, names in alike.items():
        out[why_no_order([why], one, listing(names), own_files=False)] += names
    return out


NO_DIFFERENCE = "no clear difference"
WAYS = {"ahead": "ahead of", "behind": "behind"}


def common_reason(rows, metrics=S.SPEEDS):
    """What stands in the way of an order most often, in short words."""
    count = collections.Counter()
    for row in rows:
        for metric in metrics:
            for rt in S.named(row)[1:]:
                way, why = S.stands(row, rt, metric)
                count.update([words for words, _, _ in why] or [f"their numbers show {NO_DIFFERENCE}"] * (way == "level"))
    return shorter(count.most_common(1)[0][0]) if count else "a number is missing on one side"


def _by_number(items):
    """{number: its runtime}. A number that differs from several older versions is one number, with a change for each of them."""
    return {(id(c["line"]), c["metric"]): c["runtime"] for c in items}


def numbers(items):
    return len(_by_number(items))


def others(items, said):
    """The changes of the numbers that these ones, already said, are not about."""
    return [c for c in items if (id(c["line"]), c["metric"]) not in _by_number(said)]


def by_runtime(data, items):
    count = collections.Counter(_by_number(items).values())
    return ", ".join(f"{rt} {count[rt]}" for rt in sorted(count, key=lambda rt: (not rt.startswith(data["subject"] or rt), rt)))


def weight(data, c):
    return (c["line"]["family"] == data["subject"], c["beside"] or c["same"], c["metric"] != "mem_peak_mb", min(c["runs"]) >= MIN_RUNS,
            c["row"]["task"] == S.HEAD_TASK, abs(c["pct"]))


def next_steps(data, at):
    """For the terminal, never in the text for a chat: the commands that look into the first change for the worse that has any. The search
    for the commit behind a change stands once: under "Slower" where the text has it. at: as in text(), "" = this text has none."""
    if not data["lines"]:
        return ""
    found, first = data["changes"], lambda items: sorted((c for c in items if c["pct"] < 0), key=lambda c: weight(data, c), reverse=True)
    above = called_slower(data) if at and step_line(data, at) else None
    for c in (*first(found["new"]), *first(told(data)), *first(found["open"])):
        if commands := [(why, command) for why, command in steps.commands(data, c) if c is not above or not command.startswith("./bench bisect ")]:
            row, task = c["row"], task_name(c["row"]["task"])
            what = (f"{c['runtime']}, {(row['model'] + ' ' + row['label']).strip()}, {device(data, row['device'])}, {row['processor']}{', ' + task if task else ''}: "
                    f"{METRIC[c['metric']][0].lower()}")
            return (f"\nTo look into one of them ({what}):\n" + "".join(f"\n  # {why}\n  {command}\n" for why, command in commands)
                    + (f"\n{steps.FOLDER}\n" if any("<results>" in command for _, command in commands) else "") + "\nThe page has such commands under every change for the worse on an Android phone: ./bench page\n")
    return ""


def called_slower(data, still=False):
    """The change that the text calls slower: the new one that change_line names, else the one that a second night confirms, else, with
    still, the one that an earlier run told already. None where it calls none so."""
    found = data["changes"]
    worse = [c for c in found["new"] if c["pct"] < 0 and not c["line"]["own"]]
    told_ = [c for c in found["still"] if not c["tell"]] if still else []
    ones = [max(worse, key=lambda c: weight(data, c))] if worse else []
    ones += [_largest(data, items) for items in (confirmed(data), told_) if items]
    return next((c for c in ones if c["beside"] and c["verdict"] in CALLED and c["metric"] != "mem_peak_mb"), None)


def step_line(data, at, still=False):
    """The ./bench bisect command for that change, "" where the tool cannot search it."""
    c = called_slower(data, still)
    return digest_falls.line(changes(data), _cell(data, c), at) if c else ""


def change_line(data, items, word):
    """The largest change of one kind with the old and the new number: the subject's own changes before those of the others, versions
    measured side by side before others, speed before memory, enough runs before few, and the head task first."""
    if not items:
        return ""
    c = max(items, key=lambda c: weight(data, c))
    kinds = {"worse": ("Slower" if c["beside"] else "Lower", "More memory"), "better": ("Faster" if c["beside"] else "Higher", "Less memory")}
    more = others(items, [c])
    days_ = numbers([x for x in more if not x["beside"] and not x["same"]]) if c["beside"] or c["same"] else 0
    head, then = kinds[word][c["metric"] == "mem_peak_mb"], fell_again(c)
    if head == "Faster" and not c["line"]["own"] and not c.get("file") and (version := speed_before_fall(c)):
        then = f" It is back at the speed of {version_name(version)}."
    return (f"{head}: {change_sentence(data, c, then)}"
            + (f" {plural(numbers(more), 'more number')} got {word} ({by_runtime(data, more)}){f', {days_} of them between two days' if days_ else ''}." if more else ""))


def fell_again(c):
    """A fall that comes again is a new one, and whoever heard that the one before it was over hears of that day."""
    return f" {sentence(recovered(c))}" if recovered(c) else ""


def _row_where(data, row, label=None):
    """'with Qwen 3 0.6B 4-bit on the Galaxy S26, GPU (a long text)'."""
    task = f" ({task_name(row['task'])})" if task_name(row["task"]) else ""
    return f"with {(shown_model(row['model']) + ' ' + (row['label'] if label is None else label)).strip()} on the {device(data, row['device'])}, {row['processor']}{task}"


def library_changed(c):
    """'the library that does the arithmetic on the CPU changed too: ...' where the two versions of LiteRT-LM did not run on the same one, else ''."""
    return cpu_library.changed(*(p.get("cpu_library", "") for p in (c["prev"], c["point"])))


def _library(c):
    said = library_changed(c)
    return f" {sentence(said)}" if said else ""


def load_words(*points):
    """' (other programs kept up to 1.5 processor cores busy meanwhile)' where they did beside one of these numbers, else ''."""
    cores = max(filter(None, map(S.load_beside, points)), default=None)
    return f" (other programs kept up to {cores:.1f} processor cores busy meanwhile)" if cores else ""


def load_line(data):
    """How many rows of the last run were measured beside other programs, and up to how many cores those used."""
    fresh = [p for p in (measured(data, line) for line in data["lines"]) if p]
    loads = list(filter(None, map(S.load_beside, fresh)))
    return f"Other programs kept up to {max(loads):.1f} processor cores busy beside {len(loads)} of {plural(len(fresh), 'row')} of this run." if loads else ""


def file_words(c):
    """What a reader has to know of the two model files behind a number that is compared: what differs between them, and for a change that is
    called what says which file it was where that is not the hash of the file itself."""
    said, sides = [c["other_file"]], [(p, " and ".join(p["known_by"])) for p in (c["prev"], c["point"])] if c["verdict"] in CALLED else []
    if len(sides) == 2 and sides[0][1] == sides[1][1] != "":
        said.append(f"both files are known by their {sides[0][1]}, not by a hash")
    else:
        said += [f"the file of {day(p['captured'], short=True) if c['same'] else version_name(p['engine'])} is known by its {by}, not by a hash" for p, by in sides if by]
    return "; ".join(filter(None, said))


def change_sentence(data, c, then_=""):
    """One change in words. Only versions that ran side by side, with enough runs, are called slower or faster than each other.
    then_: what else is said of the number; it stands before the sentence on the library, whose "it" would be the library."""
    metric, row, own = c["metric"], c["row"], c["line"]["own"]     # a build of one's own has its label in the runtime's name
    name, unit, old, new = speed_name(c), METRIC[metric][1], version_name(c["prev_engine"]), version_name(c["point"]["engine"])
    new = "the own build" if own and not own_build(c["prev_engine"]) else new
    sure = c["beside"] and c["verdict"] in CALLED
    what = change_words(metric, *size_of(c), beside=sure, few=bool(c.get("need")))
    label = row["label"].replace(f", {c['line']['file']}", "") if c.get("file") else row["label"]     # the sentence names both files itself
    where = _row_where(data, row, label)
    before, now = number(metric, c["prev_value"]), number(metric, c["value"])
    file = f" {sentence(words)}" if (words := file_words(c)) else ""
    if c["same"] and c["verdict"] in CALLED:
        what = change_words(metric, c["prev_value"], c["value"], beside=False)
        return (f"{c['runtime']}{'' if own else ' ' + new} {name.lower()} {where}: {before} on {day(c['prev']['captured'], short=True)}, {now} {unit} "
                f"{'on ' + day(c['point']['captured'], short=True) if c['past'] else 'now'}, {what} with the same {'build' if own else 'version'} in {c['times']} runs in a row{load_words(c['prev'], c['point'])}.{then_}{file}")
    if not sure:
        then, today = ("" if c["beside"] and not c["past"] else f" ({day(p['captured'], short=True)}{few_runs(n)})"
                       for p, n in zip((c["prev"], c["point"]), c["runs"]))
        both = " and ".join(dict.fromkeys(p["captured"] for p in (c["prev"], c["point"])))
        rest = "; " + "; ".join(why.removesuffix(f": {both}") for why in c["why"]) if c["why"] else ", not confirmed side by side yet" if not c["beside"] else ", no clear difference" if round(c["pct"]) else ""
        return f"{who(c)} {name.lower()} {where}: {before} with {old}{then}, {now} {unit} with {new}{today}, {what}{rest}.{then_}{file}{_library(c)}"
    needs, is_ = ("needed", "was") if c["past"] else ("needs", "is")
    verb = f"{needs} {what} than" if metric == "mem_peak_mb" else f"{is_} {what} in {name.lower()} {'as' if what.endswith('as fast') else 'than'}"
    if c.get("file"):       # "with file 0f9e8d7c is 37 % slower in decode than with file a1b2c3d4 for Qwen 3 0.6B on ..."
        old, new, where = f"with {old}", f"with {new}", where.replace("with ", "for ", 1)
    how = sessions(c["times"]) if c["past"] and c["times"] > 1 else "in one session" if c["past"] else how_measured(c)
    return f"{who(c)}{'' if own else ' ' + new} {verb} {old} {where}: {before} to {now} {unit}, {how}{load_words(c['prev'], c['point'])}.{then_}{file}{_library(c)}"


def _largest(data, items):
    return max(items, key=lambda c: (c["line"]["family"] == data["subject"], not c["line"]["own"], c["metric"] != "mem_peak_mb", abs(c["pct"])))


def not_decided(data, c):
    """The words of a change that waits, with the next session of the sitting that measured it."""
    return not_decided_yet(c, data["next_of"].get(c["point"]["sitting"], data["next_session"]))


def told(data):
    """What waits for a second session only and is told now (news._told_now)."""
    return [c for c in data["changes"]["open"] if c["tell"]]


def number_words(data, c):
    """'LiteRT-LM prompt speed with Qwen 3 0.6B on the Galaxy S26, CPU (a long text): 300 with v1.3.0, 210 tokens per second with v1.4.0'"""
    name, unit, row = speed_name(c), METRIC[c["metric"]][1], c["row"]
    new = "the own build" if c["line"]["own"] else version_name(c["point"]["engine"])
    task = f" ({task_name(row['task'])})" if task_name(row["task"]) else ""
    old, now = number(c["metric"], c["prev_value"]), number(c["metric"], c["value"])
    values = (f" read {now} {unit}, the run before ({day(c['prev']['captured'], short=True)}) {old}" if c["same"] else
              f": {old} with {version_name(c['prev_engine'])}, {now} {unit} with {new}")
    who = f"{c['runtime']} {new}" if c["same"] and not c["line"]["own"] else c["runtime"]
    return (f"{who} {name.lower()} with {(shown_model(row['model']) + ' ' + row['label']).strip()} on the {device(data, row['device'])}, {row['processor']}{task}{values}"
            + load_words(c["prev"], c["point"]))


def first_line(data, short=False):
    """A fall that only the first answer after the start shows, night after night. The tables have that answer, and no change is called."""
    items = data["changes"]["first_only"]
    if not items:
        return ""
    if short:
        return f"Slower in the first answer after the start only: {plural(numbers(items), 'number')} ({by_runtime(data, items)})."
    c = _largest(data, items)
    more, falls, all_ = numbers(others(items, [c])), [f"{fall:.0f}" for fall in c["falls"]], "both" if c["sessions"] == 2 else f"all {c['sessions']}"
    return (f"The first answer after the start is {' to '.join(dict.fromkeys(falls))} % slower than before, in {all_} sessions; the later ones are not. "
            f"{number_words(data, dict(c, answer=''))}.{_library(c)}" + (f" {plural(more, 'more number')} like this." if more else ""))


def told_line(data, items):
    side = [c for c in items if c["pct"] < 0] or items      # a fall is never hidden behind a rise
    c = _largest(data, side)
    more, turned = numbers(side) - 1, others(items, side)
    rest = numbers(others([x for x in data["changes"]["open"] if x["beside"]], items))
    return (f"{sentence(not_decided(data, c))} {number_words(data, c)}.{fell_again(c)}{_library(c)}"
            + (f" {plural(more, 'more number')} like this." if more else "")
            + (f" {plural(numbers(turned), 'number')} moved the other way ({by_runtime(data, turned)})." if turned else "")
            + (f" {plural(rest, 'more number')} {'is' if rest == 1 else 'are'} not decided; the page says why." if rest else ""))     # some of them wait, too


def open_line(data, short=False):
    """What nobody can call yet. What is told now and waits for a second session comes first. Without one: the largest fall that the runs do not allow
    to call, or else the largest rise of two versions side by side, with its numbers. The others are counted, and with `short` all of
    them. A number that differs between two days and rests on first answers is counted, never named: there a first answer decides nothing."""
    waits, found = told(data), others([c for c in data["changes"]["open"] if not c["tell"]], [*told_alone(data), *down_again(data)])
    beside, worse = [c for c in found if c["beside"]], [c for c in data["changes"]["new"] if c["pct"] < 0]
    between = others([c for c in found if not c["beside"] and c["pct"] < 0], [*waits, *beside, *worse])
    falls = [c for c in beside if c["pct"] < 0] + [c for c in between if FIRST_ANSWERS not in c["why"]]
    one = [] if waits or short or not (falls or beside) else [_largest(data, falls or beside)]
    out = [told_line(data, waits)] if waits else [f"Not decided{' when the way of measuring changed on ' + day(c['cut'], short=True) if c['cut'] else ''}: {change_sentence(data, c)}" for c in one]
    between, beside = others(between, one), [] if waits else others(beside, one)
    if beside:
        more = " more" if one else ""
        out.append(f"Not decided: {numbers(beside)}{more} number{'' if numbers(beside) == 1 else 's'} of versions side by side ({by_runtime(data, beside)}); the page says why.")
    if between:
        more = " more" if waits or one or beside or worse else ""
        memory = numbers([c for c in between if c["metric"] == "mem_peak_mb"])
        speeds = numbers(between) - memory
        fell = [f"{speeds}{more} number{'' if speeds == 1 else 's'} fell"] if speeds else []
        rose = [f"{memory}{more if not fell else ''} needed more memory"] if memory else []
        out.append(f"{' and '.join(fell + rose)} on another day, not decided yet ({by_runtime(data, between)}).")
    return " ".join(out)


def holds_first(c):
    """The fall that an earlier run told of the first answers is there again, and the later ones, which speak now, have not fallen."""
    return bool(c.get("first_only")) and c["back"]["answer"] == "first"


def was_words(c):
    """What an earlier run said and this one takes back: 'the 20 % fall of 9 Dec did not come back' where one session said it, else
    'on 9 Dec it was 20 % slower'."""
    if c["back"]["times"] == 1:
        pct, now = (natural_change(*size_of(x)) for x in (c["back"], c))
        fall = f"the {abs(pct):.0f} % {'rise' if pct > 0 else 'fall'} of {day(c['back']['day'], short=True)}"
        if holds_first(c):
            return f"{fall} is confirmed for the first answer after the start only"
        return f"of {fall} {abs(now):.0f} % is left" if (now > 0) == (pct > 0) and round(abs(now)) else f"{fall} did not come back"
    said = change_words(c["metric"], *size_of(c["back"]), beside=c["beside"] and c["back"]["called"])
    where = f" in {ANSWERS[c['back']['answer']]}" if c["back"]["answer"] and c["back"]["answer"] != c["answer"] else ""
    return f"on {day(c['back']['day'], short=True)} it {'needed' if c['metric'] == 'mem_peak_mb' else 'was'} {said}{where}"


def back_line(data):
    """What an earlier run told and this one does not show any more: whoever heard it hears its end."""
    items = data["changes"]["back"]
    if not items:
        return ""
    side = [c for c in items if (c["back"]["value"] > c["back"]["prev_value"]) != (S.BETTER[c["metric"]] == "higher")] or items    # falls first, as in told_line
    c = max(side, key=lambda c: (c["line"]["family"] == data["subject"], not c["line"]["own"], c["metric"] != "mem_peak_mb",
                                 abs(natural_change(*size_of(c["back"])))))
    name, unit, row, own = speed_name(c), METRIC[c["metric"]][1], c["row"], c["line"]["own"]
    new = "the own build" if own else version_name(c["point"]["engine"])
    up, called = c["back"]["value"] > c["back"]["prev_value"], c["beside"] and c["back"]["called"]
    head = ("more memory" if up else "less memory") if c["metric"] == "mem_peak_mb" else ("faster" if up else "slower") if called else "higher" if up else "lower"
    task = f" ({task_name(row['task'])})" if task_name(row["task"]) else ""
    before, now = number(c["metric"], c["prev_value"]), number(c["metric"], c["value"])
    if before != now and (c["value"] > c["prev_value"]) == up:      # on the same side as before, and not far enough to say so
        head = f"clearly {head}"
    then, today = ("" if c["prev"]["sitting"] == c["point"]["sitting"] else f" ({day(p['captured'], short=True)})" for p in (c["prev"], c["point"]))
    values = f" read {now} {unit}" if c["same"] else f": {before} with {version_name(c['prev_engine'])}{then}, {now} {unit} with {new}{today}"
    who = f"{c['runtime']} {new}" if c["same"] and not own else c["runtime"]
    more, turned, once = others(side, [c]), others(items, side), c["back"]["times"] == 1
    if c["why"]:
        values += f"; {'; '.join(c['why'])}"
    number_ = f"{who} {name.lower()} with {(shown_model(row['model']) + ' ' + row['label']).strip()} on the {device(data, row['device'])}, {row['processor']}{task}{values}"
    return (f"{sentence(was_words(c)) if holds_first(c) else f'Not confirmed: {was_words(c)}.'} {number_}." if once else f"No longer {head}: {number_}; {was_words(c)}.") + (
        f" {plural(numbers(more), 'more number')} like this." if more else "") + (
        f" The same goes for {plural(numbers(turned), 'number')} that had moved the other way ({by_runtime(data, turned)})." if turned else "")


def told_alone(data):
    return [c for c in data["changes"]["alone"] if c["tell"]]


def old_speed(c):
    """'at the old speed', and 'or above it' where the newer version alone reads more than SPREAD_FLAG percent more than the older one did."""
    return "at the old speed" + " or above it" * (natural_change(c["prev_value"], c["value"]) > SPREAD_FLAG)


def alone_words(c):
    """'alone it is back at the old speed since 30 Dec; on 16 Dec it read 60.0 beside v1.4.0 with 100, and no session with both versions has decided it since'"""
    was, before, old = number(c["metric"], c["back"]["value"]), number(c["metric"], c["prev_value"]), version_name(c["prev_engine"])
    then = f" beside {old} with {before}" if c["paired"] else f", and {old} {before} on {day(c['prev']['captured'], short=True)}"
    return (f"alone it is back {old_speed(c)} since {day(c['since'], short=True)}; on {day(c['back']['day'], short=True)} it read {was}{then}, "
            "and no session with both versions has decided it since")


def alone_line(data):
    """A loss that only a session with both versions can end, and the newer one reads the old speed again without the other: whoever heard of the
    loss hears that, once."""
    items = told_alone(data)
    if not items:
        return ""
    c = max(items, key=lambda c: (c["line"]["family"] == data["subject"], abs(natural_change(*size_of(c["back"])))))
    row, more = c["row"], numbers(others(items, [c]))
    task = f" ({task_name(row['task'])})" if task_name(row["task"]) else ""
    return (f"{c['runtime']} {version_name(c['point']['engine'])} reads {number(c['metric'], c['value'])} {METRIC[c['metric']][1]} in {speed_name(c).lower()} with "
            f"{(row['model'] + ' ' + row['label']).strip()} on the {device(data, row['device'])}, {row['processor']}{task}: {alone_words(c)}.{_library(c)}"
            + (f" {plural(more, 'more number')} like this." if more else ""))


def down_again(data):
    """The losses that are there again after the newer version alone had read the old speed, without those that are told as confirmed or as waiting."""
    return [c for c in (*data["changes"]["still"], *data["changes"]["open"]) if c.get("down") and c["worse"] and not c["tell"]]


def down_line(data):
    """Whoever heard that a release alone is back at the old speed hears that it is not, once."""
    beside, gone = ([c for c in down_again(data) if c["past"] is side] for side in (False, True))
    return _joined(_still_line(data, beside, False), _gone_line(data, gone, False))


def confirmed(data):
    """The falls that an earlier run called after one session and that a second one, on another night, shows now."""
    return [c for c in data["changes"]["still"] if c["tell"]]


def confirmed_words(c):
    return f"{change_words(c['metric'], *size_of(c))}, confirmed by a second session"


def confirmed_line(data):
    """The answer of the second session, said once: whoever was told after the first one waits for it."""
    items = confirmed(data)
    if not items:
        return ""
    c = _largest(data, items)
    more, was = numbers(others(items, [c])), c["confirmed"]
    before, now = (natural_change(*size_of(x)) for x in (was, c))
    said = f" On {day(was['day'], short=True)} it was {abs(before):.0f} %." if abs(before - now) > SPREAD_FLAG else ""      # nights of different size
    if c.get("down"):
        said += fell_again(c)
    return f"Confirmed by a second session: {change_sentence(data, c, said)}" + (f" {plural(more, 'more number')} like this." if more else "")


def still_line(data, short=False):
    """What an earlier run said already, with no newer version out: what holds in this one too, and what this one did not measure side
    by side, as it was on the last day that had both versions. short: counted only."""
    items, gone = ([c for c in others(data["changes"]["still"], [*told_alone(data), *down_again(data)]) if not c["tell"] and c["past"] is side] for side in (False, True))
    return _joined(_still_line(data, items, short), _gone_line(data, gone, short or bool(items)))


def _gone_line(data, items, short):
    if not items:
        return ""
    if short:
        said = [("Worse when last measured side by side", [c for c in items if c["beside"] and not c["cut"] and "alone" not in c]),
                ("Waiting for a session with both versions", [c for c in items if (not c["beside"] or "alone" in c) and not c["cut"]]),
                ("Worse before the way of measuring changed", [c for c in items if c["cut"]])]
        return " ".join(f"{words}: {plural(numbers(some), 'number')} ({by_runtime(data, some)})." for words, some in said if some)
    c = _largest(data, items)
    more, now = others(items, [c]), c["line"]["current"]
    value = S.regression_value(S.later_answers(now) if c["answer"] == "later" else now, c["metric"])
    alone = f" Alone it read {number(c['metric'], value)} on {day(now['captured'], short=True)}." if value and not c["cut"] else ""
    if alone and "alone" in c:
        alone = alone[:-1] + f": back {old_speed(c['alone'])} since {day(c['alone']['since'], short=True)}, and no session with both versions has decided it since."
    if c.get("down"):
        alone = fell_again(c)
    head = (f"Worse until the way of measuring changed on {day(c['cut'], short=True)}, and the new numbers cannot show yet whether it still is" if c["cut"] else
            f"When last measured side by side, on {day(c['point']['captured'])}" if c["beside"] else
            f"{'Higher' if c['metric'] == 'mem_peak_mb' else 'Lower'} since {day(c['told'], short=True)}, until a session with both versions decides")
    return (f"{head}: {change_sentence(data, c, alone)}"
            + (f" {plural(numbers(more), 'more number')} {'was' if numbers(more) == 1 else 'were'} worse when last measured so ({by_runtime(data, more)})." if more else ""))


def _still_line(data, items, short):
    if not items:
        return ""
    if short:
        return f"Still worse, as an earlier run said: {plural(numbers(items), 'number')} ({by_runtime(data, items)})."
    c = _largest(data, items)
    head, more = "more memory" if c["metric"] == "mem_peak_mb" else "slower" if c["beside"] else "lower", others(items, [c])
    return (f"Still {head}: {change_sentence(data, c, fell_again(c) if c.get('down') else '')}"
            + (f" {plural(numbers(more), 'more number')} {'is' if numbers(more) == 1 else 'are'} still worse ({by_runtime(data, more)})." if more else ""))


def moved_line(data, items):
    """A build of one's own that lies lower or higher than the one of the run before."""
    if not items:
        return ""
    c = _largest(data, items)
    more = others(items, [c])
    return (f"{'Lower' if c['pct'] < 0 else 'Higher'} than in the run before: {change_sentence(data, c)}"
            + (f" {plural(numbers(more), 'more number')} like this." if more else ""))


def front_changes(data):
    """One sentence per switch. A change of file says nothing about a change of runtime speed."""
    if not any(row["older"] for rows in data["tables"].values() for row in rows):
        return {}
    previous = S.previous(data["lines"], data["last"], data["subject"])
    out = {}
    for key, rows in data["tables"].items():
        before = {row["model"]: row for row in previous.get(key, ())}
        for row in rows:
            old = before.get(row["model"])
            if not old:
                continue
            for rt in sorted(row["eligible"] & old["eligible"]):
                line = row["cells"][rt]
                one, two = [(x["stands"] or x)["current"] for x in (old["cells"][rt], line)]
                names = [S.file_title(x) for x in (old["cells"][rt], line)]
                if names[0] == names[1] or one["sha256"] and one["sha256"] == two["sha256"]:
                    continue
                out[id(S.own_number(line))] = f"The front file of {rt} {_row_where(data, row)} changed from {names[0]} to {names[1]}."
    return out


def other_files(data):
    """The numbers of the rows whose model file is another one than in the run before, without the rows whose two files a verdict names."""
    found = data["changes"]
    said = {id(c["line"]) for key in ("new", "still", "back", "open") for c in found[key] if c.get("file")}
    return [c for c in found["files"] if id(c["line"]) not in said]


def file_line(data, switches=()):
    """The rows whose model file is another one than in the run before: the largest fall or else the largest change with both numbers, the
    others counted."""
    items = [c for c in other_files(data) if id(c["line"]) not in switches]
    if not items:
        return ""
    c = max(items, key=lambda c: (c["tell"], c["line"]["family"] == data["subject"], c["pct"] < -SPREAD_FLAG, abs(c["pct"])))
    more = numbers(others(items, [c]))
    return f"The model file changed: {change_sentence(data, c)}" + (f" {plural(more, 'more number')} with another file than before." if more else "")


def other_archives(data, but=()):
    """Labels stay and the builds behind them change: {label: the build, the one of the run before, its day}, without the labels `but`."""
    out = {}
    for line in data["lines"]:
        new = line["current"]
        if line["own"] and line["own"] not in but and new["sitting"] in data["last"] and (before := before_run(line, data["last"])):
            old = before[-1]
            if old["engine"] != new["engine"] and (line["own"] not in out or old["time"] > out[line["own"]][2]):
                out[line["own"]] = version_name(new["engine"]), version_name(old["engine"]), old["time"], old["captured"]
    return {label: (new, old, seen) for label, (new, old, _, seen) in sorted(out.items())}


def archives_line(data, but=()):
    return " ".join(f"The own build {label} is another archive than on {day(seen)} ({new}, before {old})."
                    for label, (new, old, seen) in other_archives(data, but).items())


def own_lines(data):
    """A line for each build of one's own that got faster or slower than the release beside it, that moved since the run before, or that
    gave no number."""
    builds = collections.defaultdict(lambda: ([], []))
    for c in data["changes"]["new"]:
        if c["line"]["own"]:
            builds[c["line"]["own"]][0].append(c)
    for m in data["missing"]:
        if own_build(m["version"]):
            builds[own_build(m["version"])][1].append(m)
    moved = collections.defaultdict(list)
    for c in data["changes"]["moved"]:
        moved[c["line"]["own"]].append(c)
        builds[c["line"]["own"]]
    out, labels = [], {line["own"] for line in data["lines"] if line["own"]}
    for label, (items, lost) in sorted(builds.items()):
        worse, better = ([c for c in items if (c["pct"] < 0) is side] for side in (True, False))
        parts = [missing_words(data, lost)] if lost else []
        parts.append(change_line(data, worse, "worse"))
        parts.append(f"{plural(numbers(better), 'number')} got better ({by_runtime(data, better)})." if worse and better else change_line(data, better, "better"))
        parts += [moved_line(data, [c for c in moved[label] if (c["pct"] < 0) is side]) for side in (True, False)]
        parts.append(archives_line(data, labels - {label}))
        out.append(" ".join(filter(None, parts)))
    return out


def unlike_groups(data, items):
    """The numbers that cannot be compared with the version before, or with earlier runs of the same one, put together by version, device and
    reason: [(what, why, items)], the subject's own first, of these the newest version."""
    groups = collections.defaultdict(list)
    for c in items:
        what = (f"with {'earlier runs' if c['same'] else version_name(c['prev_engine'])}: {c['runtime']} {version_name(c['point']['engine'])} on the "
                f"{device(data, c['row']['device'])}, {c['row']['processor']}")
        groups[what, c["why"][0]].append(c)
    return sorted(((what, why, items) for (what, why), items in groups.items()),
                  key=lambda g: (g[2][0]["line"]["family"] != data["subject"],
                                 [-n for n in version_key(g[2][0]["point"]["engine"]) or ()], -len(g[2]), g[0]))


def unlike_line(data, same=False):
    """A version that nothing can be said about is named: silence would read as "nothing changed". A new one, or, with same, one whose earlier runs
    were measured in another way."""
    groups = unlike_groups(data, [c for c in data["changes"]["unlike"] if c["news"] and c["same"] is same])
    if not groups:
        return ""
    what, why, items = groups[0]
    rest = sum(len(found) for _, _, found in groups[1:])
    return (f"Not comparable {what}, {plural(len(items), 'number')}: {why}."
            + (f" The same goes for {plural(rest, 'more number')}; the page says why." if rest else ""))


def way_groups(data):
    """What the bench measures in a new way since the last run, put together by day and by what changed: [(the sentence, items)], the
    subject's own first, then the ones with the most numbers."""
    groups = collections.defaultdict(list)
    for c in data["changes"]["ways"]:
        groups[same_way.sentence(c["since"], c["found"])].append(c)
    return sorted(groups.items(), key=lambda g: (all(c["line"]["family"] != data["subject"] for c in g[1]), -len(g[1]), g[0]))


def ways_line(data):
    """The break is told once, in the run that made it: silence would read as "nothing changed". The task is named: the other tasks of a
    runtime may be measured as before, and are compared."""
    groups = way_groups(data)
    if not groups:
        return ""
    said, items = groups[0]
    rest = sum(len(found) for _, found in groups[1:])
    moved = [c["step"] | {k: c[k] for k in ("row", "runtime", "line")} for c in items if c["step"] and abs(c["step"]["pct"]) > SPREAD_FLAG]
    if moved:
        c = _largest(data, moved)
        more = numbers(others([x for _, found in groups for x in found], [c]))
        then, now = (f"{number(c['metric'], value)}{unit} ({day(point['captured'], short=True)})" for value, unit, point in (
            (c["prev_value"], f" {METRIC[c['metric']][1]}", c["prev"]), (c["value"], "", c["point"])))
        return (f"{c['runtime']} {version_name(c['point']['engine'])} {speed_name(c).lower()} {_row_where(data, c['row'])}: {then}, {now}, "
                f"{change_words(c['metric'], *size_of(c), beside=False)}; {lower(same_way.changes(c['prev'], c['point'], c['metric'])[0])}, so whether the runtime itself changed cannot be said."
                + (f" The same goes for {plural(more, 'more number')}; the page has them." if more else ""))
    where = collections.defaultdict(lambda: collections.defaultdict(list))        # runtime and processor -> task -> (device, model)
    for c in items:
        spot, row = where[f"{c['runtime']} on the {c['row']['processor']}"], c["row"]
        spot[task_name(row["task"]) or lower(task_words(row["task"])[0])].append((device(data, row["device"]), shown_model(row["model"])))
    models = lambda found: listing(sorted({m for _, m in found})) if len({m for _, m in found}) <= FEW else f"{len({m for _, m in found})} models"  # noqa: E731
    places = [f"{who_} of the {listing(sorted({d for d, _ in found}))} with {task} ({models(found)})"
              for who_, tasks in sorted(where.items(), key=lambda x: (not x[0].startswith(data["subject"] or "\n"), x[0])) for task, found in tasks.items()]
    named = listing(places) if len(places) <= FEW else f"{plural(len(items), 'number')} of {listing(sorted({c['runtime'] for c in items}))}"
    return f"{said} This holds for {named}" + (f"; {plural(rest, 'more number')} changed in another way, and the page says how." if rest else ".")


def versions(data, everyone=False):
    """The runtimes with a new version. In the text the subject's own stands in the first line already, but where a device has several, or
    where it only ran beside the one in use."""
    found, named, first = data["changes"]["versions"], [], [engine for engines in _engines(data).values() for engine in engines]
    everyone = everyone or bool(several_versions(data)) or any(rt == data["subject"] and not any(same_version(new, e) for e in first) for rt, new in found)
    for rt in sorted({rt for rt, _ in found if everyone or rt != data["subject"]}, key=lambda rt: (rt != data["subject"], rt)):
        new = [version for r, version in found if r == rt]
        old = {v for r, version in found if r == rt for v in found[r, version]} - set(new)
        named.append(f"{rt} {listing(_in_order(new))}" + (f" (before: {listing(_in_order(old))})" if old else ""))
    return f"New versions: {'; '.join(named)}." if named else ""


def _in_order(names):
    return sorted(names, key=lambda v: (version_key(v) or (), v))


def absent_line(data):
    """A device that the run before had and this one has not. Its part may still come: "yet"."""
    if not data["absent"]:
        return ""
    names = [f"the {device(data, ident)}" if whole else f"the list {listed} on the {device(data, ident)}" for ident, listed, _, _, whole in data["absent"]]
    return f"Nothing yet in this run from {listing(dict.fromkeys(names))}, unlike the run of {day(max(seen for _, _, _, seen, _ in data['absent']))}."


def not_run(data):
    """Builds of one's own have their own lines. A limit is named separately."""
    missing = [m for m in data["missing"] if not own_build(m["version"])]
    return _joined(absent_line(data), missing_words(data, missing), cut_line(data))


def missing_words(data, missing, details=True):
    """Group the rows sent by device and runtime. Keep a lone row's model and version."""
    rows = [m for m in missing if not m["cut"]]
    sent = [m for m in rows if not m["never"] and not m["skipped"]]
    left = sum(m["never"] for m in rows)
    skipped = len(rows) - left - len(sent)
    words = []
    if sent:
        words.append(f"{plural(len(sent), 'sent row')} gave no number.")
    if details and sent:
        groups = collections.defaultdict(list)
        for m in sent:
            groups[m["device"], m["runtime"]].append(m)
        for (ident, runtime), group in sorted(groups.items(), key=lambda pair: -len(pair[1])):
            example = next((m for m in group if m["version"]), None)
            why = example["why"] if example else collections.Counter(m["why"] for m in group).most_common(1)[0][0]
            if why.startswith("runtime=") and why.endswith(" not_available"):
                why = "the runtime was unavailable"
            where = _row_words(data, group[0]) if len(sent) == 1 else f"{runtime} on the {device(data, ident)}, {plural(len(group), 'row')}"
            if example and len(sent) > 1:
                where = f"{plural(len(group), 'row')} including {_row_words(data, example)}"
            words.append(f"{where}: {why.rstrip('.')}.")
    if left:
        words.append(f"The plan left out {plural(left, 'row')}.")
    if details and skipped == 1:
        row = next(m for m in rows if m["skipped"] and not m["never"])
        words.append(f"Skipped {_row_words(data, row)}: {row['why']}.")
    elif skipped:
        words.append(f"{plural(skipped, 'row')} {'was' if skipped == 1 else 'were'} skipped.")
    return " ".join(words)


def cut_line(data, most=4):
    """What a limit left out of the last run, a sentence for each limit, each thing once with its devices; `most` names, the page has them all.
    The limits of a week on a Mac are of that Mac alone, so it stands once, before them."""
    limits = collections.defaultdict(lambda: collections.defaultdict(dict))
    for m in data["missing"]:
        if m["cut"] and not own_build(m["version"]):
            where = device(data, m["device"])
            limits[m["cut"], where if m["cut"].endswith(" a week") else ""][cut_name(m)][where] = None
    said = []
    for (limit, where), found in limits.items():
        names = list(found) if where else [f"{what} on the {listing(devices)}" for what, devices in found.items()]
        rest = f", and {len(names) - most} more" if len(names) > most else ""
        said.append(f"Not measured in the last run{' on the ' + where if where else ''}, {limit}: {', '.join(names[:most])}{rest}.")
    return " ".join(said)


def _row_words(data, m):
    task = f" ({task_name(m['task'])})" if task_name(m["task"]) else ""
    return f"{with_version(m)} with {(shown_model(m['model']) + ' ' + m.get('label', '')).strip()} on the {device(data, m['device'])}, {processor_of(m)}{task}"


def failed_words(m):
    """'2 of 3 runs (exit code 139)'"""
    return f"{m['failed']} of {plural(m['runs'], 'run')}" + (f" (exit code {listing(map(str, m['codes']))})" if m["codes"] else "")


def failed_line(data, tell):
    """Runs that ended with an error where others of the version gave the number: the first with its count. tell: the line where somebody gets a
    message for the first of them, which then leads the text, or the one where nobody does."""
    found = data["failed_runs"]
    if not found or found[0]["tell"] is not tell:
        return ""
    first = found[0]
    return (f"Some runs ended with an error: {_row_words(data, first)}, {failed_words(first)}."
            + (f" {plural(len(found) - 1, 'more row')} had such runs." if len(found) > 1 else ""))


def empty_reason(data):
    """Why there is no number at all, for the text and the page."""
    folder = data["folder"]
    if files := len(folder.broken) + len(folder.unusable):
        return f"No number yet: none of the {files} record files in this folder has a number that can be used."
    if folder.other_tasks:
        return "No number yet: the records in this folder are of tasks this page does not show."
    if folder.skipped or folder.failed or data["missing"]:
        return "No number yet: every row was skipped or stopped."
    return "No number yet: this folder has no records."


# ---------------------------------------------------------------- changes.json

def against(data, old, asked=""):
    """What ./bench regress says below the text, for one version against the version `old` -> (its lines, the same for changes.json)."""
    wrong, times, alone = broken(data, old, asked), first_tokens(data), without_older(data, old)
    lines = [f"{data['subject']} failed in {plural(len(wrong), 'place')} (exit code 1):", *(f"  {where}: {why}" for where, why in wrong)] if wrong else []
    if alone:
        lines.append(f"No number of {version_name(old)} to compare with in {plural(len(alone), 'row')}: {alone[0]}" + (f", and {len(alone) - 1} more." if alone[1:] else "."))
    if times:
        lines += ["Time to the first token, no verdict:", *(f"  {where}: {number('ttft_ms', t['before'])} ms with {t['version_before']}, "
                                                            f"{number('ttft_ms', t['now'])} ms with {t['version']}"
                                                            + f" (both {AS_REPORTED.get(data['subject'], BY_ITS_CLOCK)})" * t["as_reported"] for where, t in times)]
    return "".join(line + "\n" for line in lines), {"failed": [{"row": where, "reason": why} for where, why in wrong], "without_older": alone,
                                                    "first_token_ms": [{"row": where, **t} for where, t in times],
                                                    # a fall that an earlier run told already is no news for a chat, and it is an answer here
                                                    "changed": any(not c["past"] for c in (*data["changes"]["new"], *data["changes"]["still"]))}


def under_test(data, old=None):
    """-> a test of a row of the last run: is it one of the version under test? That is the newest one of each device, and a build of one's
    own. A row without a record may not name its version: then it is the pinned one, which is the older one where the list has a beside=
    line of this runtime and that names another version than `old`."""
    subject, here = data["subject"], versions_here(data["folder"], data["last"], data["subject"])

    def test(m):
        if m["family"] != subject:
            return False
        if not m["version"]:
            beside = {c["opts"]["beside"] for name in data["last"] for c in data["folder"].planned.get(name, ())
                      if c["opts"].get("beside") and runtime_of(c["platform"], c["arm"])[0] == subject}
            return not beside or any(same_version(old, version) for version in beside)
        top = newest(here.get(m["device"], ()))
        return not (top and version_key(m["version"]) and version_key(m["version"]) < version_key(top))
    return test


def broken(data, old, asked=""):
    """[(row, what is wrong)] of the version under test: a row without a number that was started, runs that ended with an error, replies
    that fail the text check, unless those of the older version do too. asked: the version that the run was made for; a run without a
    record of it says nothing about it."""
    subject, tested = data["subject"], under_test(data, old)
    found = set().union(*versions_here(data["folder"], data["last"], subject).values())
    if asked and not any(same_version(asked, v) for v in found):
        return [(f"{subject} {asked}", f"no run of it is here, the versions are {listing(sorted(map(version_name, found))) or 'none'}")]
    out = [(_row_words(data, m), m["why"]) for m in data["missing"] if tested(m) and not (m["never"] or m["cut"] or m["skipped"])]
    out += [(_row_words(data, m), f"{failed_words(m)} ended with an error") for m in data["failed_runs"] if tested(m)]
    lines = [(line, row) for line, row in _measured(data) if tested(row)]
    for line, row in lines:
        before = [step["prev"] for steps in line["steps"].values() for step in steps]
        if (words := told_words(line["current"]["rows"])) and not (before and all(told_words(p["rows"]) for p in before)):
            out.append((_row_words(data, row), words))
    if not out and not any(line["current"]["decode_tps"] or line["current"]["prefill_tps"] for line, _ in lines):
        out.append((subject, "no number of it in this run"))
    return out


def _as_measured(data):
    """The lines with the version that the last run measured, also where a newer one is on record (standings.as_measured)."""
    return [line["older"] or line for line in data["lines"]]


def _labels(data):
    """The folded files keep their names in reports against a chosen version too."""
    return {id(line["older"] or line): other["label"] for rows in data["tables"].values() for row in rows
            for other in row.get("files", ()) for line in other["cells"].values()}


def _measured(data):
    """[(line, its row as news.missing names one)] of what the last run measured."""
    labels = _labels(data)
    return [(line, {**{k: line[k] for k in ("device", "runtime", "processor", "task", "family")}, "version": line["current"]["engine"],
                    "model": model_name(line["current"]["model_id"], line["current"]["file"]), "label": labels.get(id(line), "")})
            for line in _as_measured(data) if line["current"]["sitting"] in data["last"]]


def without_older(data, old):
    """The rows of the version under test that no run of `old` has a number of."""
    tested = under_test(data, old)
    return sorted(_row_words(data, row) for line, row in _measured(data) if tested(row) and not line["own"] and not same_version(row["version"], old)
                  and (line["current"]["decode_tps"] or line["current"]["prefill_tps"])
                  and not any(same_version(p["engine"], old) and (p["decode_tps"] or p["prefill_tps"]) for p in line["every"]))


# Of two numbers that leave out what the tables add to them: LiteRT-LM prints its own, and on Android other clocks start late (prompt_clock.first_token_columns)
AS_REPORTED, BY_ITS_CLOCK = {"LiteRT-LM": "as LiteRT-LM reports it"}, "by a clock that starts after the question was handed over"


def by_one_clock(old, new):
    """((the time to the first token in ms of the one point, of the other), are both the numbers of the runtime's own record). The tables show the measured time where the log has the
    first step (prompt_clock.first_token_columns), and older releases of LiteRT-LM have none on record. Beside such a release both are the reported ones: a measured one next to them is
    longer by that step, which no release changed. So are two estimates with the first step of other runs: each can take its step from another kind of
    run (prompt_clock.HOW), and that is no change of the release. None where the two points share no clock."""
    kinds = set()
    for point in (old, new):
        rows = [r for r in point["rows"] if r["ttft_ms"]]
        clock = judge.prompt_clock.clock_of(max(rows, key=lambda r: r["timestamp"]))       # as render_leaderboard.arm_row picks it
        kinds |= {(clock, r["ttft_how"], r["ttft_ms"] == r["ttft_engine_ms"], bool(r["ttft_engine_ms"])) for r in rows if judge.prompt_clock.clock_of(r) == clock}
    if len(kinds) == 1 and not any((how, its_own) == (judge.prompt_clock.ESTIMATE, False) for _, how, its_own, _ in kinds):
        return (old["ttft_ms"], new["ttft_ms"]), False
    if not all(reported for *_, reported in kinds):
        return None
    return tuple(S.make_point(p["sitting"], p["engine"], list(map(judge.prompt_clock.by_the_engine, p["rows"])), p.get("answer") == "later")["ttft_ms"] for p in (old, new)), True


def first_tokens(data):
    """[(row, {before, version_before, now, version, as_reported})] in ms, of each row that the last run compares with an older version. No rule judges it."""
    out, labels = [], _labels(data)
    for line in _as_measured(data):
        steps = [step for metric in S.SPEEDS for step in line["steps"][metric][:1] if step["verdict"] != "unlike" and step["point"]["sitting"] in data["last"]]
        old, new = (steps[0]["prev"], steps[0]["point"]) if steps else (None, None)
        if line["family"] == data["subject"] and steps and old["ttft_ms"] and new["ttft_ms"] and (read := by_one_clock(old, new)):
            (before, now), reported = read
            row = {**{k: line[k] for k in ("device", "runtime", "processor", "task")}, "version": "", "model": model_name(new["model_id"], new["file"]), "label": labels.get(id(line), "")}
            out.append((_row_words(data, row) + (f", {ANSWERS[steps[0]['answer']]}" if steps[0]["answer"] else ""),
                        {"before": round(before, 1), "version_before": version_name(old["engine"]), "now": round(now, 1),
                         "version": version_name(new["engine"]), "as_reported": reported}))
    return sorted(out, key=lambda item: item[0])


def changes(data):
    found = data["changes"] if data["lines"] else {
        "new": [], "still": [], "back": [], "alone": [], "down": [], "open": [], "moved": [], "first_only": [], "files": [], "few": [], "unlike": [], "ways": [], "updates": [], "gaps": [], "unsure": 0, "versions": {}}
    runs = {str(data["folder"].sessions[n].get("run")) for n in data["last"] if data["folder"].sessions.get(n, {}).get("run")}
    return {"schema": "bench-changes.v1", "run": max(runs) if runs else None, "subject": data["subject"],
            "first_day": data["first_day"], "last_day": data["last_day"], "sittings": sorted(data["last"]),
            "next_session": data["next_session"] or None,
            "tell": any(c["tell"] for c in (*found["open"], *found["still"], *found["back"], *found["alone"], *found["down"], *found["moved"], *found["files"], *data["failed_runs"])),
            "changed": bool(found["new"]), "cells": [_cell(data, c) for c in found["new"]],
            "open": [{**_cell(data, c), "tell": c["tell"], **({"said": not_decided(data, c)} if c["tell"] else {})}
                     for c in found["open"]], "gaps": [_gap(data, g) for g in found["gaps"]],
            "still": [{**_cell(data, c), "tell": c["tell"], **({"said": confirmed_words(c)} if c["tell"] else {})} for c in found["still"]],
            "back": [{**_cell(data, c), "tell": c["tell"], "said": was_words(c), "was": c["back"]} for c in found["back"]],
            "back_alone": [{**_cell(data, c), "tell": c["tell"], "said": alone_words(c), "since": c["since"], "was": c["back"],
                            "row": next((one["line"] for one in lines_behind(data["folder"], c["point"]) if "beside" not in one["opts"]), None)} for c in found["alone"]],
            "slower_again": [{**_cell(data, c), "tell": c["tell"], "said": down_words({**c, "down": c}), "had_read": c["was"]} for c in found["down"]],
            "moved": [{**_cell(data, c), "tell": c["tell"]} for c in found["moved"]],
            "cannot_tell": [{**{k: v for k, v in _cell(data, c).items() if k not in ("direction", "worse")}, "runs_needed": c["need"]} for c in found["few"]],
            "first_answer_only": [_cell(data, c) for c in found["first_only"]],
            "other_files": [{**_cell(data, c), "tell": c["tell"]} for c in found["files"]],
            "other_archives": [{"own_build": label, "build": new, "before": old, "seen_on": seen} for label, (new, old, seen) in other_archives(data).items()],
            "unknown_files": dict(zip(("files", "not_compared"), unknown_files(data) if data["lines"] else (0, 0))),
            "not_comparable": [{k: v for k, v in _cell(data, c).items() if k not in ("direction", "worse", "change_pct")} for c in found["unlike"]],
            "not_counted": [{"metric": metric, "sitting": point["sitting"], "why": why, "cell": list_row(data["folder"], line, point)}
                            for line in data["lines"] for metric, point, why in not_counted(line, data["last"])],
            "new_way": [{**_where(data, c["row"]), "runtime": c["runtime"], "metric": c["metric"], "since": c["since"], "changed": c["found"]}
                        for c in found["ways"]],
            "new_versions": [{"runtime": rt, "version": new, "before": sorted(old)} for (rt, new), old in sorted(found["versions"].items())],
            "without_number": [{"device": m["device"], "device_name": _plain_name(data, m["device"]),
                                "processor": m["processor"] or None, "model": (m["model"] + " " + m["label"]).strip(), "file": m["file"] or None,
                                "task": m["task"], "runtime": m["runtime"],
                                "version": version_name(m["version"]) if m["version"] else None, "own_build": own_build(m["version"]) or None,
                                "sitting": m["sitting"], "reason": m["why"], "never": m["never"]} for m in data["missing"]],
            "failed_runs": [{"device": m["device"], "device_name": _plain_name(data, m["device"]), "processor": m["processor"] or None,
                             "model": m["model"], "task": m["task"], "runtime": m["runtime"], "version": version_name(m["version"]),
                             "own_build": own_build(m["version"]) or None, "sitting": m["sitting"], "runs": m["runs"], "failed": m["failed"],
                             "exit_codes": m["codes"], "tell": m["tell"]} for m in data["failed_runs"]],
            "absent": [{"device": ident, "device_name": _plain_name(data, ident), "list": listed, "seen_in_run": run, "seen_on": seen}
                       for ident, listed, run, seen, _ in data["absent"]]}


def falls(data):
    """The losses that a session with both versions has to settle (news.open_falls), for the program that plans it. Every one of them is in the
    list, whether the last run measured its row or not. `id` stays the same from run to run until the loss is settled."""
    folder, out = data["folder"], []
    for f in open_falls(data):
        step, line, metric = f["step"], f["line"], f["metric"]
        old, fell, new = step["prev"], step["point"], f["point"]

        def side(p):
            return {"engine": p["engine"], "value": S.regression_value(p, metric), "day": p["captured"], "sitting": p["sitting"]}
        place = [line["device"], line["arm"], new["model_id"], line["file"], line["task"], line["context"], metric]
        c = {**step, "row": f["row"], "line": line, "runtime": next(rt for rt, one in f["row"]["cells"].items() if S.own_number(one) is line)}
        out.append({"id": " | ".join(map(str, (*place, f["older"], f["told"]))),
                    **dict(zip(("device", "arm", "model_id", "file", "task", "context", "metric"), place)),
                    "device_name": _plain_name(data, line["device"]), "device_key": (folder.sessions.get(new["sitting"]) or {}).get("device_key"),
                    "cell": list_row(folder, line, new), "older": side(old), "newer": side(new), "fell": side(fell),
                    "change_pct": round(natural_change(*size_of(c)), 1), "sha256": {"older": old["sha256"] or "not on record", "newer": new["sha256"] or "not on record"},
                    "nights": {"older": nights_of(line, f["older"], metric), "newer": nights_of(line, f["newer"], metric)},
                    "sessions_with_both": f["pairs"], "alone": f["alone"], "measured_in_another_way_since": f["cut"], "told": f["told"], "why": step["why"],
                    "said": change_sentence(data, c)})
    return {"schema": "bench-open-falls.v1", "subject": data["subject"], "last_day": data["last_day"], "falls": out}


def _plain_name(data, ident):
    return device_name(ident, data["folder"].named())[0]


def _where(data, row):
    return {"device": row["device"], "device_name": _plain_name(data, row["device"]),
            "processor": row["processor"], "model": (row["model"] + " " + row["label"]).strip(), "task": row["task"]}


def _cell(data, c):
    def side(point, runs):
        engine = point.get("ran", point["engine"])       # two model files (news._files) ran on one version
        return {"value": round(point[c["metric"]], 2), "version": version_name(engine), "engine": engine, "day": point["captured"],
                "sitting": point["sitting"], "runs": runs, **({"file": point["file"], "sha256": point["of"]} if "of" in point else {})}
    apart = "on different days" if c["prev"]["captured"] != c["point"]["captured"] else "on one day, not side by side"
    words = ("more memory", "less memory") if c["metric"] == "mem_peak_mb" else (
        ("slower", "faster") if c["beside"] and c["verdict"] in CALLED else ("lower", "higher"))
    return {**_where(data, c["row"]), "runtime": c["runtime"], "metric": c["metric"], "direction": words[c["pct"] > 0],
            "worse": c["worse"], "before": side(c["prev"], c["runs"][0]), "now": side(c["point"], c["runs"][1]),
            "change_pct": round(natural_change(*size_of(c)), 1), "pairs": c["pairs"],
            "measured": "side by side" if c["beside"] else "one version, run after run" if c["same"] else apart, "times": c["times"],
            "limit_pct": None if c["limit"] is None else round(c["limit"], 1),
            "usual_spread_pct": None if c["spread"] is None else round(c["spread"], 1), "why_open": c["why"],
            "in_this_run": not c["past"], **({"measured_in_another_way_since": c["cut"]} if c["cut"] else {}), **({"recovered": c["recovered"]} if c.get("recovered") and c["pct"] < 0 else {}), "answer": c["answer"] or None, "own_build": c["line"]["own"] or None, "cell": list_row(data["folder"], c["line"], c["point"])}


def _gap(data, g):
    def side(points):
        return dict(zip((g["one"], g["other"]), (round(p[g["metric"]], 2) for p in points)))
    return {**_where(data, g["row"]), "runtime": g["one"], "rival": g["other"], "metric": g["metric"], "was": g["was"], "is": g["is"],
            "before_pct": round(g["before_pct"], 1), "now_pct": round(g["now_pct"], 1), "before": side(g["before"]),
            "now": side(g["now"]), "grew": g["grew"], "moved": list(g["steps"]), "said": standing_words(g)}
