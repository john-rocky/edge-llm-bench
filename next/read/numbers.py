"""Summarize warnings and comparison facts from legacy launches grouped into one result."""
import copy
import re
import statistics
from contextlib import closing
from collections import defaultdict
from functools import partial
from ..fields import driver
from .fields import *
from .identity import mapping
from .records import HELPED, HELPER, compact, put_away
from .shares import parts, together

KEY = (MACHINE, UNIT, SYSTEM, PROCESSOR, MODEL, TASK, CONDITIONS, CONTEXT, RUNTIME, PROGRAM, RELEASE, DRAFT, SETTINGS, SET, 'apart', 'paused')
OTHER_PROGRAMS = 'other programs ran beside it'
SHARED_GPU = 'another program used the GPU'
LOW_BATTERY = 'a run started with less than 20 % of the battery'
CACHED, UNCHECKED = "each of these launches also built the engine's file cache", 'answer at this length not checked'
SPEEDS = ('reply', DECODE), ('prompt', PREFILL), ('first token', TTFT)


ONE_CLOCK = '_one_clock'         # a prompt speed that ends at a first text that was timed; it leaves the launch before anybody reads it


OLDER_WAY = 'older way of measuring'
OF_THE_PAIR = 'not measured in turns', 'one side has a single launch', 'one side has fewer than 3 launches', 'not known to be measured inside one job'       # asked of two numbers alone
# Map the beginning of a legacy pair warning to the note for the affected result.
HELD_CORES = 'the cores were limited from outside'
HELPER_TABLE = 'these runs belong to the table with and without a helper model'
ONE_TOKEN = 'read one repeated token, and with a text its place could be another one'
WARMER = 'its launches started warmer'
OUT_OF_REACH = 'the model file of one side is not published', 'whether anybody can download the model file of one side'        # not said of a file that the lists call public
WORDS = {HELPER_TABLE: HELPER, SHARED_GPU: SHARED_GPU, 'other programs ran beside': OTHER_PROGRAMS, 'a reply repeats itself': 'the reply repeats itself',
         'one side read the prompt in a step that our program set': "read the prompt in steps that this benchmark set, not in MLX's own steps",
         'a build that is in no numbered release': 'not a release', 'the model file of one side is': 'file not public', 'the reply fell in': 'reply speed fell',
         "the two clocks of one side's reply": 'two clocks disagree', 'our own build': 'not the published package', 'not timed in the same state': 'state not recorded'}


def key(x, reply=True, way=True):
    facts = x.get(CONDITIONS) or {}
    if not reply: facts = {k: v for k, v in facts.items() if k != 'reply'}
    return compact([facts if k == CONDITIONS else x.get(k) for k in KEY] + [mapping(x.get(FILE)).get(MARK)] + [driver(x)] * way)


def numbers(launches):
    """The launches of each number. Two known marks of the program part a number, a launch without one joins neither of them."""
    groups = defaultdict(list)
    for x in launches:
        groups[key(x)].append(x)
    for group in groups.values():
        marks = {x['program_mark'] for x in group if x.get('program_mark')}
        parts = defaultdict(list)
        for x in group:
            parts[x.get('program_mark') if len(marks) > 1 else None].append(x)
        yield from parts.values()


def lost(page, a, plat):
    """(a speed of a number that a pass of its launches lost, the words for it)"""
    for name, m in SPEEDS:
        what, _, amount = page.slowed_words(a, m, plat).partition(': ')
        if amount: yield m, f"{what.removeprefix('one side ')}, {name}: {amount}"


def fallen(page, a, plat):
    return [words for _, words in lost(page, a, plat)]


def best_and_last(page, a, plat):
    """What an order asks of a number whose device slowed down within its launches: behind another one, that it stays behind with the best pass of each launch,
    and ahead, that it stays ahead with the last one. -> (the speed, the words, the side, how many times its speed)"""
    for m, words in lost(page, a, plat):
        _, best, last = a['slowed'][m]
        if best[0] > 1: yield m, words, 'behind', best[0]
        if last[0] < 1: yield m, words, 'ahead', last[0]


