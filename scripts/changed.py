"""One rule for "the new version changed this number", for every table that sets two versions of one runtime side by side.

A measurement is one configuration in one session: the counted runs of the old and of the new version, each side as its
median, lowest and highest run and their number. A change is called faster or slower only when both sides have MIN_RUNS or
more counted runs, the runs of the two versions do not overlap, and
- on two nights or more: it is larger than MORE_NIGHTS percent in every measurement, in one direction;
- on one night so far: it is larger than ONE_NIGHT percent, and larger than this place moves by itself. Such a change is
  one_night: whoever shows it says so (words). Where one version alone has doubled or halved, one night judges nothing.
A measurement with fewer runs on a side says nothing: it takes no change back, and where there is no other one, the words are
"cannot tell", not "no change". A new night begins with the first run that starts NEW_NIGHT hours or more after the first run
of the night before it. No hour of the day cuts a night in two.

Why one night needs more: three runs against three fall apart by chance in 2 of 20 orders, and two measurements of ONE
version do so in 1 of 6 cases on this bench's machines. data/version_moves.json beside this file counts them by device,
processor, length of the prompt and speed (count_moves.py), and lists the size of every one, so that the limit of a place can
be read back from it: all but 1 in 20 of its comparisons of one version stay at or below it. A place without a count gets the
largest limit that any device has for the same processor, prompt and speed, not the smallest. A second night does more than
any limit: two nights agree by chance in 0.4 of 100 cases on average, in 1.6 of 100 at the worst place.

A move is a ratio. From 100 to 158 and from 158 to 100 (-36.7 percent) is one swing, and two measurements of one version have no
order; so sizes and limits are swings (swing: the rise it is one way round), and a loss is held against the loss of the same
swing (least). Until 2026-12-23 a loss was held against the larger figure of the rise. Counted on one version against itself, by
this form alone: one night 32 of 1,080 comparisons called instead of 28, the next night 114 of 2,578 instead of 94; with DOUBLED 28
and 89. Rises and losses are called about as often now (15 and 13; 18 and 10 before), and more real losses are seen: a fifth of
the prefill at 1K on a processor in 46 of 100 cases instead of 31.

DOUBLED comes from the same counts. With each device taken as one without history, one night calls at least 92 of 100 real losses
of half where the limit is under it, and at most 41 of 100 where it is over it. The largest limits are no broken nights: the
decode at 1K of llama.cpp on the Pixel 11 Pro's processor was 1.2 to 2.8 instead of 6 to 18 tok/s on several days of two months.

On a device without history a loss of a third can stay under the line after one night (prefill at 1K on a processor: 36.7 percent).
That says neither that the loss is there nor that it is not, and it does not test this rule: the second night decides.

What it cannot see: the file also says how many of the comparisons would have shown a real loss of 10 and of 20 percent, on
one night (`seen`) and on each of two nights (`apart`). Where blind() is true, more than half of the losses of 20 percent
are missed (prefill on the phones' CPUs first of all): there "no change" says nothing.

  where = device, changed.processor(platform, arm), changed.runtime(arm), task, "decode"
  limit = changed.place_limit(*where)
  v = changed.verdict([(start of the first run, old, new), ...], limit)   # old / new: dict(median, low, high, n)
  v["sign"], v["one_night"]                                 # -1 slower, 1 faster, 0 not called; True: one night so far
  changed.words(v, changed.known(*where))                   # what stands beside the number

The first answer after a program starts holds work that is done once per start, and on a phone it is often the only one on record.
Two versions are compared on it when both were timed on it, never with a later answer, and one night calls no change of it, however
large: verdict(..., first=True).

regression_rule.py is another question: two sessions on two days, one version each, in a long series of one configuration.
"""
import datetime
import json
from pathlib import Path

