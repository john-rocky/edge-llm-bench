"""Classify benchmark comparisons in place for the watch and the page.

A drop past 5% is red when the engine build changed and the drop exceeds
ordinary spread. Same-build comparisons provide the spread, leaving out
comparisons that share either sitting with the one being judged, including
in peer cells. Use at least four finite comparisons, from the cell first
and then from its device, backend and task. Use the second largest of four
to nine samples because nearest-rank P90 would let a single outlier set
the spread. From ten samples on, use nearest-rank P90. The other drops
are within spread, same build, or unjudged.

diff_pct is asymmetric for rates and lower-is-better metrics. Compare
absolute percentages as computed, without reversing the comparison or
converting it to a symmetric percentage.

On the December 2026 checkout, 100 drops were red under the 5% rule.
With spread and build checks, 26 are regressions, 36 are within spread,
35 are same build, and 3 are unjudged.
"""
import re
from collections import defaultdict
from math import ceil, isfinite

from bench_common import corrected_engine

SPREAD_FLAG = 5.0  # percent
VERDICTS = ("regression", "within-spread", "same-build", "unjudged")
RULE_VERSION = "build-and-spread-v2"
MIN_SPREAD_SAMPLES = 4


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


def beyond_spread(pct, spread):
    """A drop strictly past the reporting threshold and any known spread."""
    return pct < -SPREAD_FLAG and (spread is None or -pct > spread)


def change_verdict(vp):
    """For a reader that also shows gains: the drop's test in both directions, on a vs_prev entry apply_verdicts
    annotated. "slower" or "faster" = another version, past 5% and past the usual spread; "small" = within them;
    "same" = the version did not change, also when it was built anew; "open" = past 5%, but too few repeats to know
    the spread; None = nothing to compare with."""
    pct = vp["pct"]
    if pct is None or not isfinite(pct) or "build_changed" not in vp:
        return None
    if not vp["engine_changed"]:
        return "same"
    if not beyond_spread(-abs(pct), vp["spread"]):
        return "small"
    if vp["spread"] is None:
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
                changed = build_changed(p, prev)
                cell_key, device_key = (index, metric), (*group, metric)
                comparisons.append((vp, sittings, changed, cell_key, device_key))
                if changed is False:
                    magnitude = abs(vp["pct"])
                    cell_samples[cell_key].append((sittings, magnitude))
                    device_samples[device_key].append((sittings, magnitude))

    for vp, sittings, changed, cell_key, device_key in comparisons:
        sample = [v for pair, v in cell_samples[cell_key] if sittings.isdisjoint(pair)]
        source = "cell"
        if len(sample) < MIN_SPREAD_SAMPLES:
            sample = [v for pair, v in device_samples[device_key] if sittings.isdisjoint(pair)]
            source = "device"
        n = len(sample)
        rank = n - 1 if n < 10 else ceil(0.9 * n)
        spread = sorted(sample)[rank - 1] if n >= MIN_SPREAD_SAMPLES else None
        verdict = None
        if vp["pct"] < -SPREAD_FLAG:
            if not beyond_spread(vp["pct"], spread):
                verdict = "within-spread"
            elif changed is False:
                verdict = "same-build"
            elif changed is True and spread is not None:
                verdict = "regression"
            else:
                verdict = "unjudged"
        vp.update(build_changed=changed, spread=spread, spread_from=source if spread is not None else None,
                  spread_n=n, verdict=verdict, regression=verdict == "regression")
