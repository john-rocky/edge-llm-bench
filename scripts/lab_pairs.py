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
time the middle one of the differences also has to be above LEAST_MS. Two versions in turns on a phone of the bench itself are read
the same way; there the middle one has to pass that phone's own limit instead of APART, and both launches of a pair have to begin at
FREE percent of the clock or more, which a lab phone never allows, and each version has to run first in one of them (changed.own_turns).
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
  v.across      the rounds of counted pairs with a launch between the two that built a cache and was started again (one_a_round)
"""
import re
import statistics
from typing import NamedTuple, Optional

MIN_PAIRS = 3
START_WITHIN = 2.0   # points: percent of a group's own maximum clock
FREE = 95.0          # percent of its maximum: a group's clock ceiling from here on is a free one (methodology/fairness-rules.md)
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
    across: tuple = ()


def starts(record):
    """{group of cores: its clock ceiling when the launch began, in percent of its maximum}, {} when the record holds none."""
    groups = (record.get("conditions") or {}).get("cpuMaxFreqMHz") or {}
    return {name: 100 * g["start"] / g["hw"] for name, g in groups.items() if g.get("start") and g.get("hw")}


def command_of(conditions):
    """The command that started the engine, "" where nobody wrote it down. A run of several launches keeps one with each of them."""
    launches = conditions.get("launches") if isinstance(conditions.get("launches"), list) else []
    return str(next(filter(None, (x.get("engineCommand") for x in (conditions, *launches) if isinstance(x, dict))), ""))


def reply(record):
    """Which reply of a launch counts, and after how long a rest: "reply 2, 120 s before it"."""
    c = record.get("conditions") or {}
    rest = c.get("restBeforeSecondPassSeconds")
    return f"reply {c.get('countedPass') or 1}" + (f", {rest:g} s before it" if rest else "")


def own_folder(record):
    """Did the launch start a build from a folder of its own on the phone (engines/<build>), and not the one beside the tools? None: the
    record does not hold the command."""
    command = command_of(record.get("conditions") or {})
    return "/engines/" in command if command else None


def way(record):
    """How a launch was measured: which of its replies counts and after how long a rest, the build of the engine, its options and its cores.
    What launches of one way do by themselves says nothing of another one."""
    c = record.get("conditions") or {}
    # a release that runs beside the pinned one is stamped b13642, and which of its files ran stands in engineBuild
    version = re.match(r"b\d+-(.+)", str(c.get("engineBuild") or record.get("engineVersion") or ""))
    options = sorted(re.findall(r"(?<!\S)-(?:ub|t|fa) \S+", command_of(c)))
    stamp = re.search(r"\+(threads-\d+)", str((record.get("metrics") or {}).get("harnessStamp") or ""))
    mask = c.get("cpuAffinity")
    return ", ".join(filter(None, (reply(record), version and version[1],
                                   " ".join(options) or (stamp and stamp[1]), "" if mask in (None, "none") else mask)))


def built_cache(record):
    """Did this launch build a file cache of the engine, by the record's own words?"""
    made = (record.get("conditions") or {}).get("engineCache")      # a text in the Mac's records
    return (record.get("metrics") or {}).get("firstEver") is True or isinstance(made, dict) and "built" in made.values()


def launch(record, side, value, job=None):
    """One launch for verdict(), from a raw record of a lab phone, or of a phone of the bench, whose driver writes the round into it
    (conditions.roundPlace); job: the session, for the second. value: its speed or time, None when it gave none."""
    c = record["conditions"]
    n, job = (c["ddp"]["runIndex"], (c["ddp"]["sessionId"], c["ddp"]["jobId"])) if c.get("ddp") else (c["roundPlace"]["round"], job)
    return {"side": side, "round": n, "at": record["timestamp"], "job": job, "way": way(record), "command": bool(command_of(c)),
            "reply": reply(record), "own_folder": own_folder(record),
            "id": None if c.get("ddp") else c.get("launchID"), "starts": starts(record), "built": built_cache(record), "value": value}


def one_a_round(launches):
    """The phones' driver starts a row once more, in the same round, when its launch built a cache of the engine: the new launch stands in
    for that one. Of the launches of one side in one round the first that built none is kept, with the times of those it `replaced`; where
    each built one, the first. The pair counts although the phone ran one launch more before it: each has its own rest and begins at the
    same clock. Verdict.across names such pairs, so that they can be counted apart."""
    rounds = {}
    for x in sorted(launches, key=lambda x: x["at"]):
        rounds.setdefault((x["job"], x["round"], x["side"]), []).append(x)
    kept = [(next((x for x in some if not x["built"]), some[0]), some) for some in rounds.values()]
    return [dict(one, replaced=[x["at"] for x in some if x["built"] and x is not one]) for one, some in kept]


