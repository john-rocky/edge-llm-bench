"""Derive warnings and ranking conditions for records written by the current runner.

Make legacy summary rows for eligible passes, including planned extras, so the same functions can evaluate old and new records."""
import re
import statistics
from contextlib import contextmanager
from .asides import _EMPTY, board as page, picks_its_cores
from .fields import *
from ..replies import garbled
from .identity import mapping
from .new import number
from .numbers import HELD_CORES, OTHER_PROGRAMS, WARMER, battery_note, beside_it, best_and_last, cores_of_others, fallen, load, numbers, read_otherwise, spoken, uncounted, warmer
import bench_common as bench

PLATFORMS = {'Mac': 'mac', 'iPhone': 'ios', 'Android': 'android', 'Linux': 'linux', 'Windows': 'windows'}
STATES = {FIRST: page.FIRST_PASS, STARTUP: page.START_UP_RUN, LATER: page.FULL_PASS}
BY_PLAN = 'Not counted by plan'         # Prefix used for a planned extra reply that checks whether speed is still rising.
CEILING, HELD = 'clock ceiling fell', 'phone held back from the start'
CLOCKS, CIRCLES, GARBLED = 'two clocks disagree', 'the reply went round in circles', 'the reply is garbled'
SPEEDS = PREFILL, DECODE, TTFT
LEFT_TO_THE_FILE = 'as the file or the engine sets it'       # what the runner writes where it gives an engine no sampler
RESTED = 'rested between its replies'       # a mark on a row; the record says it
LOOK, LOOKS = page.BESIDE_SEEN       # Legacy labels for a single load reading before launch and for readings before and after launch.


@contextmanager
def rests_as_told():
    """Use the rest recorded by the runner instead of inferring it from the platform and command."""
    asked, page._rested = page._rested, lambda passes: bool(passes[0].get(RESTED))
    try: yield
    finally: page._rested = asked


def raw_passes(d):
    """Another record can share the id of a split launch and hold no list of passes."""
    return d[PASSES] if isinstance(d.get(PASSES), list) else []


def rows(x, d):
    """Build a legacy summary row for each eligible reply and mark the first row as the start of the launch."""
    rest = mapping(d.get(SETTINGS)).get('rest')
    eligible = (p for p, raw in zip(x[PASSES], raw_passes(d)) if number(p.get(N))
                and (p[COUNTS] or raw.get(COUNTS) is True or str(p.get(WHY)).startswith(BY_PLAN)))
    shared = {**_EMPTY, 'platform': PLATFORMS.get(x.get('kind'), ''), 'runtime': x[RUNTIME], 'task': x[TASK], 'timestamp': x[START] or '', 'engine_version': x.get(RELEASE) or '',
              'compare_start': 'one start', RESTED: number(rest) and rest > 0, 'ttft_how': page.prompt_clock.TIMED,
              'first_step_ms': '1e-9'}         # Prompt timing already includes the first token. Use a negligible first step in the legacy calculation.
    return [{**shared, **{m: str(v[V]) for m in SPEEDS if (v := p[VALUES].get(m)) and v.get(V)}, 'launch_pass': str(p[N]), 'cold_run': str(not i), '_counts': p[COUNTS]}
            for i, p in enumerate(eligible)]


def launch_row(replies):
    """Summarize counted passes, using the first for comparison and the fifth for gains. Return a single counted pass unchanged without a fifth."""
    middle = [r for r in replies if r['_counts']]
    fifth, first = (next((r for r in replies if r['launch_pass'] == n and not r['_counts']), None) for n in ('5', '1'))
    if not middle: return None
    return bench._middle_row(middle, fifth, False, None, first) if len(middle) > 1 or fifth else middle[0]


