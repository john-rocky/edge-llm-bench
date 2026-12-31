"""Extract release comparison data from the legacy summary before joining records.

The scripts of the benchmark lie beside next/, or in the checkout that
BENCH_SOURCE names.
"""
from collections import defaultdict
from importlib.util import find_spec
import os
from pathlib import Path
import re
import sys

if find_spec('same_way') is None:
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    if not (scripts / 'same_way.py').is_file():
        scripts = Path(os.environ.get('BENCH_SOURCE', '')) / 'scripts'
    sys.path.append(str(scripts))

import bench_common
import build_summary
import regression_rule
if find_spec('fcntl') is None:       # Windows has none. The watch locks a list of its own with it, which nothing here asks for.
    sys.modules['fcntl'] = type(sys)('fcntl')
import regression_watch as watch
if not hasattr(sys.modules.get('fcntl'), 'flock'):
    sys.modules.pop('fcntl', None)
import render_dashboard as dashboard
import render_leaderboard as board
import run_flags
import same_way


# Keep only the named facts. In particular "CPU weight cache" is a
# switch, distinct from the observation "weight cache" on the Mac.
NAMES = {
    'program': 'program', 'file': 'release file', 'cores': 'cores',
    'room': 'room', 'state': 'pass before', 'rest': 'rest',
    'cooling': 'cooling', 'first token': 'first token clock',
    'weight cache': 'weight cache', 'gpu library': 'gpu library',
    'gpu programs': 'gpu programs', 'app': 'app', 'qos': 'qos',
    'sampler': 'sampler',
}


def run_facts(original):
    keys = ('program', 'release file', 'prompt version', 'sampler', 'system')
    return {'runner': 'next/run.py', **{k: original[k] for k in keys if original.get(k)}}


# How many times a launch did the task. `pass before` says only what the counted
# pass came after, so these words of a stamp stay in it, as same_way.changes has it.
COUNTS = ('three-pass', 'four-pass', 'five-pass')


def system(found):
    """same_way.system_of as facts. One system whose version and patch (or build) are told has a text; everything else is unknown.
    The build of an Android is a fact of its own: it parts two numbers only where both tell it (same_way.same_system)."""
    if len(found) != 1 or not all(found[0][:3]):
        return {'system': 'unknown'}
    name, version, which, build = found[0]
    text = f'{name} {version}.{which}' if name == 'Windows' else f'{name} {version} ({which})'
    return {'system': text, **({'system build': build} if build else {})}


def runner(stamps, parts=(), stopped=False):
    # Use the bare column. harness_of also appends prose for flags and
    # exclusions, which are separate fields here.
    if stamps <= {'next-run-1', 'next-run-1+outside-clock'}:
        return {'runner': 'next/run.py'}
    tokens = {t for stamp in stamps for t in stamp.split('+') if t}
    early = run_flags.PROMPT_CLOCK_EARLY
    told = tuple(prefix for k in parts for prefix in same_way.TOLD.get(k, ()) if prefix not in COUNTS)
    left = [t for t in tokens - same_way.SILENT_STAMPS - {early} if not t.startswith(told)]
    # The runner ID "today's programs" denotes the legacy scripts. build_summary adds the suffix even to a missing stamp.
    present = any(s and s != '+' + early for s in stamps)
    return {'runner': "today's programs", 'prompt clock early': 'yes' if early in tokens or stopped else 'no',
            'stamp': '+'.join(sorted(left)) or ('none' if present else 'no stamp')}


def _flat(rows, raw):
    parts = {**same_way.DEFAULTS, **raw}
    facts = {name: str(parts[k]) for k, name in NAMES.items() if parts.get(k)}
    if parts.get('reply'):
        facts['over budget'] = 'yes' if parts['reply'][1] else 'no'
    facts.update(system(parts.get('system') or ()))
    if any(r.get('prompt_version') is not None for r in rows):
        facts['prompt version'] = watch.prompt_word(watch.prompt_of(rows))
    stamps = {r.get('harness_stamp') or '' for r in rows}
    facts.update(runner(stamps, parts, any(run_flags.PROMPT_CLOCK_EARLY in run_flags.row_flags(r) for r in rows)))
    return facts