def cores_of_others(page, plat, arm, a):
    """The word for the processor cores that other programs used. On the GPU of a Mac one to two cores cost a reply 4.1 % at the most, and two or more once
    10.6 % (methodology/fairness-rules.md, 16.7, no. 5). So below two cores the word is a detail with its number there."""
    cores, where = a['beside_cores'], page.place(plat, arm)
    if cores is None or cores < page.cores_beside(plat, where, a.get('beside_read')): return []
    few = (plat, where) == ('mac', 'GPU') and cores < page.BESIDE_MANY
    many = f'{cores:.1f}' if cores < page.BESIDE_MANY - .05 else f'{min(cores, page.BESIDE_MANY - .01):.2f}'      # never the 2.0 from which the other word stands
    return [f'other programs used up to {many} processor cores beside it' if few else OTHER_PROGRAMS]


def words(page, clock, rows, public, first=False):
    """Return the warnings and comparison facts for a result from its legacy summary rows."""
    a = page.arm_row(rows, include_cpu_capped=True, **({'first': True} if first else {}))        # Include first replies and replies after warmup even where the legacy tables show later replies.
    plat, arm, task = (rows[0][k] for k in ('platform', 'runtime', 'task'))
    said = [page.rising_reason(a, PREFILL), page.rising_reason(a, DECODE), page.known_low(plat, arm, a)]
    said += fallen(page, a, plat)
    if plat in page.COOL: said += [why for why, *_ in page._phone_heat(a, a)]
    if page._ceiling_fell(rows, True): said.append('clock ceiling fell')        # in any pass of a launch that counts, its first one too
    said += cores_of_others(page, plat, arm, a)
    if any(', ran on ' in mask for mask in a['cpu_masks']): said.append(HELD_CORES)
    if plat == 'ios' and a['start_battery'] is not None: said.append(LOW_BATTERY)
    if a['prompt_clock_early_n']: said.append(page.WRONG_CLOCK)
    if page._not_public(a) == page.public_files.TEST_FILE: said.append(page.public_files.TEST_FILE)
    if any((s := page.prompt_speed(r)) and s.why == clock.TOO_FEW for r in rows): said.append(clock.TOO_FEW)
    facts, told = {}, {'clock': a['first_token_clock'], 'window': a['ttft_clock'] if plat in ('mac', 'ios') else ''}
    if any(told.values()): facts['first_token'] = {k: v for k, v in told.items() if v}
    if a['empty_context']: facts['empty_context'] = True
    warm = page._reads_warm
    if first: page._reads_warm = lambda *_: False
    try:
        facts.update(for_order(page, plat, task, arm, a, public))
        if left := clocks(page, task, a): facts['order_facts']['clocks'] = left
        if not first and (rest := rested(page, a)) is not None: facts['order_facts']['rest'] = rest
    finally: page._reads_warm = warm
    if any(e['says'] == OTHER_PROGRAMS and not {'as', 'percent'} & e.keys() for e in facts.get('for_order', ())): said.append(OTHER_PROGRAMS)
    return [w for w in said if w], facts


def spoken(text):
    """Convert a legacy comparison warning to a note on one result. Fall back to the full warning."""
    for start, word in WORDS.items():
        if text.startswith(start): return word
    text = re.sub(r'^another public form of .+? (?=was |may )', 'another public form ', text)
    return text.replace("one side's ", 'its ').replace('the launches of one side', 'its launches').replace(' of one side', '')


def of_a_set(page, plat, arm):
    """Compare background load across a set only for non-CPU measurements on a Mac."""
    return plat == 'mac' and page.place(plat, arm) != 'CPU'


def load(page, plat, x):
    """Record how background load was measured. Include core usage when comparing load across the set."""
    arm, a = x
    return dict(load_read=str(page.load_read(a.get('beside_read'))), **(dict(load=a['beside_cores'], steady_load=a['beside_mean']) if of_a_set(page, plat, arm) else {}))


