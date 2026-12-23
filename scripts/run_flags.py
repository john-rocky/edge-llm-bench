"""What a flag on a run's record does to its numbers: the one table every reader uses.

A runner that sees something wrong with a run keeps the record and writes a flag (conditions.protocolFlags). TABLE says
for each flag whether it

  ENDS   the run ended badly or was not the run the cell asks for: the record stays, no number counts it;
  TELLS  the run counts and carries its mark. A rule of its own may still leave it out (cpu-cap-rule).

A flag that is not in TABLE stops the reader with its name (UnknownFlag), so a new flag is never passed over: add it
here with the runner that writes it. scripts/test_run_flags.py reads the runners' code and fails on a flag TABLE lacks.

Some runners say it without a flag: an exit code other than 0, a stop reason, a record or endurance session marked as
failed, other token counts than a native-benchmark task names. flags_of reads those as flags too (engine-exit-<n>,
stop-<reason>, status-<status>, endurance-<status>, prompt- and decode-token-count-mismatch).

build_summary writes a record's flags into device-runs.csv (run_flags); ended() and left_out() read them from a row.
methodology/fairness-rules.md §14 is the rule in words.
"""
import functools
import re

ENDS, TELLS = "ends the run", "tells something"
# The rule that leaves an ENDS run out, for a surface's words: RUN_ENDED here, the other two have their own column in
# the summary (text_check, backend_registered) and their own reason.
RUN_ENDED, TEXT, BACKEND, NONE = "run-ended-rule", "text-check-rule", "backend", ""

# (the whole flag as a regular expression, ENDS or TELLS, the rule, what it means)
TABLE = [
    # how the process ended
    (r"engine-exit-(-?\d+|None)", ENDS, RUN_ENDED, "the engine exited with another code than 0, or with none"),
    (r"engine-timeout|timeout", ENDS, RUN_ENDED, "the runner ended the engine at its time limit"),
    (r"host-adb-failure", ENDS, RUN_ENDED, "the connection to the phone broke during the launch"),
    (r"(run|warm-up) raised", ENDS, RUN_ENDED, "the engine raised an error (the flag goes on with ': ' and the error)"),
    (r"stop-(error|cancelled|hang)", ENDS, RUN_ENDED, "the app's stop reason: generation ended before its end"),
    (r"status-failed", ENDS, RUN_ENDED, "the runner marked the record as failed and wrote no flag"),
    (r"endurance-(crash|hang|empty-output)", ENDS, RUN_ENDED, "an endurance session that did not complete"),
    # what the engine printed
    (r"benchmark-iteration-count-\d+-expected-\d+", ENDS, RUN_ENDED, "a launch with another number of iterations"),
    (r"iteration-\d+-incomplete-metrics", ENDS, RUN_ENDED, "an iteration without a rate or a token count"),
    (r"invalid-decode", ENDS, RUN_ENDED, "the engine logged an invalid decode"),
    (r"model-benchmark-output-missing", ENDS, RUN_ENDED, "model_benchmark printed no whole report"),
    (r"stats-line-count-\d+|stats-line-unparsable|stats-report-(missing|incomplete)", ENDS, RUN_ENDED,
     "ExecuTorch's statistics are missing or cut"),
    (r"stats-rate-mismatch", ENDS, RUN_ENDED, "a printed rate is not its own counts over its own times"),
    (r"counter-\w+-not-positive-finite", ENDS, RUN_ENDED, "an mlx-lm counter is zero, negative or not a number"),
    (r"echo-mismatch", ENDS, RUN_ENDED, "the output does not start with the prompt, so what ran is not known"),
    # the token counts the cell asks for
    (r"prompt-token-count-mismatch|decode-token-count-mismatch", ENDS, RUN_ENDED, "another token count than the cell's"),
    (r"native-count-line-missing|native-count-line-count-\d+", ENDS, RUN_ENDED, "the counts were not printed once"),
    (r"prefill-turns-not-one|prefill-calls-not-one|prefill-not-one-forward", ENDS, RUN_ENDED,
     "the prefill did not run in one piece"),
    (r"decode-depth-mismatch", ENDS, RUN_ENDED, "llama-bench decoded on another context than the prefill's"),
    (r"generated-\d+-of-\d+", ENDS, RUN_ENDED, "mlx-lm generated another number of tokens than the task's budget"),
    (r"real-long-prompt-not-prefilled", ENDS, RUN_ENDED, "the long prompt did not reach the engine"),
    (r"(iteration-\d+-)?output-budget-exceeded", ENDS, RUN_ENDED, "more generated tokens than the task's budget"),
    # the context the cell asks for
    (r"(iteration-\d+-)?context-budget-exceeded", ENDS, RUN_ENDED, "more tokens than the context holds"),
    (r"allocation-witness-(missing|mismatch)", ENDS, RUN_ENDED, "the log shows no context size, or not the cell's"),
    # the device the cell asks for
    (r"backend-not-registered", ENDS, BACKEND, "the engine's own lines do not show the cell's device"),
    (r"gpu-preference-not-applied", ENDS, BACKEND, "Windows did not run the tool on the GPU the row asks for"),
    # the reply
    (r"text-empty-or-degenerate|text-off-task-screen|text-repetition-loop", ENDS, TEXT, "the reply failed the text check"),
    # conditions of a run that counts
    (r"cpu-capped", TELLS, NONE, "the phone lowered a CPU clock ceiling during the run (cpu-cap-rule: how far decides)"),
    (r"cpu-capped-at-start", TELLS, NONE, "the ceiling was still lowered when the wait before the launch ran out"),
    (r"end-state-unavailable", TELLS, NONE, "the phone's temperature and battery were not read after the run"),
]
# the token counts the task's name asks for, which the Apple runners record and do not compare
NATIVE_COUNTS = re.compile(r"native-benchmark-(\d+)x(\d+)")
COUNT_FLAGS = ("prompt-token-count-mismatch", "decode-token-count-mismatch")
_COMPILED = [(re.compile(pattern), does, rule) for pattern, does, rule, _ in TABLE]


