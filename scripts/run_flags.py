"""What a flag on a run's record does to its numbers: the one table every reader uses.

A runner that sees something wrong with a run keeps the record and writes a flag (conditions.protocolFlags). TABLE says
for each flag whether it

  ENDS   the run ended badly or was not the run the cell asks for: the record stays, no number counts it;
  TELLS  the run counts and carries its mark. A rule of its own may still leave it out (cpu-cap-rule).

A flag that is not in TABLE costs its own run and no other: no number counts the run until TABLE says what the flag
does, and unknown() names the flag and the record for a person. scripts/test_run_flags.py collects the flags and stop
reasons from the runners' code and fails on one TABLE lacks, so a new one is added here with the runner that writes it.

Some runners say it without a flag: an exit code other than 0, a stop reason, a record or endurance session marked as
failed, other token counts than a native-benchmark task names, a login on the PC while the launch ran. flags_of reads
those as flags too (engine-exit-<n>, stop-<reason>, status-<status>, endurance-<status>, prompt- and
decode-token-count-mismatch, login-while-running).

One flag says what no runner knew: prompt-clock-early, an error of the app's clock that was found later (below). Its run
counts, its prompt rate is in no number.

The flags named reply-* no runner writes either: they are read off the reply the record keeps, by scripts/stored_reply.py,
when the summary is built.

build_summary writes a record's flags into device-runs.csv (run_flags); ended() and left_out() read them from a row.
methodology/fairness-rules.md §14 is the rule in words.
"""
import functools
import re