def read_otherwise(page, plat, arm, a):
    """On a Mac CPU, whole-machine readings and process lists cannot establish which run had more background activity.
    Yield a warning paired with the incompatible measurement method."""
    if plat == 'mac' and page.place(plat, arm) == 'CPU' and not a['load_unread']:
        yield page.LOAD_UNKNOWN, {'load_read': 'programs' if page.load_read(a.get('beside_read')) == page.LOAD_READ else page.LOAD_READ}


def alone(page, plat, x, m, v):
    """Estimate how much the best run could improve without background activity, relative to the favorable endpoint.
    Use per-run limits when available, else the overall cost. An estimate can already exceed the adjusted best run."""
    a, span = x[1], x[1]['ranges'][m]
    if not span or not v: return 1
    if m not in a.get('pass_limits', {}): return 1 + (page.beside_cost(plat, x, m) or 0) / 100
    _, best = a['pass_limits'][m]
    end = page.clock_ends(a, m, (v, span))[1][1][0 if m == TTFT else 1]
    return (end / best if m == TTFT else best / end) if best else 1


def beside_it(page, plat, task, x, m, ahead, behind):
    """Yield ranking adjustments for background activity using the legacy leaderboard's required leads for either side."""
    arm, a = x
    beside, few, v = dict(against={'load_read': load(page, plat, x)['load_read']}), a['few_beside'].get(m), page.ordered_number(plat, task, x, m)
    # Where fewer than half of the launches had them: how many times as good the number is with these at the worst and at the best that a launch can be.
    worst, best = ({'unless': end / v if m != TTFT else v / end} for end in few['ends'][:2]) if few and v else ({}, {})
    if of_a_set(page, plat, arm):
        least, short = page.cores_beside(plat, page.place(plat, arm), a.get('beside_read')), task == page.HEADLINE_TASK and m != DECODE
        yield dict(as_='ahead', percent=[[least, page.BESIDE_APART]], **worst, **beside)
        yield dict(as_='behind', percent=[[least, page.BESIDE_FIRST_APART]] if short else [[least, page.BESIDE_APART], [page.BESIDE_MANY, page.BESIDE_MANY_APART]], **best, **beside)
        if a['beside_cores'] > page.BESIDE_MOST: yield dict(as_='behind', **best, **beside)
        return
    if behind and (more := alone(page, plat, x, m, v)) > 1: yield dict(as_='behind', fastest=more, **best, **beside)
    if ahead: yield dict(as_='ahead', percent=ahead, **worst, **beside)
    if behind != 0: yield dict(as_='behind', **({'percent': behind} if behind else {}), **best, **beside)


def uncounted(page, plat, task, arm, a):
    """The speeds of a phone's processor for which the set of a number was left out when the changes between two sets were counted there. No other place has its percents from that count."""
    return [m for _, m in SPEEDS if page._on_phone_cpu(plat, arm) and page._out_of_the_count(task, arm, a, m)]


def beside_another_set(page, plat, task, arm, a):
    """The facts of a number that today's program compares with those of another one: on the processor of an Android phone how warm the battery was at the start of each
    launch, and the cores that the bench gave the program (where the program picks its cores by itself, the bench's did not count), and the speeds for which its set was left out when the changes between two sets were counted."""
    masks = {m.split(', ran on ')[0] for m in a['cpu_masks'] if ', picked ' not in m} - {'', page.UNSAID} if plat == 'android' and page._on_phone_cpu(plat, arm) else ()
    start = page._start_temperatures(tuple(a['records'])) if plat == 'android' and page._on_phone_cpu(plat, arm) else None
    return dict(start_c=start, cores=sorted(masks), uncounted=uncounted(page, plat, task, arm, a))


def battery_note(start):
    """What Details says of a number on the processor of an Android phone: how warm the battery was when its launches began. No comparison reads it."""
    low, high = (f'{c:.1f}' for c in (min(start), max(start)))
    return f"Battery at the start: {low}{'' if low == high else ' to ' + high} °C"