class UnknownFlag(LookupError):
    """A flag no line of TABLE covers. Not a ValueError: readers pass over a file they cannot parse, never this."""


@functools.lru_cache(maxsize=None)
def lookup(flag):
    """(ENDS or TELLS, the rule) of a flag."""
    for pattern, does, rule in _COMPILED:
        if pattern.fullmatch(flag):
            return does, rule
    raise UnknownFlag(f"run flag {flag!r} is not in TABLE of scripts/run_flags.py: say there whether it ends the run")


def flags_of(record):
    """Every flag of a record, the ones its other fields state included, each checked against TABLE. A flag that quotes
    an error ("run raised: RuntimeError: …") is cut to its name."""
    conditions = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    written = conditions.get("protocolFlags") or []
    if not isinstance(written, list):
        raise UnknownFlag(f"conditions.protocolFlags is not a list: {written!r}")
    flags = [str(flag).partition(": ")[0] for flag in written]
    launches = conditions.get("launches") if isinstance(conditions.get("launches"), list) else []
    if not any(flag.startswith("engine-exit-") for flag in flags):
        flags += [f"engine-exit-{code}" for code in (conditions.get("exitCode"), *(
            launch.get("exitCode") for launch in launches if isinstance(launch, dict))) if code not in (None, 0)]
    if metrics.get("stopReason") not in (None, "", "stop", "length"):
        flags.append(f"stop-{metrics['stopReason']}")
    counts = NATIVE_COUNTS.fullmatch(str(record.get("task") or ""))
    if counts:
        ran = metrics.get("promptTokenCount"), metrics.get("generatedTokenCount")
        flags += [flag for flag, n, want in zip(COUNT_FLAGS, ran, counts.groups()) if n is not None and n != int(want)]
    endurance = record.get("endurance")
    if isinstance(endurance, dict) and endurance.get("status") not in (None, "completed"):
        flags.append(f"endurance-{endurance['status']}")
    check = conditions.get("textCheck")
    explained = (isinstance(check, dict) and check.get("status") == "FAIL") or any(lookup(f)[0] == ENDS for f in flags)
    if record.get("status") not in (None, "ok") and not explained:
        flags.append(f"status-{record['status']}")
    flags = list(dict.fromkeys(flags))
    for flag in flags:
        lookup(flag)
    return flags


def column(record, source=""):
    """A record's flags as the summary's run_flags column. source names the record when a flag is unknown."""
    try:
        return ",".join(flags_of(record))
    except UnknownFlag as exc:
        raise UnknownFlag(f"{source}: {exc}" if source else str(exc)) from None


def row_flags(row):
    """The flags of a summary row; none on a row of a summary built before the column (2026-12-23)."""
    return [flag for flag in (row.get("run_flags") or "").split(",") if flag]


def ended(row, rule=RUN_ENDED):
    """The flags of a summary row that end the run by one rule."""
    return [flag for flag in row_flags(row) if lookup(flag) == (ENDS, rule)]


def left_out(row):
    """Every flag of a summary row that keeps the run out of every number."""
    return [flag for flag in row_flags(row) if lookup(flag)[0] == ENDS]
