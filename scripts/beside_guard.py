"""What a newer release measured beside the pinned one may cost: no more than minutes, and never the pinned rows' night.

A cells row with beside=<tag> runs the newer release right with its pinned row (docs/dashboard-cells-v1.md). A release that
hangs, crashes or is not on the phone is left out by these rules, and the rest of the list runs as if it had no such row.
They are kept per build, "<runtime>/<engine-build>": one LiteRT-LM release has two on a phone, one for the CPU and one for
the GPU, and one of them can be well while the other is not.

  the week    Before each newer launch the pinned launches still to come and that launch must end by END_ENV. At the
              start of a round the remaining rounds needed for pairs must fit too. Otherwise the pinned rows go on
              alone and the release keeps its turn (NO_WEEK).

  the hang    A reply has a limit of its own (launch_limit): LIMIT_FACTOR times what a reply of the pinned row's newest good
              launch of this run took, at least LIMIT_MIN_S (LIMIT_MIN_LONG_S for a slow_row) and at most LIMIT_MAX_S;
              LIMIT_MAX_S while the pinned row has none. A launch of two passes may take twice that and its rest
              (run_cell.longest_launch); of a llama-bench run, which is two launches, the longer one counts.
              The first launch that reaches it leaves the build out.
  the crash   CRASHES launches in a row, on as many different rows (on all rows of the build, where the list has fewer),
              that end with an exit code or without a record. A launch that ends well, or whose reply alone is bad, ends
              the row. A launch whose pinned row crashed too, at its newest launch or at the next one, does not count: the
              phone or the model file may be at fault. Either of the two may come first in a round
              (run_campaign.round_order).
  the next    A crash right after which a pinned launch crashes too, where the pinned launch before the two ended well and
              the row had not crashed: the build is left out at once. This takes for granted that the first crash is the
              reason for the second (memory not given back yet, a driver not back yet). A phone that goes away in a launch
              of the build looks the same: that costs the build one night.
  slow        A night has SLOW_BUDGET_S for what the launches of newer releases take beyond as many of their pinned rows
              (over), with both replies of a launch, all builds and all lists of the phone together, and the hours of a day
              (DAY) have as much again. Once it is used up no row beside runs any more in that time (SPENT), and the pinned
              rows go on. Then each build is slow whose launches took at least SLOW_TIMES as long as the pinned launch
              beside them, their rests apart (worked): the median of ENOUGH of them or more (too_slow). That counts against
              it. A release that is a quarter slower everywhere uses the time up as well: that is a result, and the next
              night measures it again. The runner writes after each launch what a build took into BESIDE.txt (times), so that
              a run that is cut has said it too; the job hands the sum so far to the next run (used_before, USED_ENV). A
              launch that left no record counts with the time it took.
  the fall    A llama.cpp launch can reply at a small share of what the same file does in the launches around it
              (cell_gate.fell), the pinned release's as well as the newer one's, in either of its two replies. The time it takes
              counts, but whether the release is slow is asked of the launches that did not fall. A pinned launch that fell is
              no measure for the newer one. A release that is that slow all the time looks the same at first: it is slow by
              ENOUGH launches that all fell, one after the other, over the nights. A launch that does not fall begins that
              count anew.
  how long    Three crashes in a row: until the end of the run, and until the night is over (nights) once CRASHES different
              rows of the build were left out for it in that night, over all its lists: one model that fails in a list of
              its own takes no other list's rows. The others: until the night is over.
              Left out on NIGHTS nights for the same cause: until it is given another try by hand (dashboard_job.py <phone>
              --try-beside <tag>). A night in which the build ran whole in a list (Guard.whole) and was left out of none
              begins that count anew.
  not there   A build that is not on the phone, a phone without room for the weight caches of its rows, or a list that no
              night is long enough for with its rows, leaves the build out of that one run (scripts/dashboard_job.py looks
              before each). A row whose pinned row does not run because its tool is not on the phone goes with it.

android/bench/run_campaign.py keeps all but the last two (Guard). It writes one line for each row it leaves out into
SKIPPED.txt (line_of) and one for each build that ran whole into BESIDE.txt, next to those with the times.
scripts/dashboard_job.py copies those lines into the sitting's SESSION.json, reads out of them how long a build stays out
(left_out_before) and tells the ledger what became of the release (said_of): there is no list of sick releases anywhere
else, so a sitting nobody can read costs one more try and never a release its place.
"""
import datetime
import itertools
import json
import math
import re
import statistics
import time

from cell_gate import fell

