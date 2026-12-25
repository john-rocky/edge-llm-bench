"""Classify benchmark comparisons in place for the watch and the page.

A drop past 5% is red when the version of the engine changed, the drop exceeds
ordinary spread, and it is confirmed: both versions ran in turn in one session
(in_turn) and their runs do not overlap, or each was measured on two nights or
more and every number of the newer version (its newest three nights) lies beyond
every one of the older version's by more than the limit (confirmed). Two
sittings of one night are one look at it (changed.nights). One night can read
low by itself, the older one can have been the odd one, and a phone can change
its own state. Until then the drop is "unconfirmed". Where the version and the kind of our build changed at once, or
only our build did, it is "other-build" (same_way.step_note): never the
release's. A drop across an update of the device's system stays "unconfirmed" however often it is seen,
until the older version has run on the new system. A gain is held to the same. Same-build comparisons
on one system provide the spread, leaving out
comparisons that share either sitting with the one being judged, including
in peer cells. Use at least four finite comparisons, from the cell first
and then from its device, backend and task. Use the second largest of four
to nine samples because nearest-rank P90 would let a single outlier set
the spread. From ten samples on, use nearest-rank P90. Memory on a phone's
GPU is called within one sitting only, for now (uncounted). The other drops are within
spread, same build, or unjudged.

Where a sitting has fewer than three counted runs, one slow launch is
its median. Such a drop is red only when changed.thin says so as well:
two runs or more on each side, none overlapping, and a larger change
than two runs of one version show in 199 of 200 comparisons. Else it is
unjudged, and the watch still queues its retake. The runs are the
point's run_values; a point without them is judged by its medians alone.

diff_pct is asymmetric for rates and lower-is-better metrics. Compare
absolute percentages as computed, without reversing the comparison or
converting it to a symmetric percentage.
"""
import re
from collections import defaultdict
from math import ceil, isfinite

import changed
import same_way
from bench_common import corrected_engine
from changed import MIN_RUNS, NIGHTS_EACH, NIGHTS_READ, ONE_NIGHT, nights

SPREAD_FLAG = ONE_NIGHT  # percent
VERDICTS = ("regression", "unconfirmed", "other-build", "within-spread", "same-build", "unjudged")
RULE_VERSION = "two-sittings-and-runs-v4"
MIN_SPREAD_SAMPLES = 4
THIN_METRIC = {"decode_tps": "decode", "prefill_tps": "prefill", "mem_peak_mb": "memory"}      # as changed.thin_limit names them


def side(point, metric):
    """A point as changed.py reads it, or None where it does not carry its runs."""
    values = (point.get("run_values") or {}).get(metric)
    return dict(median=point[metric], low=min(values), high=max(values), n=len(values)) if values else None


def enough_runs(point, prev, metric, platform, backend):
    """Whether the counted runs of two points can show the change between their medians."""
    old, new = side(prev, metric), side(point, metric)
    return not (old and new) or changed.tells(old, new) or bool(
        changed.thin(old, new, changed.thin_limit(platform, backend, THIN_METRIC.get(metric))))


def false_stamp(point):
    """Do a point's artifacts name a version that did not run? One pins file stamped the version and the artifact of some Mac
    sittings; bench_common.corrected_engine knows which, and point["engine"] is its answer already."""
    sitting = point.get("sitting") or point.get("campaign") or ""
    named = [re.match(r"CLiteRTLM_mac\S*@(v[\d.]+)", artifact or "") for artifact in point.get("engine_artifact") or ()]
    return any(corrected_engine(sitting, "mac", "litert-lm", found[1])[1] for found in named if found)


def build_changed(point, prev):
    """Compare engine labels and the sets of known artifacts. Beside a false stamp the label, which is corrected, decides alone."""
    if point["engine"] != prev["engine"]:
        return True
    if false_stamp(point) or false_stamp(prev):
        return False
    artifacts = set(filter(None, point.get("engine_artifact") or ()))
    prior = set(filter(None, prev.get("engine_artifact") or ()))
    if bool(artifacts) != bool(prior):
        return None
    return artifacts != prior


