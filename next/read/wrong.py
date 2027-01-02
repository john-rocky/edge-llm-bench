"""Report invalid field types once per path and retain the other usable fields in each record."""
import json
import math
import re
from datetime import datetime, timedelta, timezone
from operator import is_not
from pathlib import Path

from .measure import named_by
from .records import moment

LIMITS = json.loads((Path(__file__).resolve().parents[1] / 'lists/launch_limits.json').read_text(encoding='utf-8'))


def start_time(start):
    """Interpret dates for the cutoff even when the ordinary reader drops the start."""
    if not start: return
    week = re.match(r'^(\d{4})-?W(\d\d)(?:-?(\d))?', start)
    if week:
        try:
            day = datetime.fromisocalendar(int(week[1]), int(week[2]), int(week[3] or 1))
        except (ValueError, OverflowError):
            return
        start = day.date().isoformat() + start[week.end():]
    if re.fullmatch(r'\d{4}-?\d\d-?\d\d[Zz]', start):
        start = start[:-1] + 'T00:00:00Z'
    return moment(start)[0]


def start_reason(start, made_at):
    when = start_time(start)
    if when is None: return
    limit = LIMITS['start']
    if when.year < limit['first_year']: return limit['early']
    # The earliest possible instant of an unzoned reading is at UTC+14.
    if when.tzinfo is None: when = when.replace(tzinfo=timezone(timedelta(hours=14)))
    if when - made_at > timedelta(hours=limit['hours_ahead']): return limit['late']


def outside(v, limit):
    return type(v) in (int, float) and v > 0 and not limit.get('minimum', 0) <= v <= limit.get('maximum', math.inf)


def remember_readings(p):
    """A summary may replace a clock, or a short reply lose its rate."""
    for name, limit in LIMITS['measures'].items():
        v = p['values'].get(name, {}).get('v')
        if outside(v, limit):
            p.setdefault('reported', {})[name] = v


def speed_reason(passes):
    # The first reply can count in one launch and be a warm-up in another.
    for p in passes:
        if p.get('counts') is not True:
            p.pop('reported', None)
            continue
        if 'ttft_s' in p and not math.isfinite(float(p['ttft_s']) * 1000):
            return LIMITS['overflow']
        for name, limit in LIMITS['measures'].items():
            reading = p['values'].get(name, {})
            if (outside(p.get('reported', {}).get(name), limit) or outside(reading.get('v'), limit)
                    or outside(reading.get('order'), limit)):
                return limit['why']


# Identify numeric fields by suffix, allowing exceptions for text and collections.
AMOUNT = re.compile(r'(?:Count|WallClock|Seconds?|Sec|M[SB]|Tokens|Budget|Index|Iterations?|Pass|^ops|_(?:tps|ts|ms|mb|s|us|tokens))$')
OR_A_WORD = re.compile('-|atSeconds$|contextTokens$|contextBudget$|add_special_tokens$|vlVisualTokenBudget$')
SEVERAL = re.compile('vl[A-Z]|allocationWitness|logged|measuredIterations$|samples_|peakSeconds$|warmupIteration$')
MEASURED = re.compile(r'(?:Count|PerSecond|WallClock|_tps|_ts|_ms|_tokens)$')       # below zero there is no such amount
# Additional numeric paths for new records. Conditions and settings can contain text.
NUMBERS = {tuple(at.split('.')) for at in 'context asked_context order passes.n passes.values.*.v passes.values.*.low passes.values.*.high state.*.busy state.*.free_mb state.*.battery_c state.*.clock_limit state.during.clock_mhz.low state.during.clock_mhz.middle state.during.clock_mhz.high state.during.clock_mhz.steady state.gpu_others state.machine_threads'.split()}
# Field types for legacy and current records. A trailing [] specifies the type of list elements.
SHAPES = {False: {str: 'id task runtime timestamp engineVersion engineArtifact outputSample model.id model.sha256 model.quantization device.modelIdentifier device.systemName '
                       'conditions.instrument metrics.harnessStamp provenance.rawLog provenance.decodedText',
                  dict: 'conditions metrics provenance parameters'},
          True: {str: 'set machine kind system start day runtime program release processor model task purpose reply conditions.reply passes.role passes.why passes.reply passes.values.*.how '
                      'builds[] command[] notes[] broken file.mark file.name file.link draft.mark draft.name draft.link way.*',
                 dict: 'conditions settings state state.before state.during state.during.clock_mhz state.after file draft way details passes[] passes.values passes.values.* passes.outside',
                 bool: 'passes.counts file.public draft.public conditions.draft'}}
