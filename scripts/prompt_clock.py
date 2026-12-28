"""One clock for the prompt speed of every runtime: prompt tokens / (time from the start of the prompt to the first output
token). An order of prompt speeds is read from it (render_leaderboard.prompt_speed); the tables show the rate each engine
reports. Which clock stops where, with the lines of the source: methodology/measurement.md, "Prefill tok/s".

LiteRT-LM leaves the last prompt token to the first step of the reply and stops its prompt clock before it, so its own rate
is too high beside the others by that step: about 1 % on a phone's CPU and a prompt of 1,000 tokens, up to a third on its
GPU in a new process, where the first step also sets the sampler up. The step comes from the records, in this order:
  1. the run's own pass has it measured (first_step_in_reply_ms: this pass, whichever it is), without the work that lies between the
     prompt's clock and the reply's. That work is no reading of the prompt: LiteRT-LM copies a recurrent model's state there for a
     later message (runtime/conversation/conversation.cc:1295-1302). The time to the
     first token holds it, the prompt speed does not. Where the log cannot part the two, the step is an average one and the speed an
     estimate (_step);
  2. the median of the measured steps of the same device, runtime, model file, engine version and task, in the same state;
  3. nobody measured it. The speed is then an estimate, and it is a span: a table prints it with the usual first step of such a pass
     (methodology/first-steps.tsv, up_to_first_token), or with an average reply step where nobody ever timed one; it is at most the engine's own
     rate, at least the rate with the longest first step the records allow. That is the run's own upper bound (first_step_max_ms,
     on the Mac, the iPhone, Linux and Windows; own_bound), else the longest step or bound on record for the device, runtime and model (FirstSteps.longest).
     With none on record there is no speed: nobody knows.

llama.cpp's clock includes the first token. Where a program around it timed the whole request (./bench compare on Linux and Windows), what
the engine's own times leave of it may belong to the prompt (first_step_max_ms), so the speed is a span too: a few ms wide as a rule.

The time to the first output token is read by the same step (shown_first_token). What LiteRT-LM prints under that name is no time: it
adds one average reply step to the prompt's time (runtime/engine/io_types.cc GetTimeToFirstToken, v0.16.0 to v0.21.0).
"""
import collections
import csv
import functools
import math
import os
import statistics

import cpu_weights
from bench_common import DEVICE_DISPLAY

FEWEST_TOKENS = 128     # LiteRT-LM reads a prompt in steps of 128 tokens and fills the last one up, so 2 tokens take as long as 100
ONE_ENGINE = "+litert-one-engine"   # harness stamp of the Mac and iPhone programs: all forced passes of a launch ran on one engine
NEW_ENGINE = "new engine in a used process"     # the state of such a pass where each built its own (render_leaderboard.pass_state)
# The runtimes whose prompt clock stops at the first output token, or when the scores it is picked from are ready. The pick itself
# takes less than 0.1 ms, so nothing is added.
AT_THE_FIRST_TOKEN = {
    "android": ("llama.cpp", "executorch", "onnxruntime-genai"),
    "windows": ("llama.cpp",),
    "linux": ("llama.cpp",),
    "mac": ("llama.cpp", "mlx-swift", "mlx-lm", "core-ai", "executorch", "onnxruntime-genai"),
    "ios": ("llama.cpp", "mlx-swift", "core-ai", "executorch", "onnxruntime-genai"),
}
# The clock of the test app (Mac, iPhone) beside the engine's own. TEXT_STEPS: so many reply steps the first text of a long text may come after
# the prompt. In counted runs of today's builds it came up to 8 late, with older llama.cpp builds up to 38. CLOCK_ROOM, s: what a call takes
# beside its prompt and its reply; no stored run took more than 0.013.
TEXT_STEPS, CLOCK_ROOM = 20, 0.02
REQUEST_ROOM = 0.05     # s; how much longer a run may take that ./bench compare timed itself: a request to a local server took up to 18 ms
                        # more than the engine's own times. It can only add time, so the other way CLOCK_ROOM holds
TOO_FEW = "too few prompt tokens for a speed"
UNKNOWN_CLOCK = "it is not known where this runtime's prompt clock stops"
NO_COUNT = "a LiteRT-LM run does not say how many tokens its prompt had"
LONGER_REQUEST = "llama.cpp's request took longer than its own times for the prompt and the reply"
NO_STEP = "LiteRT-LM's first output token was not timed, and nothing on record says how long it took"
NO_START = "this runtime's own clock starts after the question was handed over, and nothing on record says how long after"
NOT_TIMED = "LiteRT-LM's first output token was not timed"
NOT_PARTED = "LiteRT-LM's log does not say how long its first reply step alone took"