from bench_common import drafter_of, helper_gave_up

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
    (r"(run|warm-up|first pass) raised", ENDS, RUN_ENDED, "the engine raised an error (the flag goes on with ': ' and the error)"),
    (r"stop-(error|cancelled|hang|max_length)", ENDS, RUN_ENDED,
     "the stop reason: generation ended before its end (max_length: ONNX Runtime GenAI's context was full)"),
    (r"status-failed", ENDS, RUN_ENDED, "the runner marked the record as failed and wrote no flag"),
    (r"endurance-(crash|hang|empty-output)", ENDS, RUN_ENDED, "an endurance session that did not complete"),
    # what the engine printed
    (r"benchmark-iteration-count-\d+-expected-\d+", ENDS, RUN_ENDED, "a launch with another number of iterations"),
    (r"iteration-\d+-incomplete-metrics", ENDS, RUN_ENDED, "an iteration without a rate or a token count"),
    (r"cpu-weight-cache-not-loaded", ENDS, RUN_ENDED, "LiteRT-LM did not show that it loaded an unchanged CPU weight cache"),
    (r"invalid-decode", ENDS, RUN_ENDED, "the engine logged an invalid decode"),
    (r"model-benchmark-output-missing", ENDS, RUN_ENDED, "model_benchmark printed no whole report"),
    (r"(iteration-\d+-)?(stats-line-count-\d+|stats-line-unparsable|stats-report-(missing|incomplete))", ENDS, RUN_ENDED,
     "ExecuTorch's statistics are missing or cut"),
    (r"(iteration-\d+-)?stats-rate-mismatch", ENDS, RUN_ENDED, "a printed rate is not its own counts over its own times"),
    (r"counter-\w+-not-positive-finite", ENDS, RUN_ENDED, "an mlx-lm counter is zero, negative or not a number"),
    (r"(iteration-\d+-)?echo-mismatch", ENDS, RUN_ENDED, "the output does not start with the prompt, so what ran is not known"),
    # the token counts the cell asks for
    (r"prompt-token-count-mismatch|decode-token-count-mismatch", ENDS, RUN_ENDED, "another token count than the cell's"),
    (r"native-count-line-missing|native-count-line-count-\d+", ENDS, RUN_ENDED, "the counts were not printed once"),
    (r"prefill-turns-not-one|prefill-calls-not-one|prefill-not-one-forward", ENDS, RUN_ENDED,
     "the prefill did not run in one piece"),
    (r"decode-depth-mismatch", ENDS, RUN_ENDED, "llama-bench decoded on another context than the prefill's"),
    (r"warmup-(mismatch|iteration-missing|iteration-not-asked-for)", ENDS, RUN_ENDED, "the log does not show the warm-up passes the runner asked for"),
    (r"generated-\d+-of-\d+", ENDS, RUN_ENDED, "mlx-lm generated another number of tokens than the task's budget"),
    (r"real-long-prompt-not-prefilled", ENDS, RUN_ENDED, "the long prompt did not reach the engine"),
    (r"(iteration-\d+-)?output-budget-exceeded", ENDS, RUN_ENDED, "more generated tokens than the task's budget"),
    # a launch that answers the same request several times (cold-warm-split, same-state-rule)
    (r"two-pass-launch-failed", ENDS, RUN_ENDED, "the launch ended before two whole passes; its log says why"),
    (r"(iteration-\d+-)?(not-from-an-empty-cache|empty-cache-witness-missing)", ENDS, RUN_ENDED,
     "a pass of ONNX Runtime GenAI or ExecuTorch went on from the pass before it, or its log does not say that it did not"),
    (r"(iteration-\d+-)?server-(error|answer-missing|answer-incomplete)", ENDS, RUN_ENDED,
     "llama-server answered a pass with an error, not at all, or not to its end"),
    (r"(iteration-\d+-)?prompt-cache-used", ENDS, RUN_ENDED, "a pass took tokens of the prompt from the pass before it"),
    (r"(iteration-\d+-)?prompt-truncated", ENDS, RUN_ENDED, "llama-server cut the prompt to its context"),
    (r"pass-\d+-not-counted", ENDS, RUN_ENDED, "a pass after the counted one, of a trial (BENCH_PASSES): it did not end badly"),
    (r"prompt-tokens-differ-between-passes", ENDS, RUN_ENDED, "the passes did not run the same prompt"),
    (r"reply-tokens-differ-between-passes", ENDS, RUN_ENDED, "the first two passes did not write the same number of tokens"),
    (r"rest-between-passes-not-kept", ENDS, RUN_ENDED, "the measured rest before the counted pass is not the one asked for"),
    # the context the cell asks for
    (r"(iteration-\d+-)?context-budget-exceeded", ENDS, RUN_ENDED, "more tokens than the context holds"),
    (r"allocation-witness-(missing|mismatch)", ENDS, RUN_ENDED, "the log shows no context size, or not the cell's"),
    (r"cpu-threads-mismatch", ENDS, RUN_ENDED, "ExecuTorch's log shows another number of threads than it was asked for, or none"),
    # the device the cell asks for
    (r"backend-not-registered", ENDS, BACKEND, "the engine's own lines do not show the cell's device"),
    (r"opencl-fa-gmem-not-seen", ENDS, RUN_ENDED,
     "the engine's log does not show an OpenCL on-chip attention program in every launch"),
    (r"opencl-fa-gmem-unexpected", ENDS, RUN_ENDED,
     "the engine reports an OpenCL on-chip attention program with the switch off"),
    (r"gpu-kernel-library-not-loaded", ENDS, RUN_ENDED,
     "the sampler did not find the GPU maker's kernel library in llama.cpp's memory"),
    (r"gpu-preference-not-applied", ENDS, BACKEND, "Windows did not run the tool on the GPU the row asks for"),
    # the helper model that guesses the next tokens
    (r"drafter-did-not-run", ENDS, RUN_ENDED, "the row asks for a helper model, and the engine's lines show none at work in a reply"),
    (r"drafter-ran-unasked", ENDS, RUN_ENDED, "a helper model guessed tokens in a row without one"),
    # the state of the machine
    (r"began-hot", ENDS, RUN_ENDED,
     "of a row that was made twice in one night: the device was hot already when this launch began, and another launch of it began free. It did not end badly "
     "(build_summary.mark_launches_that_began_hot)"),
    (r"low-power-mode", ENDS, RUN_ENDED, "the system's Low Power Mode was on: it holds the processors down"),
    # the build the row names
    (r"no-cpu-part-for-this-phone", ENDS, RUN_ENDED, "the llama.cpp release carries no CPU part for this phone"),
    # the reply
    (r"text-empty-or-degenerate|reply-empty|reply-broken", ENDS, TEXT, "the reply is empty, or broken characters only"),
    (r"reply-one-word", ENDS, TEXT, "the reply is the same word over and over: the engine did not answer"),
    (r"reply-wrong-language", ENDS, TEXT, "the question asks for a reply in Japanese"),
    (r"reply-not-checked", ENDS, TEXT, "a check failed the reply on its beginning alone, which is all the record keeps"),
    (r"reply-without-its-prompt", ENDS, TEXT, "the prompt did not reach the model: no more tokens than it has words"),
    (r"reply-does-not-fit-its-input", ENDS, TEXT,
     "the reply is whole words that do not fit the recording or the image: found by reading (stored_reply.found_by_reading)"),
    # The summary reads these decisions from SESSION.json.
    (r"cloud-week-incomplete", ENDS, RUN_ENDED, "a measurement or its supporting file is missing or invalid (see SESSION.json)"),
    (r"withdrawn", ENDS, RUN_ENDED, "it was withdrawn after it was published (scripts/withdraw.py); SESSION.json says why"),
    # conditions of a run that counts
    (r"engine-part-of-another-build(-\S+)?", TELLS, NONE, "llama.cpp loaded a CPU library, or another part of itself, from another "
     "build's folder: the number stands with that reason beside it, in no order (told_words). The name of that build, where its folder has one"),
    (r"engine-part-not-said", TELLS, NONE, "a release beside the pinned one, and nothing says whose CPU library computed: the number "
     "stands with that reason beside it, in no order (told_words)"),
    (r"engine-part-unread", TELLS, NONE,
     "a release beside the pinned one on a lab phone, and nothing says whose CPU part computed: no lab phone has shown yet that it can"),
    (r"cpu-capped", TELLS, NONE, "the phone lowered a CPU clock ceiling during the run (cpu-cap-rule: how far decides)"),
    (r"cpu-capped-at-start", TELLS, NONE, "the ceiling was still lowered when the wait before the launch ran out"),
    (r"clock-not-back-at-start", TELLS, NONE, "a lab holds this phone's clock down, and when the wait before the launch ran out a ceiling was still lower than that"),
    (r"second-program-clock-\d+-percent-lower", TELLS, NONE,
     "llama-bench times the prompt and the reply with two programs, and the second one started with a clock ceiling so much lower than the first"),
    (r"warm-start", TELLS, NONE, "the phone was over the start temperature when the wait before the launch ran out"),
    (r"start-temperature-unread", TELLS, NONE, "the phone's temperature was not read before the launch"),
    (r"left-to-cool", TELLS, NONE,
     "the launch waited until the phone was below a set temperature (conditions.startTemperature), which hardly any launch here does: its number has an order only with "
     "one that waited too, and where the other engines of its list did not wait, it stands only where no other set of that release and file has one (render_leaderboard._cooled_alone)"),
    (r"battery-low-at-start-\d+", TELLS, NONE, "an iPhone's run started with so many percent of its battery, less than 20 (same-state-rule)"),
    (r"sampled-at-temperature-[\d.e-]+", TELLS, NONE, "the engine drew its tokens at this temperature, where the task takes the most likely one"),
    (r"login-while-running", TELLS, NONE,
     "somebody logged into the PC while the launch ran, and a login starts programs of its own (conditions.sshConnections): the number says so (login_note)"),
    (r"end-state-unavailable", TELLS, NONE, "the phone's temperature and battery were not read after the run"),
    (r"reply-fell-\d+", TELLS, NONE, "the reply ran at that percentage of what this file and engine do on this phone "
     "(cell_gate.fell, reply_fell.json): the number stays with the run in it, and no order is read from it"),
    (r"prompt-clock-early", TELLS, NONE, "the app stopped llama.cpp's prompt clock too early: its prompt rate is in no number"),
    (r"text-repetition-loop|reply-loop|reply-repeats-itself", TELLS, NONE,
     "the reply goes round in circles up to its end: the number stands with that reason beside it, in no order (told_words)"),
    (r"text-off-task-screen|reply-off-task", TELLS, NONE,
     "the reply never mentions what was asked: the number stands with that reason beside it, in no order (told_words)"),
    (r"reply-not-an-answer", TELLS, NONE,
     "a person read the reply: it does not answer. The number stands with that reason beside it, in no order (told_words)"),
    (r"reply-in-other-words", TELLS, NONE,
     "the check on Linux finds fewer than two words of the question in the reply, and the filler text again or hardly a small word "
     "such as \"the\": the number stands with that reason beside it, in no order (told_words)"),
    (r"reply-one-word-by-the-model", TELLS, NONE,
     "the reply is the same word over and over with every engine that ran the model: the number and its order stay (noted_words)"),
    (r"reply-read-by-its-beginning", TELLS, NONE,
     "the record keeps only the beginning of the reply, which restates the request: the reply cannot be judged, and the number stands with "
     "that beside it (noted_words)"),
    (r"reply-in-(chinese|portuguese)", TELLS, NONE,
     "the reply is in that language, to an English question: these words stand beside the number (noted_words), its order stays"),
    (r"reply-not-kept-whole", TELLS, NONE,
     "the record keeps only the beginning of the reply, or none of it: nobody can check whether it repeats itself"),
    (r"reply-stopped-\d+-of-\d+", TELLS, NONE,
     "the reply ended before its token budget: the speed stands with these words beside it (stopped_words), in no order"),
    (r"reply-over-\d+-of-\d+", TELLS, NONE,
     "the reply went past its token budget: the speed stands with these words beside it (stopped_words), in no order"),
]
# the token counts the task's name asks for, which the Apple runners record and do not compare
NATIVE_COUNTS = re.compile(r"native-benchmark-(\d+)x(\d+)")
COUNT_FLAGS = ("prompt-token-count-mismatch", "decode-token-count-mismatch")
STOPPED, OVER = re.compile(r"reply-stopped-(\d+)-of-(\d+)"), re.compile(r"reply-over-(\d+)-of-(\d+)")
# What a reply can say of its run (scripts/stored_reply.py), and the names the runners and the session check have for the same
# no number, only the reason
NO_PROMPT, BROKEN, ONE_WORD, UNCHECKED = "reply-without-its-prompt", "reply-broken", "reply-one-word", "reply-not-checked"
UNFIT = "reply-does-not-fit-its-input"      # the same
# the number with the reason beside it, in no order
REPEATS, OFF_TASK, NO_ANSWER, OTHER_WORDS = TOLD = ("reply-repeats-itself", "reply-off-task", "reply-not-an-answer",
                                                    "reply-in-other-words")