def warmer(page, device, m):
    """What a warmer start may have cost a number on the processor of this phone, which an order asks beside a number that started cooler:
    [[from so many degrees on, how many times as good]]; None for the times = nobody has measured so few on this phone."""
    steps = [[c, 1 + loss / 100 if m == TTFT else 1 / (1 - loss / 100)] for c, loss in page._warm_start_lines(page.WARM_START_TSV).get((page.shown_device(device), m), ())]
    return steps if steps and steps[0][0] <= page.WARM_START_C else [[page.WARM_START_C, None], *steps]


def for_order(page, plat, task, arm, a, public):
    """Find warnings that affect ranking (for_order) and the facts required of the other result (order_facts)."""
    x, found = (arm, a), {}

    def add(m, says, **more):
        entry = dict(says=says, **{k.strip('_'): v for k, v in more.items()})
        found.setdefault(compact(entry), (entry, []))[1].append(m)

    state, states, asks = page.headline_state(plat, task, a), page.widths.STATES, not task.startswith(page.PROTOCOL_TASK_PREFIX)      # does the task ask something?
    starts = page._reply_starts(tuple(a['records'])) if asks else ()
    begins = 'answer' if starts == {'answer'} else 'thought' if starts and 'answer' not in starts else None
    facts = dict(state=state, named=a['names_its_state'], hidden_tag='thought' in starts, begins=begins, **load(page, plat, x), circles=asks and page._loops(tuple(a['records'])) is True, **beside_another_set(page, plat, task, arm, a))
    # What the text of the replies says against the number. Where every number of a row says the same it is the model that does it, and no order goes by it (page.settled).
    flaw = page.run_flags.reason_words(page.headline_reply(plat, task, a, 'told')) in page.run_flags.SAID.values()
    for _, m in SPEEDS:
        asked = page._asked(plat, task, arm, a, m)
        times, said = asked.get('times', 1), page._blocked(plat, task, x, x, m)
        rest = page._blocked(plat, task, *[(arm, dict(a, every_reply=True))] * 2, m) if flaw else said
        for text in dict.fromkeys(said + list(asked.get('words', ()) if times is None else ())):
            if text.startswith(OF_THE_PAIR + (HELPER_TABLE,) * (task in HELPED) + (OUT_OF_REACH if public else ())): continue
            add(m, spoken(text), **({'shared': True} if text in said and text not in rest else {}))
        if times and times > 1:
            add(m, ', '.join(spoken(w) for w in asked['words'] if w not in (*a['prompt_words'], *a['ttft_words'])), as_='behind', times=times)
        for why, _, ahead, behind in page.held_back(plat, task, x, m):
            if not why.startswith('other programs'): add(m, why, as_='behind'); continue
            for more in beside_it(page, plat, task, x, m, ahead, behind): add(m, OTHER_PROGRAMS, **more)
        for other in states[states.index(state) + 1:] if state in states else ():
            line, words = page.widths.state_line(plat, a['device'], arm, m, task, state, other, a.get('package', False)), OLDER_WAY if a['older_way'] else f'not timed in the same state ({state} / {other})'
            if not line: add(m, words, against={'state': other})
            elif more := float(line['width_percent']) / 100:
                add(m, words, as_='behind', times=1 + more, against={'state': other})
                add(m, words, as_='ahead', times=1 / (1 + more), against={'state': other})
        if gain := page.repeated_token_gain(plat, task, x, m): add(m, ONE_TOKEN, as_='ahead', times=1 / (1 + gain / 100))
        if a['older_way']: add(m, OLDER_WAY, against={'named': True})
        if facts['circles']: add(m, 'the reply went round in circles', against={'circles': False})
        for says, other in read_otherwise(page, plat, arm, a): add(m, says, against=other)
        if facts.get('start_c'): add(m, WARMER, as_='behind', one_day=True, warmer=warmer(page, a['device'], m))
    for m, says, side, times in best_and_last(page, a, plat): add(m, says, as_=side, times=times)
    early, v = page._hidden_tag_ms(plat, task, x, (arm, dict(a, records=[])), TTFT), page.ordered_number(plat, task, x, TTFT)
    if text := page._second_clock(task, tuple(a['records']))[1]: facts.update(first_text=dict(tokens=text[0], ms=text[1] * 1000), tag_ms=early)
    if early and v: add(TTFT, f'the tag of the thought is kept back: its first token may have come {early:.0f} ms before its first text', as_='behind', sooner=early, against={'hidden_tag': False})
    return dict(for_order=[dict(entry, measures=ms) for entry, ms in found.values()], order_facts={k: v for k, v in facts.items() if v})


