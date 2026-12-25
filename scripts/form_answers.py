"""One runtime is faster than another, and methodology/fastest-forms.tsv knows a faster public form of the slower one: does the order stand? answer() says what the
table knows about one number of the slower runtime, and kind() what that does to a lead. The three answers:
  1  no faster form is known: the order stands
  2  a faster form was measured here, and it could turn the order: no order
  3  a faster or a newer form is known, and what it brings was not measured here or is too little to turn the order: the order stays, with the note beside it
Measured here: the line says "measured in turns" or "measured, not in turns" (on two days), names a size, or a bound, for this very model and task, and its column
`against` names this device and the release that the number ran. A size from another model, task, phone or release, a size that only the maker names, a bound that nobody
measured, and a release that is only newer make a note and take no order away.

Whose binary a number ran is a question of its own. Where the maker ships a package for a place and we built the same release ourselves, the package has a line, and
its column `package` says how our build stands to it: "unpaired" (never run in turn), "faster" (the package is, in turn) or "same" (shown the same, in turn: our build
may stand for it). own_build() has the word for a number and SAYS the words for a page. answer() knows it too: "unpaired" is a note, and the size of a "faster" one is
a measured size like the others, with a note that names it. A doubt reaches as far as its size: a lead over our build falls when it is not larger than what the package
gained and a tenth (PACKAGE_ROOM), and a larger one stays. A model without a size of its own there takes one over only where the line gives it one with "~", and its note says from which model.
The line does that only for models whose file the engine runs the same way as the measured one; every other model takes none, and its order stays. package_gain() is the
one place where an order gets that size from.

A form that was measured here in one task and did not run in another has no size there. For a lighter file the column `most` says how much it may gain there: the larger of what
was measured and of how many times fewer bytes a step of the reply reads. Without a measured gain for this model, only those bytes count, only in tasks named in `times`,
where the same change of file gained on another model. It counts like a measured size in the tasks that are not measured: a lead that the form may turn is no order
until it ran. The bytes of a step do not depend on the release, so it counts for a number of another release too, even in the task that was measured, where the measured
size itself makes only a note. A lead that is larger even so stays, with the note. Answer.most says that the size is of this kind, so that a page does not call it measured.

Two sizes that nobody measured together ("adds?" in the column `joins`) are never multiplied here: such a product is a calculation, and it takes no order away. The
largest single one counts.

The fastest form itself, the columns and the joins are in fastest_forms.py; scripts/check_fastest_forms.py and the order function read this file."""
import collections
import re

from fastest_forms import MAKERS, PROOFS, Estimate, factors, fits, for_device, in_form, joined, numbers, older, on_device, one_model, place_of, read_times, untried_mac

MEASURED = PROOFS[:2]
WIDTH = re.compile(r"(?:mixed_?int|mixed|int|wi|q|w)([48])|([48])-?bit")      # the bits of a file by its name

Answer = collections.namedtuple("Answer", "factor used notes most foreign", defaults=[False, False])      # factor: what the measured sizes make, 1 without any; used: their lines; notes: [Note]; most: one of the sizes is at_most(), not measured in this task
Note = collections.namedtuple("Note", "line name size by says", defaults=[""])      # name: the form in a few words; size: how many times faster, None for not known; by: "maker", "elsewhere", "bound" or ""; says: the words for a page where the ones for "faster form" and "newer release" are wrong
PACKAGE_ROOM = 1.10      # how much has to be left of a lead over our own build, once what the maker's package gained is taken off
GAINED = {"prefill_tps": "reads", "decode_tps": "replies", "ttft_ms": "gives its first word"}
TASKS = {"short-chat": "short chat", "long-context-1024-gen256": "1K text", "long-context-2048-gen256": "2K text", "native-benchmark-1024x256": "1,024 / 256"}
SAYS = {"": "", "unpaired": "our own build; the maker's package has not been measured here yet", "faster": "our own build; the maker's package is faster with this model",
        "other": "our own build; the maker's package has not been measured with this model yet"}
ANOTHER_WAY = ("Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm",)      # files of a model with a size taken over that the engine runs another way than the measured file: they take none


def width(r):
    """The bits of the file that a record ran, "4" or "8", by its name or its label; None where neither says it."""
    m = WIDTH.search(r["model_file"].lower()) or WIDTH.search(r["model_id"].lower()) or WIDTH.search(r["quantization"].lower())
    return m and (m[1] or m[2])