ASKED = "; the question was in English"
# a word beside the number, no more
LANGUAGE = {"reply-in-chinese": "Chinese", "reply-in-portuguese": "Portuguese"}
BY_THE_MODEL, MODEL_WORDS = "reply-one-word-by-the-model", "the model itself repeats this word"      # build_summary.mark_the_models_word
# stored_reply.verdict
BEGINNING, BEGINNING_WORDS = "reply-read-by-its-beginning", "only the first 200 characters of the reply are kept, so it cannot be judged"
NOTES = {BY_THE_MODEL: MODEL_WORDS, BEGINNING: BEGINNING_WORDS}
SAME = {"text-repetition-loop": REPEATS, "reply-loop": REPEATS, "text-off-task-screen": OFF_TASK,
        "text-empty-or-degenerate": BROKEN, "reply-empty": BROKEN}
# each reads on after "No number:" and "not counted:" as one sentence
SAID = {NO_PROMPT: "the prompt did not reach the model",
        BROKEN: "the reply was empty or only broken characters, so the model did not run correctly here",
        ONE_WORD: "the reply was the same word over and over, so the model did not run correctly here",
        "reply-wrong-language": "the model did not reply in Japanese",
        UNCHECKED: "only the first 200 characters of each reply were saved, and they say nothing about the topic of the prompt",
        UNFIT: "the reply does not fit the recording or the image",
        REPEATS: "the reply repeats itself", OFF_TASK: "the reply never mentions what was asked",
        NO_ANSWER: "the reply does not answer the question", OTHER_WORDS: "the reply uses almost no word of the question"}