def passes(launches):
    """What a number of later replies says of its passes: which of its speeds still rose, and which fell from pass to pass."""
    counted, rising = list(filter(None, map(launch_row, launches))), {}
    for m in SPEEDS:
        gains = [r[bench.LATER_GAIN][m] for r in counted if m in r.get(bench.LATER_GAIN, {})]
        if gains and (middle := statistics.median(gains)) > bench.RISE_LIMIT: rising[m] = (middle - 1) * 100
    with rests_as_told(): fall = {m: page._fall(tuple(counted), m) for m in SPEEDS} if counted else {}
    slowed = {m: found for m in SPEEDS if (found := bench.slowed_down([r for rs in launches for r in rs], counted, m, page.FIRST_TOKEN_APART))}
    return dict(rising=rising, fall=fall, slowed=slowed)


def ceiling(x, d):
    """Report Android CPU clock limits. Use an empty legacy column for a missing reading."""
    state = mapping(d.get('state'))
    start, lowest = (v if number(v := mapping(state.get(when)).get('clock_limit')) else None for when in ('before', 'during'))
    if x.get('kind') != 'Android' or x[PROCESSOR] != 'cpu' or min((v for v in (start, lowest) if v is not None), default=1) >= 1: return
    down = lambda v: '' if v is None else f'{max(100 * (1 - v), 0):.1f}'       # Express the drop as a percentage to one decimal place, so 0.95 gives 5.0.
    r = {**_EMPTY, 'platform': 'android', 'runtime': x[RUNTIME], 'task': x[TASK], 'engine_version': x.get(RELEASE) or '', DECODE: '1',
         'cpu_capped': 'true', 'cpu_cap_drop_pct': down(lowest), 'cpu_cap_start_drop_pct': down(start)}
    if not page._counts(r): yield HELD
    elif page._ceiling_fell([r]): yield CEILING


def cores_beside(x, d):
    """Estimate cores used by other programs. Prefer a reading during the launch for Mac CPUs.
    Otherwise use the pre-launch reading, or the higher of the before and after readings on Windows. Missing data gives None."""
    state, windows = mapping(d.get('state')), x.get('kind') == 'Windows'
    busy = lambda when: mapping(state.get(when)).get('busy')
    ran = x.get('kind') == 'Mac' and x[PROCESSOR] == 'cpu' and number(busy('during'))
    looks = [busy(when) for when in (('during',) if ran else ('before', 'after') if windows else ('before',))]
    if all(map(number, [*looks, threads := state.get('machine_threads')])): return round(max(looks) * threads, 3), bench.LOAD_READ if ran else LOOKS if windows else LOOK


def just_before(launches, current):
    """Say so where other programs used as many processor cores just before a launch as the list devices/other-programs.tsv minds on that place.
    What is said beside a number speaks of its counted passes, and a first reply comes before those. A launch that speaks of other programs already is left as it is.
    current: [(a launch of the new tool, its record)]"""
    for x, d in current:
        state = mapping(d.get('state'))
        if number(busy := mapping(state.get('before')).get('busy')) and number(threads := state.get('machine_threads')): x['look_before'] = round(busy * threads, 3)
    for x in launches:
        cores, plat = x.pop('look_before', None), PLATFORMS.get(x.get('kind'), '')
        if cores is None or any(w.startswith(('other programs', 'another program')) for w in x.get('asides') or ()): continue
        if cores >= bench.cores_beside(plat, page.place(plat, f"{x[RUNTIME]}-{x[PROCESSOR]}")): x['asides'] = sorted([*(x.get('asides') or ()), JUST_BEFORE])