# Give a throttled phone time to finish. Scale the timeout with the pinned reply and allow
# a higher minimum for llama.cpp on long inputs. LIMIT_MAX_S caps the wait per reply.
LIMIT_FACTOR, LIMIT_MIN_S, LIMIT_MIN_LONG_S, LIMIT_MAX_S = 4, 600, 1200, 1800
# All builds share the allowance for extra time spent on slow launches.
SLOW_BUDGET_S = 1800        # of one night, and of one day, for all builds and lists
SLOW_TIMES, ENOUGH = 2, 3
DAY = 9, 20                 # a sitting that starts from 09:00 until 20:00 is one by day (period_of)
CRASHES = 3
NIGHTS = 2
# the flags (conditions.protocolFlags) of a launch that loaded an engine's library out of another build, or did not say which
OTHER_PART = re.compile("engine-part-(of-another-build|not-said)")
NEW_NIGHT_H = 12            # a new night begins with the first sitting at least this long after the first one of the night before
CRASHED, HUNG, SLOW = "crashed", "hung", "slow"
SPENT = "budget-spent"      # nothing held against the build: the newer releases had their time of the night
NOT_THERE, NO_ROOM, NO_TIME = "not-on-the-phone", "no-room", "no-time"      # the job looks at these before each run
NO_TURN, NO_WEEK = "not-its-turn", "no-time-this-week"      # and at these, for all lists of the week (scripts/beside_turns.py)
WAITS = {NO_ROOM: "no room", NO_TIME: "no night is long enough", NO_TURN: "another list's turn", NO_WEEK: "no time"}      # in a word, for a week
NO_PINNED = "no-pinned-row"         # of a single row: the build's others run
OF_ROWS = (NO_PINNED,)
CAUSES = (CRASHED, HUNG, SLOW, SPENT, NOT_THERE, NO_ROOM, NO_TIME, NO_TURN, NO_WEEK, *OF_ROWS)
LASTING = (CRASHED, HUNG, SLOW)     # the release's own
# a run left out for one of these was no try of the release (its list goes first)
NO_TRY = (SPENT, NOT_THERE, NO_ROOM, NO_TURN, NO_WEEK, *OF_ROWS)
# android/bench/run_cell.py's exit codes for a beside= row, besides 0 and 1: the build is not its pins entry's (nothing was
# launched), the launch reached its limit and the engine is gone, and the same with an engine that is still there
PIN_MISMATCH, CUT, ENGINE_STAYS = 5, 124, 125
ENV = "BENCH_BESIDE_OUT"    # the job's word to the runner: {build: {"cause", "exit", "since", "short"}} left out from the first round on
END_ENV = "BENCH_BESIDE_END"        # [latest end in epoch seconds, {launch label: seconds with rest}]
USED_ENV = "BENCH_BESIDE_USED"      # and what the builds used of the night's budget before this run: used_before
LINE = re.compile(r"^CELL_LEFT_OUT (\S+) (\S+) (\S+) beside=(\S+)((?: [\w-]+=\S*)*)\s*$")
WHOLE = re.compile(r"^BESIDE_WHOLE build=(\S+) beside=\S+ rows=\d+\s*$")
TIME = re.compile(r"^BESIDE_TIME build=(\S+) beside=(\S+) run=(\S+) over=(-?\d+) slower=(\S*)\s*$")
LONG_TEXT = re.compile(r"^(?:long-context|native-benchmark)-(\d+)")
# the engines this bench starts on a phone, as `ps -A` names them (scripts/dashboard_job.py reads it here)
ENGINES_RE = re.compile(r"litert_lm|llama|ortgenai_run|model_benchmark|executorch|et_native_|et_gemma4_|gemma4_e2e_")


def launch_label(runtime, backend, model_id, task, file="", beside=""):
    """The runner and its time plan share this label. A folder can hold a separate model."""
    name = f"{runtime}{'/' + backend if backend else ''} {model_id} {task}"
    if file and "/" in file and not file.startswith(("/", "~/", "./", "../")):
        name += f" file={file}"
    return name + (f" beside={beside}" if beside else "")


def build_of(cell):
    """The build a beside= row runs, "<runtime>/<engine-build>"; None for any other row (run_campaign.parse_cells and
    render_dashboard.load_cells rows alike)."""
    opts = cell["opts"]
    return f"{cell['runtime']}/{opts.get('engine-build') or opts['beside']}" if opts.get("beside") else None


def slow_row(cell):
    """Whether a well engine is known to take LIMIT_MIN_S and more for one launch of this row: llama.cpp with a long text."""
    text = LONG_TEXT.match(cell["task"])
    return cell["runtime"] == "llama.cpp" and bool(text) and int(text[1]) >= 1000


def worked(conditions):
    """Seconds a launch worked, from its record's conditions. The rest between its two replies, and the one between the two
    launches of a llama-bench run, lie in its own time and are the same for each release: with them in, one twice as slow
    would look like less."""
    each = [launch["elapsedSeconds"] for launch in conditions.get("launches") or () if launch.get("elapsedSeconds")]
    return sum(each) or max((conditions.get("elapsedSeconds") or 0) - (conditions.get("restBeforeSecondPassSeconds") or 0), 0)