OTHER_PART, NO_PART = re.compile(r"engine-part-of-another-build(?:-(\S+))?"), "engine-part-not-said"
OF_THE_BUILD = "whose build a number shows is not certain"       # why such a number is in no order, where there is no room for its words
WITHDRAWN = "withdrawn"
INCOMPLETE = "cloud-week-incomplete"
LOGIN, COOLED, BEGAN_HOT = "login-while-running", "left-to-cool", "began-hot"
_COMPILED = [(re.compile(pattern), does, rule) for pattern, does, rule, _ in TABLE]

# Until commit fffa0d85e the Mac and iPhone app stopped llama.cpp's prompt clock when llama_decode() returned
# (LlamaCppRuntime.swift, runGenerate). On Metal that call only submits the work, and the wait for the end of the prompt was
# billed to the answer: the prompt rate is several times too high, the decode rate a few percent too low. The fix left the
# harness stamp as it was. native-benchmark-* (nativeBenchmark) and the CPU arm (llama.cpp-cpu) never had the error.
PROMPT_CLOCK_EARLY, PROMPT_CLOCK_FIXED = "prompt-clock-early", "2026-12-05T22:27:06Z"


def incomplete_records(session):
    """Paths within a weekly folder, one per record the importer could not verify.
    Planned rows that never ran have a reason too, but no record path."""
    week = (session or {}).get("cloud_week")
    if not isinstance(week, dict) or not isinstance(week.get("rows_without_number"), list):
        return set()
    return {row["record"] for row in week["rows_without_number"]
            if isinstance(row, dict) and isinstance(row.get("record"), str)}