class Speed(collections.namedtuple("Speed", "least value most engines why", defaults=("",))):
    """One run's prompt speed in tokens a second, the least and the most it may truly be (all three the same where the first output
    token was timed), and the rate its engine reports. None in the first three = no speed that may be held against another. why:
    why there is none, or why it is an estimate."""


def latest_first_text(prompt, rate):
    """How many s after its start a run may show its first text at the latest, where the engine says that the prompt took `prompt` s and that it
    writes `rate` tokens a second: twice the prompt, and the steps. On a machine that reads very fast the steps are most of it."""
    return 2 * prompt + TEXT_STEPS / rate + CLOCK_ROOM


def _number(text):
    try:
        n = float(text)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def is_litert(r):
    return (r.get("runtime") or "").startswith("litert-lm")


def _is_forced(r):
    return (r.get("task") or "").startswith("native-benchmark-")


def own_bound(r):
    """The longest the first step of a run's own pass can have been, in ms, or None. The summary has it (first_step_max_ms) but for a
    text task on the Mac's Neural Engine: its program times the first text by a clock of its own, from before the prompt starts, so
    the step is no longer than that time less the prompt's."""
    bound = _number(r.get("first_step_max_ms"))
    if bound or r.get("runtime") != "litert-lm-npu" or r.get("platform") not in ("mac", "ios") or _is_forced(r):
        return bound
    first, rate, tokens = (_number(r.get(k)) for k in ("ttft_ms", "prefill_tps", "prompt_tokens"))
    return _number(first - tokens / rate * 1e3) if first and rate and tokens else None


class FirstToken(collections.namedtuple("FirstToken", "least value most")):
    """One run's time to the first output token in ms, the least and the most it may truly be: all three the same where a clock
    stopped at it. most None = nothing on record says how late it can be."""

    @property
    def timed(self):
        return self.least == self.value == self.most


TIMED, ESTIMATE = "timed", "estimate"       # summary column ttft_how
# scripts/mlxlm_mac.py has a clock of its own for the first token since this stamp. The rows before it hold mlx-lm's prompt time, which leaves out the chat
# template and the tokenizer, and nothing in them says how long those two took
FIRST_TEXT = "call to first text"
PACKAGE_PROMPT = "package prompt time"
OUR_CLOCK_IN_PYTHON = "mlx-lm-mac-v2-first-text"
# the same clock under an earlier stamp: the 2K texts of three Qwen3 models of 26 December 2026
OUR_CLOCKS_IN_PYTHON = (OUR_CLOCK_IN_PYTHON, "mlx-lm-mac-v1-2026-12-25")


def as_the_test_app(r):
    """Did one of our own programs time the first token of the run r as the test app does, from handing the question over to the first text? The tasks of a
    set length hold the package's prompt time in every program of ours for MLX's Python package."""
    stamp = r.get("harness_stamp") or ""
    if r.get("runtime") == "mlx-lm":
        return not _is_forced(r) and stamp.partition("+")[0] in OUR_CLOCKS_IN_PYTHON
    return "-protocol-r" in stamp


def python_prompt_time(r):
    """The package's prompt time on a text task leaves out part of the call."""
    return r.get("runtime") == "mlx-lm" and not _is_forced(r) and not as_the_test_app(r)


def clock_of(r):
    """The recorded clock, inferred for older summaries that did not name it."""
    if r.get("ttft_clock"):
        return r["ttft_clock"]
    if python_prompt_time(r):
        return PACKAGE_PROMPT
    return FIRST_TEXT if as_the_test_app(r) and not _is_forced(r) else ""


def _by_a_clock(r):
    """Was the first token or first text timed, including Windows package calls with a named clock?"""
    return (not is_litert(r) or (r.get("task") or "").startswith("endurance")
            or not _is_forced(r) and (r.get("platform") in ("mac", "ios")
                                      or r.get("platform") == "windows" and r.get("ttft_clock") in ("call to first text", "call to first token")))


def _clock_starts_late(r):
    """Does the clock of the time to the first token in the run's record start after the question was handed over? Asked on Android, where
    each engine's own program reads it: ONNX Runtime's starts when the generator is made, that of ExecuTorch's Gemma 4 runner when the
    question is cut into tokens. A record that says how long that took has it in ttft_before_ms (build_summary.before_its_clock)."""
    runtime = r.get("runtime") or ""
    return r.get("platform") == "android" and not is_litert(r) and (
        r.get("ttft_before_ms") not in (None, "") or runtime.startswith("onnxruntime-genai")
        or runtime.startswith("executorch") and "gemma-4" in (r.get("model_id") or "").lower())


