"""Which lists of a phone's week run with the lines of a newer release beside the pinned ones (beside=), and which run their
pinned rows alone this time (docs/dashboard-recurring-job-v1.md §17, "Turns").

Two rules, both about one phone:

  time   With the lines the nights hold as many lists as with none of them and no list brought forward for them: where the
         time is short the lines give way, never a list. The lists that had their lines least often get the time first. Lines
         that ran before leave more room: the nights hold as many lists then also when one of the coming ones is lost.
  turns  No list has its lines of a release once more while another list that had them less often is to have them this week.
         One whose lines the week has no time or the phone no room for keeps nobody waiting.

The caller (scripts/dashboard_job.py beside_rotation) reads the sessions, the lengths and the phone. Nothing is read here.
"""
import collections

TURN, TIME = "turn", "time"

# the nights that count for the lists of a phone. tonight, night: seconds this night and a whole one have after the anchor
# phase; after: how many whole ones follow; reserve: what the evening keeps free for each run, wait: how long a
# later one may have to wait for a capped CPU; here: the lists that can run this night (None: all); ran: a run of it is over;
# apart: which lists the coming nights hold cannot be told now, so each night by itself holds the very lists it holds with no
# lines at all, in the week's usual order: then the week goes on as it does without them. Builds of a release share its
# turn (releases: build -> release), but one can have time where both together have none.
Nights = collections.namedtuple("Nights", "tonight night after reserve wait here ran apart releases", defaults=(0.0, 0.0, None, False, False, None))


def held(order, need, nights, waits):
    """Those of the lists `order` that end in their nights, one after the other, one that would end too late in the next night; with
    `apart` a shorter one behind it takes the time that is left, as the firing does it (dashboard_job.night_plan).
    `need(list)`: seconds. `waits`: the evening counts the reserve of every run and the wait for a cool phone
    before each later one (night_runs). When the runs follow at once the start test still asks for that wait, once."""
    left, out = list(order), []
    for i, room in enumerate([nights.tonight] + [nights.night] * nights.after):
        t, follows = 0.0, nights.ran and i == 0
        for f in [f for f in left if i or nights.here is None or f in nights.here]:
            took = need(f) + (nights.reserve if waits else 0.0)
            wait = nights.wait if follows else 0.0
            if t + took + wait > room:
                if nights.apart:
                    continue
                break
            t += took + (wait if waits else 0.0)
            left.remove(f)
            out.append(f)
            follows = True
    return out


def week(first, usual, length, nights):
    """(the order the lists run in, {list: {build: TURN or TIME}} that leave out their lines). `first`, `usual`: [(list,
    {build: how often the list had its release})], with the lists brought forward that owe a release numbers, and in the
    week's usual order; `length(list, builds left out)`: seconds. The nights hold as many lists as in the usual order without
    any lines (for lines that ran before: with one of the nights lost too), and this night holds one if it does so then: whether
    the runs wait or not (held). `nights.apart`: this night holds the same lists as without any lines."""
    def holds(order, out, after):
        def lists(waits, after):
            return held([f for f, _ in order], lambda f: length(f, out[f]), nights._replace(after=after), waits)
        return ([n for waits in (False, True) for n in (lists(waits, after), lists(waits, 0)[:1])],
                [lists(waits, max(after - 1, 0)) for waits in (False, True)])

    def enough(order, out, lost=False):
        got = holds(order, out, after)
        return all(set(n) >= set(least) if nights.apart else len(n) >= len(least)
                   for i in range(1 + lost) for n, least in zip(got[i], most[i]))
    out = {f: frozenset(had) for f, had in usual}
    after = 0 if nights.apart else nights.after
    most = holds(usual, out, after)
    order = first if not nights.apart and enough(first, out) else usual
    why, served = collections.defaultdict(dict), {}
    for n, build in sorted({(n, build) for _, had in order for build, n in had.items()}):
        release = (nights.releases or {}).get(build, build)
        for f in [f for f, had in order if had.get(build) == n]:
            more = {**out, f: out[f] - {build}}
            if served.get(release, n) < n:
                why[f][build] = TURN
            elif enough(order, more, lost=n > 0):
                out, served[release] = more, n
            else:
                why[f][build] = TIME
    return [f for f, _ in order], dict(why)