def compared(x, row):
    """Were the sizes of a line measured on this device, against the release that the number ran?"""
    return x["proof"] in MEASURED and measured_on(x, row["shown"]) and any(ran(row["engine_version"], r) for r in x.get("against", "").partition(": ")[2].split(", "))


def measured_on(x, device):
    """Does the column `against` name this device?"""
    on = x.get("against", "").partition(": ")[0]
    return on_device(x, device) and (on == "all" or device in on.split(", "))


def measured(x, row, metric=None):
    """Was the size that a line gives this number measured here, with this very model and task?"""
    # The table lists gains only. A gain in any metric confirms that this task ran.
    size = None
    for models, tasks, sizes in x["times"]:
        if models and tasks and one_model(row["model"]) in map(one_model, models) and row["task"] in tasks:
            if metric is None and any(type(v) is float for v in sizes.values()):
                return compared(x, row)
            size = sizes.get(metric, size)
    return size is not None and not isinstance(size, Estimate) and compared(x, row)


def has_a_size(x, model, metric):
    """Has the line a size of this model that was measured here in some task?"""
    return any(models and tasks and type(got.get(metric)) is float and one_model(model) in map(one_model, models) for models, tasks, got in x["times"])


def file_transfer(x, model, metric):
    """A bound from another model needs a measured file change on a named device.
    In shows, a negative model_file match excludes every file outside the baseline."""
    if (metric != "decode_tps" or x["joins"].replace("?", "") != "adds, another file"
            or x["against"].partition(": ")[0] in ("-", "all") and not x["devices"]):
        return False
    source = any(len(group) == 1 and group[0][:2] == ("model_file", False) for group in x["shows"])
    target = any(column == "model_file" and wanted for group in x["shows"] for column, wanted, _ in group)
    named = any(models and one_model(model) in map(one_model, models) and metric in got for models, _, got in x["times"])
    return source and target and named and any(models and tasks and type(got.get(metric)) is float for models, tasks, got in x["times"])


def at_most(x, row, metric):
    """How much a form may gain for a number in whose task it has not run here, by the column `most` ("Gemma 4 E4B: decode_tps 1.157"); None where the line gives
    no such size, where the task is measured, or where the form was not measured in any task on this device."""
    if x["proof"] not in MEASURED or not on_device(x, row["shown"]) or not measured_on(x, row["shown"]) or measured(x, row, metric):
        return None
    bound = next((got[metric] for models, _, got in read_times(x.get("most") or "-", x["id"])
                  if models and metric in got and one_model(row["model"]) in map(one_model, models)), None)
    if bound and not has_a_size(x, row["model"], metric):
        if metric not in factors(x, row) or not file_transfer(x, row["model"], metric) or fits(x["shows"], row):
            return None
    return bound


def ran(version, release):
    """Did a record run this release ("v0.19.0"; "3.33.0=ca661dc6885f", for records that hold the commit; "any")?"""
    tag, _, commit = release.partition("=")
    return release == "any" or bool(commit) and (version or "").startswith(commit) or numbers(tag) is not None and numbers(version) == numbers(tag)


def package_of(row, lines):
    """The line of the package that the maker ships for the place where a number ran our own build; None where the number ran the package, or where there is no such line."""
    return next((x for x in lines if x.get("package", "-") != "-" and place_of(x) == row["place"] and on_device(x, row["shown"]) and not fits(x["shows"], row)), None)


def own_build(row, lines):
    """"unpaired", "faster" or "other" for a number of our own build: the maker's package was never run beside this release at this place, it was and is the faster one with
    this model, or it was with other models only. "" for a number of the maker's file, or of a build that was shown the same."""
    x = package_of(row, lines)
    if x is None or x.get("package", "-") == "same":
        return ""
    if x.get("package", "-") == "unpaired" or not compared(x, row):
        return "unpaired"
    return "faster" if any(tasks and one_model(row["model"]) in map(one_model, models or ()) and any(type(v) is float for v in got.values()) for models, tasks, got in x["times"]) else "other"


def package_size(row, lines, metric):
    """(size, is it this number's own): how many times faster the maker's package was than our own build, in turn, on this device and release; (None, False) where nobody
    measured it there or the number did not run our build. Its own is one for this very model and task, with the count of threads of the pair (no "-threads8" in the name of
    its runtime). A number without one takes over what the line gives its model with "~", and none where the line does not name its model or its file runs another way."""
    x = package_of(row, lines)
    if x is None or x.get("package", "-") != "faster" or not compared(x, row):
        return None, False
    size = factors(x, row).get(metric)
    if "-threads" not in row["runtime"] and measured(x, row, metric):
        return size, True
    return None if size is None or row["model_file"].endswith(ANOTHER_WAY) else float(size), False