def shown_first_token(r, steps):
    """The FirstToken of one summary row whose ttft_ms is the record's own number; None where it has none. steps() -> FirstSteps.
    It counts from the opening of a new conversation with the question at hand, for every engine: what an engine does before its own
    clock starts belongs to it (ttft_before_ms). Where a clock started late and the record does not say by how much, the number is an
    estimate without an upper end.
    The step of the run's own pass gives a time. Without it the number is an estimate: the prompt's time and a first step chosen as the prompt
    speed of the same row chooses it (_untimed_step), else the engine's own sum. It is no less than the prompt's time. The most it may be is known
    only where the run's own clock bounds that step (own_bound): what other runs took does not bound this one."""
    shown, before = _number(r.get("ttft_ms")), _number(r.get("ttft_before_ms")) or 0
    if shown and _clock_starts_late(r) and r.get("ttft_before_ms") in (None, ""):
        return FirstToken(shown, shown, None)
    if not shown or _by_a_clock(r):
        return shown and FirstToken(*[shown + before] * 3)
    rate, tokens, own = (_number(r.get(k)) for k in ("prefill_tps", "prompt_tokens", "first_step_ms"))
    if not (rate and tokens):
        return FirstToken(0, shown, None)
    prompt = tokens / rate * 1e3
    if own:
        return FirstToken(*[before + prompt + own] * 3)
    bound = own_bound(r)
    step, how = _untimed_step(r, steps, whole=True)
    value = prompt + step if step and how != ONE_STEP else shown
    if bound:       # an average step can be longer than the engine's own clock allows this first one
        value = min(value, prompt + bound)
    return FirstToken(before + min(prompt, value), before + value, before + prompt + bound if bound else None)


def first_token_columns(r, steps):
    """What the summary holds of a row's time to the first token: ttft_ms becomes the FirstToken's value, ttft_how says whether a
    clock read it, and where it is an estimate the two ends stand beside it (no upper end = not known). ttft_engine_ms keeps
    the record's own number where it was the engine's sum, or read by a clock that started late."""
    got = shown_first_token(r, steps)
    if not got:
        return {}
    keep = {} if _by_a_clock(r) and not _clock_starts_late(r) else {"ttft_ms": r["ttft_ms"] if got.value == _number(r["ttft_ms"]) else round(got.value, 3),
                                         "ttft_engine_ms": r["ttft_ms"]}
    if got.timed:
        return {**keep, "ttft_how": TIMED}
    return {**keep, "ttft_how": ESTIMATE, "ttft_least_ms": round(got.least, 3), "ttft_most_ms": "" if got.most is None else round(got.most, 3)}


BY_ITS_SUM = "read_as_reported"       # in a row of as_reported


def as_reported(rows):
    """Rows of the summary for a count of how far runs lie apart (widths.py, count_sittings_differ.py, count_conditions.py): an estimated first token is
    LiteRT-LM's own sum there, or the most that the run's own clock allows where that is less.
    The estimate holds one usual first step for all of them, and with it they would look closer together than they were. An average reply step is no
    reason to leave such a number out (BY_ITS_SUM): both sides of the count have it."""
    def own(r):
        most = own_bound(r) and _number(r.get("ttft_most_ms"))
        return r["ttft_most_ms"] if most and most < _number(r["ttft_engine_ms"]) else r["ttft_engine_ms"]
    return [dict(r, **{BY_ITS_SUM: "yes"}, **({"ttft_ms": own(r)} if r.get("ttft_how") == ESTIMATE and r.get("ttft_engine_ms") else {})) for r in rows]


