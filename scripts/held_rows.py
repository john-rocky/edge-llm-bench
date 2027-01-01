#!/usr/bin/env python3
"""held_rows: which rows of a dashboard sitting stay out of its commit, and what ends that.

Design: docs/dashboard-autopilot-v1.md, "Rows held back". scripts/dashboard_post.py asks this file three
things; scripts/dashboard_job.py asks it for the rows to measure again.

  plan()    the checker's findings of one sitting -> the whole sitting stays (why), or the rows that stay
            and the files that hold them. A row is one runtime, model and task (row_group): its files of
            one model and its releases measured beside the pinned one stay with it, so nothing goes out
            one-sided. A release measured beside the pinned one (beside=<tag>) is a row of its own the
            other way round: what is wrong with it alone never keeps the pinned row back
  settle()  the open rows of the device that this sitting measured again -> both readings go out, the new
            one stands and the old is set aside, or a person decides
  listing() what is held now, since when, what comes next and, for a person, the command

State: logs/dashboard-job/held-rows.json, beside the retakes; written only under the post's lock. No device,
no network, no git.
"""
import collections
import datetime
import json
import os
import re
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_REL = os.path.join("logs", "dashboard-job", "held-rows.json")
STATE_SCHEMA = "held-rows.v1"
WITHHELD = "WITHHELD.txt"       # in the campaign dir, committed: which rows are not in this run's data
NOT_HERE = "not_in_this_commit"  # in SESSION.json, committed: how many of the run's rows are not in this folder's data
WITHHELD_HEAD = "# Measured in this run and not in this folder's data, one per line (runtime, model, task: why)."

# a finding that another measurement of the row can settle: a speed far from the cell's last one, a run or a row
# that was lost. Every other row finding reads the same however often the row is measured (the same build, prompt or
# file does the same thing again): the row stays back and a person decides
UNSTEADY = ("launches-apart", "cell-moved")
REPEAT = ("prefill-drop", "failures", "partial", "flagged") + UNSTEADY
MODEL_FILE = ("file-unknown", "file-name", "file-label")
RECORD_REVIEW = MODEL_FILE + ("speed-clock",)
RECORD_DETAILS = RECORD_REVIEW + ("speed-time",)     # the morning report gives their numbers; speed-time still holds the whole sitting
PERSON = RECORD_REVIEW + ("text-fail", "reply-empty", "reply-loop", "reply-off-task", "prompt-tokens", "prompt-newtag", "gen-budget",
          "invalid-decode", "model-sha-source", "flagged-text", "engine-stamp", "reply-cut", "reply-count", "new-form", "row-unknown")
# of these, what one row's replies say. It is no word about the speed of the machine, on which a run's admission rests.
# A token count that does not fit its reply (reply-count) is one: the decode speed comes from it
REPLY = ("text-fail", "flagged-text", "reply-empty", "reply-loop", "reply-off-task", "reply-cut")
# what the commit message and WITHHELD.txt say of a rule (public wording: no percentage, no standing word)
WORDS = {"prefill-drop": "prompt speed far below its last run", "failures": "a run failed", "partial": "no record",
         "launches-apart": "reply speeds varied between launches", "cell-moved": "timing changed since the last run on this build",
         "flagged": "the spread check found no steady speed", "flagged-text": "the reply repeats itself",
         "text-fail": "the reply failed the text check", "reply-empty": "an empty reply", "reply-loop": "the reply repeats itself",
         "reply-off-task": "the reply is off the prompt", "reply-cut": "the reply may be cut", "reply-count": "its token count does not fit its reply",
         "prompt-tokens": "another prompt length",
         "prompt-newtag": "another prompt length", "gen-budget": "output exceeded its budget",
         "invalid-decode": "invalid decode lines", "model-sha-source": "the file on the phone was not hashed",
         "engine-stamp": "the recorded engine build differs from the named build", "new-form": "written in a way that no run before it was", "row-unknown": "does not say which row it belongs to", "left-out": "left out part way through the run",
         "release-down": "its release failed on other rows of this run"}
# the rules of a record that does not agree with its log, its file or its clock (scripts/record_truth.py)
TRUTH = RECORD_REVIEW + ("engine-file", "engine-log", "engine-place", "speed-log", "speed-time", "memory-size",
         "prompt-cut", "two-clocks", "changed-midway")
WORDS.update(dict.fromkeys(TRUTH, "its record does not agree with its log or its file"))
WORDS.update({"speed-clock": "the recorded speeds do not fit the run",
              "file-unknown": "the model file has different bytes under the same name",
              "file-name": "the model file does not match the name in the row",
              "file-label": "the model file does not match the quantization label in the row"})
# a run of a release beside the pinned one that gave nothing to read. TOGETHER rows of one release with one of these, or a
# line that was left out (session_check.py left_out), are the release: all its rows stay out, the sound ones too. A row
# without a record and without a line in FAILURES.txt never started ("partial"): that says nothing about the release
DOWN = ("failures", "text-fail", "reply-empty", "reply-loop", "flagged-text", "invalid-decode", "left-out")
BESIDE = "beside"               # rows_step's way when the switch is off: the rows of such a release alone
# what run_campaign.py leaves when it stopped before its end
STOP_NOTES = ("SITTING_STOP.txt", "SMOKE_STOP.txt", "REVIEW_STOP.txt", "DEVICE_LOST.txt", "UNRUN_CELLS.jsonl")
PARTNER = "kept with the row it is compared with"
# two readings of one row agree when they are within this many percent of the larger one
AGREE_PCT = 10.0
# this many rows of one build falling in one run are the build or the device, not the rows. A build with the wrong GPU
# accelerator linked in reads the same wrong numbers the next time, so a second measurement would only agree with the first
TOGETHER = 3
# Hold the device for timing findings only when they affect at least one in SHARE measured rows.
SHARE = 3
# rows a device measures again before its weekly runs, at most: they are the sitting's first run, and a first run
# that cannot end by release_by cancels the sitting (dashboard_job.py TooLate)
AGAIN_MAX = 3
AGAIN_PLATFORMS = ("android", "iphone")     # where the job has a rerun run (dashboard_job.GATE_DEADLINE_PLATFORMS)
# a row set aside (its next measurement was clean) is not set aside a second time within these days: a cell that
# reads low every other time has two speeds, and dropping the low one each time would publish only the high one
SET_ASIDE_DAYS = 30
OPEN_DAYS = 14                              # not measured again by then: a person decides
RUNTIME_VARIANT = re.compile(r"-(?:ynnpack|xnnpack)$")
SIDE_ARMS = ("litert-lm-npu", "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack")
OPEN = ("again", "person")
DOWN_WHY = "the release failed as a whole in this run; its next run is judged by itself"
SPREAD_WHY = "the run is only for the spread by chance; its list runs again as a whole"
ANCHOR_RUNS = 2         # good launches of the anchor row that a session is admitted with (schedule.json min_anchor_runs)