def borrowed(row, lines, metric):
    """The model and the task that the size of package_size() was measured with, in words, where it is not the number's own."""
    size = package_gain(row, lines, metric)
    models, tasks = next(((models, tasks) for same in (True, False) for models, tasks, got in package_of(row, lines)["times"]
                          if models and tasks and got.get(metric) == size and type(got[metric]) is float and (row["task"] in tasks or not same)), (["another model"], []))
    return ", ".join(filter(None, (" and ".join(models), " and ".join(TASKS.get(t, t) for t in tasks))))


def package_gain(row, lines, metric):
    """The size alone, or None. The one place where an order gets it from."""
    return package_size(row, lines, metric)[0]


def answer(row, lines, metric, newer=None):
    """What the table knows above one number. row: as fastest_forms.known() takes it, with model_file, model_id and quantization. metric: prefill_tps, decode_tps or
    ttft_ms. newer: {runtime: tag} of the newest releases that are out (./bench release-watch --json), for a release that the table does not know yet."""
    if untried_mac(row["place"], row["shown"], lines):
        return Answer(1, [], [])
    mine = for_device(row, lines)
    first = next((x for x in mine if x["status"] == "fastest"), None)
    build, package, (gain, own) = own_build(row, mine), package_of(row, mine), package_size(row, mine, metric)
    sizes, notes, ends, foreign = [], [], [], []
    for x in mine:
        if x.get("package", "-") != "-":
            if x is package and gain:
                sizes.append((x, {metric: gain}))
            if x is package and own:
                notes.append(Note(x, x.get("name") or x["form"], gain, "", f"the maker's own package {GAINED[metric]} {gain:.{1 if gain >= 1.1 else 2}f} times as fast as our build here"))
            elif x is package and gain:
                notes.append(Note(x, x.get("name") or x["form"], None, "", f"our own build; the maker's package is faster, {gain:.{1 if gain >= 1.1 else 2}f} times with {borrowed(row, mine, metric)}"))
            elif x is package and build and not measured(x, row):
                notes.append(Note(x, x.get("name") or x["form"], None, "", SAYS[build]))
            continue
        if x["status"] not in ("fastest", "open", "file") or (in_form(x, row) if x is first else x["shows"] and fits(x["shows"], row)) or x["status"] == "file" and width(row) != x["form"][0]:
            continue
        got, most = factors(x, row), at_most(x, row, metric)
        if metric in got or most:
            size = got.get(metric)
            if measured(x, row, metric):
                sizes.append((x, {metric: size}))
            else:
                if most:
                    sizes.append((x, {metric: most}))
                    ends.append(x["id"])
                    if not has_a_size(x, row["model"], metric):
                        foreign.append(x["id"])
                notes.append(Note(x, x.get("name") or x["form"], size, "" if size is None else "maker" if x["proof"] == MAKERS else "elsewhere" if isinstance(size, Estimate) or x["proof"] in MEASURED else "bound"))
        elif not (got and compared(x, row)) and older(row["engine_version"], x["release"]) and (x is first or not x["times"] and first and (numbers(first["release"]) or ()) < (numbers(x["release"]) or ())):
            notes.append(Note(x, x["release"].partition("=")[0], None, ""))      # only newer: nobody has said what the release brings to this number
    out = (newer or {}).get(row["place"][2])
    if out and first and older(first["release"], out) and older(row["engine_version"], out):
        notes.append(Note(first, out, None, ""))
    sure = [t for t in sizes if "?" not in t[0]["joins"]]
    factor, used = max([joined(sure, metric)] + [joined([t], metric) for t in sizes if "?" in t[0]["joins"]], key=lambda t: t[0])
    return Answer(factor, used, notes, any(x["id"] in ends for x in used), any(x["id"] in foreign for x in used))


def kind(got, lead, line=1.05):
    """1, 2 or 3 for a lead ("1.5 times as fast") over the number of an Answer. line: how much has to be left of a lead to call it one, 1.05 in one session, 1.10 between two.
    Over our own build it is PACKAGE_ROOM at least where a maker's package counts."""
    if any(x.get("package", "-") == "faster" for x in got.used):
        line = max(line, PACKAGE_ROOM)
    if got.factor > 1 and lead / got.factor <= line:
        return 2
    return 3 if got.notes or got.factor > 1 else 1
