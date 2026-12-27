"""The fastest public form of every runtime, from methodology/fastest-forms.tsv, and what it says of one number: known(row) is a faster
public form that the number was not measured in, None where no line of the table gives a gain for its model and task. The tables, the
weekly page, its digest and ./bench compare all read it here. check_fastest_forms.py describes the columns and holds the lists and the records against them.

A form counts as faster where a published measurement or the maker says so. A line without a measurement ("not measured"),
a bound ("<1.95" in `times`), a form tried without a gain ("not taken") and a newer release alone give a number no note.
Without the table there is none."""
import collections
import csv
import datetime
import functools
import json
import math
import os
import re

import validate_cells

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join("methodology", "fastest-forms.tsv")
COLUMNS = ("id", "platform", "devices", "processor", "runtime", "status", "form", "proof", "found", "source", "times", "joins", "shows",
           "release", "since", "checked_on", "watch", "trial")
STATUS = ("fastest", "not taken", "open", "kept", "file")
JOINS = ("replaces", "adds", "adds, another file")      # how a factor meets those of the other lines about the same number (joined)
PROOFS = ("measured in turns", "measured, not in turns", "measured once", "by its maker's words", "default, nothing else known", "not measured")
KNOWN = PROOFS[:4]      # the proofs that make a form a faster one; the others leave it open
MAKERS = PROOFS[3]
PLATFORMS = ("android", "ios", "mac", "windows", "linux")
PROCESSORS = ("CPU", "GPU", "integrated GPU", "NPU")
WATCH = re.compile(r"(github|hub):[\w.-]+/[\w.-]+(@[\w./-]+)?|pypi:[\w.-]+|maven:[\w.-]+:[\w.-]+")      # where a new form would come out
METRICS = ("prefill_tps", "decode_tps", "ttft_ms")
OTHER_WORK = re.compile(r"^(asr|vl|tts)-|^(energy|quality|lifecycle|sustained|endurance)")      # tasks that are no speed of a chat model
MARK = "⇡"


class Broken(ValueError):
    """The table is not whole."""


class AtMost(float):
    """A factor that is only a bound: so much faster the form may be, and nobody has shown that it is."""


class Estimate(float):
    """A factor that was measured with another model, device or text: the line names those without a "~"."""


# ---------------------------------------------------------------- the table

LEAST = 5.0  # percent of the whole task


def saved_seconds_pct(present, candidate):
    """Percentage of the whole task saved by the candidate, relative to the present form."""
    return (present - candidate) * 100 / present


def faster(saved):
    return saved > LEAST


def gains(model, task, factors):
    """One model and task in the times column. Only the whole task decides the form."""
    words = " ".join(f"{metric} {v:.2f}" for metric, v in factors.items() if round(v, 2) > 1)
    return f"{model} @ {task}: {words}" if words else ""


def read_times(text, where=""):
    """The column `times` -> [(models or None for "any", tasks or None, {metric: factor or None for "any"})]; "<1.95" is an AtMost,
    "~5.5" an Estimate."""
    out = []
    for part in filter(None, map(str.strip, text.split(";"))) if text != "-" else ():
        who, sep, what = part.partition(":")
        models, at, tasks = who.partition("@")
        words = what.split()
        got = dict(zip(words[::2], words[1::2]))
        if not sep or not words or len(words) % 2 or set(got) - set(METRICS) or not all(
                v == "any" or re.fullmatch(r"[<~]?\d+(\.\d+)?", v) and float(v.lstrip("<~")) > 1 for v in got.values()):
            raise Broken(f"{where}: times {part!r}")
        names = [m.strip() for m in models.split(",")]
        out.append((None if names == ["any"] else names, [t.strip() for t in tasks.split(",")] if at else None,
                    {m: None if v == "any" else {"<": AtMost, "~": Estimate}.get(v[0], float)(v.lstrip("<~")) for m, v in got.items()}))
    return out


def read_shows(text, where=""):
    """The column `shows` -> [[(column, wanted, text), ...], ...]: all conditions of one group are enough; [] for "-"."""
    out = []
    for group in text.split(" or ") if text != "-" else ():
        got = [re.fullmatch(r"([a-z_0-9]+)(!?~)(.+)", part.strip()) for part in group.split(";")]
        if not all(got):
            raise Broken(f"{where}: shows {group!r}")
        out.append([(m[1], m[2] == "~", m[3].lower()) for m in got])
    return out


def local_table():
    return os.path.expanduser("~/.config/edge-llm-bench/fastest-forms.tsv")