def as_today(part, record):
    """Group counted replies into the platform, task and runtime row expected by the legacy leaderboard."""
    plat, arm, made = PLATFORMS.get(part[0].get('kind'), ''), f"{part[0][RUNTIME]}-{part[0][PROCESSOR]}", []
    later = part[0][CONDITIONS].get('reply') == LATER
    for x in part:
        cores, threads = cores_beside(x, record[x[ID]]), x[SETTINGS].get('threads')
        shared = dict(campaign=x[SET], runtime=arm, device=x[MACHINE], cpu_threads=str(threads) if number(threads) else '', cold_run=str(not later),
                      prompt_tokens=str(next((p[PROMPT] for p in x[PASSES] if p[COUNTS] and p.get(PROMPT)), '')), **(dict(zip(('beside_cores', 'beside_read'), map(str, cores))) if cores else {}))
        replies = [{**r, **shared} for r in rows(x, record[x[ID]])]
        # The later replies come as the one row of their launch: without the first one before them nothing says where the next launch begins.
        if not later: made += [r for r in replies if r['_counts']]
        elif row := launch_row(replies): made.append(row if bench.COUNTED_PASSES in row else {**row, 'launch_pass': '2-4', bench.COUNTED_PASSES: [row]})
    if made: return plat, part[0][TASK], (arm, page.arm_row(made, include_cpu_capped=True, later=later, first=not later))


def beside(plat, task, x):
    """Return background activity warnings, ranking adjustments and comparison facts for this result."""
    if plat in page.COOL: return [], [], {}         # a phone does not say it
    (arm, a), found = x, {}
    for m in SPEEDS:
        for why, _, ahead, behind in page.held_back(plat, task, x, m):
            for more in beside_it(page, plat, task, x, m, ahead, behind) if why.startswith('other programs') else ():
                entry = {'says': OTHER_PROGRAMS, **{k.strip('_'): v for k, v in more.items()}}
                found.setdefault(str(entry), dict(entry, measures=[]))['measures'].append(m)
    entries = [*found.values(), *({'says': said, 'measures': list(SPEEDS)} for said in [page._disturbed(plat, arm, a)] if said)]
    entries += [{'says': said, 'against': other, 'measures': list(SPEEDS)} for said, other in read_otherwise(page, plat, arm, a)]
    return cores_of_others(page, plat, arm, a), entries, load(page, plat, x)


def kept_back(plat, a, reply, shown):
    """Estimate the delay in milliseconds between the first token and the first visible text on macOS and iOS.
    Allow for a hidden reasoning tag even when no stored reply is available to check it."""
    speed = a['warm' if reply == LATER else 'cold_median']
    return page.TAG_STEPS * 1000 / speed if plat in ('mac', 'ios') and speed and not shown else 0


def replies(x, d):
    """Splitting a launch changes which passes count but preserves their positions."""
    for p, raw in zip(x[PASSES], raw_passes(d)):
        if p[COUNTS]:
            yield raw, p[VALUES]


def by_the_wall(found):
    """Estimate wall clock reply speed from gaps between text updates and compare it with engine speed.
    Also report prompt size, time to first text and whether at least half the eligible replies were late."""
    speeds, against, first, late = [], [], [], []
    for p, values in found:
        engine = values.get(DECODE, {}).get(V)
        if not engine: continue
        o = mapping(p.get('outside'))
        rate = values.get(PREFILL, {})
        prompt = rate.get(ORDER, rate.get(V))
        start, end, texts, tokens = (v if number(v := o.get(k) if k != PROMPT else p.get(k)) else 0 for k in ('first_text_ms', 'last_text_ms', 'texts', PROMPT))
        if not rate.get('no_engine') and start > 0 and tokens >= page.prompt_clock.FEWEST_TOKENS and number(prompt) and prompt > 0:
            first.append((tokens, start))
            late.append(start / 1000 > page.prompt_clock.latest_first_text(tokens / prompt, engine))
        if start > 0 and texts > 1 and end > start:
            speeds.append(1000 * (texts - 1) / (end - start))
            against.append(engine / speeds[-1])
    middle = lambda values: statistics.median(values) if values else None
    return middle(speeds), middle(against), dict(zip(('tokens', 'ms'), map(statistics.median, zip(*first)))), bool(late) and 2 * sum(late) >= len(late)


def begins(texts):
    """Classify consistent reply openings as answers or reasoning. Flag untagged reasoning even when openings differ."""
    found = [page._THINKS.match(t) for t in texts]
    kinds = {'thought' if m else 'answer' for m in found}
    return dict(begins=next(iter(kinds)) if len(kinds) == 1 else None, hidden_tag=any(m and not m['tag'] for m in found))