def free(starts):
    """Did a launch begin with every group of cores at FREE percent of its maximum or more? None: that was not recorded."""
    return min(starts.values()) >= FREE - 1e-9 if starts else None


def _why_out(pair, place, own):
    """Why a pair does not count, "" when it does. place: {id of a launch: its place among all launches}; own: a phone of the bench."""
    if len(pair) != 2:
        return "one of its launches is missing"
    a, b = pair
    if not a["value"] or not b["value"]:
        return "a launch gave no number"
    if a["built"] or b["built"]:
        return "a launch built the file cache"
    if abs(place[id(a)] - place[id(b)]) != 1:
        return "its launches did not follow each other"
    same = alike(a["starts"], b["starts"])
    if same is None:
        return "the clocks at the start were not recorded"
    if own and not (free(a["starts"]) and free(b["starts"])):
        return f"a launch began below {FREE:g} % of the clock"
    return "" if same else f"the clocks at the start were {max(abs(a['starts'][k] - b['starts'][k]) for k in a['starts']):.1f} points apart"


def alike(a, b):
    """Did two launches start at the same clock ceilings? None: that was not recorded."""
    return max(abs(a[k] - b[k]) for k in a) <= START_WITHIN + 1e-9 if a and set(a) == set(b) else None


def verdict(launches, time=False, apart=APART, own=False):
    """The Verdict on the launches of side 0 and side 1 of one job (launch()). time=True: values are times, the smaller is better.
    apart: how many percent the middle pair has to pass; own: a phone of the bench, whose launches begin at a free clock."""
    if len({x["job"] for x in launches}) > 1:
        return Verdict(None, False, None, 0, 0, {}, "the two sides did not run in one job on one phone")
    ran = sorted(launches, key=lambda x: x["at"])
    place, rounds = {id(x): n for n, x in enumerate(ran)}, {}
    for x in ran:
        rounds.setdefault(x["round"], {})
        if x["side"] in rounds[x["round"]]:
            raise ValueError(f"two launches of side {x['side']} in round {x['round']}")
        rounds[x["round"]][x["side"]] = x
    left_out = {n: why for n, pair in rounds.items() if (why := _why_out(list(pair.values()), place, own))}
    pairs = [pair for n, pair in rounds.items() if n not in left_out]
    across = tuple(n for n, pair in rounds.items() if n not in left_out
                   and any(min(x["at"] for x in pair.values()) < at < max(x["at"] for x in pair.values()) for x in pair.values() for at in x.get("replaced", ())))
    # how many times as fast side 1 is as side 0
    ratios = [p[0]["value"] / p[1]["value"] if time else p[1]["value"] / p[0]["value"] for p in pairs]
    ahead = 1 if ratios and min(ratios) > 1 else 0 if ratios and max(ratios) < 1 else None
    # read from the side that is ahead, so that an even number of pairs has the same middle whichever side comes first
    middle = 1 / statistics.median(1 / r for r in ratios) if ahead == 0 else statistics.median(ratios) if ratios else None

    def says(why, decided=True, faster=None):
        return Verdict(faster, decided, middle, len(pairs), len(rounds), left_out, why, across)

    if len(pairs) < MIN_PAIRS:      # no word on how the pairs lie: that takes enough of them
        out = f"{len(left_out)} {'was' if len(left_out) == 1 else 'were'} taken out, " if left_out else ""
        return says(f"not decided yet ({TOO_FEW}): {len(pairs)} of {len(rounds)} pairs of launches count, {out}and it takes {MIN_PAIRS}", decided=False)
    if ahead is None:
        return says("the pairs of launches do not all point the same way")
    if max(middle, 1 / middle) <= 1 + apart / 100:
        return says(f"the middle pair of launches is not more than {apart:g} % apart")
    if time and statistics.median(abs(p[0]["value"] - p[1]["value"]) for p in pairs) <= LEAST_MS:
        return says(f"the middle pair of launches is not more than {LEAST_MS:g} ms apart")
    first = {min(p, key=lambda side: place[id(p[side])]) for p in pairs}
    if own and len(first) == 1:
        return says("the same version ran first in every pair of launches")
    if first == {ahead}:
        return says("the side that is ahead ran first in every pair, on the cooler phone")
    return says("", faster=ahead)