def rested(page, a):
    """Return the median rest in seconds before counted replies, or None if any duration is missing or negative."""
    rests = [next((v for k in ('restBeforePassSeconds', 'restBeforeSecondPassSeconds') if (v := page.fnum(how.get(k))) is not None), -1) for how in page._record_conditions(a)]
    return statistics.median(rests) if rests and min(rests) >= 0 else None


def clocks(page, task, a):
    """Collect timing evidence for ranking, including unaccounted time per call, wall clock reply speed and slowdown across passes."""
    outside, said = page._left_over(task, tuple(a['records'])), {}
    if round(outside, 12) > 0: said['outside_s'] = outside      # taking times off can leave a fraction of a picosecond
    if a['request_timed']: said['prompt_timed'] = True          # the slow end of its prompt speed has them already
    if a['wall_reply'] and not task.startswith(page.PROTOCOL_TASK_PREFIX): said['wall_reply_tps'] = a['wall_reply']
    said['fall'] = {m: v for m, v in a['fall'].items() if v > 1}
    said['slowed'] = {m: best[0] for m, (_, best, _) in a['slowed'].items()}
    return {k: v for k, v in said.items() if v}


def memory(page, part, rows_of):
    """The two memory values of a number come from one list of runs: the counted passes that hold both. Where none does, the steady value stands alone,
    else the peak. The passes of an ExecuTorch launch on the Mac hold one reading, the most since the launch began, so it stands at one of them."""
    passes = [p for x in part for p in x[PASSES] if p[COUNTS]]
    held = [(STEADY in p[VALUES], MEMORY in p[VALUES]) for p in passes]
    both, steady = any(map(all, held)), any(s for s, _ in held)
    for p, found in zip(passes, held):
        if both and not all(found): p[VALUES].pop(STEADY, None), p[VALUES].pop(MEMORY, None)
        elif not both and steady: p[VALUES].pop(MEMORY, None)
    if both and (lack := sum(any(h) and not all(h) for h in held)):
        for x in part: x['asides'] = sorted({*x['asides'], f"{lack} of {len(passes)} counted runs left out: no peak or no steady value"})
    for x in () if steady else part:
        rows = rows_of(x)
        most = max((v for r in rows if (v := page.fnum(r.get('mem_peak_since_start_mb')))), default=None)
        mine = [p for p in x[PASSES] if p[COUNTS] and MEMORY in p[VALUES]]
        if most and mine and all(map(page.several_passes, rows_of(x, True))):
            mine[0][VALUES][MEMORY] = {V: most, HOW: TIMED}
            for p in mine[1:]: del p[VALUES][MEMORY]


def one_clock(part):
    """Two clocks never share a middle value: where the first text was timed in some of a number's passes, the prompt speeds of its others say nothing."""
    held = [p[VALUES] for x in part for p in x[PASSES] if p[COUNTS] and PREFILL in p[VALUES]]
    if any(ONE_CLOCK in v[PREFILL] for v in held):
        for v in held:
            if ONE_CLOCK not in v[PREFILL]: del v[PREFILL]