def drew(x, d):
    """Did the launch draw its tokens? The engine's own setting is known to draw for LiteRT-LM alone; elsewhere the setting of the file has to say it."""
    told, litert = str(mapping(d.get(SETTINGS)).get('sampler') or ''), x[RUNTIME] == 'litert-lm'
    if not told or x[PROCESSOR] == 'npu': return False
    row = {**_EMPTY, 'platform': PLATFORMS.get(x.get('kind'), ''), 'runtime': x[RUNTIME], 'run_settings': 'sampler=' + ('engine-default' if litert and told == LEFT_TO_THE_FILE else told)}
    return bool(page.sampler_settings([row]))


def out_of_reach(x, d):
    """Yield reasons to skip ranking when model access or release information is missing."""
    if x[FILE].get(PUBLIC) is False: yield 'file not public'
    elif x[FILE].get(PUBLIC) is None: yield 'whether anybody can download the model file is not known'
    if not d.get(RELEASE): yield 'not a release'


def of_a_number(part, record):
    """Return the warnings, ranking adjustments and facts shared by all launches in this result."""
    reply, plat = part[0][CONDITIONS].get('reply'), PLATFORMS.get(part[0].get('kind'))
    a = passes([rows(x, record[x[ID]]) for x in part]) if reply == LATER else dict(rising={}, fall={}, slowed={})
    rises = {m: said for m in (PREFILL, DECODE) if (said := page.rising_reason(a, m))}
    entries = [{'says': said, 'as': 'behind', 'measures': [DECODE] if m == DECODE else [PREFILL, TTFT]} for m, said in rises.items()]
    words, found = [*rises.values(), *fallen(page, a, plat)], [p for x in part for p in replies(x, record[x[ID]])]
    wall, against, first, late = by_the_wall(found)
    if part[0][TASK].startswith(page.PROTOCOL_TASK_PREFIX): wall = first = late = None        # A native benchmark without a text reply cannot supply time to first text.
    if late: entries.append({'says': spoken(page.UNFIT), 'measures': [PREFILL]})
    if page.reply_clocks_apart(dict(reply_clocks=against)):
        words.append(CLOCKS)
        entries.append({'says': CLOCKS, 'measures': [DECODE]})
    entries += [{'says': said, 'measures': list(SPEEDS)} for said in dict.fromkeys(w for x in part for w in out_of_reach(x, record[x[ID]]))]
    entries += [{'says': says, 'as': side, 'times': times, 'measures': [m]} for m, says, side, times in best_and_last(page, a, plat)]
    texts = [t for x in part for t in ([p['reply'] for p, _ in replies(x, record[x[ID]]) if p.get('reply')] or [record[x[ID]].get('reply') if reply != LATER else None]) if isinstance(t, str) and t.strip()]
    rests = [v if number(v := mapping(record[x[ID]].get(SETTINGS)).get('rest')) else -1 for x in part] if reply == LATER else [-1]
    if today := as_today(part, record):
        busy, asked, facts = beside(*today)
        words, entries = words + busy, entries + asked
        if out := uncounted(page, plat, today[1], *today[2]): facts['uncounted'] = out
        if first: facts['tag_ms'] = kept_back(plat, today[2][1], reply, texts and not begins(texts)['hidden_tag'])
    else: facts = {}
    facts.update(state=STATES.get(reply), named=True, first_text=first, **begins(texts), circles=any(map(page.stored_reply.repeats, texts)), garbled=any(map(garbled, texts)))
    entries += [{'says': said, 'against': {fact: False}, 'measures': list(SPEEDS)} for fact, said in (('circles', CIRCLES), ('garbled', GARBLED)) if facts[fact]]
    clocks = dict(wall_reply_tps=wall, fall={m: v for m, v in a['fall'].items() if v > 1}, slowed={m: best[0] for m, (_, best, _) in a['slowed'].items()})
    facts = {k: v for k, v in dict(facts, clocks={k: v for k, v in clocks.items() if v}).items() if v}
    return words, entries, dict(facts, rest=statistics.median(rests)) if min(rests) >= 0 else facts