def reply_speed(r, steps):
    """The reply speed of one summary row as (least, value, most): the steps after the first output token over the time of those steps.
    None without a rate. A runtime whose record counts the steps keeps its rate, and one that counts the first token too has the
    right one in reply_tps already (build_summary.reply_counts_first_token).
    LiteRT-LM's reply clock starts before the first token: N tokens in N steps, the first of them with the sampler's set-up in a new
    process on a phone's GPU. That step is taken out: the part of it that is sure to lie inside the clock (_inside) gives the value, the
    whole step the most, because the log does not say how much of the rest came after the reply. In the text tasks on the Mac and the
    iPhone our program timed the texts of every runtime alike, from the first to the last, and the steps between them give the number
    (build_summary.reply_by_our_clock). Where nobody timed the step, the engine's own rate is the value, which is right for a first
    step as long as the others; the least is for one that took no time, the most for the longest on record (0 = not known)."""
    rate, right, tokens = (_number(r.get(k)) for k in ("decode_tps", "reply_tps", "gen_tokens"))
    if not rate:
        return None
    ends = [_number(r.get(k)) for k in ("reply_least_tps", "reply_most_tps")]
    if right and all(ends):
        return ends[0], right, ends[1]
    if right or not is_litert(r) or (r.get("task") or "").startswith("endurance") or not tokens or tokens < 2:
        return (right or rate,) * 3
    clock = tokens / rate * 1e3

    def without(ms):
        return (tokens - 1) / (clock - ms) * 1e3 if ms < clock else 0
    inside, whole = _inside(r), _number(r.get("first_step_ms"))
    if whole:
        least = without(inside) if inside else min(rate, without(whole) or rate)
        return least, least if inside else rate, max(without(whole), least)
    longest = own_bound(r) or steps().longest(r)
    return without(0), rate, max(without(longest), rate) if longest else 0


def reply_columns(r, steps):
    """What the summary holds of a row's reply speed (reply_speed)."""
    got = reply_speed(r, steps)
    if not got:
        return {}
    least, value, most = (round(v, 6) for v in got)
    return {"reply_tps": value, **({} if least == value == most else {"reply_least_tps": least, "reply_most_tps": most or ""})}


ENGINE_REPLY = "decode_engine_tps"      # in a row of one_clock: the reply speed that the engine itself reported
EARLY_CLOCK = 0.995                     # a reply clock below this part of our program's own started before the first token


def one_clock(r):
    """A summary row of the Mac or an iPhone with the reply speed of reply_speed as its decode_tps, for every runtime, and the engine's own as ENGINE_REPLY. The tables and the
    orders read it so (render_leaderboard.arm_row). Any other row comes back itself, and so does a row that was read so before. Android and Windows still show the engines' numbers.
    llama.cpp up to b12359 keeps its own there: its reply clock starts well before the first token (up to 14 % under our program's clock of the same run), so one token less
    does not make it the same clock."""
    right, wall = _number(r.get("reply_tps")), _number(r.get("decode_tps_wall"))
    if r.get("platform") not in ("mac", "ios") or not right or not _number(r.get("decode_tps")) or r.get(ENGINE_REPLY) or (
            wall and (r.get("runtime") or "").startswith("llama.cpp") and right < EARLY_CLOCK * wall):
        return r
    return dict(r, decode_tps=r["reply_tps"], **{ENGINE_REPLY: r["decode_tps"]})


def engine_sum(r):
    """The time to the first token that the engine itself printed for a summary row, where the table shows another one: LiteRT-LM computes it,
    and some clocks start late. None where the two are one. A row without a word in ttft_how is from before they were parted: its ttft_ms
    holds the printed number."""
    return _number(r.get("ttft_engine_ms") if r.get("ttft_how") else None if _by_a_clock(r) and not _clock_starts_late(r) else r.get("ttft_ms"))


def by_the_engine(r):
    """A summary row with the time to the first token its record holds. For two versions of one engine: LiteRT-LM's first step is on
    record from v0.21.0 on, so the measured time beside an older version's sum would show a change that nobody measured."""
    return dict(r, ttft_ms=r["ttft_engine_ms"]) if r.get("ttft_engine_ms") else r


def estimate_range(launches):
    """The least and the most that a number's time to the first token may be, launch by launch: None where a clock read every run. Each end is taken over
    the launches as the number itself is (middle). One run without an upper end leaves the number without one (None)."""
    runs = [r for launch in launches for r in launch]
    if not any(r.get("ttft_how") == ESTIMATE for r in runs):
        return None
    least, most = ([[_number(r.get(key)) or without if r["ttft_how"] == ESTIMATE else _number(r["ttft_ms"]) for r in launch] for launch in launches]
                   for key, without in (("ttft_least_ms", 0), ("ttft_most_ms", math.inf)))
    return middle(least)[0], None if any(math.inf in launch for launch in most) else middle(most)[0]


def estimate_words(launches):
    """What stands behind the time to the first token of a number's runs, launch by launch: "" where a clock read every one."""
    if not (ends := estimate_range(launches)):
        return ""
    least, most = ends
    return f"estimate, {least:,.0f} ms or more" if most is None else f"estimate, {least:,.0f} to {most:,.0f} ms"


