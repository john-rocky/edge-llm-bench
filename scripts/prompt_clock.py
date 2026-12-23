"""One clock for the prompt speed of every runtime: prompt tokens / (time from the start of the prompt to the first output
token). An order of prompt speeds is read from it (render_leaderboard.prompt_speed); the tables show the rate each engine
reports. Which clock stops where, with the lines of the source: methodology/measurement.md, "Prefill tok/s".

LiteRT-LM leaves the last prompt token to the first step of the reply and stops its prompt clock before it, so its own rate
is too high beside the others by that step: about 1 % on a phone's CPU and a prompt of 1,000 tokens, up to a third on its
GPU in a new process, where the first step also sets the sampler up. The step comes from the records, in this order:
  1. the run's own pass has it measured (first_step_ms: this pass, whichever it is);
  2. the median of the measured steps of the same device, runtime, model file, engine version and task, in the same state;
  3. nobody measured it. The speed is then an estimate with an average reply step, and it is a span: at most the engine's own
     rate, at least the rate with the longest first step the records allow. That is the run's own upper bound (first_step_max_ms,
     on the Mac, the iPhone and Linux; own_bound), else the longest step or bound on record for the device, runtime and model (FirstSteps.longest).
     With none on record there is no speed: nobody knows.

llama.cpp's clock includes the first token. Where a program around it timed the whole request (./bench compare on Linux and Windows), what
the engine's own times leave of it may belong to the prompt (first_step_max_ms), so the speed is a span too: a few ms wide as a rule.
"""
import collections
import math
import statistics

FEWEST_TOKENS = 128     # LiteRT-LM reads a prompt in steps of 128 tokens and fills the last one up, so 2 tokens take as long as 100
ONE_ENGINE = "+litert-one-engine"   # harness stamp of the Mac and iPhone programs: all forced passes of a launch ran on one engine
NEW_ENGINE = "new engine in a used process"     # the state of such a pass where each built its own (render_leaderboard.pass_state)
# The runtimes whose prompt clock stops at the first output token, or when the scores it is picked from are ready. The pick itself
# takes less than 0.1 ms, so nothing is added.
AT_THE_FIRST_TOKEN = {
    "android": ("llama.cpp", "executorch", "onnxruntime-genai"),
    "windows": ("llama.cpp",),
    "linux": ("llama.cpp",),
    "mac": ("llama.cpp", "mlx-swift", "core-ai", "executorch", "onnxruntime-genai"),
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


class Speed(collections.namedtuple("Speed", "least value most engines why open", defaults=("", "LiteRT-LM's first output token was not timed"))):
    """One run's prompt speed in tokens a second, the least and the most it may truly be (all three the same where the first output
    token was timed), and the rate its engine reports. None in the first three = no speed that may be held against another, and
    why. open: why the least and the most are not the same."""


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


def _is_litert(r):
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


class FirstSteps:
    """What the rows of the summary hold about LiteRT-LM's first step, for the runs whose own pass was not timed.
    state(row): what the engine had done before the pass; model(model_id): one name for all files of a model."""

    def __init__(self, rows, state, model):
        self._state, self._model = state, model
        steps, self._longest = collections.defaultdict(list), collections.defaultdict(float)
        for r in filter(_is_litert, rows):
            step, bound = _number(r.get("first_step_ms")), own_bound(r)
            if step:
                steps[self._alike(r)].append(step)
            if step or bound:
                for place in self._places(r, state(r)) + ([] if _is_forced(r) else self._places(r, None)):
                    self._longest[place] = max(self._longest[place], step or bound)
        self._median = {k: statistics.median(v) for k, v in steps.items()}

    def _alike(self, r):
        return tuple(r.get(k) for k in ("device", "runtime", "model_file", "engine_version", "task")) + (self._state(r),)

    def _places(self, r, state):
        """The keys of a longest step: the engine's own version first, then any (None). The state None = any pass of the text tasks."""
        return [(r.get("device"), r["runtime"], self._model(r.get("model_id") or ""), state, v) for v in (r.get("engine_version"), None)]

    def median(self, r):
        """The median measured step of runs like `r`, in ms, or None."""
        return self._median.get(self._alike(r))

    def longest(self, r):
        """The longest step or bound on record for the device, runtime and model of `r`, in ms, or None. For the first pass of a process:
        of the first passes. For a pass on a new engine (NEW_ENGINE): of any pass of the text tasks, none of which was timed in just
        that state.
        For any other: of the passes in its state, else of any pass of the text tasks."""
        alike, any_text = self._places(r, self._state(r)), self._places(r, None)
        places = alike if r.get("cold_run") == "True" else any_text if self._state(r) == NEW_ENGINE else alike + any_text
        return next((self._longest[p] for p in places if p in self._longest), None)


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
    if not _is_litert(r):
        known = (r.get("runtime") or "").startswith(AT_THE_FIRST_TOKEN.get(r.get("platform"), ()))
        if not known:
            return none(UNKNOWN_CLOCK)
        beyond = tokens and own_bound(r)
        return Speed(with_step(beyond) if beyond else rate, rate, rate, rate, "", LONGER_REQUEST)
    if not tokens:
        return none(NO_COUNT)
    step = _number(r.get("first_step_ms")) or steps().median(r)
    if step:
        return Speed(*[with_step(step)] * 3, rate)
    own, reply = own_bound(r), _number(r.get("decode_tps"))
    longest = own or steps().longest(r)
    if not longest:
        return none(NO_STEP)
    average = 1e3 / reply if reply else longest
    if own:
        average = min(average, own)
    return Speed(with_step(max(longest, average)), with_step(average), rate, rate)


def first_token(r, s):
    """(the least, the most) ms from the start of the prompt to the first output token, from the run's Speed `s`, where the time the run
    reports was not measured: a forced pass of LiteRT-LM reports its prompt's time plus an average reply step. (None, None): nobody
    knows how long the first step took. None where a clock timed it."""
    if not (_is_litert(r) and _is_forced(r)) or s is None:
        return None
    return (None, None) if s.value is None else tuple(_number(r["prompt_tokens"]) / v * 1e3 for v in (s.most, s.least))


def middle(launches):
    """[[a value for each counted pass] for each launch] -> (the number: the middle one of the launches' middle values, [the lowest, the
    highest launch, or pass where there is one launch, how many passes])."""
    mids = [statistics.median(v) for v in launches]
    ends = mids if len(mids) > 1 else launches[0]
    return statistics.median(mids), [min(ends), max(ends), sum(map(len, launches))]


def first_token_of_runs(launches):
    """first_token of a number's runs, launch by launch -> {"ends": (the longest, the shortest), each as `middle` gives it, "words":
    [what a reader is told]}; ends None where every run was timed (no words), or where one run's time is not known."""
    found = [t for launch in launches for t in launch]
    if not found or None in found:
        return {"ends": None, "words": []}
    if (None, None) in found:
        return {"ends": None, "words": [NO_STEP]}
    least, most = (middle([[t[i] for t in launch] for launch in launches]) for i in (0, 1))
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
    if any(s.least < s.most for s in speeds):
        words = [f"{speeds[0].open}: its prompt speed is an estimate, "
                 f"between {least[0]:,.1f} and {most[0]:,.1f} tok/s"]
    return {"value": value[0], "runs": value[1], "ends": (least, most, engines), "words": words}