LISTS = {tuple(at[:-2].split('.')) for kinds in SHAPES.values() for names in kinds.values() for at in names.split() if at.endswith('[]')}
SHAPES = {new: {tuple(at.removesuffix('[]').split('.')): kind for kind, names in kinds.items() for at in names.split()} for new, kinds in SHAPES.items()}
KINDS = {str: 'a text', dict: 'an object', bool: 'true or false', list: 'a list'}
WHOLE = {(name,) for name in 'task runtime id timestamp engineVersion metrics passes set machine kind system start program release processor model file broken'.split()} | {('model', 'id'), ('file', 'mark')}      # without one of these there is no launch


def amount(x):
    """Parse finite numbers and numeric strings. Return None for Booleans and invalid input."""
    if type(x) not in (int, float, str): return None
    try: v = float(x)
    except (ValueError, OverflowError): return None
    return None if not math.isfinite(v) else int(x) if isinstance(x, str) and re.fullmatch(r'\s*[+-]?\d+\s*', x) else v if isinstance(x, str) else x


def like(paths, at):
    """Does the field path match an entry, allowing a wildcard for either of its last two components?"""
    return at in paths or len(at) > 1 and ((*at[:-1], '*') in paths or (*at[:-2], '*', at[-1]) in paths)


def shape(at, new):
    found = SHAPES[new]
    return found.get(at) or len(at) > 1 and (found.get((*at[:-1], '*')) or found.get((*at[:-2], '*', at[-1]))) or None


def at_path(at, new):
    """What the path of a field says without its value: (the type it needs, is it a list with typed elements, must it hold a number, is a text of a number there
    read as one). A read asks once for each path (summary.reading), for its records have the same ones."""
    name = at[-1]
    amount_there = bool(AMOUNT.search(name)) and not (new and at[0] in ('conditions', 'settings'))
    counted = bool(new and like(NUMBERS, at)) or amount_there and not OR_A_WORD.match(name) and not (new and at[-2:-1] == ('values',))
    return shape(at, new), at in LISTS, counted, amount_there and not OR_A_WORD.match(at[-1])


def fault(x, at, new, part):
    """Return the expected type on mismatch, otherwise None. Set part when checking a list element."""
    if x is None or isinstance(x, str) and not x.strip(): return None
    needs, listed, counted, _ = at_path(at, new)
    if needs and not part and listed: needs = list
    if needs: return None if isinstance(x, needs) else KINDS[needs]
    if not counted: return None
    name = at[-1]
    if isinstance(x, list) and not part and (not new or name == 'order'): return None if SEVERAL.match(name) or name == 'order' else 'a number'
    return 'a number' if amount(x) is None and not (isinstance(x, dict) and (SEVERAL.match(name) or 'v' in x and amount(x['v']) is not None and not new and named_by(name))) else None      # {v, how, low, high}: a value with its limits


def mended(record):
    """Return the cleaned record, diagnostics by field and the first error that prevents a launch."""
    if not isinstance(record, dict) or not ('metrics' in record or 'passes' in record): return record, {}, None
    new, said, changed = 'form' in record, {}, []

    def nothing(at):
        """Use zero to count an invalid legacy measurement as unusable. Treat other invalid values as missing."""
        return 0 if not new and named_by(at[-1]) else None

    def clean(x, at, part=False):
        # Of most paths nothing can be wrong but what lies under them, so their values are not asked about.
        needs, _, counted, read = at_path(at, new) if at else (None, False, False, False)
        if (needs or counted) and (needs := fault(x, at, new, part)):
            said.setdefault('.'.join(at), (at, f"A field in the record is not {needs}."))
            return nothing(at)
        if isinstance(x, dict):
            found = {k: clean(v, (*at, str(k))) for k, v in x.items()}
            return found if any(map(is_not, found.values(), x.values())) else x
        if isinstance(x, list):
            if x and type(x[0]) in (int, float, str) and at and not AMOUNT.search(at[-1]) and at not in LISTS: return x      # a list of plain values that nobody counts with
            found = [clean(v, at, True) for v in x]
            if all(a is b for a, b in zip(found, x)): return x
            return [v for v in found if v is not None] if at in LISTS and at != ('passes',) or at and AMOUNT.search(at[-1]) else found
        if read:
            v = amount(x)
            if v is not None and v < 0 and MEASURED.search(at[-1]): return nothing(at)
            return v if isinstance(x, str) and v is not None else x
        return x

    out = clean(record, ())
    return out, {field: said[field][1] for field in sorted(said)}, next((said[field][1] for field in sorted(said) if said[field][0] in WHOLE), None)


def lost(record, out):
    """Exclude a pass with a validation error and no remaining nonzero reading. Give its first diagnostic as the reason."""
    if not isinstance(record.get('passes'), list): return
    for i, p in enumerate(record['passes']):
        said = mended({'form': 1, 'passes': [p]})[1]
        mine = out['passes'][i] if said else None
        if not said or isinstance(mine, dict) and any(isinstance(v, dict) and v.get('v') for v in (mine.get('values') or {}).values()): continue
        out['passes'][i] = dict(mine or {}, counts=False, why=next(iter(said.values())), values={})