MIN_RUNS = 3
NEW_NIGHT = 12         # hours
ONE_NIGHT = 5.0        # percent; also the limit of scripts/regression_rule.py (SPREAD_FLAG)
MORE_NIGHTS = 3.0      # percent, on every night
DOUBLED = 100.0        # percent, a swing: from here on one night judges nothing
WRONG = 0.05           # the share of one version's own moves that may pass the limit of a place
MIN_PAIRS = 15         # fewer comparisons than this say nothing about a place
ONE_NIGHT_WORDS = "one night so far"
FEW_WORDS = f"cannot tell: fewer than {MIN_RUNS} counted runs"
FIRST_WORDS = "one night so far, and a change of the first answer after the start needs a second one"
MOVES = Path(__file__).resolve().parent / "data/version_moves.json"

RUNTIMES = (("litert-lm", "LiteRT-LM"), ("llama.cpp", "llama.cpp"), ("mlx", "MLX"), ("executorch", "ExecuTorch"),
            ("onnxruntime", "ONNX Runtime"), ("core-ai", "Core AI"))

_places = {}


def processor(platform, arm):
    """CPU, GPU or NPU: where an arm of the summary (`runtime`) computes on a platform."""
    if platform in ("mac", "ios"):
        return ("CPU" if arm.endswith("-cpu") or "xnnpack" in arm or "ynnpack" in arm else
                "NPU" if arm.endswith(("npu", "ane")) else "GPU")
    return "NPU" if "npu" in arm or "qnn" in arm else "GPU" if any(x in arm for x in ("gpu", "cuda", "vulkan")) else "CPU"


def runtime(arm):
    """The runtime of an arm, as scripts/data/version_moves.json names it; None for one it does not count."""
    return next((name for stem, name in RUNTIMES if arm.startswith(stem)), None)


def prompt(task):
    return "short" if task == "short-chat" else "long"


def percent(old, new):
    """The change of the new median against the old one, to the one decimal shown; None without both."""
    return round((new["median"] / old["median"] - 1) * 100, 1) if old and new else None


def tells(old, new):
    """Whether both sides have enough counted runs to say anything."""
    return bool(old and new) and min(old["n"], new["n"]) >= MIN_RUNS


def apart(old, new):
    """1 when every run of the new version is above every run of the old one, -1 when below, else 0."""
    if not tells(old, new):
        return 0
    return 1 if new["low"] > old["high"] else -1 if new["high"] < old["low"] else 0


def moment(start):
    """A start as an instant: a datetime, or its ISO text; one without an offset is UTC. A day alone is refused: it does not
    say how far two nights lie apart."""
    if isinstance(start, str):
        if "T" not in start and ":" not in start:
            raise ValueError(f"a measurement needs the time of its first run, not a day: {start!r}")
        start = datetime.datetime.fromisoformat(start.replace("Z", "+00:00"))
    return start if start.tzinfo else start.replace(tzinfo=datetime.timezone.utc)


def nights(starts):
    """Which night each start belongs to, counted from 0, in the order given. This is the one place that cuts nights: a table with
    one point a night takes its points from here, not from a UTC day, which can hold two nights (05:10 and 23:10) and cut one in
    two. starts: when each measurement began; a session that runs longer than NEW_NIGHT is one start, not its runs."""
    starts, first, night, out = [moment(s) for s in starts], None, -1, {}
    for at in sorted(starts):
        if first is None or at - first >= datetime.timedelta(hours=NEW_NIGHT):
            first, night = at, night + 1
        out[at] = night
    return [out[at] for at in starts]


def swing(old, new):
    """The size of a change as the rise it is one way round, in percent: 100 -> 158 and 158 -> 100 are both 58."""
    a, b = sorted((old["median"], new["median"]))
    return (b / a - 1) * 100 if a else float("inf")


def least(limit, percent):
    """The percent that a change of this direction has to pass at a limit: a loss is the same swing seen from the other side."""
    return max(ONE_NIGHT, limit if percent > 0 else limit / (1 + limit / 100))


def move_limit(pairs, sizes):
    """The swing a change must pass where `pairs` comparisons of one version fell apart by `sizes` (swings): all but WRONG of
    the comparisons stay at or below it."""
    allowed = int(WRONG * pairs)
    return sorted(sizes, reverse=True)[allowed] if len(sizes) > allowed else 0.0