def launch_limit(pinned_s, slow=False):
    """Seconds one reply of a beside= row may take; `pinned_s`: those of a reply of its pinned row's newest good launch, None:
    none; `slow`: slow_row of it."""
    if not pinned_s:
        return LIMIT_MAX_S
    return int(min(max(LIMIT_FACTOR * pinned_s, LIMIT_MIN_LONG_S if slow else LIMIT_MIN_S), LIMIT_MAX_S))


# ---------------------------------------------------------------- the line of a row that is left out

def line_of(arm, cell, cause, **said):
    """One row's line for SKIPPED.txt. It begins as the row's line in FAILURES.txt does; what follows is key=value."""
    opts = cell["opts"]
    said = {"cause": cause, **said, "build": opts.get("engine-build") or opts["beside"], "regime": opts.get("regime")}
    return f"CELL_LEFT_OUT {arm} {cell['model_id']} {cell['task']} beside={opts['beside']} " + " ".join(
        f"{k}={v}" for k, v in said.items() if v is not None)


def read_line(line):
    """{"arm", "model", "task", "beside", "build": "<runtime>/<engine-build>", "cause", ...} of such a line, None for
    another."""
    m = LINE.match(line)
    if not m:
        return None
    said = dict(kv.split("=", 1) for kv in m[5].split())
    if said.get("cause") not in CAUSES:
        return None
    runtime = next((r for r in ("litert-lm", "llama.cpp", "executorch", "onnxruntime-genai") if m[1].startswith(r)), m[1])
    return {**said, "arm": m[1], "model": m[2], "task": m[3], "beside": m[4],
            "build": f"{runtime}/{said.get('build') or m[4]}"}


# ---------------------------------------------------------------- in the runner

