"""The words the page and the short text share: numbers, dates, comparisons, reasons, tasks."""
import datetime
import re
import statistics

import changed
import lab_pairs
from bench_common import TEXT_KINDS
from names import own_build, version_name
from regression_rule import MIN_SPREAD_SAMPLES, SPREAD_FLAG
from render_leaderboard import START_DROP
from standings import HEAD_TASK, HIGHER, number_decimals

# metric: name, unit, unit in a narrow column
METRIC = {"decode_tps": ("Decode", "tokens per second", "tok/s"), "prefill_tps": ("Prompt speed", "tokens per second", "tok/s"),
          "ttft_ms": ("First token", "ms", "ms"), "mem_peak_mb": ("Peak memory", "MB", "MB")}


def number(metric, value):
    if value is None:
        return "—"
    if number_decimals(metric, value) == 0:
        return f"{value:,.0f}"
    return f"{value:.1f}"


def plural(count, noun):
    return f"{count:,} {noun}" + ("" if count == 1 else "s")


def listing(names):
    names = list(names)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def sentence(text):
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def lower(text):
    return text[:1].lower() + text[1:]


def day(date, short=False):
    d = datetime.date.fromisoformat(date[:10])
    return f"{d.day} {d:%b}" if short else f"{d.day} {d:%B} {d.year}"


def days(first, last):
    """One day or a range, each part of the date said once."""
    a, b = datetime.date.fromisoformat(first), datetime.date.fromisoformat(last)
    if a == b:
        return day(last)
    if a.year != b.year:
        return f"{day(first)} to {day(last)}"
    return f"{a.day}{'' if a.month == b.month else f' {a:%B}'} to {day(last)}"


# ---------------------------------------------------------------- comparisons

ANSWERS = {"first": "the first answer after the start", "later": "the later answers"}     # what was timed, where a reader has to know it


def speed_name(step):
    """'Prompt speed', or 'Prompt speed of the first answer after the start' where both versions were timed on that one."""
    return METRIC[step["metric"]][0] + (f" of {ANSWERS[step['answer']]}" if step["answer"] else "")


def natural_change(before, now):
    return (now / before - 1) * 100


def size_of(c):
    """What a change is worded by: the two numbers, or, where the launches were read pair by pair, the middle pair's ratio."""
    return (1, c["ratio"]) if c.get("ratio") else (c["prev_value"], c["value"])


def change_words(metric, before, now, short=False, beside=True, few=False):
    """'21 % slower', '1.9 times as fast', '17 % more peak memory'; short for a cell. A version is called slower or faster only
    when both were measured side by side; else its number is lower or higher. few: too few runs to say that nothing changed."""
    pct = natural_change(before, now)
    if not short and not round(pct):
        return "about the same" if few else "no change"
    if metric == "mem_peak_mb":
        word = "more" if pct > 0 else "less"
        return f"{abs(pct):.0f} % {word} peak memory"
    if metric == "ttft_ms":
        return f"{abs(pct):.0f} % {'later' if pct > 0 else 'sooner'}"
    if pct >= 100:
        return f"{1 + pct / 100:.1f}×" if short else f"{1 + pct / 100:.1f} times as {'fast' if beside else 'high'}"
    return f"{abs(pct):.0f} %" if short else f"{abs(pct):.0f} % {('faster' if beside else 'higher') if pct > 0 else 'slower' if beside else 'lower'}"


