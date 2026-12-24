"""From a comparison's report to the reason: the finished `./bench profile` line for the place where LiteRT-LM is furthest behind.

compare.faster, which every report asks who is faster, tells this module every order it gives, so the line follows that rule and there is
no second one. `./bench profile <the comparison's folder>` reads the same report again, without printing it (row_in).
"""
import collections
import contextlib
import functools
import io
import os
import sys
from pathlib import Path

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
DOING = {"prefill_tps": "reading the prompt", "decode_tps": "writing the answer"}
# one place where the other runtime's number is the better one: how many times as high, whose, the times in words, and the model id of
# LiteRT-LM's file with what the report calls it: a comparison can have two files of it
Behind = collections.namedtuple("Behind", "times platform task metric ours theirs said model name", defaults=("", "LiteRT-LM"))

SYSTEMS = {"Android": "android", "Linux": "linux", "macOS": "mac", "iOS": "ios"}      # as a record names it -> as a report does

BY_HAND = {"mac": "a Mac", "ios": "an iPhone"}        # where no command of ours looks for the reason yet

_heard = None     # [Behind, ...] of the report that is being made, None outside of one


def _why_slow(name):
    if os.path.join(SCRIPTS, "why_slow") not in sys.path:
        sys.path.append(os.path.join(SCRIPTS, "why_slow"))
    return __import__(name)


def command_of(row, shared=False):
    """The finished `./bench profile` line of a row of device-runs.csv, None where it runs no such row (why_slow/rows.py)."""
    return _why_slow("rows").command_of(row, shared)


def heard(platform, task, metric, pair, ahead, times, said, names=()):
    """Told of each order that a report gives, by the function every report asks (compare.faster). pair: (runtime, its numbers) of the two;
    ahead: which of them has the better number, times: how many times as high it is, said: that in the report's words, a range where one
    of the two numbers is a rough one. names: what the report calls the two. Of two files of LiteRT-LM neither is behind another runtime."""
    ours, theirs = (runtime for runtime, _ in pair)
    if _heard is not None and ahead == 1 and ours.startswith("litert-lm") and ours != theirs:
        _heard.append(Behind(times, platform, task, metric, ours, theirs, said, pair[0][1].get("model_id", ""), *names[:1]))


@contextlib.contextmanager
def listening():
    """The list of what is heard inside, the furthest behind first once it is over."""
    global _heard
    outer, _heard = _heard, []
    mine = _heard
    try:
        yield mine
    finally:
        _heard = outer
    mine.sort(key=lambda b: -b.times)


def _records(directory):
    """[(path, record)] of a comparison, the oldest first."""
    import run_mac_matrix
    found = [(str(path), record) for path, record, _ in run_mac_matrix.campaign_records(Path(directory))]
    return sorted(found, key=lambda one: (one[1].get("timestamp") or "", one[0]))


def place(directory, behind):
    """(what is slow, its record file, [the runtime to put beside it]) of the furthest one that `profile` can run, or None. behind: as
    listening() leaves it, the furthest first."""
    rows, newest = _why_slow("rows"), {}
    for path, record in _records(directory):
        for model in ("", (record.get("model") or {}).get("id")):
            newest[record.get("runtime"), record.get("task"), model] = path
    for b in behind:
        record = rows.can_run(b.platform, b.ours) and (newest.get((b.ours, b.task, b.model)) or newest.get((b.ours, b.task, "")))
        if record:
            furthest = "furthest " if b is behind[0] else ""
            return (f"{b.name} is {furthest}behind at {DOING[b.metric]} in {b.task}: the number of {b.theirs} is {b.said} times as high.",
                    record, [b.theirs] if rows.can_run(b.platform, b.theirs) else [])
    return None


def by_hand(behind):
    """For a comparison without a place that `profile` can run: the furthest one on a Mac or an iPhone, and what to do there. None without one."""
    for b in behind:
        if b.platform in BY_HAND:
            return (f"LiteRT-LM is {'furthest ' if b is behind[0] else ''}behind at {DOING[b.metric]} in {b.task}: the number of {b.theirs} is {b.said} "
                    f"times as high. `./bench profile` does not run on {BY_HAND[b.platform]} yet; to see where the time goes, attach Instruments by "
                    "hand, as skills/profile-litert-lm-system/SKILL.md says.")
    return None


def closes(report):
    """For the function that prints a comparison's tables, its folder first: the line stands under them. What the report ends with
    (compare_screen.ending) comes after it and stays the last line."""
    @functools.wraps(report)
    def told(directory, *rest):
        if _heard is not None:      # the report of one platform inside the general one, or row_in
            return report(directory, *rest)
        with listening() as behind:
            result = report(directory, *rest)
        if behind and (found := place(directory, behind)):
            words, record, beside = found
            print(f"\n{words} Where the time goes{', in both' if beside else ''}:\n  "
                  + _why_slow("rows").command(record, *(word for name in beside for word in ("--beside", name))))
        elif words := by_hand(behind):
            print(f"\n{words}")
        return result
    return told


def row_in(folder):
    """(record file, [the runtime to put beside it], why this row): what `./bench profile <a comparison's folder>` runs, the row of the
    line under the comparison's report."""
    rows = _why_slow("rows")
    import compare
    directory = str(compare.record_folder(Path(folder)))
    if not os.path.isfile(os.path.join(directory, "compare.json")):
        raise rows.CannotProfile(f"{folder}: no comparison is in this folder (it has no compare.json). A row is a record file or words of its name; "
                                 "--page <folder> makes the page of an earlier profile again")
    try:
        with listening() as behind, contextlib.redirect_stdout(io.StringIO()):
            compare.report_campaign(Path(directory))
    except (ValueError, OSError, KeyError) as error:
        raise rows.CannotProfile(f"the comparison in {folder} has no report that counts: {error}") from None
    found = place(directory, behind)
    if found:
        return found[1], found[2], found[0]
    own = {}
    for path, record in _records(directory):
        if record["runtime"].startswith("litert-lm") and rows.can_run(SYSTEMS.get(record["device"].get("systemName")), record["runtime"]):
            own[record["runtime"], record["task"]] = path
    if not own:
        raise rows.CannotProfile(f"the comparison in {folder} has no row of LiteRT-LM that `profile` can run: it runs rows of an Android phone and of "
                                 "a Linux computer")
    why = ("where this comparison's report has LiteRT-LM behind, `profile` cannot run its row." if behind else
           "this comparison's report names no place where LiteRT-LM is behind: either it is not, or the report gives no order.")
    raise rows.CannotProfile(f"{why} One of these profiles a row of it:\n"
                             + "\n".join(f"  {rows.command(path)}" for path in own.values()))