class Guard:
    """The builds beside the pinned ones in one run of the phone's runner: which are left out, from when, and why.

    `rows`: the run's rows (run_campaign.parse_cells). `write`: takes one line for SKIPPED.txt. `arm_of` and `same`: the
    runner's own names of a row, `same` one that a beside= row shares with its pinned row. `before`, `used`: the texts of ENV
    and USED_ENV."""

    def __init__(self, rows, write, arm_of, same, before=None, used=None):
        self.epoch = time.time() - time.monotonic()
        self.launch_end = self.wait_until = None
        self.short_limit = False
        self.rows = [r for r in rows if build_of(r)]
        self.write, self.arm_of, self.same = write, arm_of, same
        self.outs = {}          # build -> the cause
        self.failing = {}       # build -> [(row, its name, exit code, rc)] of its newest launches, as far back as all crashed
        self.made = {}          # id(row) -> its launches
        self.finished = set()   # id(row): all its launches made, the last one ended well; it has no block re-run (in_pair)
        self.unwell = set()     # the builds with a launch that crashed or was cut
        # (row, seconds, {pass: tokens a second of its reply}) of each launch, {} for one that left no reply; a pinned row's good ones
        self.timed = []
        self.pinned_crashed = set()     # the names of the pinned rows whose newest launch crashed
        self.after = None       # (build, exit code) when the launch just before this one was a crash of it
        self.phone_ok = False   # the newest pinned launch ended well, one that a crash took along apart
        self.used = self._used(used)    # build -> {"over", "slower", "before"} of used_before
        self.run, self.told = f"{time.time_ns():x}", {}     # this run's name in its BESIDE_TIME lines; build -> the newest of them
        for build, said in self._before(before).items():
            self._leave_out(build, said["cause"], exit=said.get("exit"), since=said.get("since"), short=said.get("short"))

    @staticmethod
    def _used(text):
        """What USED_ENV says. A text that does not read says nothing: the night's budget begins with this run."""
        try:
            return {b: {"over": float(u.get("over") or 0),
                        **{k: [(float(times), bool(fell)) for times, fell in u.get(k) or ()] for k in ("slower", "before")}}
                    for b, u in json.loads(text or "{}").items()}
        except (ValueError, TypeError, AttributeError):
            return {}

    @staticmethod
    def _before(text):
        """The builds ENV names. A text that does not read names none: they are tried."""
        try:
            named = json.loads(text or "{}")
            return {b: said for b, said in named.items() if isinstance(said, dict) and said.get("cause") in CAUSES}
        except (ValueError, AttributeError):
            return {}

    def plan(self, text, rows, label, rest):
        """Read END_ENV. With no readable plan the launches run as before."""
        self.end = self.launch_by = None
        if text is None:
            return
        try:
            end, lengths = json.loads(text)
            if type(end) in (int, float) and math.isfinite(end) and all(type(n) in (int, float) and n > 0 and math.isfinite(n) for n in lengths.values()):
                self.expected = {id(r): max(lengths[label(r)] - rest(r), 0.0) for r in rows if not self.out(r)}
                self.end = end
                return
        except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
            pass
        print(f"WARN cannot read {END_ENV}, running without a time check for newer releases", flush=True)

    def check(self, now, remaining, before, rest, took, start):
        """At a round's start keep its lines through MIN_RUNS, to the end of each row's runs=. At a launch
        keep only that line and the pinned rows. The longest wall time of each row excludes the preceding rest."""
        if self.end is None or not any(build_of(row) for *_, row in remaining):
            return
        from changed import MIN_RUNS
        first = remaining[0][3]
        through = MIN_RUNS if start else 0
        ratios = [seconds / self.expected[k] for k, seconds in took.items() if self.expected.get(k)]
        pace = statistics.median(ratios) if ratios else 1
        ready, need = now + max(before, rest(first)), 0.0
        for i, (n, _, _, row) in enumerate(remaining):
            if i and build_of(row) and n > through:
                continue
            own = rest(row)
            need += (max(before, own) if i else 0) + took.get(id(row), self.expected[id(row)] * pace)
            before = own
        self.launch_by = self.end - need
        # Even a hung engine must leave the remaining launches their time.
        self.launch_end = self.launch_by + took.get(id(first), self.expected[id(first)] * pace)
        self.late(ready)

    def late(self, ready):
        """Check again after the rest and any wait for a cool phone."""
        if self.launch_by is None or ready <= self.launch_by:
            return False
        self.end = self.launch_by = None
        print("no time this week: the pinned rows run on alone", flush=True)
        for build in dict.fromkeys(build_of(r) for r in self.rows if not self.out(r) and id(r) not in self.finished):
            self._leave_out(build, NO_WEEK)
        return True

    def out(self, row):
        """Whether this row runs no more."""
        return build_of(row) in self.outs

    def in_pair(self, row):
        """Whether this row runs in turns with its other release: it is a row beside a pinned one, or the pinned one, and the
        build is not left out."""
        return self.same(row) in {self.same(r) for r in self.rows if not self.out(r)}

    def whole(self):
        """At the end of a run: one line for BESIDE.txt for each build whose rows had all their launches, each of which ended
        well (a bad reply is no crash)."""
        for build in dict.fromkeys(map(build_of, self.rows)):
            rows = [r for r in self.rows if build_of(r) == build]
            if build not in self.outs and build not in self.unwell and all(id(r) in self.finished for r in rows):
                yield f"BESIDE_WHOLE build={build} beside={rows[0]['opts']['beside']} rows={len(rows)}"

    def times(self):
        """After a launch: one line for BESIDE.txt for each build whose times it changed; the newest one of a run holds (newest).
        over: the seconds its launches took beyond their pinned ones, slower: how many times as long as the pinned launch beside
        it each of them took that left a reply, with an f after one that fell."""
        for build in dict.fromkeys(build_of(launch[0]) for launch in self.timed if build_of(launch[0])):
            tag = next(r["opts"]["beside"] for r in self.rows if build_of(r) == build)
            line = (f"BESIDE_TIME build={build} beside={tag} run={self.run} over={self.over(build)} "
                    f"slower={','.join(f'{times:.2f}' + 'f' * fell for times, fell in self._slower(build))}")
            if self.told.get(build) != line:
                self.told[build] = line
                yield line

    def _leave_out(self, build, cause, **said):
        self.outs[build] = cause
        for row in self.rows:
            if build_of(row) == build and id(row) not in self.finished:
                self.write(line_of(self.arm_of(row), row, cause, **said, launches=self.made.get(id(row), 0)))

    def launched(self, row, rc, records, limit=None, took=None):
        """After a call of run_cell.py: `rc` is its exit code, `records` the records it wrote, `limit` the seconds a launch had,
        `took` the seconds until the call ended, which count when it left no record. The first call of a row makes a launch
        more, which builds the engine's caches: the longest one counts."""
        build, name = build_of(row), self.same(row)
        said = [r.get("conditions") or {} for r in records]
        bad = next((c["exitCode"] for c in said if c.get("exitCode") not in (0, None)), None)
        crashed = rc != 0 and (not records or bad is not None)      # else it ran to its end, whatever its reply was
        seconds = max(map(worked, said), default=0)     # two passes of one launch are two records
        mixed = any(OTHER_PART.match(flag) for c in said for flag in c.get("protocolFlags") or ())
        if seconds and not (build is None and crashed):
            speeds = {c.get("iterationIndex") or 1: (r.get("metrics") or {}).get("decodeTokensPerSecond")
                      for c, r in zip(said, records) if worked(c) == seconds}
            self.timed.append((row, seconds, {} if mixed else {n: speed for n, speed in speeds.items() if speed}))
        elif build is not None and rc != PIN_MISMATCH:
            hung = rc in (CUT, ENGINE_STAYS)    # it had `limit`, its rests in it; llama_two_pass.sh may have given up sooner
            self.timed.append((row, (min(limit, limit if took is None else took) if hung else took) or 0, {}))
        after, self.after = self.after, None
        if build is None:
            self._pinned_launched(name, crashed, bad, after)
            return
        self.made[id(row)] = self.made.get(id(row), 0) + 1
        if build in self.outs:
            return
        if rc in (CUT, ENGINE_STAYS):
            if rc == CUT and self.short_limit:
                self._leave_out(build, NO_WEEK)
            else:
                self._leave_out(build, HUNG, limit=limit)
        elif crashed:
            self.unwell.add(build)
        elif self.made[id(row)] >= int(row["opts"].get("runs", "3")):
            self.finished.add(id(row))
        if not crashed:
            self.failing.pop(build, None)
        elif name not in self.pinned_crashed and build not in self.outs:
            if rc != PIN_MISMATCH:      # else nothing was launched
                self.after = (build, bad)
            rows = self.failing.setdefault(build, [])
            rows.append((id(row), name, bad, rc))
            all_rows = sum(build_of(r) == build for r in self.rows)
            if len(rows) >= CRASHES and len({r[0] for r in rows}) >= min(CRASHES, all_rows):
                wrong_files = all(r[3] == PIN_MISMATCH for r in rows)
                self._leave_out(build, NOT_THERE if wrong_files else CRASHED, exit=bad)
        self._budget()

    def _budget(self):
        """Once the newer releases took SLOW_BUDGET_S more in this night than their pinned rows, none of them runs any more. What
        is the build's own is only that it was slow (too_slow)."""
        night, none = {}, {"over": 0, "slower": [], "before": []}
        for build in {**self.used, **dict.fromkeys(map(build_of, self.rows))}:
            before = self.used.get(build, none)
            night[build] = {"over": before["over"] + self.over(build), "slower": [*before["slower"], *self._slower(build)],
                            "before": before["before"]}
        if total(night) > SLOW_BUDGET_S:
            for build in dict.fromkeys(map(build_of, self.rows)):
                if build not in self.outs:
                    used = night[build]
                    self._leave_out(build, SLOW if too_slow(used["slower"], used["before"]) else SPENT,
                                    over=round(used["over"]) if used["over"] > 0 else None)

    def _slower(self, build):
        """[(how many times as long as the pinned launch beside it, whether it fell)] of this build's launches that replied. A launch
        that loaded a library of another build (OTHER_PART) says nothing of the release, whichever of the two it was; its
        time counts all the same."""
        return [(round(launch[1] / beside[1], 2), self._fell(launch)) for launch, beside in self._pairs(build) if launch[2] and beside[2]]

    def over(self, build):
        """Seconds the launches of this build took in this run beyond as many of their pinned rows."""
        return round(sum(launch[1] - beside[1] for launch, beside in self._pairs(build)))

    def _pairs(self, build):
        """(a launch of this build, the pinned launch beside it) each: launch by launch, so that a phone that slows down in a
        later round slows both. A pinned launch that fell or says nothing of its release is passed over; one that is still to come counts as the newest one
        before it."""
        pinned_ones = [launch for launch in self.timed if build_of(launch[0]) is None]
        for row in self.rows:
            if build_of(row) == build:
                own = [launch for launch in self.timed if launch[0] is row]
                pinned = [launch for launch in pinned_ones if self.same(launch[0]) == self.same(row)]
                pinned = [launch for launch in pinned if launch[2] and not self._fell(launch)] or pinned
                yield from zip(own, pinned + pinned[-1:] * len(own))

    def _fell(self, launch):
        """Whether one of this launch's replies fell (cell_gate.fell), as far as the run's own launches of that file tell: a
        first reply is compared with first ones, a second with second ones. Looked for only where it is known to happen, on
        llama.cpp: anywhere else a slow reply is a slow release. In the first round the row has one other launch, its other
        release's: that one is the measure then (fell() takes no list of one value)."""
        row, _, replies = launch
        if row["runtime"] != "llama.cpp":
            return False
        others = [o for o in self.timed if o is not launch and o[0]["model_id"] == row["model_id"] and all(
            o[0]["opts"].get(k) == row["opts"].get(k) for k in ("backend", "file")) and o[0]["runtime"] == row["runtime"]]
        for n, reply in replies.items():
            by_task = {}
            for other, _, said in others:
                if n in said:
                    by_task.setdefault(self.same(other), []).append(said[n])
            beside = by_task.pop(self.same(row), [])
            if fell(reply, beside * 2 if len(beside) == 1 else beside, by_task.values()) is not None:
                return True
        return False

    def _pinned_launched(self, name, crashed, bad, after):
        """After a launch of a pinned row; `after`: the crash of a build beside it that came right before."""
        if crashed and after and self.phone_ok and name not in self.pinned_crashed:
            if after[0] not in self.outs:
                self._leave_out(after[0], CRASHED, exit=after[1], next=bad or "no-record")
            return      # the row's own next launch is judged as if this one had not been
        self.phone_ok = not crashed
        if crashed:
            self.pinned_crashed.add(name)
            self.failing = {b: [r for r in rows if r[1] != name] for b, rows in self.failing.items()}
        else:
            self.pinned_crashed.discard(name)