def started(part, record):
    """(what an order asks of a number on the processor of an Android phone, its fact): how warm the battery was at the start of each launch. Nothing where a record does not say it."""
    states = [mapping(mapping(record[x[ID]].get('state')).get('before')) for x in part]
    warmth = sorted(s['battery_c'] for s in states if number(s.get('battery_c')))
    if part[0].get('kind') != 'Android' or part[0][PROCESSOR] != 'cpu' or len(warmth) < len(part): return [], {}
    return [{'says': WARMER, 'as': 'behind', 'one_day': True, 'warmer': warmer(page, part[0][MACHINE], m), 'measures': [m]} for m in SPEEDS], {'start_c': warmth}


def mask_of(before):
    """The cores that the words before a command name, as the bits of a number."""
    mask = re.fullmatch(r'\s*(?:\S*/)?taskset\s+(?:0x)?([0-9a-fA-F]+)\s*', before)
    return int(mask[1], 16) if mask else None


def cpus(text):
    """The cores of a list such as 0-3,6. Nothing where the record has no such list."""
    blocks = re.findall(r'(\d+)(?:-(\d+))?', text) if isinstance(text, str) and re.fullmatch(r'\d{1,3}(-\d{1,3})?(,\d{1,3}(-\d{1,3})?)*', text) else ()
    return {i for first, last in blocks for i in range(int(first), int(last or first) + 1)}


def cores_given(part, record):
    """The cores of an Android phone's processor that the bench gave the program of a number, by the words before its command, as today's summary reads them.
    Nothing for a program that picks its cores by itself."""
    if part[0].get('kind') != 'Android' or part[0][PROCESSOR] != 'cpu': return {}
    masks = set()
    for d in (record[x[ID]] for x in part):
        if picks_its_cores(dict(runtime=part[0][RUNTIME], device=dict(soc=d.get('chip')))): continue
        before = str(mapping(d.get(SETTINGS)).get('before') or '')
        mask = mask_of(before)
        masks.add(before if mask is None and 'taskset' in before else 'none' if mask is None else f'{mask:x}')
    return dict(cores=sorted(masks)) if masks else {}


def held_cores(part, record):
    """The word for a launch on an Android phone that could not use the cores it was given: the mask before its command, and without one all of them.
    Nothing for a program that picks its cores by itself."""
    if part[0].get('kind') != 'Android': return []
    for d in (record[x[ID]] for x in part):
        ran, every = (cpus(mapping(mapping(d.get('state')).get('during')).get(k)) for k in ('cores', 'all_cores'))
        mask = mask_of(before := str(mapping(d.get(SETTINGS)).get('before') or ''))
        if not ran or not every or mask is None and 'taskset' in before or picks_its_cores(dict(runtime=part[0][RUNTIME], device=dict(soc=d.get('chip')))): continue
        if ran != (every if mask is None else {i for i in every if mask >> i & 1}): return [HELD_CORES]
    return []


def say(pairs):
    """Write into the launches of this tool what they say of themselves. pairs: [(a launch, its record)]"""
    record = {x[ID]: d for x, d in pairs}
    for part in numbers(x for x, _ in pairs if not x[BROKEN]):
        (words, entries, facts), (asked, warmth), cores = of_a_number(part, record), started(part, record), cores_given(part, record)
        held = held_cores(part, record)
        for x in part:
            x['asides'] = sorted({*x['asides'], *words, *held, *ceiling(x, record[x[ID]])})
            if said := [*(x.get('for_order') or ()), *entries, *asked]: x['for_order'] = said
            x['order_facts'] = facts | warmth | cores
            if warmth: x['notes'] = [*(x.get('notes') or ()), battery_note(warmth['start_c'])]
            if drew(x, record[x[ID]]): x['drawn'] = True