def own(page, rows):
    """The facts of one launch: which repair of the bench it is from before, one that moved the number first, and whether it drew its tokens at random."""
    older = set(map(page.before_repair, rows))
    repair = next((x['name'] for x in page._repairs(page.REPAIRS_TSV) if x['name'] in older), None)
    facts = {'before_repair': repair} if repair else {}
    if again := rows[0].get('made_again'): facts['made_again'] = again      # a row that was made twice in one night: which of the two times
    facts['ran_as'] = ' | '.join(sorted({r.get('harness_stamp') or '' for r in rows}))      # the whole mark of the program that ran it
    if page.sampler_settings(rows): facts['drawn'] = True
    return facts


def said_of(page, clock, part, rows_of):
    """What say() adds to each launch of one number: (facts of the launch, warnings, facts of the number or None)."""
    # A first reply stands alone: what a later pass of the launch did is said of another number.
    mine = [rows_of(x, x[CONDITIONS].get('reply') != LATER) for x in part]
    # What ran and which attempt it was: all rows of the launch say it, also where this reply has none of its own.
    alone = [own(page, every) if (every := rows_of(x, False)) else {} for x in part]
    rows = [r for rs in mine for r in rs]
    if rows and CACHED in part[0]['asides']: rows = page._allow_cache_builds(rows)
    said, facts = [], None
    if rows:
        public = part[0][FILE].get('public') is True
        said, facts = words(page, clock, rows, public, part[0][CONDITIONS].get('reply') != LATER) if page._sets_in_use(rows, True) else ([], {})     # Skip warnings and comparison facts if the legacy leaderboard excludes these rows.
    return [(one, said, facts if rs else None) for one, rs in zip(alone, mine)]


def say(page, clock, launches, rows_of):
    """Update contributing launches. rows_of returns legacy summary rows and is empty for new records."""
    every = list(numbers(x for x in launches if not x[BROKEN]))
    def some(these): return [said_of(page, clock, part, rows_of) for part in these]
    with closing(together([partial(some, these) for these in parts(every, 200)])) as shares:
        for part, told in zip(every, (told for those in shares for told in those)):
            for x, (alone, said, facts) in zip(part, told):
                x.update(alone)
                if facts is None: continue
                x['asides'] = sorted({*x['asides'], *said})
                x.update(facts)
                if start := mapping(facts.get('order_facts')).get('start_c'): x['notes'] = [*(x.get('notes') or ()), battery_note(start)]


def without_cache(group):
    """The same records of a launch as if it had not built its cache; None where none of them did."""
    if not any(r['_']['cache'] for r in group): return None
    result = []
    for r in group:
        r, meta = {k: copy.deepcopy(v) for k, v in r.items() if k != '_'}, dict(r['_'])
        for p in r[PASSES]:
            if meta['cache'] and p.get('_failure') == meta['cache']: del p['_failure']
        r['_'] = dict(meta, cache=None)
        result.append(r)
    return result


def bring_back(launches, again):
    """Restore cache-building launches with a warning only when no usable alternative or relevant failure takes precedence.
    again maps failed launch IDs to candidates recomputed without the cache exclusion. Return only eligible replacements."""
    again = {i: those for i, those in again.items() if any(not x[BROKEN] for x in those)}
    others = [x for x in launches if x[ID] not in again]
    sound = {key(x) for x in others if not x[BROKEN]}
    # A diagnostic is no launch of the number. One that failed before its first pass may name its runner alone: it stands for each program, unless a folder of diagnostics holds it.
    failed = {key(x, reply=False, way=bool(driver(x)[0]) or DIAGNOSTIC in map(put_away, x.get(SOURCE) or ()))
              for x in others if x[BROKEN] and not x[BROKEN].endswith(DIAGNOSTIC)}
    back = {}
    for i, those in again.items():
        those = [x for x in those if not x[BROKEN] and key(x) not in sound and not failed & {key(x, reply=False), key(x, reply=False, way=False)}]
        for x in those: x['asides'] = sorted({*x['asides'], CACHED})
        if those: back[i] = those
    return back