def places():
    if not _places:
        for p in json.loads(MOVES.read_text(encoding="utf-8"))["places"]:
            _places[p["device"], p["processor"], p["runtime"], p["prompt"], p["metric"]] = p
    return _places


def place(device, processor, runtime, task, metric):
    """The count of a place: the runtime's own before that of all runtimes; None for a place without history."""
    where = lambda who: (device, processor, who, prompt(task), metric)
    return places().get(where(runtime)) or places().get(where(None))


def known(*where):
    return place(*where) is not None


def place_limit(*where):
    """The swing one night must pass on a place: ONE_NIGHT, or the place's own moves where they are larger. Without history: the
    largest limit of any device for that processor, prompt and speed (of any processor where none has a count, as for an NPU)."""
    p, (_, processor, _, task, metric) = place(*where), where
    others = [x for x in places().values() if (x["prompt"], x["metric"]) == (prompt(task), metric)]
    found = [p] if p else [x for x in others if x["processor"] == processor] or others
    return max([ONE_NIGHT, *(move_limit(x["pairs"], x["sizes"]) for x in found)])


def sees(*where, nights=1):
    """The share of real losses of 20 percent that the rule calls on a place after so many nights, each of which has to show
    it; None without history."""
    p = place(*where)
    return None if not p else p["seen"]["20"] / p["pairs"] if nights == 1 else (p["apart"]["20"] / p["pairs"]) ** nights


def blind(*where, nights=1):
    """Whether more than half of the real losses of 20 percent are missed there. Without history nobody knows: False, and
    whoever shows the place says that it has none (known)."""
    share = sees(*where, nights=nights)
    return share is not None and share < 0.5


def verdict(measurements, limit, first=False):
    """measurements: [(start of the first run, old side, new side)] of one configuration and one speed; limit: place_limit's; first:
    both sides are first answers after the start.
    -> dict(sign: 1 faster, -1 slower, 0 not called; nights: how many; one_night: called on one night only; under: the percent
    that the change of a single night did not pass although its runs are apart, else None; open: one night cannot judge this
    place, and a second one is not there; few: no measurement has enough runs; first: as given)."""
    measurements = [m for m in measurements if tells(*m[1:])]
    if not measurements:
        return dict(sign=0, nights=0, one_night=False, under=None, open=False, few=True, first=first)
    count = max(nights([start for start, _, _ in measurements])) + 1
    signs = {apart(old, new) for _, old, new in measurements}
    one_way = signs.pop() if len(signs) == 1 else 0
    # the medians of runs that lie apart lie the same way, so the sign of the runs is the sign of the change
    large = bool(one_way) and all(abs(percent(old, new)) > (MORE_NIGHTS if count > 1 else ONE_NIGHT) for _, old, new in measurements)
    if count == 1:
        large = large and not first and limit < DOUBLED and all(swing(old, new) > limit for _, old, new in measurements)
    return dict(sign=one_way if large else 0, nights=count, one_night=large and count == 1,
                under=least(limit, one_way) if one_way and not large and count == 1 else None,
                open=count == 1 and limit >= DOUBLED, few=False, first=first)


def no_history(under):
    """Why a change on a place without history is not called after one night. under: the percent it had to pass."""
    return f"not enough history on this device yet, so a change counts only above {under:.0f} %, what the most restless device we know needs"


def cannot_judge(has_history=True):
    return ("one night cannot judge this: one version alone has doubled or halved here" if has_history else
            "one night cannot judge this: there is not enough history on this device yet, and on others one version alone has doubled or halved")


def words(v, has_history=True):
    """What stands beside a change that rests on one night, or on too few runs; "" for every other one. has_history: known's."""
    if v["few"]:
        return FEW_WORDS
    if v["one_night"]:
        return ONE_NIGHT_WORDS
    if v["under"] is None:
        return ""
    if v["first"]:
        return FIRST_WORDS
    if v["open"]:
        return cannot_judge(has_history)
    return f"{ONE_NIGHT_WORDS}, too small to tell" if has_history else f"{ONE_NIGHT_WORDS}; {no_history(v['under'])}"
