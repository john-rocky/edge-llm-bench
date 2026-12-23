"""What a flag on a run's record does to its numbers: the one table every reader uses.

A runner that sees something wrong with a run keeps the record and writes a flag (conditions.protocolFlags). TABLE says
for each flag whether it

  ENDS   the run ended badly or was not the run the cell asks for: the record stays, no number counts it;
  TELLS  the run counts and carries its mark. A rule of its own may still leave it out (cpu-cap-rule).

A flag that is not in TABLE costs its own run and no other: no number counts the run until TABLE says what the flag
does, and unknown() names the flag and the record for a person. scripts/test_run_flags.py collects the flags and stop
reasons from the runners' code and fails on one TABLE lacks, so a new one is added here with the runner that writes it.

Some runners say it without a flag: an exit code other than 0, a stop reason, a record or endurance session marked as
failed, other token counts than a native-benchmark task names. flags_of reads those as flags too (engine-exit-<n>,
stop-<reason>, status-<status>, endurance-<status>, prompt- and decode-token-count-mismatch).

build_summary writes a record's flags into device-runs.csv (run_flags); ended() and left_out() read them from a row.
methodology/fairness-rules.md §14 is the rule in words.
"""
import functools
import re

ENDS, TELLS, UNKNOWN = "ends the run", "tells something", "is not in the table"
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
    (r"stop-(error|cancelled|hang|max_length)", ENDS, RUN_ENDED,
     "the stop reason: generation ended before its end (max_length: ONNX Runtime GenAI's context was full)"),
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
    (r"warm-start", TELLS, NONE, "the phone was over the start temperature when the wait before the launch ran out"),
    (r"start-temperature-unread", TELLS, NONE, "the phone's temperature was not read before the launch"),
    (r"end-state-unavailable", TELLS, NONE, "the phone's temperature and battery were not read after the run"),
]
# the token counts the task's name asks for, which the Apple runners record and do not compare
NATIVE_COUNTS = re.compile(r"native-benchmark-(\d+)x(\d+)")
COUNT_FLAGS = ("prompt-token-count-mismatch", "decode-token-count-mismatch")
_COMPILED = [(re.compile(pattern), does, rule) for pattern, does, rule, _ in TABLE]


@functools.lru_cache(maxsize=None)
def lookup(flag):
    """(ENDS or TELLS, the rule) of a flag; one TABLE lacks is UNKNOWN and leaves its run out like a run that ended."""
    for pattern, does, rule in _COMPILED:
        if pattern.fullmatch(flag):
            return does, rule
    return UNKNOWN, RUN_ENDED


def counts(flag):
    """Whether a run with this flag still counts."""
    return lookup(flag)[0] == TELLS


def unknown(runs):
    """One sentence per flag TABLE lacks, for the person who adds it. runs: (a record's file, its flags) pairs."""
    files = {}
    for file, flags in runs:
        for flag in flags:
            if lookup(flag)[0] == UNKNOWN:
                files.setdefault(flag, []).append(file)
    return [f"run flag {flag!r} is not in TABLE of scripts/run_flags.py, so no number counts its run: say there whether "
            f"it ends the run ({found[0]}" + (f" and {len(found) - 1} more" if found[1:] else "") + ")"
            for flag, found in files.items()]


def flags_of(record):
    """Every flag of a record, the ones its other fields state included. A flag that quotes an error ("run raised:
    RuntimeError: …") is cut to its name."""
    conditions = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    written = conditions.get("protocolFlags") or []
    if not isinstance(written, list):
        written = ["protocolFlags-not-a-list"]
    # the summary's column joins them with commas, so none holds one and none is empty
    flags = [str(flag).partition(": ")[0].replace(",", ";") or "empty-flag" for flag in written]
    launches = conditions.get("launches") if isinstance(conditions.get("launches"), list) else []
    if not any(flag.startswith("engine-exit-") for flag in flags):
        flags += [f"engine-exit-{code}" for code in (conditions.get("exitCode"), *(
            launch.get("exitCode") for launch in launches if isinstance(launch, dict))) if code not in (None, 0)]
    if metrics.get("stopReason") not in (None, "", "stop", "length"):
        flags.append(f"stop-{metrics['stopReason']}")
    asked = NATIVE_COUNTS.fullmatch(str(record.get("task") or ""))
    if asked:
        ran = metrics.get("promptTokenCount"), metrics.get("generatedTokenCount")
        flags += [flag for flag, n, want in zip(COUNT_FLAGS, ran, asked.groups()) if n is not None and n != int(want)]
    endurance = record.get("endurance")
    if isinstance(endurance, dict) and endurance.get("status") not in (None, "completed"):
        flags.append(f"endurance-{endurance['status']}")
    check = conditions.get("textCheck")
    explained = (isinstance(check, dict) and check.get("status") == "FAIL") or not all(map(counts, flags))
    if record.get("status") not in (None, "ok") and not explained:
        flags.append(f"status-{record['status']}")
    return list(dict.fromkeys(flags))


def row_flags(row):
    """The flags of a summary row; none on a row of a summary built before the column (2026-12-23)."""
    return [flag for flag in (row.get("run_flags") or "").split(",") if flag]


def ended(row, rule=RUN_ENDED):
    """The flags of a summary row that leave the run out by one rule."""
    return [flag for flag in row_flags(row) if lookup(flag)[1] == rule]


def left_out(row):
    """Every flag of a summary row that keeps the run out of every number."""
    return [flag for flag in row_flags(row) if not counts(flag)]
