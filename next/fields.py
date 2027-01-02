"""Names and fixed text of the launch, page and comparison schemas."""
BASE = ("machine", "processor", "model", "task")
ROW = BASE + ("condition",)
CELL = ROW + ("runtime",)
WEAK_MARKS = ("name:", "rev:")
COUNT, AGAINST = "count", "against"
REQUIRED = BASE + ("runtime", "file", "day", "passes")
RESERVED_TOKENS, AUXILIARY_FILE = "context", "draft"
FIRST, SPEED, TOTAL = "ttft_ms", "decode_tps", "total_ms"
PROMPT_SPEED, POOLED = "prefill_tps", ("memory_mb", "memory_steady_mb")      # memory: the middle of all counted passes, not of the launches
BY_PROGRAM = SPEED, PROMPT_SPEED, FIRST      # Compare these measures separately across programs with independent release histories.
STARTUP = "after start-up"
VARIANT = ("program", "settings")
GROUP = ("unit", "system", "conditions", RESERVED_TOKENS, AUXILIARY_FILE, "release", "set") + VARIANT
DETAIL = BASE + ("runtime", "day", "began", "start", "order", "release_day", "file", "purpose", "prompt", "command", "apart") + GROUP
DEPENDENCIES = ("machines", "runtimes", "facts", "columns", "measures", "widths")
VIEWS = [
    dict(id="newest", label="Newest", pick="newest", one_day=False, apart=[]),
    dict(id="fastest", label="Fastest", pick="fastest", one_day=False, apart=[]),
    dict(id="day", label="Same day", pick="newest", one_day=True, apart=["unit", "system"]),
]
LENGTH = "context {:,}"
UNRECORDED = "context not recorded"
TOLD_WIDTH = "bits as labelled, not read from the file"      # beside a number whose `labels` hold what the records call the file
UNMEASURED = "whether a longer context helps has not been measured"
DIFFERENCES = {"day": "another day", "unit": "another unit", "system": "another system build"}
MEASURE_DEFAULTS = dict(unit="")

FIRST_ON_A_MAC = "on a Mac this also depends on which programs ran before it"
OTHER_GROUP = "Measured that day on another unit or system build"
NO_DAY = "No day on which two runtimes were measured together"
OLDER_WAY = "older way of measuring"
OLDER_DAY = "Timed in an older way that day"
UNSAID_UNIT = "Measured on one day, but the records do not say whether on one device"
FAILED = "The only file failed the check of its answers"
NOT_PART = "Not part of this measurement"
MADE = "added up from the engine's own times"
WRITTEN = "for a reply of {:,} tokens ({:,} asked)"         # beside a whole time whose reply is more than a tenth longer or shorter than the task asks
CIRCLES = "the reply went round in circles"
GARBLED = "the reply is garbled"
UNCOMPARED = "answers counted, not compared yet"
RAN_ON = {"all": "the app did not stop the engine, so there is no time to the end of the reply",       # by which of the counted passes the engine ran on in
          "some": "the app did not stop the engine in some of the passes, so there is no time to the end of the reply"}

DISPLAY_ONLY = ("prompt", "purpose", "details", "command", "notes", "known")


def fact(n, field):
    if field == "set":
        return n["session"]
    if field in n and field not in DISPLAY_ONLY:
        return n[field]
    return (n.get("conditions") or {}).get(field)


DEVICE = "unit"
SYSTEM = "system"
COST_UNKNOWN = "what a longer context costs has not been measured"
ALLOWANCES_MISSING = "The list allowances is missing"

def draft_words(draft):
    return "draft model " + draft["name"] if draft.get("name") else "draft model"

def draft_key(x):
    draft = x.get(AUXILIARY_FILE)
    if draft and draft.get("mark"):
        return draft["mark"], draft.get("mode"), draft.get("most")
    return draft


def driver(x):
    way = x.get("way") or {}
    return way.get("program"), way.get("runner")


def identity(x):
    return [x["file"]["mark"]] + [draft_key(x) if f == AUXILIARY_FILE else x.get(f) for f in GROUP] + [bool(x.get("apart")), bool(x.get("paused")), driver(x)]


def pause_differs(a, b, measure=SPEED):
    """A pause separates speed measurements, regardless of how long it lasted."""
    def paused(n):
        return bool((n.get("watch") or {}).get("paused"))
    return measure in (*BY_PROGRAM, TOTAL) and paused(a) != paused(b)


def start_differs(a, b, measure=SPEED):
    """A first reply of a Mac right after a start of the same program says another thing than one after any program. Its Decode is the same."""
    def unwatched(n):
        return FIRST_ON_A_MAC in (n.get("asides") or ())
    return measure in (PROMPT_SPEED, FIRST, TOTAL) and unwatched(a) != unwatched(b)


def kept_apart(a, b, measure=SPEED):
    """What came right before the reply of only one of them, as the facts of cautions.jsonl call it."""
    return [fact for fact, differs in (("reply pause", pause_differs), ("first start", start_differs)) if differs(a, b, measure)]


def form_error(row, marks, runtimes):
    """Check a line of forms once the files and their other marks are known."""
    if row["file"] != "*" and row["file"] not in marks:
        return f'no file has the mark {row["file"]!r}. Give a "mark" or an "also" of files.jsonl, or "*" for every file.'
    if "other" not in row:
        if "name" in row:
            return 'Give "name" only with "other".'
        return
    other = row["other"] if isinstance(row["other"], list) else [row["other"]]
    if not other:
        return 'Give "other" at least one mark of files.jsonl.'
    readers = [r for key, r in runtimes.items() if row["runtime"] in ("*", key)]
    for mark in other:
        file = marks.get(mark) if isinstance(mark, str) else None
        if not file:
            return f'unknown mark {mark!r} in "other". Give a mark of files.jsonl.'
        if file.get("model") != row["model"]:
            return f'the file {mark!r} in "other" is not of the model {row["model"]!r}. Write a line for each model.'
        if file.get("public") is False:
            return f'the file {mark!r} in "other" is not public.'
        readers = [r for r in readers if file["kind"] in r["kinds"]]
        if not readers:
            return f'Runtime {row["runtime"]!r} cannot load the files in "other" with {mark!r} of kind {file["kind"]!r}.'
    if row["measure"] != SPEED or row["release"] != "*" or "build" in row:
        return f'Use "measure":"{SPEED}", "release":"*" and no "build" with "other".'
    name = row.get("name")
    if not isinstance(name, str) or not name.strip() or name.lstrip()[0].isdigit():
        return 'Give "name" in words that do not begin with a digit.'
    if row["times"] is not None:
        return 'Use "times":null with "other".'
    if not row["says"].strip():
        return 'Give the grounds in "says".'


def stands_behind(machines, machine, shown):
    """Follow the behind links and return the last machine with displayed rows, or None."""
    found, seen = None, set()
    while (machine := machines.get(machine, {}).get("behind")) and machine not in seen:
        seen.add(machine)
        found = machine if machine in shown else found
    return found


def check_form_values(row):
    times = row.get("times")
    if "times" not in row or not (times is None or type(times) in (int, float) and times > 1):
        raise ValueError('invalid times. Give "times" a number above 1, or null where nobody says how much faster it was.')
    if row["id"] in row.get("also", ()):
        raise ValueError(f'"also" repeats {row["id"]!r}.')