def end_engine(shell, kills=2, wait_s=10, last_s=300, poll_s=0.5, clock=time.monotonic, sleep=time.sleep):
    """After a launch that was cut at its limit (its runner has sent the engine a KILL): read the phone's process list until
    no engine is on it, and send what is still there after `wait_s` another KILL, `kills` times. After the last one it looks
    for `last_s`: giving up costs the phone's whole night. -> CUT, or ENGINE_STAYS when one is left at the end or the list
    could not be read. `shell`: runs a command on the phone and returns its output; raises when it cannot."""
    for n in range(kills + 1):
        end = clock() + (wait_s if n < kills else last_s)
        while True:
            try:
                rows = [ln.split() for ln in shell("ps -A").splitlines() if ENGINES_RE.search(ln)]
                left = {r[1]: r[-1] for r in rows if len(r) > 2 and r[1].isdigit()}
                words = "an engine still runs on the phone: " + ", ".join(f"{name} (pid {pid})" for pid, name in left.items())
            except Exception as e:  # noqa: BLE001 — a phone that does not answer is asked again, and is never taken as free
                left, words = None, f"the phone's process list could not be read ({type(e).__name__}: {str(e)[:160]})"
            if left == {}:
                print("the phone's process list shows no engine any more", flush=True)
                return CUT
            if clock() >= end:
                break
            sleep(poll_s)
        print(words + (", sent another KILL" if left and n < kills else ""), flush=True)
        if left and n < kills:
            try:
                shell(f"kill -9 {' '.join(left)}")
            except Exception:  # noqa: BLE001 — it ended in between, or the phone is gone: the list says which
                pass
    return ENGINE_STAYS