def lies_beyond(old, new, limit, higher):
    """1 where every number of `new` is better than every one of `old` by more than `limit` percent, -1 where each is worse, 0 for
    anything else and for fewer than NIGHTS_EACH nights on a side. Both as numbers_by_night gives them; the newest NIGHTS_READ of each count.
    higher: more is better."""
    if min(len(old), len(new)) < NIGHTS_EACH:
        return 0
    moves = [(b / a - 1 if higher else a / b - 1) * 100 for one in old[-NIGHTS_READ:] for a in one for other in new[-NIGHTS_READ:] for b in other]
    return 1 if min(moves) > limit else -1 if max(moves) < -limit else 0


def comparable(point, metric):
    """A session that only built caches confirms no change. A separate memory reading still allows speed comparisons."""
    return not point.get("cache_words") and not (metric.startswith(same_way.MEMORY) and point.get("mem_apart"))


def numbers_by_night(points, like, metric, unlike=None):
    """The numbers of the version of point `like` in its series, [those of one night, ...] in time order: of the same model file, and
    measured in the same way, by the same kind of build. unlike(q, like, metric): the caller's own rule for that. A point that does not say
    when it began is of its day."""
    unlike = unlike or (lambda q, p, m: not same_way.same_file(q, p) or same_way.apart(q, p, m))
    found = [q for q in points if q["engine"] == like["engine"] and q.get("shown", True) and q.get("status", "measured") == "measured" and q.get(metric)
             and comparable(q, metric) and (q is like or not unlike(q, like, metric))]
    of = nights([q["began"] for q in found]) if all(q.get("began") for q in found) else [q.get("captured") or q.get("campaign") for q in found]
    out = defaultdict(list)
    for night, q in zip(of, found):
        out[night].append(q[metric])
    return list(out.values())


def in_turn(old, new, metric):
    """Whether one sitting measured two versions in turn: MIN_RUNS starts or more of each with a number, and neither had all of its starts
    before the other's: old, new, old, new ... Two versions one after the other are not, for a machine drifts, and neither is one start
    of each: those are held against each other from night to night. A point has its launches in "runs", each with its "time"."""
    if not old.get("sitting") or old["sitting"] != new.get("sitting"):
        return False
    starts = sorted((str(r["time"]), side) for side, p in (("o", old), ("n", new)) for r in p.get("runs") or () if r.get(metric))
    order = "".join(side for _, side in starts)
    return min(order.count("o"), order.count("n")) >= MIN_RUNS and len(re.findall("o+|n+", order)) > 3


def uncounted(point, metric):
    """Why a change of this number from one session to another is not called whatever its size, or "": the peak of LiteRT-LM's memory on a phone's GPU holds a short hill
    while the model loads, and how far it moves by itself has not been counted for each phone and model."""
    on = metric.startswith(same_way.MEMORY) and (point.get("way") or {}).get("gpu programs")
    return "how far this number moves by itself on this phone has not been counted yet" if on else ""


def confirmed(points, prev, point, metric, pct, limit, unlike=None):
    """Whether the move of `pct` percent (+ = better) from `prev` to `point` of one series is the versions': seen in one session that
    measured both in turn, every run of the one beyond every run of the other, or on every one of the newest nights of the two versions."""
    if not all(p.get(metric) and comparable(p, metric) for p in (prev, point)):
        return False
    if in_turn(prev, point, metric):
        old, new = ([r[metric] for r in p["runs"] if r.get(metric)] for p in (prev, point))
        return min(new) > max(old) if point[metric] > prev[metric] else max(new) < min(old)
    if uncounted(point, metric):
        return False
    higher = (point[metric] > prev[metric]) == (pct > 0)
    return lies_beyond(*(numbers_by_night(points, side, metric, unlike) for side in (prev, point)), limit, higher) == (1 if pct > 0 else -1)


UNCONFIRMED = "changed between two measurements, not confirmed"
ONCE = "seen once with each version, not confirmed"