def _inside(r):
    """The part of the run's first step that is sure to lie in its reply's clock, in ms. It comes out short after a reply that held a thinking
    part: the engine then copies the model's state back and reads the reply again without that part (conversation.cc:1151-1160, 1624),
    before the log line the clocks are parted by. A second prompt turn in the log shows that it did, but not how long the copy took.
    None where the log has no such part, or one of less than half an average reply step, which is no step any more."""
    inside, rate = _number(r.get("first_step_in_reply_ms")), _number(r.get("decode_tps"))
    return inside if inside and (not rate or inside >= 500 / rate) else None


def _step(r):
    """The run's own first step in ms as (the least, the value, the most); None where its pass has none on record. All three are the part in
    the reply's clock, or the whole where the log has no such part. Where too little of it is left (_inside), the value is an average
    reply step, between what is left and the whole. The log's times are right to 5 ms, so the whole of a short step may read less than the
    average."""
    whole, inside, rate = _number(r.get("first_step_ms")), _inside(r), _number(r.get("decode_tps"))
    if not whole or inside or not rate or r.get("first_step_in_reply_ms") in (None, ""):
        return whole and (inside or whole,) * 3
    average = 1e3 / rate
    return _number(r["first_step_in_reply_ms"]) or 0, average, max(whole, average)


COPIED_STATE = ("qwen3.5", "lfm3")     # models with a recurrent state


def generator_words(rows):
    """What a reader has to know of ONNX Runtime's time to the first token on Android: how long it is where a program makes the generator
    earlier (it sets the room for the context aside), and what is not in it."""
    own = [float(r["ttft_engine_ms"]) for r in rows if (r.get("runtime") or "").startswith("onnxruntime-genai") and r.get("platform") == "android"
           and r.get("ttft_before_ms") not in (None, "") and _number(r.get("ttft_engine_ms"))]
    return (f"an app can make ONNX Runtime's generator before the question arrives, then it is {statistics.median(own):,.0f} ms; without the time to "
            "cut the question into tokens") if own else ""


def state_copy_words(rows):
    """How much of LiteRT-LM's time to the first token goes into a copy of the model's state for a later message (conversation.cc:1295-1302),
    where it is 20 ms or more: phones' GPUs. It is the engine's default and a person waits for it, so it stays in the time. "Up to":
    the copy back after a reply with a thinking part is in the figure too (_inside)."""
    copies = [_number(r["first_step_ms"]) - _step(r)[0] for r in rows if is_litert(r) and _step(r) and r.get("first_step_in_reply_ms") not in (None, "")
              and any(name in (r.get("model_id") or "").lower() for name in COPIED_STATE)]
    ms = statistics.median(copies) if copies else 0
    return f"up to {ms:,.0f} ms of it copy the model's state for a later message" if ms >= 20 else ""


class FirstSteps:
    """What the rows of the summary hold about LiteRT-LM's first step, for the runs whose own pass was not timed.
    state(row): what the engine had done before the pass; model(model_id): one name for all files of a model."""

    def __init__(self, rows, state, model):
        self._state, self._model = state, model
        steps, alone, self._longest = collections.defaultdict(list), collections.defaultdict(list), collections.defaultdict(float)
        of_file, whole_of_file = collections.defaultdict(list), collections.defaultdict(list)
        for r in filter(is_litert, rows):
            if cpu_weights.excluded(r):
                continue
            step, bound = _number(r.get("first_step_ms")), own_bound(r)
            if step:
                steps[self._alike(r)].append(step)
                for place in self._files(r):
                    whole_of_file[place].append(step)
                least, _, most = _step(r)
                if least == most:       # an estimate is no measured step for the others
                    alone[self._alike(r)].append(least)
                    for place in self._files(r):
                        of_file[place].append(least)
            if step or bound:
                for place in self._places(r, state(r)) + ([] if _is_forced(r) else self._places(r, None)):
                    self._longest[place] = max(self._longest[place], step or bound)
        self._median, self._alone, self._of_file, self._whole_of_file = (
            {k: statistics.median(v) for k, v in found.items()} for found in (steps, alone, of_file, whole_of_file))

    def _alike(self, r):
        return tuple(r.get(k) for k in ("device", "runtime", "model_file", "engine_version", "task")) + (self._state(r), cpu_weights.windows_package(r))

    def _files(self, r):
        """The keys of a step that any version of the engine took with the file: with the same task first, a text task then with any text."""
        return [tuple(r.get(k) for k in ("device", "runtime", "model_file", "cold_run")) + (self._state(r) == NEW_ENGINE, cpu_weights.windows_package(r), task)
                for task in ((r.get("task"),) if _is_forced(r) else (r.get("task"), None))]

    def _places(self, r, state):
        """The keys of a longest step: the engine's own version first, then any (None). The state None = any pass of the text tasks."""
        return [(r.get("device"), r["runtime"], self._model(r.get("model_id") or ""), state, cpu_weights.windows_package(r), v) for v in (r.get("engine_version"), None)]

    def state(self, r):
        """What the engine had done before the pass."""
        return self._state(r)

    def median(self, r, alone=False):
        """The median measured step of runs like `r`, in ms, or None. alone: without what lies before the reply's clock (_step)."""
        return (self._alone if alone else self._median).get(self._alike(r))

    def of_file(self, r, whole=False):
        """The median measured step of passes like `r` with the same file, of any version of the engine, in ms, or None. whole: with what lies before the
        reply's clock."""
        found = self._whole_of_file if whole else self._of_file
        return next((found[p] for p in self._files(r) if p in found), None)

    def longest(self, r):
        """The longest step or bound on record for the device, runtime and model of `r`, in ms, or None. For the first pass of a process:
        of the first passes. For a pass on a new engine (NEW_ENGINE): of any pass of the text tasks, none of which was timed in just
        that state.
        For any other: of the passes in its state, else of any pass of the text tasks."""
        alike, any_text = self._places(r, self._state(r)), self._places(r, None)
        places = alike if r.get("cold_run") == "True" else any_text if self._state(r) == NEW_ENGINE else alike + any_text
        return next((self._longest[p] for p in places if p in self._longest), None)