# ---------------------------------------------------------------- in the job: the nights before, and the ledger's words

def moment(started):
    """The time of "YYYY-MM-DD HH:MM:SS", None when it does not read."""
    try:
        return datetime.datetime.strptime(str(started)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def period_of(at):
    """Whose SLOW_BUDGET_S a sitting that starts at `at` draws on: (the day, whether it is the night that follows it). A sitting
    by day is there for the lines beside, whatever the night before it used up."""
    by_day = DAY[0] <= at.hour < DAY[1]
    return at.date() - datetime.timedelta(days=at.hour < DAY[0]), not by_day


def nights(starts):
    """The night of each start (datetimes), counted from 0, in the order given. The hours from an evening to the morning are one
    night, also when a sitting by day came NEW_NIGHT_H before the last of them."""
    first, night, period, out = None, -1, None, {}
    for at in sorted(starts):
        if first is None or at - first >= datetime.timedelta(hours=NEW_NIGHT_H) and period_of(at) != period:
            first, night = at, night + 1
        out[at], period = night, period_of(at)
    return [out[at] for at in starts]


def last_of(bad, well):
    """The last of the first NIGHTS nights in `bad` ({night: the starts of its sittings that say so}) with none of `well` between
    them and NEW_NIGHT_H from the first start to the last: a sitting by day can begin a night of its own a few hours after
    another night. None when there are not so many."""
    order = sorted(bad)
    return next((end for first, end in zip(order, order[NIGHTS - 1:]) if not any(first < n < end for n in well)
                 and max(bad[end]) - min(bad[first]) >= datetime.timedelta(hours=NEW_NIGHT_H)), None)


def total(used):
    """Seconds of the night's budget that are used up; `used`: used_before's."""
    return sum(max(u["over"], 0) for u in used.values())


def read_slower(text):
    """[(times, whether it fell)] of a slower= (Guard.times); [] when it does not read."""
    try:
        return [(float(word.rstrip("f")), word.endswith("f")) for word in text.split(",") if word]
    except ValueError:
        return []


def too_slow(launches, before=(), after=()):
    """Whether a build is slow by its launches of a night whose time is used up: [(how many times as long as the pinned launch
    beside it, whether it fell)]. `before`, `after`: those of its other nights, in order: long rows can use the time up with
    two launches, and then the nearest ones are asked as well."""
    before = before[::-1]
    times = [n for n, fell in launches if not fell]
    if times:
        more = [n for n, fell in (*before, *after) if not fell]
    else:
        times = [n for n, _ in launches]
        more = [n for side in (before, after) for n, _ in itertools.takewhile(lambda launch: launch[1], side)]
    times += more[:max(ENOUGH - len(times), 0)] if times else []
    return len(times) >= ENOUGH and statistics.median(times) >= SLOW_TIMES


def newest(lines):
    """The lines of a BESIDE.txt without the BESIDE_TIME lines that a later one of the same run and build has taken the place of."""
    last = {(m[1], m[3]): n for n, m in enumerate(map(TIME.match, lines)) if m}
    return [ln for n, ln in enumerate(lines) if n in last.values() or not TIME.match(ln)]


def lines_of(session, key):
    """The lines a sitting's SESSION.json has under `key`; [] when they do not read."""
    return [ln for ln in session[key] if isinstance(ln, str)] if isinstance(session.get(key), list) else []


def _by_night(sessions, now):
    """(the readable sessions in order, the night of each, the night of `now`, [(when, words)] of the --try-beside, {period_of:
    {build: {"night", "started", "tag", "over", "slower"}}} put together from the BESIDE_TIME lines). How slow a build was before a
    --try-beside that names it is not in there, the time it used is."""
    sessions = sorted((s for s in sessions if isinstance(s, dict) and moment(s.get("started"))), key=lambda s: s["started"])
    *night_of, tonight = nights([moment(s["started"]) for s in sessions] + [now or datetime.datetime.now()])
    tries = [(s["started"], s["try_beside"]) for s in sessions if isinstance(s.get("try_beside"), list)]
    times = {}
    for s, night in zip(sessions, night_of):
        for m in filter(None, map(TIME.match, newest(lines_of(s, "beside")))):
            of = times.setdefault(period_of(moment(s["started"])), {}).setdefault(m[1], {"over": 0, "slower": []})
            again = any(t > s["started"] and named(m[1], words) for t, words in tries)
            of.update(night=night, started=s["started"], tag=m[2], over=of["over"] + int(m[4]),
                      slower=of["slower"] + ([] if again else read_slower(m[5])))
    return sessions, night_of, tonight, tries, times


def _launches(times, build, period):
    """(the launches of this build in this period, those before it, those after it), each as too_slow takes them."""
    own = [(at, times[at][build]["slower"]) for at in sorted(times) if build in times[at]]
    return [[launch for at, launches in own if when(at) for launch in launches]
            for when in (lambda at: at == period, lambda at: at < period, lambda at: at > period)]


def used_before(sessions, now=None):
    """{build: {"over", "slower", "before"}} for USED_ENV: the seconds each build used of the budget `now` draws on, how slow its
    launches were then, and how slow those before were (too_slow)."""
    now = now or datetime.datetime.now()
    *_, times = _by_night(sessions, now)
    out, period = {}, period_of(now)
    for build in dict.fromkeys(b for builds in times.values() for b in builds):
        slower, before, _ = _launches(times, build, period)
        used = {"over": times.get(period, {}).get(build, {"over": 0})["over"], "slower": slower, "before": before}
        if any(used.values()):
            out[build] = used
    return out


def left_out_before(sessions, now=None):
    """{build: {"cause", "exit", "since", "for_good", "tag"}} of the builds a sitting that starts at `now` leaves out from
    its first round on. `sessions`: the SESSION.json of the phone's sittings, dicts in any order.

    Read are the lines of rows that a sitting left out by itself ("skipped"); one that was left out because of an earlier
    sitting (since=) says nothing new, and only the causes that are the release's own (LASTING) last. Out for the rest of the
    night: a build that hung in it, was too slow, took the next launch along, or crashed on CRASHES different rows, in one of
    its sittings or in several. Out for good: one left out for the same cause on NIGHTS nights, NEW_NIGHT_H apart, without a
    night between them in which it ran whole ("beside", Guard.whole) and was left out of nothing. What was before a --try-beside no longer counts for
    the builds it names. since: the day of the sitting that left it out.

    Slow is told by the night's times (Guard.times), not by those lines: the last launch of a build can use the time up and leave
    no row of it to leave out. A night in which it was as slow and the time was enough is none that went well."""
    sessions, night_of, tonight, tries, times = _by_night(sessions, now)
    seen = {}       # (build, cause) -> {night: [(the sitting's start, a line that says so)]}
    whole = {}      # build -> the nights in which it ran whole in a sitting
    for s, night in zip(sessions, night_of):
        for ran in filter(None, map(WHOLE.match, lines_of(s, "beside"))):
            whole.setdefault(ran[1], set()).add(night)
        for said in filter(None, map(read_line, lines_of(s, "skipped"))):
            if said["cause"] in (CRASHED, HUNG) and "since" not in said and not any(
                    t > s["started"] and named(said["build"], words) for t, words in tries):
                seen.setdefault((said["build"], said["cause"]), {}).setdefault(night, []).append((s["started"], said))
    slow = {}       # build -> the nights in which it was slow, whether their time was used up or not
    for period, builds in times.items():
        for build, of in builds.items():
            if too_slow(*_launches(times, build, period)):
                slow.setdefault(build, set()).add(of["night"])
                if total(builds) > SLOW_BUDGET_S:
                    seen.setdefault((build, SLOW), {}).setdefault(of["night"], []).append(
                        (of["started"], {"beside": of["tag"], "over": of["over"]}))
    out = {}
    for (build, cause), found in seen.items():
        well = whole.get(build, set()) - {n for (b, _), at in seen.items() if b == build for n in at}
        well -= slow.get(build, set()) if cause == SLOW else set()
        if cause == CRASHED:
            found = {n: told for n, told in found.items() if any("next" in d for _, d in told) or len({
                (d["arm"], d["model"], d["task"], d.get("regime")) for _, d in told if d.get("launches") != "0"}) >= CRASHES}
        last = last_of({n: [moment(at) for at, _ in told] for n, told in found.items()}, well)
        for_good, night = last is not None, tonight if last is None else last
        if night in found and (build not in out or for_good and not out[build]["for_good"]):
            at, said = found[night][0]
            out[build] = {"cause": cause, "exit": said.get("exit"), "since": at[:10], "for_good": for_good, "tag": said["beside"],
                          **({"over": said["over"]} if said.get("over") else {})}
    return out


def named(build, words):
    """Whether one of `words` (--try-beside) names this build: its label, with or without the runtime, or its release."""
    label = build.split("/", 1)[1]
    return any(w in (build, label, label.removesuffix("-pregpu").removesuffix("-snapdragon")) for w in words)


def cause_words(said):
    """Why a build is left out, in words, from its line (read_line)."""
    if said["cause"] == CRASHED:
        how = (", and the pinned launch right after it crashed too" if "next" in said else
               "" if said.get("since") else " at three launches in a row")      # since: the earlier sitting's line says how
        return f"crashed{how} ({'exit ' + said['exit'] if said.get('exit') else 'no record'})"
    if said["cause"] == SLOW:
        return "too slow" + ("" if said.get("since") or not said.get("over") else
                             f" (launches at least {SLOW_TIMES} times as long as the pinned ones, {int(said['over']) // 60} minutes more in one night)")
    if said["cause"] == HUNG:
        return "hung" + (f" (limit {said['limit']} s)" if said.get("limit") else "")
    return {NOT_THERE: "its build is not on the phone as android/engine-pins.json has it",
            SPENT: f"the {SLOW_BUDGET_S // 60} minutes a night has for newer releases were used up"
                   + (f" ({int(said['over']) // 60} by this one)" if int(said.get("over") or 0) >= 60 else ""),
            NO_ROOM: "no room on the phone for the weight caches of its lines" + (f" ({said['short']} GB too little)" if said.get("short") else ""),
            NO_TIME: "no night is long enough for the list with its lines",
            NO_TURN: "another list has not had its lines yet",
            NO_WEEK: "the nights left of the week hold fewer lists with its lines",
            NO_PINNED: "the pinned lines beside them did not run, their program is not on the phone"}[said["cause"]]


def said_of(tags, skipped, failures, from_now_on=()):
    """What became of the newer releases of one run, for its ledger line: one part for each that did not run whole, joined by
    "; ", and "" when all of them did.

        beside v9.9.9: 0 of 8 lines, crashed at three launches in a row (exit 139), left out for the rest of the sitting

    `tags`: the beside= of each such row of the list on this phone. `skipped`, `failures`: the lines of the run's SKIPPED.txt
    and FAILURES.txt. `from_now_on`: the builds (build_of) this run was the last try of, as left_out_before has them: one whose
    last launch used the time up has no line in `skipped`. A release's builds that were left out are named where they are not
    its tag. A row counts when it was not left out and none of its launches failed."""
    lines, out = [said for said in map(read_line, skipped) if said], []
    for tag in dict.fromkeys(tags):
        gone = [said for said in lines if said["beside"] == tag]
        cells = {(said["arm"], said["model"], said["task"]) for said in gone}
        failed = {tuple(ln.split()[:3]) for ln in failures if f" beside={tag} " in ln} - cells
        no_line = [{**said, "build": b, "since": None} for b, said in dict(from_now_on).items()
                   if said["tag"] == tag and b not in {g["build"] for g in gone if g["cause"] not in OF_ROWS}]
        if not gone and not failed and not no_line:
            continue
        n = tags.count(tag)
        words = [f"beside {tag}: {max(n - len(gone) - len(failed), 0)} of {n} lines"]
        for build, cause in dict.fromkeys((said["build"], said["cause"]) for said in gone + no_line):
            said, label = next(s for s in gone + no_line if (s["build"], s["cause"]) == (build, cause)), build.split("/", 1)[1]
            words.append((f"{label} " if label != tag else "") + cause_words(said))
            words.append(f"left out since {said['since']}" if said.get("since") else
                         "left out from now on" if build in from_now_on and cause not in OF_ROWS else
                         "left out for the rest of the " + ("night" if cause == SPENT else "sitting")
                         if cause in (*LASTING, SPENT) else "left out of this run")
        if failed:
            words.append(f"{len(failed)} line{'s' if len(failed) > 1 else ''} with launches that failed (FAILURES.txt)")
        out.append(", ".join(words))
    return "; ".join(out)