def now_text(now=None):
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def parse_now(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- rows

def row_group(arm, model, task, beside=""):
    """A row: the runtime (its kernel variants one), the model's repository (its files one) and the task; a fourth
    field for a release measured beside the pinned one."""
    base = (RUNTIME_VARIANT.sub("", arm or ""), "/".join((model or "").split("/")[:2]), task or "")
    return (*base, beside) if beside else base


def group_text(group):
    return " ".join(group[:3]) + (f" at {group[3]}" if len(group) > 3 else "")


def named_row(line):
    """(arm, model, task, release beside the pinned one or "") a FAILURES.txt or FLAGGED.txt line names, or None. The drafter= of
    a line stands behind its arm, as in the records: that half of a pair with and without a helper model."""
    parts = line.partition(" reason=")[0].split()
    if parts[:1] and parts[0] in ("FAIL", "GATE_FAIL"):
        parts = parts[1:]
    if len(parts) < 3 or "/" not in parts[1] or "=" in parts[0] or "=" in parts[2]:
        return None
    drafter, beside = (next((p.split("=", 1)[1] for p in parts[3:] if p.startswith(f"{word}=")), "") for word in ("drafter", "beside"))
    return parts[0] + (f"-drafter-{drafter}" if drafter else ""), *parts[1:3], beside


def mac_failed_arms(line, present):
    """The arms that a Mac failure line with a backend means among `present`, the arms that the records of its model and
    task have here; None for any other line. The line does not say everything that an arm of LiteRT-LM or llama.cpp does (the
    -gpu of older records), so each arm of its backend is meant; the Metal build and a helper model only where the line names them."""
    from bench_common import drafter_of, plain_arm
    from render_dashboard import arm_of
    name = named_row(line)
    if not name or not line.startswith("FAIL "):
        return None
    opts = dict(word.split("=", 1) for word in line.partition(" reason=")[0].split() if "=" in word)
    runtime, opts["drafter"] = name[0].partition("-drafter-")[0], drafter_of(name[0])
    if not (opts.get("backend") or ("round" in opts and runtime in ("litert-lm", "llama.cpp"))):
        return None
    arm = RUNTIME_VARIANT.sub("", arm_of("mac", runtime, opts))
    if runtime not in ("litert-lm", "llama.cpp") or opts.get("engine-build") or opts["drafter"]:
        return {arm}
    mine = {arm, f"{runtime}-{opts.get('backend') or 'gpu'}"}
    return {x for x in present if plain_arm(x) in mine and not drafter_of(x)} or {arm}       # a backend that left no record: its row alone


def groups_named(name, groups):
    """The groups of a dir that a named row means. An Android failure line can name the bare runtime while the records
    carry the backend's arm (session_check.cell_records reads it the same way). A row with a helper model and the same row
    without one never stand for each other."""
    (arm, _, helper), want = name[0].partition("-drafter-"), row_group(*name)

    def means(there):
        plain, _, half = there.partition("-drafter-")
        return there == want[0] or half == helper and there.startswith(arm + "-") and plain not in SIDE_ARMS
    return {g for g in groups if g[1:] == want[1:] and means(g[0])}


class Row:
    """One held row of one sitting: every dir of the sitting that holds it keeps it back, its partners with it."""

    def __init__(self, group):
        self.group = group
        self.rules, self.details = [], []
        self.fell = set()       # the members whose prompt speed fell (prefill-drop)
        self.builds = set()     # the engine builds of those of them that are not beside another
        self.partners = set()   # the groups that stay with it
        self.files = {}         # campaign dir -> its files that stay out, relative to the checkout
        self.down = False       # of a release beside the pinned one that failed as a whole
        self.lines, self.exits = 1, set()       # the rows of the cells file it covers, the exit codes its runs recorded
        self.unrun = 0          # on the first row of a release that is down: its other rows of the cells file, never run

    def add(self, rule, detail):
        if rule not in self.rules:
            self.rules.append(rule)
        self.details.append(detail)

    @property
    def groups(self):
        return {self.group} | self.partners

    @property
    def repeat(self):
        return all(r in REPEAT for r in self.rules)

    def why(self):
        return " and ".join(dict.fromkeys(WORDS.get(r, r) for r in self.rules))

    def text(self):
        return f"{group_text(self.group)}: {self.why()}"


class Dir:
    """What plan() and settle() read of one campaign dir: its session, its records by group, the rows of its cells file."""

    def __init__(self, name, session, members, cells=(), files=()):
        self.name, self.session = name, session or {}
        self.owners = members          # all physical files, including repeated record IDs
        self.members = members          # [{"group", "key", "build", "record" (path in the dir), "raw_log", "row"}]
        self.cells = list(cells)        # [{"group", "text", "have", "runs", "launches"}] the runnable rows of the cells file; empty: not read
        self.files = list(files)        # the paths in the dir a commit would carry

    @property
    def groups(self):
        return {m["group"] for m in self.owners}

    def anchor_group(self):
        a = next((a for a in ((self.session.get("anchor") or {}).get("anchors") or []) if a.get("primary")), None) or {}
        name = named_row(a.get("cell") or "")
        return row_group(*name) if name else None

    def anchor_stands(self):
        """Words for a session that the job admitted on fewer launches of its anchor row than were begun, "" for any other: the
        launches that are there are enough to compare the run with the one before (dashboard_job.admit), and it was."""
        a = next((a for a in ((self.session.get("anchor") or {}).get("anchors") or []) if a.get("primary")), None) or {}
        good = a.get("n") if self.session.get("admitted") is True else None
        return f"{self.name}: a launch of the anchor row failed, admitted on the {good} others" if isinstance(good, int) and good >= ANCHOR_RUNS else ""

    def missing(self):
        """The groups with a row without a record, or None when the rows found missing are not as many as the session
        counted: then nobody can say which they are."""
        want, have = self.session.get("cells_expected"), self.session.get("cells_with_records")
        if not self.cells or not isinstance(want, int) or not isinstance(have, int):
            return None
        out = [c for c in self.cells if not c["have"]]
        # counted as dashboard_job.cells_with_records counts: two files of one repository are one name
        names = {c.get("name") or i for i, c in enumerate(out)}
        return list(dict.fromkeys(c["group"] for c in out)) if len(names) == want - have else None

    def exit_of_releases(self, findings):
        """Did the runner end with 1 for runs of a release beside the pinned one alone? What the sitting left says so: it ran
        to its end, every line of FAILURES.txt names such a release, and every pinned row has all its launches."""
        lines = [named_row(f["detail"]) for f in findings if f["rule"] == "failures"]
        return (self.session.get("runner_exit") == 1 and self.session.get("verdict") == "COMPLETED"
                and bool(lines) and all(n and n[3] for n in lines)
                and not any(os.path.basename(f) in STOP_NOTES for f in self.files)
                and bool(self.cells) and all(c["launches"] >= c["runs"] for c in self.cells if len(c["group"]) == 3))


def read_dir(top, name, files, screens=None):
    """The Dir of results/raw/<name>. `files`: the paths of the checkout a commit of it would carry."""
    from build_summary import device_row
    from dashboard_job import MAC_BESIDE_RUNTIMES, PLATFORM_TOKEN, beside_cell_of
    import list_copy
    from session_check import cells_of, list_ran, load_records, measurement_rows, prefill_key, read_session
    path = os.path.join(top, "results", "raw", name)
    session = read_session(path) or {}
    screens = {} if screens is None else screens
    listed, lines, recs = [], [], list(load_records(path))
    plat, key = PLATFORM_TOKEN.get(session.get("platform")), session.get("device_key")
    if session.get("cells") and plat:
        try:
            text = list_ran(top, list_copy.ran(session["cells"], path, top), recs)
            lines, listed = [ln.split("#", 1)[0].strip() for ln in text.splitlines()], cells_of(text, session["cells"])
        except (OSError, ValueError):       # without its list a dir has no rows to name (Dir.missing)
            listed = []
        listed = [c for c in listed if c["platform"] == plat and not c["exclude"] and key not in c["exclude_on"]
                  and not (plat == "mac" and c.get("base_arm") and c["runtime"] not in MAC_BESIDE_RUNTIMES)]
    members, owner, ran = [], collections.defaultdict(set), collections.defaultdict(set)
    duplicates = []
    measured = measurement_rows(path, f"results/raw/{name}", screens,
                                on_duplicate=lambda p, rec, key: duplicates.append((p, rec)))
    by_source = {(p, rec.get("id")): row for p, rec, row in measured}
    for p, rec in recs:
        if rec is None:
            continue
        row = by_source.get((p, rec.get("id"))) or device_row(p, rec, screens, campaign=f"results/raw/{name}")
        if row is None:
            continue
        what = (row["runtime"], row["model_id"], row["task"])
        c = beside_cell_of(listed, plat, *what, p)
        owner[what].add(c["line"] if c else None)
        ran[(*what, c["line"] if c else None)].add((p, rec.get("id")) if p.endswith(".jsonl") else re.sub(r"_iter\d+\.json$", "", p))
    owners = []
    for p, rec in duplicates:
        row = device_row(p, rec, screens, campaign=f"results/raw/{name}")
        if row is not None:
            owners.append((p, rec, row))
    for p, rec, row in [*measured, *owners]:
        what = (row["runtime"], row["model_id"], row["task"])
        c = beside_cell_of(listed, plat, *what, p)
        tag = c["opts"]["beside"] if c else ""
        members.append({"group": row_group(*what, tag), "row": row, "build": row.get("engine_version") or "",
                        "key": (*prefill_key(row)[2:], (rec.get("model") or {}).get("sha256") or "", tag),
                        "record": os.path.relpath(p, path), "raw_log": (rec.get("provenance") or {}).get("rawLog"),
                        "exit": (rec.get("conditions") or {}).get("exitCode")})
    cells, runs = [], collections.Counter()

    def owner_of(c):        # the pinned rows of one runtime, model and task share their captures' names here
        return (c.get("base_arm") or c["arm"], c["model_id"], c["task"], c["line"] if c.get("base_arm") else None)
    for c in listed:
        runs[owner_of(c)] += int(c["opts"]["runs"]) if str(c["opts"].get("runs", "")).isdigit() else 3
    for c in listed:
        arm = c.get("base_arm") or c["arm"]
        cells.append({"group": row_group(arm, c["model_id"], c["task"], c["opts"].get("beside") or ""), "text": lines[c["line"] - 1],
                      "name": (arm, c["model_id"], c["task"], c["line"] if c.get("base_arm") else None),
                      "have": (c["line"] if c.get("base_arm") else None) in owner.get((arm, c["model_id"], c["task"]), ()),
                      "runs": runs[owner_of(c)], "launches": len(ran.get(owner_of(c), ()))})
    base = f"results/raw/{name}/"
    directory = Dir(name, session, members[:len(measured)], cells, [f[len(base):] for f in files if f.startswith(base)])
    directory.owners = members
    return directory


def record_files(record, files, raw_log=None):
    """The files of one record: itself, its log, and what carries its name. A capture is named <row>_<time>[_run<n>]
    [_iter<n>].<ext>; a Mac row's runs are the lines of one <row>.jsonl; an iPhone row has one console_<row>.txt."""
    base = os.path.basename(record).removesuffix(".attempt1")
    folder = os.path.dirname(record)
    stem = re.sub(r"(?:_iter\d+)?\.(?:json|jsonl)$", "", base)
    row = re.sub(r"_\d{4}-\d\d-\d\dT.*$", "", stem)
    row = re.sub(r"^native_(.+)_\d+$", r"\1", row)
    out = {record}
    # an Android launch has its own time in its name, so everything that begins with it is that launch's (_run1_logcat.txt)
    heads = (stem + ".", stem + ("_" if row != stem else "_iter"))
    for f in files:
        name = os.path.basename(f)
        if os.path.dirname(f) == folder and name.startswith(heads):
            out.add(f)
        elif name in (f"console_{row}.txt", f"{row}.jsonl", f"console_{row}.jsonl"):
            out.add(f)
    if raw_log:
        out |= {f for f in files if os.path.basename(f) == os.path.basename(raw_log)}
    return out


# ---------------------------------------------------------------- one sitting

# whole: [why], and no row then goes out; anchor: words for the anchor rows that lost a launch and hold nothing (anchor_stands)
Plan = collections.namedtuple("Plan", "whole rows anchor", defaults=((),))


def live(findings):
    return [f for f in findings if not f.get("allowed_by") and not f.get("waived")]


def plan(results, dirs):
    """The findings of one sitting (session_check.py's dirs[]) over its dirs ({name: Dir}) -> Plan. The whole sitting
    stays for a FAIL, for a finding about anything but rows, for one that names no row of the dir, for one about the
    row its admission rests on (but for a launch it lost when the others were enough: anchor_stands), and when TOGETHER rows
    fell on one build, have model file findings on one runtime, or are unsteady and a third of what was measured (SHARE).
    Otherwise, a finding whose every row is one of a release beside the pinned one is that release's: its rows stay, and all
    rows of a release that is down (DOWN). It says nothing about a pinned number, so it never holds one."""
    whole, rows, fell, stands = [], collections.OrderedDict(), collections.defaultdict(set), []
    files, unsteady = collections.defaultdict(set), set()
    # a DDP unit's sitting has no anchor (each run carries its own cap marks): its rows are judged as rows
    anchors = {d.anchor_group() for d in dirs.values() if d.session.get("platform") != "ddp"}
    for r in results:
        d = dirs[r["name"]]
        for f in live(r["findings"]):
            rule, detail, records = f["rule"], f["detail"], set(f.get("records") or ())
            if rule == "flagged" and "DEGENERATE" in detail:
                rule = "flagged-text"
            about = [m for m in d.owners if m["record"] in records]
            if rule == "runner-exit" and d.exit_of_releases(r["findings"]):
                continue        # the lines of FAILURES.txt say the same, each with its row
            if rule == "partial":
                groups = d.missing()
            elif rule in ("failures", "flagged", "flagged-text"):
                name = named_row(detail)
                want = row_group(*name)[1:] if name else ()
                arms = (mac_failed_arms(detail, {g[0] for g in d.groups if g[1:] == want})
                        if d.session.get("platform") == "mac" else None)
                if arms:
                    groups = {(arm, *want) for arm in arms}
                else:
                    groups = name and (groups_named(name, d.groups) or [row_group(*name)])
            else:
                groups = {m["group"] for m in about}
            release = bool(groups) and all(len(g) > 3 for g in groups)
            if not release and (f["severity"] == "FAIL" or rule not in REPEAT + PERSON or rule == "engine-stamp"):
                whole.append(f"{d.name}: {f['rule']}")
                continue
            if not groups:
                whole.append(f"{d.name}: {f['rule']} names no row")
                continue
            if rule in UNSTEADY or rule == "speed-clock":
                unsteady.update(groups)
            if rule == "failures" and set(groups) == {d.anchor_group()} and d.anchor_stands():
                stands.append(d.anchor_stands())
                continue
            # a doubt about a reply's end keeps back that row and never more; the other findings about replies do so where a run is its
            # own measure (own_anchor: its first rows read the same at its end) and names no row of an anchor
            by_row = rule == "reply-cut" or rule in REPLY and d.session.get("own_anchor")
            # a new way of writing keeps back the runs written that way, also in a set without an anchor row (a PC's)
            by_row = by_row or rule in ("new-form", "row-unknown") and not anchors & set(groups)
            if not (release or by_row) and (None in anchors or anchors & set(groups)):
                whole.append(f"{d.name}: {f['rule']} on the row the admission rests on")
                continue
            for g in sorted(groups):
                row = rows.setdefault(g, Row(g))
                row.add(rule, detail)
                if rule in MODEL_FILE:
                    files[g[0]].add(g)
                if rule == "prefill-drop":
                    row.fell |= {m["key"] for m in about}
                    for build in {m["build"] for m in about if len(g) == 3}:
                        row.builds.add(build)
                        fell[(g[0], build)].add(g)
    measured = {g for d in dirs.values() for g in d.groups} - anchors
    unsteady -= anchors
    if len(unsteady) >= TOGETHER and len(unsteady) * SHARE >= len(measured):
        whole.append(f"Timing changed on {len(unsteady)} rows of {len(measured)}. Hold the whole sitting and check the device.")
    for (arm, build), groups in sorted(fell.items()):
        if len(groups) >= TOGETHER:
            whole.append(f"prefill-drop on {len(groups)} rows of {arm} {build} at once: the build or the device, not the rows")
    for arm, groups in sorted(files.items()):
        if len(groups) >= TOGETHER:
            whole.append(f"model file findings on {len(groups)} rows of {arm} at once: check the copied files and the list")
    if whole:
        return Plan(list(dict.fromkeys(whole)), [])
    asked = [c["group"] for d in dirs.values() for c in d.cells]
    everywhere = set().union(*(d.groups for d in dirs.values()))
    down = collections.defaultdict(set)
    for g, row in rows.items():
        if len(g) > 3 and set(row.rules) & set(DOWN):
            down[g[3]] |= {g} if "left-out" not in row.rules else {(g, i) for i in range(TOGETHER)}
    for g in sorted(everywhere | set(rows), key=str):
        if len(g) > 3 and len(down.get(g[3], ())) >= TOGETHER:
            row = rows.setdefault(g, Row(g))
            row.down = True
            if not row.rules:
                row.add("release-down", None)
    for g in [g for g in rows if len(g) == 3]:      # a held row takes its partners along
        row = rows[g]
        # a release that is down stays by itself: its rules are not the pinned row's
        row.partners = {x for x in everywhere | set(rows) if len(x) > 3 and x[:3] == g and not (x in rows and rows[x].down)}
        for x in sorted(row.partners & set(rows)):
            other = rows.pop(x)
            for rule in other.rules:
                row.add(rule, None)
            row.details = [t for t in row.details if t] + other.details
            row.fell |= other.fell
    held = set().union(*(r.groups for r in rows.values())) if rows else set()
    for row in rows.values():
        row.files = {n: held_files(d, row.groups, held) for n, d in dirs.items() if row.groups & d.groups}
        row.details = [t for t in row.details if t]
        row.lines = max([sum(c["group"] == row.group for c in d.cells) for d in dirs.values()] + [1])
        row.exits = {m["exit"] for d in dirs.values() for m in d.members if m["group"] == row.group and m.get("exit")}
        row.exits |= {int(x) for t in row.details for x in re.findall(r"^beside=\S+ was left out .*, exit (\d+)", t)}
    for tag in {row.group[3] for row in rows.values() if row.down}:
        first = next(row for row in rows.values() if row.down and row.group[3] == tag)
        first.unrun = sum(len(g) > 3 and g[3] == tag and g not in rows for g in asked)
    return Plan([], list(rows.values()), tuple(dict.fromkeys(stands)))


def beside_only(the_plan):
    """Is every row this sitting holds back one of a release beside the pinned one? Then no pinned number depends on the
    answer, and the post does it without the switch."""
    return not the_plan.whole and not the_plan.anchor and all(len(r.group) > 3 for r in the_plan.rows)


def release_words(entries):
    """[(tag, how many rows of the cells file, why)] of the held rows of releases beside the pinned one."""
    out = collections.OrderedDict()
    for e in entries:
        n, unrun, exits, why = out.get(e["group"][3], (0, 0, set(), []))
        out[e["group"][3]] = (n + e.get("lines", 1), unrun + e.get("unrun", 0), exits | set(e.get("exits") or ()), why + [e["why_public"]])
    return [(tag, n + unrun, (f"{unrun} of them not run, " if unrun else "")
             + ("exit " + " and ".join(str(x) for x in sorted(exits)) if exits else
                ", ".join(w for w in dict.fromkeys(why) if len(set(why)) == 1 or w != WORDS["release-down"])))
            for tag, (n, unrun, exits, why) in out.items()]


def held_files(d, groups, all_groups):
    """The files of `groups` in a dir, relative to the checkout; one that a row outside `all_groups` needs too (a log two
    rows share) is not among them."""
    out, others = set(), set()
    for m in d.owners:
        if m["group"] in groups:
            out |= record_files(m["record"], d.files, m.get("raw_log"))
        elif m["group"] not in all_groups:
            others |= record_files(m["record"], d.files, m.get("raw_log"))
    return sorted(f"results/raw/{d.name}/{f}" for f in out - others)


def prompt_speed(rows):
    """The prompt speed the page would read from a cell's rows (render_leaderboard.arm_row), or None."""
    from render_leaderboard import arm_row
    return arm_row(rows)["prefill"]


def readings(dirs, groups, number=prompt_speed):
    """{member key: its prompt speed} of `groups` over a sitting's dirs, the payload's rows before the anchor phase's."""
    out = {}
    for d in sorted(dirs.values(), key=lambda d: d.session.get("phase") == "anchor"):
        by = collections.defaultdict(list)
        for m in d.members:
            if m["group"] in groups:
                by[m["key"]].append(m["row"])
        for k, v in by.items():
            out.setdefault(k, number(v))
    return out


def agree(a, b):
    return bool(a and b) and abs(a - b) <= max(a, b) * AGREE_PCT / 100


Verdict = collections.namedtuple("Verdict", "entry what why row")


def gave_number(rows):
    """Is there any speed the page would read from a cell's rows? None from launches under a lowered CPU clock, for one."""
    from render_leaderboard import arm_row
    got = arm_row(rows)
    return any(got[k] is not None for k in ("prefill", "cold_median", "warm"))


def settle(entries, device, the_plan, dirs, number=prompt_speed, now=None, counted=gave_number):
    """What this sitting says about the rows held before on `device` -> [Verdict]. `what`: "both" (the same reading
    twice: the entry's files go in, this sitting's row is released), "new" (clean this time: this sitting's row stands,
    the entry's is set aside), "person" (this sitting's row, when held, joins the entry), "seen" (a release that was
    slower than the pinned one is measured a second time: nothing was held, the entry ends). A row that is a person's
    already stays a person's: a later clean reading does not close it."""
    now = now or datetime.datetime.now()
    held = {r.group: r for r in the_plan.rows}
    groups_of = {n: d.groups for n, d in dirs.items()}
    mine = set().union(*groups_of.values(), held)
    open_ = [e for e in entries if e.get("kind") in ("row", "release") and e.get("status") in OPEN and e["device"] == device
             and not {s["dir"] for s in e["sittings"]} & set(dirs)]
    # rows of one build that fell on this device and wait at the same time, over all its sittings
    fell = collections.defaultdict(set)
    for g, builds in [(tuple(e["group"]), e.get("builds") or []) for e in open_] + [(r.group, r.builds) for r in held.values()]:
        for build in builds:
            fell[(g[0], build)].add(g)
    out = []
    for e in open_:
        group = tuple(e["group"])
        row = held.get(group)
        if group not in mine or row and row.down:      # a release that failed as a whole says nothing about one row's reading
            continue
        if e["kind"] == "release":
            out.append(Verdict(e, "seen", "measured a second time", None))
            continue
        if e["status"] == "person":
            if row:
                out.append(Verdict(e, "person", e["why"], row))
            continue
        before = {tuple(k): v for s in e["sittings"] for k, v in s["readings"]}
        after_groups = {g for g in mine if g == group or (len(group) == 3 and g[:3] == group)}
        after = readings(dirs, after_groups, number)
        speed = e["rules"] == ["prefill-drop"]
        name = ([n for n in dirs if group in groups_of[n]] or list(dirs))[-1]
        if row is None:
            newest = max(s.get("started") or "" for s in e["sittings"])
            if (payload(dirs).session.get("started") or newest) < newest:
                continue        # an older run posted late: its clean reading is not a second look at the newer one
            numbers, had = readings(dirs, after_groups, counted), {tuple(k) for s in e["sittings"] for k in s.get("counted") or []}
            if any(k in had and not numbers[k] or before.get(k) and not after[k] for k in after if len(group) > 3 or not k[-1]):
                continue        # no number where the held reading has one: nothing was found, and nothing is known
            twice = speed and any(x is not e and x.get("kind") == "row" and x["device"] == device
                                  and tuple(x["group"]) == group and x.get("status") == "back"
                                  and x["rules"] == ["prefill-drop"] and parse_now(x.get("ended"))
                                  and (now - parse_now(x["ended"])).days < SET_ASIDE_DAYS for x in entries)
            # a release beside the pinned row may have moved on: only the pinned row's own members must be there
            own = {k for k in before if len(group) > 3 or not k[-1]}
            if twice:
                out.append(Verdict(e, "person", "far below its last run every other time: two speeds, and leaving the low "
                                                "one out again would show only the high one", None))
            elif own <= set(after):
                out.append(Verdict(e, "new", f"clean in {name}" if any(numbers.values()) else f"nothing found in {name}, which gave no number either", None))
            else:
                out.append(Verdict(e, "person", f"{name} measured the row with another file or context", None))
            continue
        same = {tuple(k) for k in e.get("fell") or []} | row.fell
        many = max([len(fell[(group[0], b)]) for b in {*(e.get("builds") or []), *row.builds}], default=0)
        if not (speed and row.rules == ["prefill-drop"]):
            out.append(Verdict(e, "person", f"again in {name}: {row.why()}", row))
        elif any(s.get("passes", [""]) != passes(dirs, row.groups) for s in e["sittings"]):
            out.append(Verdict(e, "person", f"far below its last run twice, and {name} counts another pass of a launch", row))
        elif not same or not all(agree(before.get(k), after.get(k)) for k in same):
            out.append(Verdict(e, "person", f"far below its last run twice, and {name} reads another speed", row))
        elif many >= TOGETHER:
            out.append(Verdict(e, "person", f"{many} rows of {group[0]} on one build fell on this device: the build or the "
                                            "device, which a second reading cannot tell", row))
        else:
            out.append(Verdict(e, "both", f"the same reading in {name}", row))
    return out


# ---------------------------------------------------------------- the state

def state_path(top):
    return os.path.join(top, STATE_REL)


def load(top):
    """The entries, or [] without a file. A file that cannot be read raises: a post that cannot read what is held must
    not commit as if nothing were."""
    try:
        with open(state_path(top), encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return []
    if not isinstance(doc, dict) or not isinstance(doc.get("held"), list):
        raise ValueError(f"{STATE_REL} is not a {STATE_SCHEMA} document")
    return doc["held"]


def save(top, entries):
    path = state_path(top)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".held-rows.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"schema": STATE_SCHEMA, "held": entries}, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def entry_id(name, group=None):
    stem = re.sub(r"-(?:android|ios|mac)$", "", name).replace("-dashboard-v1", "")
    if not group:
        return stem
    row = " ".join((group[0], group[1].replace("/", " "), *group[2:]))
    return stem + "-" + re.sub(r"[^a-z0-9]+", "-", row.lower()).strip("-")


def payload(dirs):
    """The sitting's last payload dir, else its last dir."""
    names = [n for n, d in dirs.items() if d.session.get("phase") == "payload"] or list(dirs)
    return dirs[names[-1]]


def passes(dirs, groups):
    """The passes that the launches of `groups` count: a number of the second one is never held against one of the first."""
    return sorted({m["row"].get("counted_pass") or "" for d in dirs.values() for m in d.members if m["group"] in groups and isinstance(m["row"], dict)})


def sitting_part(row, dirs, number=prompt_speed, counted=gave_number):
    """What the state keeps of one sitting of a held row."""
    got = [n for n in dirs if row.group in dirs[n].groups]
    return {"dir": got[-1] if got else payload(dirs).name, "of": list(dirs), "started": payload(dirs).session.get("started"), "files": sorted(f for fs in row.files.values() for f in fs),
            "partners": sorted(list(g) for g in row.partners), "passes": passes(dirs, row.groups),
            "readings": [[list(k), v] for k, v in sorted(readings(dirs, row.groups, number).items())],
            "counted": sorted(list(k) for k, v in readings(dirs, row.groups, counted).items() if v),
            "details": row.details}


def entry_of(kind, group, part, dirs, now):
    """The fields every row entry has. "rows": the cells rows to measure again, a release's with its pinned row's."""
    src = next((d for d in dirs.values() if any(c["group"] == group for c in d.cells)), payload(dirs))
    s = src.session
    texts = [c["text"] for c in src.cells if c["group"][:3] == group[:3] and (len(group) == 3 or c["group"] in (group, group[:3]))]
    return {"id": entry_id(part["dir"], group), "kind": kind, "group": list(group), "sittings": [part],
            "device": s.get("device_key"), "display": s.get("device_display") or s.get("device_key"),
            "platform": s.get("platform"), "campaign": f"results/raw/{src.name}", "cells_file": s.get("cells"),
            "catalog": s.get("extra_catalog"), "rows": texts, "since": now_text(now)}


def row_entry(row, dirs, number=prompt_speed, now=None, counted=gave_number):
    """The state's entry of a row that stays back. One of a release that failed as a whole is decided at once: this
    reading stays out, nothing waits for a decision, and the release's next run is judged by itself."""
    e = {**entry_of("row", row.group, sitting_part(row, dirs, number, counted), dirs, now), "rules": row.rules, "why": row.why(),
         "why_public": row.why(), "fell": sorted([list(k) for k in row.fell]), "builds": sorted(row.builds),
         "status": "again" if row.repeat else "person", "lines": row.lines, "unrun": row.unrun, "exits": sorted(row.exits)}
    if row.down:
        close(e, "back", DOWN_WHY, now)
    elif payload(dirs).session.get("spread_only"):      # measured again by itself it would be in the tables
        close(e, "back", SPREAD_WHY, now)
    return e


def release_entries(results, dirs, now=None):
    """The entries of the releases the checker let out as slower than the pinned one, seen in one run ("release_slower" in its
    JSON): nothing is held, the row is only measured once more. "measure": what was slower, "repeat" false: no second run is
    asked for."""
    out = {}
    for r in results:
        d = dirs[r["name"]]
        for x in (x for x in r.get("release_slower") or [] if x.get("repeat", True)):
            for g in {m["group"] for m in d.members if m["record"] in set(x["records"])}:
                part = {"dir": d.name, "files": [], "readings": [], "details": [x["detail"]]}
                out[g] = {**entry_of("release", g, part, dirs, now), "rules": [], "why": "a new release "
                          + ("whose first token comes later than the pinned one's" if x.get("measure") == "first token" else
                             "slower than the pinned one") + ", seen in one run", "status": "again"}
    return list(out.values())


def sitting_entry(dirs, why, needs=(), now=None):
    """The entry of a sitting that is held whole. `needs`: campaign dirs that must be committed first."""
    s = payload(dirs).session
    return {"id": entry_id(payload(dirs).name), "kind": "sitting", "dirs": list(dirs), "why": "; ".join(why),
            "device": s.get("device_key"), "display": s.get("device_display") or s.get("device_key"),
            "cells_file": s.get("cells"), "started": s.get("started"), "needs": sorted(set(needs)),
            "since": now_text(now), "status": "person"}


def put(entries, entry):
    """`entry` in place of the open one of its id (its first date stays), else at the end. An id is one row's: another row
    whose name makes the same one gets a number behind it."""
    first, n = entry["id"], 1
    while any(e["id"] == entry["id"] and e.get("group") != entry.get("group") for e in entries):
        n += 1
        entry = dict(entry, id=f"{first}-{n}")
    for i, e in enumerate(entries):
        if e["id"] == entry["id"] and e.get("status") in OPEN:
            entries[i] = dict(entry, since=e["since"])
            return entries[i]
    entries.append(entry)
    return entry


def close(entry, status, why, now=None):
    """status: "out" (its data is committed) or "back" (it stays out for good)."""
    entry.update(status=status, ended_why=why, ended=now_text(now))


def step(before, after):
    """What one commit changed in the state: the entries that differ, as they were and as it left them."""
    was, now = ({e["id"]: e for e in x} for x in (before, after))
    return {"before": [e for i, e in was.items() if now.get(i) != e], "after": [e for i, e in now.items() if was.get(i) != e]}


def without_step(entries, step):
    """The state without that one step: its commit is off the branch again. What was changed after it, by hand, stays."""
    was, left = ({e["id"]: e for e in step[k]} for k in ("before", "after"))
    out = []
    for e in entries:
        if left.get(e["id"]) != e:
            out.append(e)
        elif e["id"] in was:
            out.append(was[e["id"]])
    have = {e["id"] for e in out}
    return out + [e for i, e in was.items() if i not in left and i not in have]


def close_committed(entries, tree, now=None):
    """What HEAD holds (`tree`: its files) is not held any more: a post that ended between its commit and its state, or a commit
    by hand. Closes such entries, takes such a reading out of an entry that has another -> were there any?"""
    seen = False
    for e in entries:
        if e.get("status") not in OPEN or e["kind"] == "release":
            continue
        if e["kind"] == "sitting":
            if all(f"results/raw/{d}/SESSION.json" in tree for d in e["dirs"]):
                close(e, "out", "its data is committed", now)
                seen = True
            continue
        rest = [s for s in e["sittings"] if not s["files"] or not set(s["files"]) <= tree]
        if not rest:
            close(e, "out", "its data is committed", now)
        elif len(rest) < len(e["sittings"]):
            e["sittings"] = rest
        else:
            continue
        seen = True
    return seen


def has_sitting(top, dirs):
    """Is the sitting of these campaign dirs held whole, or was it decided that it stays out? Then its post is not owed any more
    (dashboard_job.owed_posts). A sitting of which only rows are held is not meant: until HEAD holds it, its post is still
    to come. A state that does not read says nothing."""
    names = {os.path.basename(d) for d in dirs}
    try:
        return any(e.get("kind") == "sitting" and e.get("status") != "out" and names <= set(e["dirs"]) for e in load(top))
    except (OSError, ValueError):
        return False


def rows_title(name):
    """The headline of a REVIEW.md that only names the rows which stayed out of a commit of the dir `name`."""
    return f"# REVIEW: {name}, rows held back"


def review_holds(top, name):
    """Whether a REVIEW.md gives the campaign dir `name` to a person: one that only names the rows which stayed out of its
    commit does not."""
    try:
        with open(os.path.join(top, "results", "raw", name, "REVIEW.md"), encoding="utf-8", errors="replace") as fh:
            return rows_title(name) not in fh.read().splitlines()[:2]
    except FileNotFoundError:
        return False


def kept_files(entries, names):
    """{file: its entry} of the rows of the dirs `names` that stay out, a decided one's too."""
    return {f: e for e in entries if e.get("kind") == "row" and e.get("status") != "out" for s in e["sittings"]
            for f in s["files"] if f.split("/")[2] in names}


def with_not_here(text, n):
    """SESSION.json's `text` with NOT_HERE = n, without the field for 0. Every other byte stays as the run wrote it."""
    doc = json.loads(text)
    doc.pop(NOT_HERE, None)
    out = re.sub(rf',\n "{NOT_HERE}": \d+(?=\n\}})', "", text)
    if n:
        doc[NOT_HERE] = n
        out = re.sub(r"\n\}(\s*)$", lambda m: f',\n "{NOT_HERE}": {n}\n}}{m[1]}', out)
    try:
        same = json.loads(out) == doc
    except ValueError:
        same = False
    return out if same else json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def withheld_text(rows):
    """WITHHELD.txt of a campaign dir: `rows` {group: why}; None when there is none to name."""
    if not rows:
        return None
    return WITHHELD_HEAD + "\n" + "".join(f"{group_text(g)}: {why}\n" for g, why in sorted(rows.items()))


def again_rows(root, now=None):
    """{campaign (results/raw/<name>): {"rows": [cells rows], "catalog"}} of the rows the job measures again, oldest first,
    at most AGAIN_MAX rows a device and never part of a row's; a row that has left its cells file is not measured. No state
    or an unreadable one: none (the job's week goes on without them)."""
    now = now or datetime.datetime.now()
    try:
        entries = load(root)
    except (OSError, ValueError):
        return {}
    out, used = {}, collections.Counter()
    # a held row before a release that is only looked at once more
    for e in sorted((e for e in entries if e.get("kind") in ("row", "release")),
                    key=lambda e: (e["kind"] == "release", e.get("since") or "")):
        if e.get("status") != "again" or e.get("platform") not in AGAIN_PLATFORMS or not e.get("rows") or e.get("rerun") is False:
            continue
        since = parse_now(e.get("since"))
        if since is None or (now - since).days >= OPEN_DAYS or used[e["device"]] + len(e["rows"]) > AGAIN_MAX:
            continue
        path = os.path.join(root, e.get("cells_file") or "")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                have = {ln.split("#", 1)[0].strip() for ln in fh}
            if not set(e["rows"]) <= have:
                continue
        used[e["device"]] += len(e["rows"])
        got = out.setdefault(e["campaign"], {"rows": [], "catalog": e.get("catalog")})
        got["rows"] += [r for r in e["rows"] if r not in got["rows"]]
    return out


def listing(top, now=None):
    """What is held now, oldest first -> [{"id", "device", "what", "why", "since", "next", "person", "step"}]. `person`: only a
    person can end it, `step` the command that does; otherwise `next` says what will. A row of a release beside the pinned one that
    no second reading decides is a finding about that release (`finding`: its version), not a person's. A release that is only measured
    once more is not held and not listed."""
    now = now or datetime.datetime.now()
    taken = {(c, r) for c, x in again_rows(top, now).items() for r in x["rows"]}
    out = []
    for e in load(top):
        if e.get("status") not in OPEN or e["kind"] == "release":
            continue
        since = parse_now(e.get("since"))
        late = since is None or (now - since).days >= OPEN_DAYS
        about = e["group"][3] if e["kind"] == "row" and len(e["group"]) > 3 and (e["status"] == "person" or late) else ""
        person = not about and (e["status"] == "person" or late)
        back = f'python3 scripts/dashboard_post.py --keep-back {e["id"]} --why "<reason>"'
        if e["kind"] == "sitting":
            what = " ".join(e["dirs"])
            nxt = ("a person decides" if late else "goes out by itself once its cause is gone (an allow-list line, the "
                   "registry, a run flag's line, its reference, the program): the first post after that looks at it")
            step = "python3 scripts/dashboard_post.py " + " ".join(f"results/raw/{d}" for d in e["dirs"])
        else:
            what = f"{group_text(e['group'])} of " + " and ".join(s["dir"] for s in e["sittings"])
            nxt = (f"a finding about {about}: it stays out, nobody is asked" if about else "a person lets it out or keeps it back" if person else
                   "measured again at the device's next sitting" if any((e["campaign"], r) in taken for r in e["rows"]) else
                   "decided by the device's next sitting that measures it")
            step = f'python3 scripts/dashboard_post.py --let-out {e["id"]} --why "<reason>"'
            if not any(s["files"] for s in e["sittings"]):      # no reading exists: there is nothing to let out
                nxt, step, back = "a person closes it, or has it measured by hand" if person else nxt, back, ""
        why = e["why"]
        details = e.get("details", ())
        if e["kind"] == "row" and set(e.get("rules", ())) & set(RECORD_DETAILS):
            details = [t for s in e["sittings"] for t in s.get("details", ())]
        if details:
            why += ": " + "; ".join(dict.fromkeys(details))
        why += (f"; not settled in {OPEN_DAYS} days" if late and e["status"] == "again" else "")
        out.append({"id": e["id"], "device": e.get("device"), "since": e.get("since"), "person": person, "next": nxt,
                    "what": what, "why": why, "finding": about,
                    "step": "   or   ".join(x for x in (step, back) if x) if person or about else ""})
    return sorted(out, key=lambda x: x["since"] or "")


def release_findings(top, now=None, cut=None):
    """What the runs since `cut` (else of the last day) found about releases beside the pinned one, a line for each release and run -> [{"id", "device",
    "what", "why", "since", "next", "person", "step"}] as listing() has them. A fact of that version and nobody's step: the morning
    check says it once."""
    cut, runs = cut or (now or datetime.datetime.now()) - datetime.timedelta(days=1), collections.OrderedDict()
    for e in load(top):
        since = parse_now(e.get("settled") or e.get("since"))
        if (e.get("kind") == "row" and len(e["group"]) > 3 and (e["status"] == "person" or e.get("ended_why") == DOWN_WHY)
                and since and since >= cut):
            runs.setdefault((e.get("device"), e["sittings"][-1]["dir"], e["group"][3]), []).append(e)
    out = []
    for (device, name, tag), es in runs.items():
        _, n, why = release_words(es)[0]
        details = [t for e in es if set(e.get("rules", ())) & set(RECORD_DETAILS) for t in e["sittings"][-1].get("details", ())]
        why += ": " + "; ".join(dict.fromkeys(details)) if details else ""
        rows = ", ".join(group_text(e["group"][:3]) for e in es) if n < TOGETHER else f"{n} lines"
        out.append({"id": es[0]["id"], "device": device, "what": f"{tag} beside the pinned version, {rows} of {name}", "why": why,
                    "since": es[0].get("settled") or es[0]["since"],
                    "next": f"a finding about {tag}: it stays out, nobody is asked", "person": False, "step": ""})
    return out