# Comments keep the individual trials behind the lines. The columns alone cannot
# distinguish a model measured at both widths, or name the winner of a tie.
TRIAL = "# forms\t"


def load(path):
    """The lines of the table, each a dict of its columns with the parsed `times`, `shows` and `watch`. The order of the columns is free, and a column that
    is not one of COLUMNS is for another reader: it comes along as text and is not looked at."""
    with open(path, encoding="utf-8", newline="") as fh:
        text = fh.readlines()
    trials = collections.defaultdict(list)
    for line in text:
        if line.startswith(TRIAL):
            _, name, data = line.split("\t", 2)
            trials[name].append(json.loads(data))
    rows = list(csv.reader((x for x in text if not x.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE))
    head = rows[0] if rows else []
    if set(COLUMNS) - set(head) or len(set(head)) != len(head):
        raise Broken(f"{path}: the first line has to name the columns {', '.join(COLUMNS)}, each once")
    out, seen, fastest, files = [], set(), collections.defaultdict(list), collections.defaultdict(list)
    for n, row in enumerate(rows[1:], 2):
        x = dict(zip(head, row))
        x["status"] = "not taken" if x.get("status") == "slower" else x.get("status")      # the word of a file that was written before 28 December 2026
        where = f"{path}: line {n} ({x.get('id', '')})"
        if len(row) != len(head) or not all(x[c] and x[c].strip() == x[c] for c in COLUMNS):
            raise Broken(f"{where}: every column needs a word, \"-\" for none")
        if x["id"] in seen:
            raise Broken(f"{where}: this id stands twice")
        seen.add(x["id"])
        if x["id"] in trials:
            x["trials"] = trials[x["id"]]
        for field, words in (("platform", PLATFORMS), ("processor", PROCESSORS), ("status", STATUS), ("proof", PROOFS)):
            if x[field] not in words:
                raise Broken(f"{where}: {field} {x[field]!r}, not one of {', '.join(words)}")
        x["watch"] = x["watch"].split("; ")
        for place in x["watch"]:
            if not WATCH.fullmatch(place):
                raise Broken(f"{where}: watch {place!r}, not github:owner/name, pypi:name, hub:owner/name (both also with @branch) or maven:group:name")
        joins = {"fastest": JOINS[:1], "open": JOINS, "file": JOINS[2:]}.get(x["status"], ("-",))
        if x["joins"].replace("adds?", "adds") not in joins:
            raise Broken(f"{where}: joins {x['joins']!r}; a line that is {x['status']} has {' or '.join(joins)}")
        x["devices"] = None if x["devices"] == "all" else [d.strip() for d in re.split(r",(?![0-9])", x["devices"])]
        x["times"], x["shows"] = read_times(x["times"], where), read_shows(x["shows"], where)
        x["since"] = x["since"] if x["since"] in ("always", "not yet", "-") else datetime.date.fromisoformat(x["since"])
        x["checked_on"] = datetime.date.fromisoformat(x["checked_on"])
        if x["status"] == "fastest":
            if x["since"] == "-":
                raise Broken(f"{where}: since when do our rows run it? a day, always, or not yet")
            for other in fastest[place_of(x)]:
                if other["devices"] is None or x["devices"] is None or set(other["devices"]) & set(x["devices"]):
                    raise Broken(f"{where}: {other['id']} is the fastest form of the same place too")
            fastest[place_of(x)].append(x)
        if x["status"] == "open" and x["times"] and not x["shows"] and x["proof"] in KNOWN:
            raise Broken(f"{where}: how does a record say that it ran this form? Without shows the note beside a number could never leave")
        if x["status"] == "file":
            models = {one_model(m) for named, _, _ in x["times"] for m in named or ("any",)}
            if not x["shows"] or not re.match(r"[48] bits: ", x["form"]) or len(models) != 1 or models == {"any"}:
                raise Broken(f"{where}: a file line names the bits (\"4 bits: ...\"), one model in times, and in shows how a record says that it ran the file")
            for other in files[(*place_of(x), x["form"][0], *models)]:
                if other["devices"] is None or x["devices"] is None or set(other["devices"]) & set(x["devices"]):
                    raise Broken(f"{where}: {other['id']} names the fastest file of this model too")
            files[(*place_of(x), x["form"][0], *models)].append(x)
        if x["status"] == "kept" and not x["shows"]:
            raise Broken(f"{where}: which rows? a kept line needs shows")
        if x["status"] in ("open", "fastest") and x["trial"] == "-" and (x["status"] == "open" or x["since"] == "not yet"):
            raise Broken(f"{where}: which trial decides it?")
        for cell in cells_of(x["trial"]):
            validate_cells.parse_line(cell)
        out.append(x)
    return out


@functools.lru_cache(maxsize=4)
def _loaded(path, changed):
    return load(path)


@functools.lru_cache(maxsize=4)
def _both(public, changed, local, written):
    return (_loaded(public, changed) if changed else []) + [dict(x, local=True) for x in _loaded(local, written)]


def table(path=None, local=False):
    """The lines of this checkout's table, [] where it has none. Read once for each state of the file. The tables and the page are made from
    this checkout alone. With `local` come the lines too that `./bench forms` found on this computer."""
    path = path or os.path.join(ROOT, TABLE)
    if local and os.path.isfile(local_table()):
        return _both(path, os.stat(path).st_mtime_ns if os.path.isfile(path) else None, local_table(), os.stat(local_table()).st_mtime_ns)
    return _loaded(path, os.stat(path).st_mtime_ns) if os.path.isfile(path) else []


_AT_PLACE = [None, {}]     # the lines that were sorted last, and {place: its lines}


def lines_at(place):
    """The lines of table() for one place (place_of), in the table's order: sorted once, for as long as table() gives the same list."""
    lines = table()
    if _AT_PLACE[0] is not lines:
        found = collections.defaultdict(list)
        for x in lines:
            found[place_of(x)].append(x)
        _AT_PLACE[:] = lines, dict(found)
    return _AT_PLACE[1].get(place, [])


def cells_of(trial):
    """The list rows in a `trial`: those between " | " that begin with a platform."""
    return [part.strip() for part in trial.split(" | ") if part.split()[0] in PLATFORMS and part.split()[0] != "linux"]


def one_model(name):
    """"Qwen 3 0.6B" and "Qwen3-0.6B" are one model."""
    return re.sub(r"[\s-]+", "", name).lower()


def place_of(x):
    return x["platform"], x["processor"], x["runtime"]


# ---------------------------------------------------------------- one number against the table
# A row: "place" (platform, processor, runtime as engine() has it), "shown" (the device as the pages name it), "model" (as the tables name
# it), "task", "day" ("2026-12-05"), "engine_version", and every column of results/summary/device-runs.csv that a `shows` asks for.

def on_device(x, device):
    return x["devices"] is None or device in x["devices"]


def for_device(row, lines):
    """Prefer a measurement here to the same form for all devices, and a local line to a public one."""
    mine = {}
    for x in lines:
        if place_of(x) != row["place"] or not on_device(x, row["shown"]):
            continue
        key = x["id"].partition("@")[0]
        if key not in mine:
            key = next((k for k, old in mine.items() if old["form"] == x["form"] and
                        (old.get("local") or x.get("local") or bool(old["devices"]) != bool(x["devices"]))), key)
        if key not in mine or x["devices"] or not mine[key]["devices"]:
            mine[key] = x
    return list(mine.values())


UNTRIED_MAC = "not tried on this Mac"


def untried_mac(place, device, lines):
    """A Mac with a trial plan for this runtime but no fastest form of its own."""
    if place[0] != "mac":
        return False
    choices = [x for x in lines if x["status"] == "fastest" and place_of(x) == place]
    return bool(choices) and not any(on_device(x, device) for x in choices) and not any(
        (x.get("trials") or x.get("local") and x["devices"]) and place_of(x) == place and on_device(x, device) for x in lines)


def engine(arm):
    """The runtime of an arm as a list names it: litert-lm for litert-lm-gpu and litert-lm-cpu-xnnpack."""
    return next((rt for rt in sorted(validate_cells.RUNTIMES, key=len, reverse=True) if arm == rt or arm.startswith((rt + "-", rt + " "))), arm)


@functools.cache
def numbers(version):
    """The numbers of a release, the first one in the text (v0.21.0, b13368-snapdragon, "onnxruntime-genai 0.17.1 + ..."); None
    for a build that is no release (main-20260821-selfbuilt), for a commit, and for a text that says that nobody knows the version ("unknown (b13368?)")."""
    m = not (version or "").startswith("unknown") and re.search(r"(?:^|[\s@])v?(\d+(?:\.\d+)+)(?![\w.])|(?:^|\s)b(\d+)(?=$|[-\s])", version or "")
    return tuple(int(n) for n in (m[1] or m[2]).split(".")) if m else None


def older(version, than):
    """Is a version older than a release? A build without a number is no release: True unless it is the very text, or the commit that the release
    was made from, for records that hold a commit: "3.33.0=ca661dc6885f". The MLX program is named after its mlx-swift-lm (3.33.0), and one with
    a newer mlx-swift after that package (0.33.1), which has numbers of its own: the tables know their order."""
    release, _, commit = than.partition("=")
    if commit and (version or "").startswith(commit):
        return False
    mine, theirs = numbers(version), numbers(release)
    if mine is None or theirs is None:
        return version != release
    if {mine[0], theirs[0]} == {0, 3}:
        import render_leaderboard      # here: it imports this module
        return render_leaderboard.newer_release(".".join(map(str, theirs)), ".".join(map(str, mine)))
    return mine < theirs


def pinned(platform, runtime, pins, lock, windows, linux):
    """The release our lists run a runtime with on a platform; None where the registry names none."""
    arms = lock["arms"]
    if platform == "windows":
        found = [t for t in windows.get(runtime, {}) if numbers(t)]
        return re.sub(r"-win-.*", "", max(found, key=numbers)) if found else None
    if platform == "linux":
        return linux.get(runtime)
    if runtime == "mlx-swift":
        return arms["mlx-swift-lm"].get(platform, {}).get("tag")
    if runtime == "core-ai":
        return arms["coreai-models"].get("tag")
    import session_check      # here: it imports the tables, which import this module
    return session_check.registry_pin(platform, runtime, pins, lock)[0]


def fits(shows, r):
    return any(all((text in (r.get(column) or "").lower()) == wanted for column, wanted, text in group) for group in shows)


def in_form(x, r):
    """Did a record run the form of a `fastest` line? Where no column of the records tells, the day does."""
    told = fits(x["shows"], r) if x["shows"] else x["since"] == "always" or x["since"] != "not yet" and r["day"] >= x["since"].isoformat()
    return told and not older(r["engine_version"], x["release"])


def factors(x, r):
    """How many times faster the form is than this number: {metric: factor or None}, {} where the table does not say."""
    if "shown" in r and not on_device(x, r["shown"]):
        return {}
    if x.get("trials") and x["times"] and x["status"] != "file":
        from form_answers import width
        bits = width(r) if "model_id" in r and "model_file" in r and "quantization" in r else None
        if bits:
            return next(({k: round(v, 2) for k, v in t["gains"].items() if round(v, 2) > 1}
                         for t in x["trials"] if t["verdict"] == "faster" and str(t["bits"]) == bits
                         and one_model(t["model"]) == one_model(r["model"]) and t["task"] == r["task"]), {})
    named = {one_model(m) for models, _, _ in x["times"] for m in models or ()}
    out = {}
    for models, tasks, got in x["times"]:
        if (one_model(r["model"]) in map(one_model, models) if models else one_model(r["model"]) not in named) and (not tasks or r["task"] in tasks):
            out.update(got)
    return out


def joined(pairs, metric):
    """The lines about one number, [(line, its factors())], as one factor by the column `joins`: (factor or None for "not known", the lines it comes from);
    (1, []) where no line has one. Of the forms that replace each other the one with the largest factor counts, of the other files too, and all that
    add up multiply. A "?" there (nobody measured the two together) multiplies as well: the product is the bound."""
    mine = [(x, got[metric]) for x, got in pairs if metric in got]
    group = {word: [t for t in mine if t[0]["joins"].replace("?", "") == word] for word in JOINS}
    parts = [max(group[word], key=lambda t: math.inf if t[1] is None else t[1]) for word in (JOINS[0], JOINS[2]) if group[word]] + group[JOINS[1]]
    return None if any(f is None for _, f in parts) else round(math.prod(f for _, f in parts), 3), [x for x, _ in parts]


Form = collections.namedtuple("Form", "line gains kept")      # gains: factors() without the bounds; kept: the line that says why such rows stay as they are, or None


def known(row, lines):
    """The faster public form that a number was not measured in, None where none is known for its model and task. Of several the one that is
    the fastest of its place, then the best proven, then the one with the larger gain."""
    if untried_mac(row["place"], row["shown"], lines):
        return None
    from form_answers import at_most, has_a_size

    # A bound from another model can leave an order open, but does not establish a faster form.
    def untried_file(x):
        return x.get("most", "-") != "-" and not has_a_size(x, row["model"], "decode_tps") and at_most(x, row, "decode_tps")

    mine = for_device(row, lines)
    found = [Form(x, gains, next((k for k in mine if k["status"] == "kept" and fits(k["shows"], row)), None)) for x in mine
             if x["proof"] in KNOWN and (x["status"] == "fastest" and not in_form(x, row) or x["status"] == "open" and not (x["shows"] and fits(x["shows"], row)))
             and (gains := {m: v for m, v in factors(x, row).items() if not isinstance(v, AtMost)}) and not untried_file(x)]
    return min(found, key=lambda f: (f.line["status"] != "fastest", KNOWN.index(f.line["proof"]), -max(v or 1 for v in f.gains.values())), default=None)


def state(row, lines):
    """How a number stands to the table: "faster" (a faster form is known), "fastest" (it ran the fastest one known for its place), "open" (it ran another
    release, file or setting, and no gain is on record for it), "" (the table has no line for its place)."""
    if untried_mac(row["place"], row["shown"], lines):
        return UNTRIED_MAC
    first = next((x for x in for_device(row, lines) if x["status"] == "fastest"), None)
    return "faster" if known(row, lines) else "" if first is None else "fastest" if in_form(first, row) else "open"


# ---------------------------------------------------------------- what a page says of it

AT = {"prefill_tps": "the prompt", "ttft_ms": "the first token", "decode_tps": "the reply"}


def size_words(form):
    """'Where it was measured, it was up to 5.3 times as fast at the prompt and the first token, up to 1.5 times at the reply'. An Estimate is of another model,
    device or text and says so, and a gain without a size has none: 'How much faster it is at the prompt is not known for this model'."""
    by = {kind: collections.defaultdict(list) for kind in ("here", "elsewhere", "open")}
    for metric in AT:
        if metric in form.gains:
            v = form.gains[metric]
            by["open" if v is None else "elsewhere" if isinstance(v, Estimate) else "here"][v].append(AT[metric])
    sizes = lambda of: ", ".join(f"up to {v:g} times{'' if n else ' as fast'} at {' and '.join(at)}" for n, (v, at) in enumerate(of.items()))  # noqa: E731
    said = [f"{'it is' if form.line['proof'] == MAKERS else 'where it was measured, it was'} {sizes(by['here'])}"] if by["here"] else []
    said += [f"with another model, device or text it was {sizes(by['elsewhere'])}, and here that is not measured"] if by["elsewhere"] else []
    said += [f"how much faster it is at {' and '.join(by['open'][None])} is not known for this model"] if by["open"] else []
    text = "; ".join(said)
    return text[:1].upper() + text[1:]


def sentence(form, runtime, what=""):
    """The whole note. runtime: the name a reader knows. what: what is true of the number, where it is not a row of our own tables."""
    x = form.line
    what = what or ("it has not been measured here yet" if x["proof"] == MAKERS else "this number was not measured in it")
    said = f"A faster public form of {runtime} is known; {what}. The form: {x['form']}. {size_words(form)} ({x['proof']}; {x['id']} in {TABLE})."
    return said + (f" Why such rows still run another form: {form.kept['found']}." if form.kept else "")


def count_words(states):
    """How many numbers of a page ran the fastest form known of their runtime, from {state(): how many}; "" for a page without any state."""
    total = sum(states.values())
    if not total or total == states.get("", 0):
        return ""
    rest = [(states.get("faster", 0), f"ran another form, and a faster one is known ({MARK}; its note says what is known of it)"),
            (states.get("open", 0), "ran another release, file or setting, and what the fastest form would change there is not measured"),
            (states.get(UNTRIED_MAC, 0), f"have no verdict on the fastest form ({UNTRIED_MAC})"),
            (states.get("", 0), "have no known fastest form to be held against")]
    return (f"Of the {total:,} numbers in these tables, {states.get('fastest', 0):,} ran the fastest public form of their runtime that is known for their device and "
            f"processor. Of the others, {'; '.join(f'{n:,} {words}' for n, words in rest if n)}." if any(n for n, _ in rest) else
            f"All {total:,} numbers in these tables ran the fastest public form of their runtime that is known for their device and processor.")


def listed(notes):
    """The list of the marks on a page, from [(mark, note)]; [] where there is none."""
    return [f"{MARK} = a faster public form of the runtime is known, and the number was not measured in it:", "",
            *(f"- {mark} {text}" for mark, text in notes), ""] if notes else []


class Notes:
    """The numbered notes of one page: the same text keeps its number."""

    def __init__(self):
        self.found = []

    def mark(self, form, runtime, metric=None):
        """The mark behind a number, "" where no faster form is known or, with a metric, where it is not faster at that."""
        if form is None or metric and metric not in form.gains:
            return ""
        text = sentence(form, runtime)
        if text not in self.found:
            self.found.append(text)
        return f" {MARK}{self.found.index(text) + 1}"

    def lines(self):
        return listed([(f"{MARK}{n}", text) for n, text in enumerate(self.found, 1)])