# How long the first step of a LiteRT-LM reply takes as a rule: in average reply steps, or in ms where the start of the sampler fills it (unit). By device,
# processor, what came before the pass, and task; an empty field = any. Counted on the runs that timed it. Two sizes that are not to be mixed: `whole`, from the
# end of the prompt's clock to the first token, which a time to the first token holds; `in_reply`, the part of it in the reply's clock, which a prompt speed
# holds (_step). The Mac and the iPhones have no such part: their lines are an upper bound of both.
@functools.lru_cache(maxsize=None)
def first_steps():
    """The lines of methodology/first-steps.tsv."""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "methodology", "first-steps.tsv"), encoding="utf-8") as fh:
        return [dict(line) for line in csv.DictReader((line for line in fh if not line.startswith("#")), delimiter="\t")]


# How the first step in a speed up to the first output token is known, from the most certain to the least (up_to_first_token)
ONE_CLOCK, THIS_PASS, ALIKE, AT_MOST, SAME_FILE, USUAL, ONE_STEP = HOW = (
    "timed to the first text, the same way for every runtime", "timed in this pass", "timed in passes that are alike", "as long as it can have been", "timed with this file in another version or text",
    "the usual one of such a pass", "one average reply step")


def processor(r):
    """Where a LiteRT-LM run computed, as first_steps() names it. The Mac's and the iPhone's names say it only where it is not the GPU."""
    said = r["runtime"].split("-")
    known = {"npu": "NPU", "igpu": "integrated GPU", "gpu": "GPU", "cpu": "CPU"}
    return next((name for word, name in known.items() if word in said), "GPU" if r.get("platform") in ("mac", "ios") else "CPU")


def usual_step(r, state):
    """The line of first_steps() for a LiteRT-LM run, None = nobody timed that kind. A line that names the device goes before one for any, then one
    that names the task. state: what the engine had done before the pass. A new engine in a used process has lines where it was looked at (the GPU of
    the Mac and the iPhone); elsewhere its pass is a later one."""
    device = DEVICE_DISPLAY.get(r.get("device"), r.get("device") or "")
    if r.get("platform") != "mac":
        device = device.split(" (")[0]
    before = ("new engine", "later") if state == NEW_ENGINE else ("first",) if r.get("cold_run") == "True" else ("later",)
    fits = [x for x in first_steps() if x["processor"] == processor(r) and x["pass"] in before
            and x["device"] in ("", device) and x["task"] in ("", r.get("task"))]
    return max(fits, key=lambda x: (x["pass"] == before[0], x["device"] != "", x["task"] != ""), default=None)


