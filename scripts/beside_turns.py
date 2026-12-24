"""Which lists of a phone's week run with the lines of a newer release beside the pinned ones (beside=), and which run their
pinned rows alone this time (docs/dashboard-recurring-job-v1.md §17, "Turns").

Two rules, both about one phone:

  time   With the lines the nights hold the same lists as with none of them and no list brought forward for them: where the
         time is short the lines give way, never a list. The lists that had their lines least often get the time first, and of
         two releases of a runtime that a list had equally often the newer one. Lines that ran before leave more room: the
         nights hold the same lists then also when one of the coming ones is lost.
  turns  No list has its lines of a release once more while another list that had them less often is to have them this week.
         One whose lines the week has no time or the phone no room for keeps nobody waiting.

The caller (scripts/dashboard_job.py beside_rotation) reads the sessions, the lengths and the phone. Nothing is read here.
"""
import collections
import re

TURN, TIME = "turn", "time"

# the nights that count for the lists of a phone. tonight, night: seconds this night and a whole one have after the anchor
# phase; after: how many whole ones follow; reserve: what the evening keeps free for each run, wait: how long a
# later one may have to wait for a capped CPU; here: the lists that can run this night (None: all); ran: a run of it is over;
# apart: which lists the coming nights hold cannot be told now, so each night by itself holds the very lists it holds with no
# lines at all, in the week's usual order: then the week goes on as it does without them. Builds of a release share its
# turn (releases: build -> release), but one can have time where both together have none.
Nights = collections.namedtuple("Nights", "tonight night after reserve wait here ran apart releases", defaults=(0.0, 0.0, None, False, False, None))


def held(order, need, nights, waits, skip=False):
    """Those of the lists `order` that end in their nights, one after the other, one that would end too late in the next night. With skip or apart
    a shorter one behind it takes the time that is left, as the firing does it (dashboard_job.night_plan).
    `need(list)`: seconds. `waits`: the evening counts the reserve of every run and the wait for a cool phone
    before each later one (night_runs). When the runs follow at once the start test still asks for that wait, once."""
    left, out = list(order), []
    for i, room in enumerate([nights.tonight] + [nights.night] * nights.after):
        t, follows = 0.0, nights.ran and i == 0
        for f in [f for f in left if i or nights.here is None or f in nights.here]:
            took = need(f) + (nights.reserve if waits else 0.0)
            wait = nights.wait if follows else 0.0
            if t + took + wait > room:
                if skip or nights.apart:
                    continue
                break
            t += took + (wait if waits else 0.0)
            left.remove(f)
            out.append(f)
            follows = True
    return out


def keep(order, need, nights, allow=None):
    """Seconds to leave tonight after the first run for the same lists as with pinned rows alone. Only an end just
    before a list would no longer fit can matter: try zero, then the lengths of tonight's successive lists.
    Also try the longer estimates for unfamiliar lists. Never let the allowance itself rule out a list that fits."""
    if allow:
        return max(keep(order, allow, nights), _keep(order, need, nights, allow))
    return _keep(order, need, nights, need)


def _keep(order, need, nights, allow):
    first, *behind = order
    spare = 0.0
    for waits, skip in ((False, False), (False, True), (True, False), (True, True)):
        room = nights.tonight - need(first) - (nights.reserve + nights.wait * nights.ran if waits else 0)
        later = nights._replace(tonight=room, ran=True, after=0 if nights.apart else nights.after)
        due = set(held(behind, need, later, waits, skip))
        left = extra = 0.0
        for f in held(behind, need, later._replace(after=0), waits, skip):
            if due.issubset(held(behind, need, later._replace(tonight=left), waits, skip)):
                break
            left += need(f) + (nights.reserve + nights.wait if waits else nights.wait if not left else 0)
            extra += allow(f) - need(f)
        spare = max(spare, left + extra)
    return spare


def newest_first(build, release):
    """The place of a build among those that a list had equally often: the runtimes by name, in each the newest release first, the
    builds of a release by name."""
    return build.rpartition("/")[0], [-int(n) for n in re.findall(r"\d+", release)], build


def week(first, usual, length, nights):
    """(the order the lists run in, {list: {build: TURN or TIME}} that leave out their lines). `first`, `usual`: [(list,
    {build: how often the list had its release})], with the lists brought forward that owe a release numbers, and in the
    week's usual order; `length(list, builds left out)`: seconds. The nights hold the same lists as in the usual order without
    any lines (for lines that ran before: with one of the nights lost too), and this night holds one if it does so then: whether
    the runs wait or not (held). `nights.apart`: this night holds the same lists as without any lines."""
    def holds(order, out, after):
        def lists(waits, after, skip=False):
            return held([f for f, _ in order], lambda f: length(f, out[f]), nights._replace(after=after), waits, skip)
        # Keep the order when the next list has to wait. Also protect the shorter
        # lists the evening can send past it when they fit.
        return ([[lists(waits, n, skip) for waits in (False, True) for skip in (False, True)]
                 for n in (after, max(after - 1, 0))], [bool(lists(waits, 0)) for waits in (False, True)])

    def enough(order, out, lost=False):
        got, tonight = holds(order, out, after)
        return (all(now or not then for now, then in zip(tonight, starts))
                and all(set(n) >= set(least) for i in range(1 + lost) for n, least in zip(got[i], most[i])))
    out = {f: frozenset(had) for f, had in usual}
    after = 0 if nights.apart else nights.after
    most, starts = holds(usual, out, after)
    order = first if not nights.apart and enough(first, out) else usual
    why, served = collections.defaultdict(dict), {}
    release_of = {build: (nights.releases or {}).get(build, build) for _, had in order for build in had}
    for n, build in sorted({(n, build) for _, had in order for build, n in had.items()},
                           key=lambda turn: (turn[0], newest_first(turn[1], release_of[turn[1]]))):
        release = release_of[build]
        for f in [f for f, had in order if had.get(build) == n]:
            more = {**out, f: out[f] - {build}}
            if served.get(release, n) < n:
                why[f][build] = TURN
            elif enough(order, more, lost=n > 0):
                out, served[release] = more, n
            else:
                why[f][build] = TIME
    return [f for f, _ in order], dict(why)