def _sentence(text):
    return text[:1].upper() + text[1:].rstrip('.') + '.'


def _exclusions(rows, arm):
    out, flags = {}, []
    if arm.get('cache_launches') or all(r.get('first_ever') == 'True' for r in rows):
        out['*'] = _sentence(board.cache_words(rows[0]['platform'], rows[0]['runtime']))
    memory = arm.get('mem_apart') or next(filter(None, map(board.memory_apart, rows)), '')
    if memory:
        out['memory_mb'] = f'The memory reading is counted separately ({memory}).'
    for r in rows:
        other = bench_common.other_pass(r.get('bench_pass'))
        if other:
            out.setdefault('*', f'llama-bench reported {other} instead of the counted repetitions.')
        parts = run_flags.parts_words([run_flags.row_flags(r)])
        if parts:
            out.setdefault('*', _sentence(parts[0]))
        # Keep the legacy wording and omit build warnings already in out.
        reply = run_flags.told_words([r]).removeprefix('; '.join(parts)).removeprefix('; ')
        if reply:
            flags.append(reply)
    return out, same_way.together(flags)


def _set_of(root, path):
    """The folder of a set below `root`, as the public tables name it."""
    if path.startswith('/'):
        return Path(path).relative_to(root).as_posix()
    return path.removeprefix('results/raw/')


def record_id(root, row):
    """The pre-join id of next.read.one, including the JSONL key if present."""
    source = below(root, row['source'])
    stem = re.sub(r'\.(?:ndjson|jsonl?)(?=\.[^./]+$|$)', '', source)
    key = row.get('source_record')
    return stem + ('#' + key if key else '')


def _launches(rows):
    """Keep sibling passes together for arm_row, including split Windows files."""
    plain = defaultdict(list)
    numbered = {}
    for r in rows:
        cell = tuple(r.get(k) for k in (*same_way.CELL, 'campaign', 'model_file',
                                        'engine_version', 'context_tokens'))
        if r.get('counted_pass'):
            key = cell, r['source'], r.get('timestamp'), bench_common.text_prompt(r)
            n = r.get('launch_pass')
            group = numbered.setdefault(key, {})
            if n in group:
                yield list(group.values())
                group.clear()
            group[n] = r
        else:
            plain[cell].append(r)
    for group in numbered.values():
        yield list(group.values())
    for group in plain.values():
        for _, passes in bench_common._places(group):
            yield [r for _, r in passes]


def _summary(row):
    # In-memory device rows may contain booleans. Keep the distinction
    # between an absent prompt column and the first (empty) version.
    text = dict.fromkeys(build_summary.DEVICE_FIELDS, '')
    text.update(build_summary.as_csv_row(row))
    if row.get('prompt_version') is None:
        text.pop('prompt_version', None)
    return text


def _record(group, arm, history, measured):
    # launch_rows normally removes a numbered pass without its siblings.
    # The headline has already used the full launch. Keep local settings
    # even for a file holding just one of the middle passes.
    local = group
    if group[0].get('counted_pass') and not bench_common.launch_rows(group):
        local = [dict(x, counted_pass='') for x in group]
    raw = same_way.way(local, arm)
    if measured is not None:
        # The clock and budget describe the counted answer. An uncounted
        # fifth pass can have a different clock even within one launch.
        for name in ('first token', 'reply'):
            raw.pop(name, None)
            if name in measured:
                raw[name] = measured[name]
    facts = _flat(group, raw)
    out, flags = _exclusions(group, history)
    if flags:
        facts['reply flags'] = flags
    if facts['runner'] == 'next/run.py':
        # A summary without the original launch still knows the prompt and the defaults.
        facts = {k: facts[k] for k in ('runner', 'app', 'qos', 'rest', 'cooling')}
        facts['prompt version'] = watch.prompt_word(watch.prompt_of(group))
    item = {'way': facts}
    artifacts = sorted({x['engine_artifact'] for x in group if x.get('engine_artifact')})
    point = dict(campaign=group[0]['campaign'], engine_artifact=artifacts)
    if regression_rule.false_stamp(point):
        item['false_stamp'] = True
    else:
        item['builds'] = artifacts
    if out:
        item['out'] = out
    return item


