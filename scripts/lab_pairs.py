"""Which of two sides is faster on the CPU of a lab phone, read pair by pair (methodology/fairness-rules.md, "When one runtime is
called faster", no. 2). One rule for every program that needs it: for two runtimes (render_leaderboard.order) and for two
versions of one runtime (changed.py).

A phone of a device lab slows its processor down while it runs, not by the same amount every time, and two such phones have differed by up to
1.6 times. So the two sides run in turn inside one job on one phone, one launch of each side in a round. The two launches of a
round are a pair, and a launch is held against the other one of its pair and nothing else.

A pair counts when both launches gave a number, neither built the engine's file cache, they ran one right after the other, and
both started at the same clock ceilings: no group of cores more than START_WITHIN points apart, in percent of its own maximum. A
pair that does not count is left out whole; its launches get no new partner.

One side is faster when at least MIN_PAIRS pairs count, all of them point the same way, and the middle one of their ratios (the
faster side over the slower one; of an even number of pairs the mean of the two in the middle) is above 1 + APART / 100. For a
time the middle one of the differences also has to be above LEAST_MS.
The side that runs first in its pair has the cooler phone, so the order inside a pair has to change from pair to pair. Where one
side ran first in every pair that counts, it can come out slower, and never faster.

One call is one job on one phone: pairs of two sittings are never added up. What two sittings say together is changed.py's rule.

  sides = [lab_pairs.launch(record, side, value) for ...]     # side 0 or 1 (old, new), value: a speed, or a time with time=True
  v = lab_pairs.verdict(sides)
  v.faster      0 or 1, None = nothing to say
  v.decided     False = too few pairs count, one more run can tell; True with faster None = no order
  v.ratio       how many times as fast side 1 is as side 0, the middle pair (None: no pair counts)
  v.counted, v.formed, v.left_out      pairs that count, rounds that ran, {round: why its pair does not count}
  v.why         the reason of a None, in words for a reader
"""
import statistics
from typing import NamedTuple, Optional

MIN_PAIRS = 3
START_WITHIN = 2.0   # points: percent of a group's own maximum clock
APART = 5.0          # percent
TOO_FEW = "too few pairs"
LEAST_MS = 10.0      # a time to the first token


class Verdict(NamedTuple):
    faster: Optional[int]
    decided: bool
    ratio: Optional[float]
    counted: int
    formed: int
    left_out: dict
    why: str


def starts(record):
    """{group of cores: its clock ceiling when the launch began, in percent of its maximum}, {} when the record holds none."""
    groups = (record.get("conditions") or {}).get("cpuMaxFreqMHz") or {}
    return {name: 100 * g["start"] / g["hw"] for name, g in groups.items() if g.get("start") and g.get("hw")}


def built_cache(record):
    """Did this launch build a file cache of the engine, by the record's own words?"""
    made = (record.get("conditions") or {}).get("engineCache")      # a text in the Mac's records
    return (record.get("metrics") or {}).get("firstEver") is True or isinstance(made, dict) and "built" in made.values()


def launch(record, side, value):
    """One launch for verdict(), from a raw record of a lab phone. value: its speed or time, None when it gave none."""
    ddp = record["conditions"]["ddp"]
    return {"side": side, "round": ddp["runIndex"], "at": record["timestamp"], "job": (ddp["sessionId"], ddp["jobId"]),
            "starts": starts(record), "built": built_cache(record), "value": value}


def _why_out(pair, place):
    """Why a pair does not count, "" when it does. place: {id of a launch: its place among all launches}."""
    if len(pair) != 2:
        return "one of its launches is missing"
    a, b = pair
    if not a["value"] or not b["value"]:
        return "a launch gave no number"
    if a["built"] or b["built"]:
        return "a launch built the file cache"
    if abs(place[id(a)] - place[id(b)]) != 1:
        return "its launches did not follow each other"
    if not a["starts"] or set(a["starts"]) != set(b["starts"]):
        return "the clocks at the start were not recorded"
    apart = max(abs(a["starts"][k] - b["starts"][k]) for k in a["starts"])
    return f"the clocks at the start were {apart:.1f} points apart" if apart > START_WITHIN + 1e-9 else ""


def verdict(launches, time=False):
    """The Verdict on the launches of side 0 and side 1 of one job (launch()). time=True: values are times, the smaller is better."""
    if len({x["job"] for x in launches}) > 1:
        return Verdict(None, False, None, 0, 0, {}, "the two sides did not run in one job on one phone")
    ran = sorted(launches, key=lambda x: x["at"])
    place, rounds = {id(x): n for n, x in enumerate(ran)}, {}
    for x in ran:
        rounds.setdefault(x["round"], {})
        if x["side"] in rounds[x["round"]]:
            raise ValueError(f"two launches of side {x['side']} in round {x['round']}")
        rounds[x["round"]][x["side"]] = x
    left_out = {n: why for n, pair in rounds.items() if (why := _why_out(list(pair.values()), place))}
    pairs = [pair for n, pair in rounds.items() if n not in left_out]
    # how many times as fast side 1 is as side 0
    ratios = [p[0]["value"] / p[1]["value"] if time else p[1]["value"] / p[0]["value"] for p in pairs]
    ahead = 1 if ratios and min(ratios) > 1 else 0 if ratios and max(ratios) < 1 else None
    # read from the side that is ahead, so that an even number of pairs has the same middle whichever side comes first
    middle = 1 / statistics.median(1 / r for r in ratios) if ahead == 0 else statistics.median(ratios) if ratios else None

    def says(why, decided=True, faster=None):
        return Verdict(faster, decided, middle, len(pairs), len(rounds), left_out, why)

    if len(pairs) < MIN_PAIRS:      # no word on how the pairs lie: that takes enough of them
        out = f"{len(left_out)} {'was' if len(left_out) == 1 else 'were'} taken out, " if left_out else ""
        return says(f"not decided yet ({TOO_FEW}): {len(pairs)} of {len(rounds)} pairs of launches count, {out}and it takes {MIN_PAIRS}", decided=False)
    if ahead is None:
        return says("the pairs of launches do not all point the same way")
    if max(middle, 1 / middle) <= 1 + APART / 100:
        return says(f"the middle pair of launches is not more than {APART:g} % apart")
    if time and statistics.median(abs(p[0]["value"] - p[1]["value"]) for p in pairs) <= LEAST_MS:
        return says(f"the middle pair of launches is not more than {LEAST_MS:g} ms apart")
    first = {min(p, key=lambda side: place[id(p[side])]) for p in pairs}
    if first == {ahead}:
        return says("the side that is ahead ran first in every pair, on the cooler phone")
    return says("", faster=ahead)