def prompt_clock_early(record):
    """Whether a record was timed with that clock."""
    device = record.get("device") if isinstance(record.get("device"), dict) else {}
    return (str(device.get("systemName") or "").lower().startswith(("mac", "ios")) and record.get("runtime") == "llama.cpp"
            and not str(record.get("task") or "").startswith("native-benchmark-")
            and str(record.get("timestamp") or PROMPT_CLOCK_FIXED) < PROMPT_CLOCK_FIXED)


SAMPLED = "sampled-at-temperature-"
# An iPhone gives its battery level in steps of 5 %.
BATTERY_LOW, BATTERY_LEAST = "battery-low-at-start-", 20


def battery_at_start(record):
    """The battery level in percent at the start of an iPhone's run, or None. The app writes the level at the end of the run over
    the one at its start and stores beside it how far it fell (metrics.batteryDeltaPercent; not for a native benchmark, whose
    level is read as it stands)."""
    device, metrics = (value if isinstance(value := record.get(key), dict) else {} for key in ("device", "metrics"))
    level, fell = device.get("batteryLevel"), metrics.get("batteryDeltaPercent")
    if not str(device.get("systemName")).lower().startswith("ios") or not isinstance(level, (int, float)) or level < 0:
        return None
    return round(level * 100 + (fell if isinstance(fell, (int, float)) else 0))


def state_flags(record):
    """What a Mac or iPhone record says about the machine its run had, as flags. A field that a runner does not write says
    nothing: it is not read as a quiet or a full-power machine."""
    device = record.get("device") if isinstance(record.get("device"), dict) else {}
    conditions = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    before = record
    for key in ("provenance", "hostBefore", "snapshot"):    # where the ONNX Runtime GenAI runner of the Mac writes it
        before = before.get(key) if isinstance(before.get(key), dict) else {}
    flags = ["low-power-mode"] if True in (device.get("isLowPowerModeEnabled"), before.get("lowPowerMode")) else []
    battery = battery_at_start(record)
    if battery is not None and battery < BATTERY_LEAST:
        flags.append(f"{BATTERY_LOW}{battery}")
    parameters = record.get("parameters") if isinstance(record.get("parameters"), dict) else {}
    heat = parameters.get("temperature")
    # the endurance chat draws its tokens in every run (methodology/endurance.md)
    if isinstance(heat, (int, float)) and heat > 0 and not str(record.get("task")).startswith("endurance-"):
        flags.append(f"{SAMPLED}{heat:g}")
    # ONNX Runtime GenAI names the provider that ran the model
    if record.get("runtime") == "onnxruntime-genai-webgpu" and conditions.get("executionProvider") not in (None, "WebGpuExecutionProvider"):
        flags.append("backend-not-registered")
    return flags


def battery_low(row):
    """The battery level in percent that the run of a summary row started at, where that is less than BATTERY_LEAST, else None."""
    return next((int(flag.removeprefix(BATTERY_LOW)) for flag in row_flags(row) if re.fullmatch(BATTERY_LOW + r"\d+", flag)), None)


def sampled_at(row):
    """The temperature at which the run of a summary row drew its tokens, as its flag writes it; "" = it took the most likely ones, or
    its runner does not record it."""
    return next((flag.removeprefix(SAMPLED) for flag in row_flags(row) if flag.startswith(SAMPLED)), "")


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


def meaning(flag):
    """What TABLE says of a flag, in words; one it lacks by its name."""
    return next((words for pattern, _, _, words in TABLE if re.fullmatch(pattern, flag)), f"the run has the flag {flag}, which has no meaning yet")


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