if __package__:
    from .summary import Rows, below, standalone
else:
    from summary import Rows, below, standalone


# same_way reads the pass state, token counts, method of timing, and
# context of a start. No speed or timestamp enters those facts. Keep only
# the projection it consumes, and only for ordinary, complete starts.
_WATCH_FIELDS = ('contexts model_id model_file model_sha256 warm_state cold_state '
                 'second_pass_due warm_n first_token_clock gen_tokens prompt_tokens '
                 'cooled package').split()
_METHOD = ('platform device runtime task model_id model_file model_sha256 engine_version '
           'harness_stamp cold_run pass_state run_settings context_tokens launch_pass '
           'counted_pass prompt_tokens gen_tokens ttft_clock ttft_how bench_pass '
           'run_flags cpu_library engine_cache text_check prompt_version').split()


def _watch_arm(rows, memo):
    key = []
    for r in rows:
        if (not r.get('model_sha256') and r['runtime'].startswith('litert-lm')
                or r.get('first_ever') == 'True' or r.get('cpu_capped') == 'true'
                or not board._counts(r) or board.memory_apart(r)
                or not (board.fnum(r.get('decode_tps')) or 0) > 0):
            return board.arm_row(rows)
        key.append((tuple(r.get(k) for k in _METHOD), board.pass_state(r),
                    bool(board.fnum(r.get('ttft_ms'))), bench_common.text_prompt(r)))
    key = tuple(key)
    if key not in memo:
        arm = board.arm_row(rows)
        memo[key] = {k:arm[k] for k in _WATCH_FIELDS if k in arm}
    return memo[key]


@standalone
def of_records(root, rows):
    """Return watch evidence keyed by the reader's id for each summary record."""
    root = Path(root).resolve()
    if not isinstance(rows, Rows):
        rows = [_summary(r) for r in rows]
    if root.name == 'raw' and root.parent.name == 'results':
        admitted = {_set_of(root, path): value
                    for path, value in watch.load_admission(str(root.parent.parent)).items()}
    else:
        admitted = dashboard.load_admission([str(root)])
    stand = watch.load_definitions(watch.DEFINITIONS)['stand_in']
    result = {}
    methods = {}
    for launch in _launches(rows):
        # point_of uses arm_row. Only the history's exclusion test may
        # bring back a cache-building run to explain why it cannot count.
        # A phone can store each numbered pass in a separate file. An
        # isolated opener cannot satisfy latest_session's later-pass filter.
        pool = launch
        if (launch[0]['platform'] == 'android' and board._later_pass_due(launch)
                and not any(r['cold_run'] == 'False' for r in launch)
                and not board._reads_warm('android', launch[0]['task'] or '',
                                          {'warm_n': 0, 'second_pass_due': True})):
            pool = [dict(r, counted_pass='') for r in launch]
        arm = _watch_arm(pool, methods)
        history = board.history_row(pool) if any(r['first_ever'] == 'True' for r in pool) else arm
        records = defaultdict(list)
        for r in launch:
            records[record_id(root, r)].append(r)
        measured = same_way.way(launch, arm) if len(records) > 1 else None
        for rid, group in records.items():
            r = group[0]
            item = _record(group, arm, history, measured)
            campaign = r['campaign']
            if 'beside' in below(root, r['source']).split('/')[:-1]:
                item['guest'], item['apart'] = True, True
            elif dashboard.is_beside_capture(r['platform'], r['runtime'], r['model_id'], r['task'], r['source']):
                item['guest'] = True
            if r.get('session_rejected') or not admitted.get(_set_of(root, campaign), True):
                item['refused'] = True
            if r.get('device') in stand or board.from_a_lab(r):
                item['lab'] = True
            result[rid] = item
    return result