def _untimed_step(r, steps, whole=False):
    """-> (the first step of a LiteRT-LM run whose own pass did not time it, in ms; how it is known: HOW); (None, "") where nothing says it. One choice for
    the prompt speed and the time to the first token of a row: the step of runs that are alike, else the longest that its own can have been, else that of any
    version with the same file, else the usual one (usual_step), no shorter than an average reply step and no longer than the longest on record; else one
    average reply step. whole: with what lies between the prompt's clock and the reply's, which a time to the first token holds and a prompt speed
    does not."""
    reply = _number(r.get("decode_tps"))
    average = 1e3 / reply if reply else 0
    if alike := steps().median(r, alone=not whole):
        return alike, ALIKE
    if most := own_bound(r):
        return most, AT_MOST
    if same_file := steps().of_file(r, whole):
        return max(average, same_file), SAME_FILE
    line = usual_step(r, steps().state(r))
    if line and (average or line["unit"] == "ms"):
        usual = float(line["whole"] if whole else line["in_reply"] or line["whole"]) * (1 if line["unit"] == "ms" else average)
        return max(average, min(usual, steps().longest(r) or usual)), USUAL
    return (average, ONE_STEP) if average else (None, "")


def first_token_kind(r, steps):
    """Where the first step of a time in the summary came from."""
    if r.get("ttft_how") == TIMED or _by_a_clock(r) or _number(r.get("first_step_ms")):
        return THIS_PASS
    return _untimed_step(r, steps, whole=True)[1]


def prompt_time(r):
    """Milliseconds from the question up to the end of the engine's prompt clock."""
    rate, tokens, before = (_number(r.get(k)) for k in ("prefill_tps", "prompt_tokens", "ttft_before_ms"))
    return (before or 0) + (tokens / rate * 1e3 if rate and tokens else 0)


def up_to_first_token(r, steps):
    """-> (one run's prompt speed up to its first output token, how its end is known: HOW). A table prints this number and colours it; an order asks
    speed(). In the text tasks on the Mac and the iPhones the first text of every runtime was timed the same way (ttft_clock), from the call on: there it is
    the prompt over that time, whoever ran. Any other runtime's own clock ends at the first token (None, ""). Of LiteRT-LM's the first step is missing,
    and the number with it lies between the two ends that speed() gives. The step is the run's own, else the one of _untimed_step. A short
    prompt has such a number too: only an order is not read from it. (None, ""): the run lacks a number, or its prompt clock holds the
    start of the program (Windows)."""
    rate, tokens, reply = (_number(r.get(k)) for k in ("prefill_tps", "prompt_tokens", "decode_tps"))
    first = _number(r.get("ttft_ms"))
    if first and tokens and rate and r.get("ttft_clock") == FIRST_TEXT:
        return tokens / first * 1e3, ONE_CLOCK
    if not is_litert(r):
        return None, ""
    own = _step(r)
    if not (rate and tokens and reply) or r.get("platform") == "windows" and r.get("cold_run") == "True" and not own:
        return None, ""
    step, how = (own[1], THIS_PASS if own[0] == own[2] else ONE_STEP) if own else _untimed_step(r, steps)
    return tokens / (tokens / rate + step / 1e3), how


def up_to_first_token_of_runs(launches):
    """up_to_first_token of a number's runs, launch by launch -> (the number, as `middle` gives it; how the least certain of its steps is known).
    (None, "") where one of the runs has none."""
    found = [x for launch in launches for x in launch]
    if not found or any(value is None for value, _ in found):
        return None, ""
    if any(how == ONE_CLOCK for _, how in found):      # two clocks never share a middle value: a run whose first text has no time on record says nothing here
        launches = [timed for launch in launches if (timed := [x for x in launch if x[1] == ONE_CLOCK])]
        found = [x for launch in launches for x in launch]
    return middle([[value for value, _ in launch] for launch in launches])[0], max((how for _, how in found), key=HOW.index)


def speed(r, steps):
    """The Speed of one summary row, None where it reports no prompt rate. steps() -> FirstSteps, asked only for a LiteRT-LM run
    that has no step of its own."""
    rate, tokens = _number(r.get("prefill_tps")), _number(r.get("prompt_tokens"))
    if not rate:
        return None

    def none(why):
        return Speed(None, None, None, rate, why)

    def with_step(ms):
        return tokens / (tokens / rate + ms / 1e3)
    if r.get("task") == "short-chat" or tokens and tokens < FEWEST_TOKENS:      # llama.cpp's tool prints no count
        return none(TOO_FEW)
    if not is_litert(r):
        known = (r.get("runtime") or "").startswith(AT_THE_FIRST_TOKEN.get(r.get("platform"), ()))
        if not known:
            return none(UNKNOWN_CLOCK)
        beyond = tokens and own_bound(r)
        return Speed(with_step(beyond) if beyond else rate, rate, rate, rate, LONGER_REQUEST if beyond else "")
    if not tokens:
        return none(NO_COUNT)
    if own := _step(r):
        return Speed(*map(with_step, reversed(own)), rate, "" if own[0] == own[2] else NOT_PARTED)
    alike, bound, reply = steps().median(r, alone=True), own_bound(r), _number(r.get("decode_tps"))
    known = alike or bound or steps().longest(r)
    step = alike or (1e3 / reply if reply else known)
    if not step or r.get(BY_ITS_SUM) and not known:
        return none(NO_STEP)
    if bound:
        return Speed(with_step(bound), with_step(min(step, bound)), rate, rate, NOT_TIMED)
    return Speed(0, with_step(step), rate, rate, NOT_TIMED if known else NO_STEP)     # no faster than the engine's own rate, and nobody knows how slow: what other runs took does not bound it