def wrong_gpu_program(r):
    flags = flags_of(r)
    return ("opencl-fa-gmem-not-seen" in flags or "opencl-fa-gmem-unexpected" in flags
            or r.get("runtime") == "llama.cpp-gpu" and "backend-not-registered" in flags)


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
        # the runners of the image and speech tasks write the code among the metrics
        flags += [f"engine-exit-{code}" for code in (conditions.get("exitCode"), metrics.get("exitCode"), *(
            launch.get("exitCode") for launch in launches if isinstance(launch, dict))) if code not in (None, 0)]
    # Windows: the logins between the launch's start and its end, from the PC's own OpenSSH log (windows/run_job.ps1
    # Get-SshAccepted). A record that could not read the log, or a PC without an SSH server, says nothing here
    if any((c.get("sshConnections") or {}).get("accepted") for c in (conditions, *launches) if isinstance(c, dict)):
        flags.append(LOGIN)
    if left_to_cool(conditions.get("startTemperature")):
        flags.append(COOLED)
    if metrics.get("stopReason") not in (None, "", "stop", "length"):
        flags.append(f"stop-{metrics['stopReason']}")
    draft = conditions.get("drafter")
    guessed = isinstance(draft, dict) and bool(draft.get("guessedTokens"))
    asked_for_draft = conditions.get("speculativeDecoding") is True
    half = drafter_of(record.get("runtime"))
    if half == "adaptive":
        if not asked_for_draft:
            flags.append("drafter-did-not-run")
    elif half == "on" or not half and asked_for_draft:
        if not guessed or helper_gave_up(draft):
            flags.append("drafter-did-not-run")
    elif guessed or asked_for_draft:
        flags.append("drafter-ran-unasked")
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
    if prompt_clock_early(record):
        flags.append(PROMPT_CLOCK_EARLY)
    flags += state_flags(record)
    return list(dict.fromkeys(flags))


def left_to_cool(gate):
    """Did a launch wait for the phone to cool to a temperature that was set before? gate: conditions.startTemperature, which android/bench/run_cell.py writes only where a limit was
    set (gateC). A launch that found the phone cool enough counts, for the limit was its condition; one that began over it without a wait does not, nor one whose phone gave no temperature. How warm the phone was
    at the start and at the end stands in every record of today (batteryTemperatureInitialC, batteryTemperatureFinalC) and says nothing of a wait. A record of two launches: either one."""
    if not isinstance(gate, dict):
        return False
    if isinstance(gate.get("launches"), list):
        return any(map(left_to_cool, gate["launches"]))
    limit, waited = gate.get("gateC"), gate.get("waitedSeconds") or 0
    return isinstance(limit, (int, float)) and limit > 0 and (waited >= 1 or gate.get("warmStart") is False and isinstance(gate.get("startC"), (int, float)))


def row_flags(row):
    """The flags of a summary row; none on a row of a summary built before the column (2026-12-23)."""
    return [flag for flag in (row.get("run_flags") or "").split(",") if flag]


# No text prompt of the bench is shorter than this with any model: 19 or 20 tokens in the short chat, more than 1,000 in the long
# texts. LiteRT-LM v0.18.0 dropped the question where a file's own chat template was older than it (docs/dashboard-cells-v1.md,
# "Prefill Turn 1: Processed 9 tokens"): the model read 8 or 9 tokens and answered another question, so its speeds are of other work.
SHORTEST_PROMPT = 10
TEXT_TASKS = ("short-chat", "long-context")
NO_QUESTION = "reply-off-task"     # the mark of such a reply where session_check.py has read it


def lost_question(row):
    """Did the question never reach the model? row: one of device-runs.csv. A row without a count of its prompt says nothing."""
    return row["task"].startswith(TEXT_TASKS) and 0 < float(row.get("prompt_tokens") or 0) < SHORTEST_PROMPT


def ended(row, rule=RUN_ENDED):
    """The flags of a summary row that leave the run out by one rule."""
    return [flag for flag in row_flags(row) if lookup(flag)[1] == rule]


def if_harmless(row):
    """A summary row as it reads if the flags TABLE lacks only tell something."""
    return dict(row, run_flags=",".join(flag for flag in row_flags(row) if lookup(flag)[0] != UNKNOWN))


def said(flag):
    """A flag as a table says it: what a reply says in words, any other by its name."""
    return SAID.get(SAME.get(flag, flag), flag)