def when(moment):
    """'30 December 2026', with the hour where one is given: '30 December 2026, 09:05 UTC'."""
    if "T" not in moment:
        return day(moment)
    at = datetime.datetime.fromisoformat(moment.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
    return f"{day(at.date().isoformat())}, {at:%H:%M} UTC"


def not_decided_yet(c, next_session):
    """What only a second session can decide. It is told at once, and never called slower or faster."""
    same = f" ({c['pairs']['counted']} of {c['pairs']['counted']} pairs the same way)" if c.get("pairs") else ""
    seen = "one session" if c["waits"] == 1 else f"{c['waits']} sessions" + ("" if c["times"] > 1 else f" less than {changed.NEW_NIGHT} hours apart")
    return (f"not decided yet: {change_words(c['metric'], *size_of(c), beside=False)} in {seen}{same}; "
            + (f"the next session is {when(next_session)}" if next_session else "no session is planned"))


def down_words(c):
    """A loss that was heard of last as over, read by the newer version alone, and that is there again (news._told_alone): 'alone it had read 101 on 23
    Dec', and where it is this version alone again 'alone it read 62.0 on 30 Dec, after 101 on 23 Dec'."""
    now, was = c["down"], c["down"]["was"]
    read = f"{number(c['metric'], was['value'])} on {day(was['day'], short=True)}"
    return f"alone it had read {read}" if now["beside"] else f"alone it read {number(c['metric'], now['value'])} on {day(now['point']['captured'], short=True)}, after {read}"


def recovered(c):
    """A fall that is told again: the day on which the one before it was over, or what the newer version alone had read."""
    if c.get("down"):
        return down_words(c)
    return f"it had recovered on {day(c['recovered'], short=True)}" if c.get("recovered") and c["pct"] < 0 else ""


def how_measured(step):
    """How the two versions of a step met."""
    if step["same"]:
        return f"the same version, {plural(step['times'], 'run')} in a row"
    if not step["beside"]:
        return "measured on different days" if step["prev"]["captured"] != step["point"]["captured"] else "measured on one day, but not side by side"
    if step["why"]:    # it says itself how many sessions there are
        return "measured side by side"
    # the percent of all pairs together stands beside the speeds of one session
    middle = f", {abs(step['pct']):.0f} % in the middle one of {step['pairs']['counted']} pairs of launches" if "one_way" in (step["pairs"] or {}) else ""
    return f"measured side by side, {changed.ONE_NIGHT_WORDS if step['times'] == 1 else sessions(step['times'])}{middle}"


def sessions(times):
    """'in 2 sessions at least 12 hours apart': one session alone calls no change for good."""
    return f"in {times} sessions at least {changed.NEW_NIGHT} hours apart"


def standing_words(g):
    """'B became faster: A is now behind B'. First whose own number changed: a runtime that stood still did
    not fall behind by itself."""
    who = listing(f"{rt} " + (f"became {step['verdict']}" if step["beside"] else f"has a {'higher' if step['verdict'] == 'faster' else 'lower'} number")
                  for rt, step in g["steps"].items())
    before, now, one, other = g["was"], g["is"], g["one"], g["other"]
    if now == "level":
        return f"{who}: {one} and {other} are " + ("still" if before == "level" else "now") + " level"
    side = "ahead of" if now == "ahead" else "behind"
    if before != now:
        return f"{who}: {one} is now {side} {other}"
    return f"{who}: {one} is " + (f"further {side} {other}" if g["grew"] == (now == "behind") else f"still {side} {other}, by less")


def processor_of(m):
    """The processor of a row without a number; the line about it may name the runtime alone (news._arms)."""
    return m["processor"] or "processor not recorded"


def with_version(m):
    """The runtime of a row without a number, with its version where news.missing names one."""
    if own_build(m["version"]):
        return f"{m['runtime']} (own build {own_build(m['version'])})"
    return f"{m['runtime']} {version_name(m['version'])}" if m["version"] else m["runtime"]


def limit_of(why):
    """The limit that left a row out, as a reader names it, else "": the money of a cloud week (scripts/cloud_week/cloud.py, OVER), the files or the hours
    of a week on a Mac of one's own (this_mac.py, cut)."""
    if why.startswith("over the limit"):
        return why.removesuffix(" by the estimate")
    found = re.match(r"left out: .* do not fit into what is left of the (\S+) (GB|hours) of a week", why)
    return f"over the limit of {found[1]} {'GB of files' if found[2] == 'GB' else 'hours'} a week" if found else ""


def who(c):
    """The runtime of a change, with its version where two model files are compared on a release that is not the newest one here (news._files)."""
    ran = c["point"].get("ran")
    return f"{c['runtime']} {version_name(ran)}" if ran and ran != c["line"]["current"]["engine"] else c["runtime"]


def cut_name(m):
    """What the limit left out, as a reader names it: a model, a version of a runtime with it, or the model with other files (its second job).
    The model has the bits or the name of its file behind it where the run has a number of it from another file (label)."""
    model = f"{m['model']} {m['label']}".strip()
    return f"{m['model']} with each runtime's own file" if m["second"] else f"{with_version(m)} with {model}" if m["version"] else model


def few_runs(count):
    """', 1 run' beside a number that rests on fewer runs than a verdict takes, else ''. 0 = its single runs are not known."""
    return "" if count >= changed.MIN_RUNS or not count else f", {plural(count, 'run')}"


def too_few(runs, need):
    """'cannot tell: 2 runs a side, 3 are needed': such a pair says neither that a number changed nor that it did not. 0 = its single runs are not known."""
    old, new = runs
    if not old or not new:
        return "cannot tell: the single runs are not on record"
    return f"cannot tell: {plural(old, 'run')} a side, {need} are needed" if old == new else f"cannot tell: {old} and {plural(new, 'run')}, {need} a side are needed"


SHORT_RULE = (f"A version is called faster or slower, or its memory more or less, only when the change is larger than one version alone moves there, and was "
              f"seen on {changed.COUNTED[changed.NIGHTS_EACH]} nights of each version, {changed.NEW_NIGHT} hours or more apart, or with both versions run in turn in one session. On the bench's own phones it "
              f"is also called where enough pairs of launches from two sessions point one way, the middle one by more than {changed.SIGNS:g} %. A move of more "
              f"than {SPREAD_FLAG:g} % that is not called stands here with both numbers and the reason.")
PAIRS_RULE = (f"Two versions in turns on the bench's own phones, launch beside launch: a change is also what {changed.SIGNS_ALL} pairs of launches from two sessions "
              f"at least {changed.NEW_NIGHT} hours apart show when all of them point the same way and the middle one is more than {changed.SIGNS:g} % apart. At the third session one "
              f"of {changed.SIGNS_BUT_ONE} may point the other way; after that there is no order, and a change is taken back when no more than half of {changed.SIGNS_ALL} pairs or more from two "
              f"later sessions point its way. Every second pair begins with the other version. A phone is "
              f"read this way once launches of one version have shown there, over {changed.LEAN_NIGHTS} nights, that they do not point one way by themselves. Where the two "
              f"versions start from unlike folders on the phone, one version has to have shown first that this makes less than {changed.FOLDER:g} % of difference.")


def rule_sentences():
    """How it is decided that a version changed a number, one sentence for each way of measuring."""
    return (f"Two versions measured side by side, in turns on one device: every run of one is faster than every run of the other, and the "
            f"middle values are more than {changed.ONE_NIGHT:g} % apart, or more where one version alone moves more on that device. A session is one set of "
            f"runs. With several, the two newest that show anything decide, two sets of runs at least {changed.NEW_NIGHT} hours apart: {changed.MORE_NIGHTS:g} % on each of them "
            f"are enough, or as much as one version alone moves on that device where that is over {changed.RESTLESS:g} %; a newer one that shows "
            f"the same speed takes an older change back, and one whose runs overlap further apart than that shows nothing. A device without "
            f"enough history takes the largest limit of the others for one session. A rise and the fall that takes it "
            f"back are the same move, so a "
            f"fall counts from a smaller percentage than a rise. Where one version alone has doubled or halved, one session decides nothing. "
            f"What only a second session can decide is told at once, as not decided yet, when it is a fall of more than {SPREAD_FLAG:g} %; a rise, "
            f"and every move of another runtime where the page takes the side of one, from {changed.JUMP:g} % on. The two numbers only set when somebody "
            f"is told: whether a number changed is decided alike for every runtime and both directions. On an iPhone the "
            f"second of two launches runs on the warmer phone, so a speed counts as changed there only when each version has run first.",
            f"The processor of a phone in a device lab is slowed down while it runs, and not by the same amount every time: one session there is "
            f"told, and called nothing. Where the two versions ran in turns, each launch is held only against the one beside it that started at "
            f"the same clocks. At least {lab_pairs.MIN_PAIRS} such pairs, all the same way, the middle one more than {lab_pairs.APART:g} % apart, show a "
            f"difference; a middle one within {lab_pairs.APART:g} % shows the same speed. The two newest sessions that show anything, two sets of runs at "
            f"least {changed.NEW_NIGHT} hours apart, have to show the same difference, so a newer one that shows the same speed takes it back. Fewer "
            f"pairs, or pairs far apart in both directions, show nothing.",
            PAIRS_RULE,
            f"Two versions measured on different days: the number moved by more than {SPREAD_FLAG:g} % and by more than repeats of one version "
            f"usually differ on that row (of 4 to 9 repeats the second-largest difference, of 10 or more the one that 90 % stay under; with "
            f"fewer than {MIN_SPREAD_SAMPLES}, the repeats of the same device and task). Both versions have {changed.MIN_RUNS} runs or more (with "
            f"fewer, only a change that two runs of one version hardly ever show counts), the runs "
            f"of the two do not overlap, and every number of the newest {changed.COUNTED[changed.NIGHTS_READ]} nights of the one lies more than {SPREAD_FLAG:g} % beyond every one of the "
            f"other, with {changed.COUNTED[changed.NIGHTS_EACH]} nights or more on each side. After one night it is told as not confirmed, with both dates. A session with both "
            f"versions side by side decides it, too.",
            f"One version against its own earlier runs: a speed has fallen when it lies below more than half of them, by more than one version "
            f"moves on that device by itself, or by a third; for two runs in a row half is enough where the run right before them is one of these; each run with two launches or more, and none of them overlapping. The first such run "
            f"is told as not decided yet; the second one, at least {changed.NEW_NIGHT} hours later and with {changed.MIN_RUNS} launches a side, makes it slower. A rise of the same "
            f"version is not told.",
            f"With fewer runs than {changed.MIN_RUNS} a side for two versions, or two a side for one version against itself, nobody can tell "
            "whether a number changed, and the page says so.",
            "The first answer after a program starts holds work that is done once per start, so it is compared with another first answer only. "
            f"Side by side, one session of it is told as not decided yet, however large the change, and a second one in the same direction, at least "
            f"{changed.NEW_NIGHT} hours later, makes it one. Where both versions gave later answers too, those are compared instead; a fall of the first ones alone, in "
            "two such sessions, is named and is no change. Between two days a first answer decides nothing.",
            f"A phone's CPU: a change of a speed is called only when every run of both versions started with the clock at {100 - START_DROP} % of its "
            "maximum or more. A phone of a device lab holds the clock down; there it has to be the same clock for both. An iPhone shows no "
            "clock; there the phone has to be cool at every start.")


def pass_words(text, means=()):
    """bench_pass of a record in a sentence: a program's own speed test repeats itself within one run, and one repetition
    is the number (build_summary). means: the speeds ("prefill", "decode") of which the record itself holds the mean, so that a
    reader who opens it finds other values (records.means_held)."""
    found = dict(re.findall(r"(prefill|decode) (\d+ of \d+)", text))
    middle = {speed: f"{first} to {last}" for speed, first, last in re.findall(r"(prefill|decode) middle of (\d+) to (\d+) of", text)}
    if max(len(found), len(middle)) < 2:
        return f"The program repeats its test within a run; read here: {text.replace('prefill', 'prompt speed')}."
    other = "" if not means else "; the two speeds in the record are the means of all of them" if len(means) == 2 else (
        f"; {'the prompt speed' if 'prefill' in means else 'decode'} in the record is the mean of all of them")
    if len(middle) == 2:
        return (f"The program repeats its test within a run. The prompt speed here is the middle one of repetitions {middle['prefill']}, decode is the "
                f"middle one of repetitions {middle['decode']}{other}.")
    return (f"The program repeats its test within a run. The prompt speed here is repetition {found['prefill']}, decode is repetition "
            f"{found['decode']}{other}.")


# ---------------------------------------------------------------- why two numbers have no order

STATES = {   # render_leaderboard.unlike says how a program was measured in these words; a reader gets plainer ones
    "first pass": "its first run", "after a start-up run": "its first run after a short warm-up",
    "after a full pass": "a later run", "new engine in a used process": "its first run after loading the model again",
    "state not recorded": "a run that does not say what ran before it"}
SHORTER = {   # its reasons in plain words; one that is not here is shown as it is
    "not timed in the same state": "timed at different points after the start of the program",
    "the reply did not start at the same place": "only one reply was timed after a prompt",
    "the prompt had not the same number of tokens": "the prompts had different lengths",
    "the reply had not the same number of tokens": "the answers had different lengths",
    "not the same context length": "set to different context lengths",
    "not measured in turns that change direction": "the runs did not take turns in both orders",
    "a model of 12 GB or more heats the machine, and these were not measured in turns that change direction":
        "a model this large heats the machine, and the runs did not take turns in both orders",
    "the size of a model file is not known, and a large one heats the machine, and these were not measured in turns that change direction":
        "the size of a file is not known, a large model heats the machine, and the runs did not take turns in both orders",
    "measured in different sessions, and how far two of them differ here by themselves is not known":
        "measured in different sessions, and how far two sessions differ here is not known",
    "measured in different sessions, one side with two builds of its engine": "measured in different sessions, with two builds on one side",
    "the launches of one side are not one build": "the runs of one side are not all of one build",
    "other programs ran beside a launch": "other programs were busy beside a run",
    "the clock's ceiling fell by more than 15 % during the launches of one side":
        "the phone lowered its CPU clock by more than 15 % during the runs of one side",
    "each of the launches of one side also built the engine's file cache": "every run of one side also built the engine's cache files",
    "not known to be measured inside one job on one phone of the lab": "not known to have run on the same phone of the lab",
    "one side has a single launch": "a single run on one side",
    "one side has a single launch, and here one launch a side gave false orders": "the program was started only once on one side, which is not enough here",
    "a launch did not start at the heat state nominal": "the phone was not cool at the start of every run",
    "the prompt timers stop at different places": "the programs stop the clock for the prompt at different places",
    "too few prompt tokens for a speed": "the question is too short for a speed",
    "LiteRT-LM's first output token was not timed, and nothing on record says how long it took": "LiteRT-LM's first output token was not timed",
    "not the same kind of number": "the two numbers do not count the same repetition",
    "an older export of this model": "one file is an older export of this model",
    "not started on the same cores": "the two programs were not started on the same CPU cores",
    "the cores were not recorded": "the CPU cores of a run were not recorded",
    "an engine ran on other cores than the bench gave it": "one program was held on other CPU cores than it was started on",
    "not the number of threads its maker names for a phone": "one program ran with another number of threads than its maker names for phones",
    "not the number of threads its maker names for a phone or the one a trial of ours chose there":
        "one program ran with another number of threads than its maker names for phones or a trial of ours chose for this one",
    "the number of threads was not recorded": "the number of threads was not recorded",
    "the processor's clock at the start was not recorded": "the CPU clock at the start was not recorded",
    "the processor's clock was already lowered at the start": "the phone had lowered its CPU clock before the start",
    "the lab phone did not hold the processor's clock alike": "the CPU clock at the start was not the same in all runs",
    "the model files are not known to have the same bits": "the files are not known to have the same bits",
    "the model files have different bits": "the files have different bits"}


def shorter(why):
    """One reason in plain words, without what the judge adds in brackets: the bits stand beside the numbers already, and the words
    of each side come from why_no_order."""
    why = re.sub(r": its (?:prompt speed|time) is an estimate, [\d,.]+ (?:tok/s or less|ms or more)$", "", why)
    why, *lead = re.split("(?=, and a lead of )", why)
    plain = re.sub(r" \(.*\)$", "", why)
    plain = re.sub(r"^one side has fewer than (\d+) (?:counted passes|launches)$", r"fewer than \1 runs on one side", SHORTER.get(plain, plain))
    plain = re.sub(r"^(one side (?:slowed down|did not hold its speed) during its runs): (?:the|a) counted pass is (\S+) % slower than the pass before it$", r"\1, by \2 % from one run to the next", plain)
    plain = re.sub(r"^one side slowed down during its runs: a counted pass is (\S+) % slower than an earlier pass$",
                   r"on one side, a run that counted was \1 % slower than an earlier run", plain)
    plain = re.sub(r"'s reply is that of the second pass alone: the middle one of passes 2 to 4 was up to (\S+) times as fast$",
                   r"'s reply was timed on its second run alone, and the middle one of its later runs was up to \1 times as fast", plain)
    plain = re.sub(r"\blaunch(es)?\b", lambda m: "runs" if m[1] else "run", plain)
    return plain.replace("sittings", "sessions") + "".join(lead)


def why_no_order(reasons, one, other, own_files=True):
    """The reasons of standings.order in one line: "files of different bits; LiteRT-LM timed on its first run, ...". own_files: also
    which number is higher, each runtime with its own file; never in a sentence that says how runtimes stand."""
    parts = []
    for why, mine, theirs in reasons:
        if mine in STATES or theirs in STATES:
            why = f"{one} timed on {STATES.get(mine, mine)}, {other} on {STATES.get(theirs, theirs)}"
        clocks = [re.fullmatch(r"clock held at (\d+) to (\d+) %", words) for words in (mine, theirs)]
        parts.append(shorter(why) + (" ({} began at {} % of the maximum, {} at {} %)".format(*(
            x for name, found in zip((one, other), clocks) for x in (name, " to ".join(dict.fromkeys(found.groups()))))) if own_files and all(clocks) else ""))
    if own_files and reasons and HIGHER in reasons[0]:
        parts.append(f"each with its own file, {one if reasons[0][1] == HIGHER else other} has the higher number")
    return "; ".join(parts)


# ---------------------------------------------------------------- tasks

TEXT_CHECK = "The text check looks for empty or broken replies, repetition and missing topic words."


def task_words(task, rows=()):
    """-> (what the task is, how it is run). The lengths of a real text are the middle values of the records."""
    forced = re.match(r"native-benchmark-(\d+)x(\d+)$", task)
    if forced:
        return (f"{int(forced.group(1)):,} tokens in, {int(forced.group(2)):,} tokens out",
                "The speed test each program brings along, with exactly these lengths.")
    tokens = [t for row in rows for line in row["cells"].values() for t in line["current"]["tokens"]]
    asked, given = ([float(t[i]) for t in tokens if t[i]] for i in (0, 1))
    size = f"about {statistics.median(asked):,.0f} tokens in, about {statistics.median(given):,.0f} out" if asked and given else ""
    if task == "short-chat":
        return f"Short question{': ' + size if size else ''}", "A real question. " + TEXT_CHECK
    if task in TEXT_KINDS:
        return f"{TEXT_KINDS[task]} (up to 256 tokens)", "The text check looks for empty or broken replies and repetition."
    long = re.match(r"long-context-(\d+)", task)
    return (f"Long text: {size or f'about {int(long.group(1)):,} tokens in'}" if long else task,
            "A real text with a question about it. " + TEXT_CHECK)


def task_name(task):
    """The task in a few words, for a sentence: '' for the head task, which every text is about."""
    if task == HEAD_TASK:
        return ""
    return {"short-chat": "a short question", "native-benchmark-20x128": "20 tokens in, 128 out"}.get(task) or (
        "a long text" if task.startswith("long-context") else lower(task_words(task)[0]))