def first_token(r, s):
    """(the least, the most) ms from the start of the prompt to the first output token, from the run's Speed `s`, where the time the run
    reports was not measured: a forced pass of LiteRT-LM reports its prompt's time plus an average reply step. (None, None): nobody
    knows how long the first step took. None where a clock timed it. A row of the summary says so itself (first_token_columns), and the
    span that is shown is the one an order has to hold over; the Speed leaves out what lies between the prompt's clock and the reply's."""
    if r.get("ttft_how") == TIMED:
        return None
    if r.get("ttft_how") == ESTIMATE:
        least, most = _number(r.get("ttft_least_ms")), _number(r.get("ttft_most_ms"))
        return (least, most or math.inf) if least else (None, None)
    if not (is_litert(r) and _is_forced(r)) or s is None:
        return None
    return (None, None) if s.value is None else tuple(_number(r["prompt_tokens"]) / v * 1e3 if v else math.inf for v in (s.most, s.least))


def middle(launches):
    """[[a value for each counted pass] for each launch] -> (the number: the middle one of the launches' middle values, [the lowest, the
    highest launch, or pass where there is one launch, how many passes])."""
    mids = [statistics.median(v) for v in launches]
    ends = mids if len(mids) > 1 else launches[0]
    return statistics.median(mids), [min(ends), max(ends), sum(map(len, launches))]


def first_token_of_runs(launches, runs=()):
    """first_token of a number's runs, launch by launch -> {"ends": (the longest, the shortest), each as `middle` gives it, "words":
    [what a reader is told]}; ends None where every run was timed (no words), or where one run's time is not known. runs: their rows."""
    found = [t for launch in launches for t in launch]
    if not found or None in found:
        return {"ends": None, "words": []}
    if (None, None) in found:
        return {"ends": None, "words": [NO_START if runs and not is_litert(runs[0]) else NO_STEP]}
    least, most = (middle([[t[i] for t in launch] for launch in launches]) for i in (0, 1))
    if any(t[1] == math.inf for t in found):        # it can only be longer than its least: an order stands where the other side is ahead even of that
        why = NO_START if runs and not is_litert(runs[0]) else NOT_TIMED
        return {"ends": ((math.inf, [math.inf, math.inf, len(found)]), least), "words": [f"{why}: its time is an estimate, {least[0]:,.0f} ms or more"]}
    return {"ends": (most, least), "words": [] if least == most else [
        f"LiteRT-LM's first output token was not timed: its time is an estimate, between {least[0]:,.0f} and {most[0]:,.0f} ms"]}


def of_runs(launches):
    """The Speeds of a number's runs, launch by launch -> {"value" and "runs": as `middle` gives them, "ends": the same two at the least and at
    the most they may be and by the engine's own clock, "words": [what a reader is told]}. One run without a speed takes the number
    out of every order."""
    speeds = [s for launch in launches for s in launch]
    why = list(dict.fromkeys(s.why for s in speeds if s.value is None))
    if why or not speeds:
        return {"value": None, "runs": None, "ends": None, "words": why}
    least, value, most, engines = (middle([[s[i] for s in launch] for launch in launches]) for i in range(4))
    words = []
    if any(s.least == 0 for s in speeds):
        least = 0, [0, 0, len(speeds)]
        words = ["; ".join(dict.fromkeys(s.why for s in speeds if s.least == 0)) + f": its prompt speed is an estimate, {most[0]:,.1f} tok/s or less"]
    elif any(s.least < s.most for s in speeds) and f"{least[0]:,.1f}" != f"{most[0]:,.1f}":   # one open launch of three may leave the middle where it is
        reason = "; ".join(dict.fromkeys(s.why for s in speeds if s.least < s.most))
        words = [f"{reason}: its prompt speed is an estimate, "
                 f"between {least[0]:,.1f} and {most[0]:,.1f} tok/s"]
    return {"value": value[0], "runs": value[1], "ends": (least, most, engines), "words": words}