def _replies(rows):
    """What the replies of `rows` say, in two lists of words: why no order is read from their number, and what else is to know of them."""
    every = [{SAME.get(flag, flag) for flag in row_flags(row) + (row.get("text_check") or "").partition("MARKED:")[2].split(",")}
             for row in rows]
    told, spoken = [], {flag: {i for i, flags in enumerate(every) if flag in flags} for flag in LANGUAGE}
    for reason in TOLD:
        having = {i for i, flags in enumerate(every) if reason in flags}
        if having:
            same = [flag for flag, runs in spoken.items() if having == runs]      # one sentence says both
            some = f" ({len(having)} of {len(rows)} runs)" if len(having) < len(rows) else ""
            told.append(SAID[reason] + some if not same else
                        SAID[reason].replace("the reply ", f"the reply is in {LANGUAGE[same[0]]} and ", 1) + some + ASKED)
            spoken.update(dict.fromkeys(same, set()))
    return told, [f"the reply is in {LANGUAGE[flag]}, to an English question" if len(runs) == len(rows) else
                  f"{len(runs)} of {len(rows)} replies {'is' if len(runs) == 1 else 'are'} in {LANGUAGE[flag]}, to an English question"
                  for flag, runs in spoken.items() if runs] + [
                      words + (f" ({same} of {len(rows)} runs)" if same < len(rows) else "") for flag, words in NOTES.items()
                      if (same := sum(flag in flags for flags in every))]


def told_words(rows):
    """Why no order is read from a number whose replies repeat themselves or are off the question, or whose engine may not be the one of
    its version (parts_words): what stands beside it, with "(2 of 4 runs)" where the others are not; "" when none is. Where the same replies
    are in another language than the question, the words say so. The engine's reason comes first: it stands against every comparison,
    also one in which all numbers have it."""
    return "; ".join(parts_words(map(row_flags, rows)) + _replies(rows)[0])


def parts_words(flags):
    """What the parts say that llama.cpp loaded in these runs (the flags of each): the number of another build's CPU library does not
    show this version."""
    every, out = [list(one) for one in flags], []
    others = [m for flags in every if (m := next(filter(None, map(OTHER_PART.fullmatch, flags)), None))]
    silent = sum(NO_PART in flags for flags in every)
    runs = lambda n: f"{n} of {len(every)} runs" if n < len(every) else "this run" if n == 1 else "these runs"       # noqa: E731
    if others:
        names = ", ".join(sorted({m[1] for m in others if m[1]}))
        out.append(f"llama.cpp loaded a CPU library from another build{names and f' ({names})'} in {runs(len(others))}, so this number does "
                   "not show this version")
    if silent:
        out.append(f"nothing shows which CPU library llama.cpp loaded in {runs(silent)}, so this number may not show this version")
    return out


def told_kind(words):
    """What told_words() says, in one phrase for a comparison."""
    return OF_THE_BUILD if any("CPU library" in one for one in words) else "a reply repeats itself or does not address the question"


def noted_words(rows):
    """What stands beside a number whose replies answer in another language than the question, are one word over and over with
    every engine, or are kept by their beginning alone; "" when none does. It says nothing against the engine, so the number
    keeps its order."""
    return "; ".join(_replies(rows)[1])


def reason_words(words):
    """told_words() without the language: two engines whose replies repeat themselves have one reason, whatever language each is in."""
    return re.sub(r"\bis in \w+ and ", "", words).replace(ASKED, "")


def stopped_words(rows):
    """What stands beside a speed when replies behind it did not end at their token budget: "the reply ended after 58 tokens (limit
    256)" or "the reply was longer than the task allows (492 of 128 tokens)", with ", 2 of 4 runs" at the end of the brackets where
    the others did; "" when all did."""
    said = []
    for kind, words in ((STOPPED, "the reply ended after {} tokens (limit {}{})"),
                        (OVER, "the reply was longer than the task allows ({} of {} tokens{})")):
        found = [tuple(map(int, m.groups())) for row in rows for flag in row_flags(row) if (m := kind.fullmatch(flag))]
        if found:
            made, budgets = zip(*found)
            said.append(words.format(" to ".join(map(str, sorted({min(made), max(made)}))), " or ".join(map(str, sorted(set(budgets)))),
                                     f", {len(found)} of {len(rows)} runs" if len(found) < len(rows) else ""))
    return "; ".join(said)


def left_out(row):
    """Every flag of a summary row that keeps the run out of every number."""
    return [flag for flag in row_flags(row) if not counts(flag)]