def unconfirmed(nights_of=None):
    """The words beside a move that is not confirmed. nights_of: on how many nights each of the two versions was measured."""
    return ONCE if nights_of and max(nights_of) == 1 else UNCONFIRMED


def beyond_spread(pct, spread):
    """A drop strictly past the reporting threshold and any known spread."""
    return pct < -SPREAD_FLAG and (spread is None or -pct > spread)


def change_verdict(vp):
    """For a reader that also shows gains: the drop's test in both directions, on a vs_prev entry apply_verdicts
    annotated. "slower" or "faster" = another version, past 5% and past the usual spread, and confirmed; "small" = within them;
    "same" = the version did not change, also when it was built anew; "open" = past 5%, but too few repeats to know
    the spread, or too few counted runs in a session, or not confirmed, or built in another way too; None = nothing to compare with."""
    pct = vp["pct"]
    if pct is None or not isfinite(pct) or "build_changed" not in vp:
        return None
    if not vp["engine_changed"]:
        return "same"
    if not beyond_spread(-abs(pct), vp["spread"]):
        return "small"
    if vp["spread"] is None or vp.get("note") or not vp.get("confirmed") or not vp.get("enough_runs", True):
        return "open"
    return "slower" if pct < 0 else "faster"


def apply_verdicts(series, metrics):
    """Annotate vs_prev entries with a finite pct and a prev_campaign in their series."""
    cell_samples, device_samples = defaultdict(list), defaultdict(list)
    comparisons = []
    for index, cell in enumerate(series):
        points = {p["campaign"]: p for p in cell["points"]}
        group = (cell["device"], cell["backend"], cell["task"])
        for p in cell["points"]:
            for metric in metrics:
                vp = p["vs_prev"].get(metric)
                if not vp or vp["pct"] is None or not isfinite(vp["pct"]):
                    continue
                prev = points[vp["prev_campaign"]]
                sittings = {p["campaign"], prev["campaign"]}
                new_build = build_changed(p, prev)
                cell_key, device_key = (index, metric), (*group, metric)
                shows = enough_runs(p, prev, metric, cell.get("platform"), cell["backend"])
                comparisons.append((vp, sittings, new_build, shows, cell_key, device_key, (cell["points"], prev, p, metric)))
                if new_build is False and (same_way.step_note(prev, p, metric) or {}).get("kind") not in ("system", "programs"):
                    magnitude = abs(vp["pct"])
                    cell_samples[cell_key].append((sittings, magnitude))
                    device_samples[device_key].append((sittings, magnitude))

    for vp, sittings, new_build, shows, cell_key, device_key, move in comparisons:
        metric = move[3]
        sample = [v for pair, v in cell_samples[cell_key] if sittings.isdisjoint(pair)]
        source = "cell"
        if len(sample) < MIN_SPREAD_SAMPLES:
            sample = [v for pair, v in device_samples[device_key] if sittings.isdisjoint(pair)]
            source = "device"
        n = len(sample)
        rank = n - 1 if n < 10 else ceil(0.9 * n)
        spread = sorted(sample)[rank - 1] if n >= MIN_SPREAD_SAMPLES else None
        verdict, note = None, same_way.step_note(*move[1:])
        sure = bool(new_build) and not note and confirmed(*move, vp["pct"], max(SPREAD_FLAG, spread or 0.0))
        if vp["pct"] < -SPREAD_FLAG:
            if not beyond_spread(vp["pct"], spread):
                verdict = "within-spread"
            elif note:
                verdict = "unconfirmed" if note["kind"] in ("short prompt", "programs", "programs unknown", *same_way.WAITS) else "other-build"
            elif new_build is False:
                verdict = "same-build"
            elif new_build is True and spread is not None and shows:
                verdict = "regression" if sure else "unconfirmed"
            else:
                verdict = "unjudged"
        vp["nights"] = [len(numbers_by_night(move[0], side, metric)) for side in move[1:3]] if new_build else None
        vp.update(build_changed=new_build, spread=spread, spread_from=source if spread is not None else None,
                  spread_n=n, enough_runs=shows, verdict=verdict, regression=verdict == "regression", confirmed=sure, note=note)
