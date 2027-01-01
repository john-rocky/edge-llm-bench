"""Run directly for tests and the full audit. --write replaces alike.tsv atomically."""
import csv
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests.support import OF_THE_DAY, OUT, PUBLIC, rows_of_the_day
from next.read import way
RAW = PUBLIC / 'results/raw'
SUMMARY = PUBLIC / 'results/summary'
import bench_common
import regression_watch as watch
import render_leaderboard as board
import same_way as sw


def row(**changes):
    return dict({'source': 'results/raw/set/r.json', 'campaign': 'results/raw/set',
                 'timestamp': '2026-10-01T10:00:00Z', 'device': 'phone',
                 'platform': 'android', 'task': 'short-chat', 'runtime': 'llama.cpp',
                 'model_id': 'm', 'decode_tps': 10, 'cold_run': True}, **changes)


FACTS = {
    'program', 'release file', 'cores', 'room', 'pass before', 'rest', 'cooling',
    'prompt version', 'first token clock', 'weight cache', 'gpu library',
    'gpu programs', 'app', 'qos', 'sampler', 'reply flags', 'over budget', 'stamp', 'runner', 'prompt clock early',
    'system', 'system build',
}


class Import(unittest.TestCase):
    def test_a_system_without_locks_of_files(self):
        # Windows has no fcntl: the reading starts all the same and leaves nothing in its place.
        code = "import sys; sys.modules['fcntl'] = None; sys.path[:0] = sys.argv[1:]; import next.read.way; print('fcntl' not in sys.modules or hasattr(sys.modules['fcntl'], 'flock'))"
        tree = Path(__file__).resolve().parents[2]
        got = subprocess.run([sys.executable, "-B", "-c", code, str(tree), str(Path(sw.__file__).parent)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "True"), got.stderr[-400:])


class Facts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'results/raw'
        self.root.mkdir(parents=True)

    def one(self, **changes):
        return next(iter(way.of_records(self.root, [row(**changes)]).values()))

    def test_each_fact(self):
        # A row without a stamp still names the runner and the state of the clock.
        a = self.one(
            engine_version='b123', cpu_mask='fc', context_tokens=2048, gen_tokens=128,
            run_settings='program=cli; sampler=greedy; rest=30; qos=on; app=Debug; gpu library=static-source',
            ttft_how='timed', prompt_version='one', run_flags='left-to-cool,reply-repeats-itself',
            harness_stamp='v1',
            os_version='Android 16', security_patch='2026-08-05', os_build='BP4A.1')['way']
        b = self.one(
            engine_version='b124-snapdragon', cpu_mask='none', context_tokens=4096, gen_tokens=320,
            run_settings='program=server; sampler=model file; gpu library=prebuilt-dynamic',
            pass_state='after a full pass', ttft_how='estimate', prompt_version='two',
            run_flags='reply-off-task', harness_stamp='v2+prompt-clock-early',
            os_version='Android 16', security_patch='2026-09-05', os_build='BP4A.2')['way']
        missing = self.one(cold_run='')['way']
        self.assertEqual(missing, {'app': 'Release', 'qos': 'off', 'rest': '0', 'cooling': 'none',
                                   'runner': "today's programs", 'stamp': 'no stamp', 'prompt clock early': 'no', 'system': 'unknown'})
        for side, cache, programs in [(a, False, 'compiled'), (b, True, 'cache')]:
            side['weight cache'] = self.one(platform='mac', runtime='litert-lm',
                                            cold_run=False, first_ever=cache)['way']['weight cache']
            side['gpu programs'] = self.one(runtime='litert-lm-gpu', gpu_programs=programs)['way']['gpu programs']
        self.assertEqual(a, {
            'program': 'cli', 'sampler': 'greedy', 'rest': '30', 'qos': 'on', 'app': 'Debug',
            'release file': "the release's plain file", 'cores': '2-7', 'room': '2,048 tokens',
            'pass before': 'after a start-up run', 'cooling': 'waited', 'prompt version': 'one',
            'first token clock': "llama.cpp's own program and timed", 'weight cache': 'in place',
            'gpu library': 'static-source', 'gpu programs': 'compiled', 'over budget': 'no',
            'reply flags': 'the reply repeats itself', 'stamp': 'v1', 'runner': "today's programs", 'prompt clock early': 'no',
            'system': 'Android 16 (2026-08-05)', 'system build': 'BP4A.1'})
        self.assertEqual(set(a), FACTS)
        self.assertEqual(set(b), FACTS)
        self.assertEqual(a['runner'], b['runner'])
        self.assertEqual((b['stamp'], b['prompt clock early']), ('v2', 'yes'))
        for name in FACTS - {'runner'}:
            with self.subTest(name=name):
                self.assertNotEqual(a[name], b[name])
                if name not in (*sw.DEFAULTS, 'stamp', 'prompt clock early', 'system'):
                    self.assertNotIn(name, missing)
        self.assertEqual(b['over budget'], 'yes')
        self.assertEqual(b['weight cache'], 'anew')
        self.assertEqual(self.one(prompt_version='')['way']['prompt version'], watch.prompt_word(''))

    def test_live_rules_and_stamp(self):
        stamp = '+'.join(['z', 'a', 'a', 'two-pass', 'threads-4', 'chat-ctx-2048',
                          'cpu-weight-cache', *sorted(sw.SILENT_STAMPS)])
        with patch.dict(sw.DEFAULTS, rest='99'), patch.object(sw, 'way', wraps=sw.way) as original:
            facts = self.one(context_tokens=2048, harness_stamp=stamp,
                             run_settings='threads=4; ubatch=256; batch=32; flash=on; poll=1; thinking=off')['way']
            original.assert_called()
            self.assertEqual(facts['rest'], '99')
            self.assertEqual(facts['stamp'], 'a+z')
            self.assertFalse(set(facts) - FACTS)
        self.assertEqual(self.one(harness_stamp='threads-4')['way']['stamp'], 'threads-4')
        self.assertEqual(self.one(harness_stamp='+'.join(sw.SILENT_STAMPS))['way']['stamp'], 'none')

    def test_same_system_matches_same_way(self):
        # Allow a speed comparison only when same_way.same_system returns yes.
        rows = [dict(platform=p, os_version=v, **more) for p, v, more in (
            ('android', 'Android 16', {'security_patch': '2026-08-05'}),
            ('android', 'Android 16', {'security_patch': '2026-08-05', 'os_build': 'BP4A.1'}),
            ('android', 'Android 16', {'security_patch': '2026-08-05', 'os_build': 'BP4A.2'}),
            ('android', 'Android 16', {'security_patch': '2026-09-05', 'os_build': 'BP4A.1'}), ('android', 'Android 16', {}),
            ('windows', 'Microsoft Windows 11 Home 10.0.26200.9711', {}), ('windows', 'Microsoft Windows 11 Home 10.0.26300.10251', {}),
            ('windows', 'Windows 11 10.0.26300', {}), ('ios', '27.2', {}), ('ios', '27.2', {'os_build': '24B5099f'}),
            ('ios', '27.0', {'os_build': '24A437'}), ('mac', 'Version 27.0 (Build 26A100)', {}), ('linux', '6.8.0-155-generic', {}), ('linux', '', {}))]
        rows = [row(campaign=f'results/raw/set{i}', **r) for i, r in enumerate(rows)]
        facts = [way.system(sw.system_of([r])) for r in rows]
        for a, x in zip(rows, facts):
            for b, y in zip(rows, facts):
                if a is not b:
                    alike = 'unknown' not in (x['system'], y['system']) and all(x[k] == y[k] for k in x.keys() & y.keys())
                    self.assertEqual(alike, sw.same_system(a, b) == 'yes', (x, y))
        self.assertEqual(facts[1], {'system': 'Android 16 (2026-08-05)', 'system build': 'BP4A.1'})
        self.assertEqual(facts[6], {'system': 'Windows 10.0.26300.10251'})
        self.assertEqual(way.system(sw.system_of(rows[5:7])), {'system': 'unknown'})      # two systems in one number
        self.assertEqual(self.one(**{k: rows[6][k] for k in ('platform', 'os_version')})['way']['system'], 'Windows 10.0.26300.10251')

    def test_how_many_times_a_launch_did_the_task(self):
        # The counted pass came after a full one in both; peak memory and heat are of four passes or of five.
        four, five = (self.one(pass_state='after a full pass', harness_stamp='v1+' + k)['way'] for k in ('four-pass', 'five-pass'))
        self.assertEqual([four['stamp'], five['stamp']], ['four-pass+v1', 'five-pass+v1'])
        self.assertEqual(four['pass before'], five['pass before'])
        self.assertEqual(self.one(pass_state='after a full pass', harness_stamp='v1+two-pass')['way']['stamp'], 'v1')

    def test_builds(self):
        self.assertEqual(self.one()['builds'], [])
        self.assertEqual(self.one(engine_artifact='a')['builds'], ['a'])
        self.assertNotIn('builds', self.one(platform='mac', runtime='litert-lm',
                         campaign='results/raw/2026-10-12-dashboard-v1-m4max-mac',
                         engine_artifact='CLiteRTLM_mac.xcframework.zip@v0.18.0'))

    def test_exclusions(self):
        self.assertNotIn('out', self.one())
        self.assertIn('*', self.one(first_ever=True)['out'])
        memory = self.one(platform='mac', runtime='litert-lm', task='native-benchmark-1024x256',
                          cold_run=False, mem_footprint_peak_mb=200)['out']
        self.assertEqual(set(memory), {'memory_mb'})
        self.assertIn('repetition', self.one(bench_pass='mean of repetitions')['out']['*'])
        for flag in ('engine-part-of-another-build-b123', 'engine-part-not-said'):
            bad = self.one(run_flags=flag + ',reply-loop')
            self.assertIn('library', bad['out']['*'])
            self.assertEqual(bad['way']['reply flags'], 'the reply repeats itself')

    def test_side_files_must_be_objects(self):
        folder = self.root / 'set'
        folder.mkdir()
        (folder / 'SESSION.json').write_text('[]')
        (folder / 'reply_fell.json').write_text('null')
        with self.subTest(file='SESSION.json'):
            self.assertEqual(way.of_records(folder, []), {})
            self.assertTrue(way.dashboard.session_admitted(str(folder)))
        with self.subTest(file='reply_fell.json'):
            self.assertEqual(way.build_summary.reply_fell_of(str(folder / 'r.json'), row()), [])

    def test_origins(self):
        (self.root / 'set').mkdir()
        (self.root / 'set/SESSION.json').write_text('{"admitted":false}')
        r = self.one(source='results/raw/set/llama.cpp_m_short-chat__beside.json',
                     device='SM-S942U1 (DDP m1q-36)')
        for k in ('lab', 'refused', 'guest'):
            self.assertIs(r[k], True)
        self.assertTrue(self.one(device='another (DDP other)')['lab'])
        self.assertEqual(set(self.one(campaign='elsewhere', beside='two-prompts')), {'way', 'builds'})
        self.assertTrue(self.one(campaign='elsewhere', session_rejected='withdrawn')['refused'])

    def test_addresses_and_passes(self):
        source = str(self.root / 'session/items.jsonl.attempt1')
        rows = [row(source=source, source_record='line:4', counted_pass=2, launch_pass=n,
                    cold_run=n == 1, engine_artifact=artifact) for n, artifact in [(1, 'z'), (2, 'a')]]
        rows.append(row(source=source, source_record='unique', engine_artifact='b'))
        output = way.of_records(self.root, iter(rows))
        self.assertEqual(set(output), {'session/items.attempt1#line:4', 'session/items.attempt1#unique'})
        self.assertEqual(output['session/items.attempt1#line:4']['builds'], ['a', 'z'])
        self.assertEqual(output['session/items.attempt1#unique']['builds'], ['b'])
        self.assertIs(rows[0]['cold_run'], True)
        self.assertEqual(way.of_records(self.root, []), {})

    def test_split_launch(self):
        rows = [row(source='set/r.jsonl', source_record=str(n), platform='windows',
                    runtime='llama.cpp-gpu', launch_pass=n, counted_pass=5, cold_run=n == 1,
                    run_settings='program=server', ttft_how='estimate' if n == 5 else 'timed')
                for n in range(1, 6)]
        output = way.of_records(self.root, rows)
        self.assertEqual(len(output), 5)
        for item in output.values():
            self.assertEqual(item['way']['program'], 'server')
            self.assertEqual(item['way']['pass before'], 'after a full pass')
            self.assertNotIn('estimate', item['way']['first token clock'])

    def test_reader_ids(self):
        from next.read import Files, lists_api, one, records
        from next.read.measure import Public
        files = Files(lists_api.index(None))
        files.program = Public(self.root)
        sample = dict(runtime='llama.cpp', task='short-chat', metrics={'decodeTps': 10})
        (self.root / 'r.json').write_text(json.dumps(dict(sample, id='a')))
        (self.root / 'r.jsonl.attempt1').write_text(json.dumps(dict(sample, id='b')))
        (self.root / 's.jsonl').write_text(json.dumps(sample))
        found = [one(*args, files, self.root)['id'] for args in records(self.root, [])]
        items = [row(source='r.json'), row(source='r.jsonl.attempt1', source_record='b'),
                 row(source='s.jsonl', source_record='line:1')]
        self.assertCountEqual(way.of_records(self.root, items), found)


# Only the new side uses joined records. The reference is the unmodified
# public point_of -> fill_in -> why_not pipeline, checked against own-past.
def joined(rows, evidence, regime):
    launches = list(way._launches(rows))
    def counts(r):
        return board._counts(r) and (r['cold_run'] == 'False') == (regime == 'warm')
    pool = [g for g in launches if any(map(counts, g))]
    if not pool:  # own_past includes even sets without a usable speed
        pool = [g for g in launches if any(r['first_ever'] != 'True' for r in g)] or launches
    values, out = defaultdict(set), {}
    for group in pool:
        for r in group:
            item = evidence[way.record_id(RAW, r)]
            for k, v in item['way'].items():
                values[k].add(v)
            for k, v in item.get('out', {}).items():
                out.setdefault(k, v)
    return {k: ' and '.join(sorted(v)) for k, v in values.items()}, out


def points(runs, evidence):
    before, after = [], {}
    for run, rows in runs.items():
        rows = board.program_rows(rows)
        p = dict(watch.point_of(rows), run=run)
        before.append(p)
        facts, out = joined(rows, evidence, p['regime'])
        # Hold everything outside this adapter constant, including the
        # settings and the token medians of the old set, BEFORE fill_in.
        raw = p['way']
        settings = {k: v for k, v in {**sw.DEFAULTS, **raw}.items()
                    if k not in way.NAMES and k not in sw.NOTED and
                    k not in ('Windows package', 'prompt', 'reply', 'picked')}
        after[run] = (raw.copy(), {**facts, **settings}, out)
    before.sort(key=lambda p: (p['captured'] or '', p['run']))
    sw.fill_in(before)
    return [(p, *after[p['run']]) for p in before]


def cuts(a, b):
    # Record GPU library changes as notes. Changes to other GPU programs affect only memory comparisons.
    _, x, left, _ = a
    _, y, right, _ = b
    different = {k for k in left.keys() & right.keys()
                 if k != 'gpu library' and left[k] != right[k]}
    p, q = x.get('prompt'), y.get('prompt')
    if p and q and abs(p - q) > max(2, min(p, q) / 100):
        different.add('prompt_tokens')
    r, s = x.get('reply'), y.get('reply')
    long = r and s and max(r[0], s[0]) > 2 * min(r[0], s[0])
    return different, long


def detail(name, a, b):
    def value(side):
        if name == 'prompt_tokens':
            return side[1]['prompt']
        if name == 'reply_tokens':
            return side[1]['reply'][0]
        return side[2].get(name)
    return f"{name} = {value(a) or '(missing)'} -> {value(b) or '(missing)'}"


def explain(a, b, metric, diff, reason):
    """Accept a residual only with a witness for the corresponding old rule."""
    old, x, left, _ = a
    new, y, right, _ = b
    memory = metric.startswith('mem')
    if diff:  # The legacy comparison permits this pair.
        special = []
        for k in sorted(diff):
            name = {'first token clock': 'first token', 'over budget': 'reply',
                    'pass before': 'state'}.get(k, k)
            if metric not in sw.ONLY.get(name, (metric,)):
                assert sw.differ(name, x.get(name, sw.DEFAULTS.get(name)),
                                 y.get(name, sw.DEFAULTS.get(name))), (name, old, new)
                special.append('ONLY')
            elif memory and name in ('state', 'rest', 'thinking'):
                special.append('memory')
            elif name == 'thinking' and not sw.thinks_unlike(x.get(name), y.get(name),
                                                            x.get('prompt'), y.get('prompt')):
                special.append('thinking')
            elif name == 'stamp' and metric not in sw.OF_THE_PROMPT and (
                    set(left[k].split('+')) ^ set(right[k].split('+'))) == {'prompt-clock-early'}:
                special.append('early clock')
            else:
                raise AssertionError((k, metric, old['run'], new['run'], left, right, reason))
        kind = ' + '.join(sorted(set(special)))
        return kind, ' | '.join(detail(k, a, b) for k in sorted(diff))

    # The old pair was cut, despite no difference in shared facts.
    one, two = old['way'], new['way']
    borrowed = [k for k in sw.KEPT if (k not in x or k not in y)
                and sw.differ(k, one.get(k), two.get(k))]
    if borrowed:
        return 'fill_in', ' | '.join(
            f"{k} = {x.get(k, '(missing)')} -> {y.get(k, '(missing)')} (filled {one[k]} -> {two[k]})"
            for k in borrowed)
    if sw.reply_changes(old, new) and left.get('reply flags') != right.get('reply flags'):
        return 'reply flags', detail('reply flags', a, b)
    if not memory and old['regime'] != new['regime']:
        return 'regime', f"regime = {old['regime']} -> {new['regime']}"
    if not memory and sw.thinks_unlike(x.get('thinking'), y.get('thinking'),
                                       x.get('prompt'), y.get('prompt')):
        return 'thinking', detail('thinking', a, b)
    if sw.stamp_words(old['harness'], new['harness']) and left.get('stamp') == right.get('stamp'):
        assert not sw.stamp_words(old['harness'], new['harness'], sw.TOLD)
        return 'covered stamp', f"stamp = {old['harness']} -> {new['harness']}"
    raise AssertionError((metric, old['run'], new['run'], left, right, reason))


def signature(point):
    return json.dumps({k: v for k, v in point.items() if k not in ('captured', 'began', 'run')},
                      sort_keys=True)


def differences(cell, runs, index, doc, counts):
    ids = [p['run'] for p, *_ in runs]
    assert ids == index['runs']
    frozen = {(i, n, m): doc['reasons'][why]
              for n, lo, hi, group, why in index['no']
              for i in range(lo, hi + 1) for m in doc['metrics'][group]}
    # Cache equal old comparisons just as own_past does. The joined facts
    # still have to be compared for every pair, including equal old points.
    signatures = [signature(p) for p, *_ in runs]
    original = [dict(p, way=raw) for p, raw, *_ in runs]
    unfilled = list(map(signature, original))
    seen = {}

    def reasons(key, old, new):
        if key not in seen:
            seen[key] = {m: sw.why_not(old, new, m) for m in sw.METRICS}
        return seen[key]

    for n, b in enumerate(runs):
        for i, a in enumerate(runs[:n]):
            counts['pairs'] += 1
            verdicts = reasons((signatures[i], signatures[n]), a[0], b[0])
            for m, why in verdicts.items():
                assert frozen.get((i, n, m), '') == why, (cell, i, n, m, why)
            if not sw.same_file(a[0], b[0]):
                continue
            counts['same file'] += 1
            common, long = cuts(a, b)
            grouped = defaultdict(list)
            for m, reason in verdicts.items():
                # A note keeps the two numbers comparable (link_previous).
                old = not reason or reason.startswith(sw.NOT_CALLED)
                diff = common.copy()
                diff.discard('runner')       # another program that measured: the watch cuts a series there, these pages do not
                if not m.startswith('mem'):
                    diff.discard('gpu programs')
                if m == 'decode_tps' and long:
                    diff.add('reply_tokens')
                measure = 'memory_mb' if m == 'mem_peak_mb' else m
                out = [o.get('*') or o.get(measure) for o in (a[3], b[3])]
                alike = not diff
                allowed = alike and not any(out)
                counts['decisions'] += 1
                counts['old alike'] += old
                counts['noted'] += reason.startswith(sw.NOT_CALLED)
                counts['facts differ'] += old != alike
                counts['with out differ'] += old != allowed
                if old == alike == allowed:
                    continue
                if old != alike:
                    kind, what = explain(a, b, m, diff, reason)
                    if kind == 'fill_in':
                        # Reverting only borrowed fields must remove the barrier.
                        why = reasons((unfilled[i], unfilled[n]), original[i], original[n])[m]
                        assert not why or why.startswith(sw.NOT_CALLED), why
                else:
                    kind, what = 'out', ''
                if any(out):
                    what += (' | ' if what else '') + "out = " + ' -> '.join(v or '(none)' for v in out)
                status = tuple('alike' if v else 'apart' for v in (old, alike, allowed))
                grouped[kind, status, what, '' if old else reason].append(measure)
            if grouped:
                counts['listed pairs'] += 1
                platform, device, runtime, model, task = cell
                def file(p):
                    return ','.join(p['sha256'] or p['files']) or '(not recorded)'
                identity = (platform, device, board.place(platform, runtime), model, task,
                            runtime, file(a[0]), file(b[0]), ids[i], ids[n])
                for (kind, status, what, reason), measures in grouped.items():
                    counts['listed decisions'] += len(measures)
                    yield kind, (*identity, ','.join(measures), *status, what, reason)


REASONS = {
    'fill_in': 'The old rule borrows a missing program from a later set, whereas next/watch.py compares only stated programs.',
    'ONLY': 'The same_way.ONLY table limits this fact to other measures, while next/watch.py has no such limit for it.',
    'memory': 'The old memory rule ignores pass state, rest and thinking.',
    'ONLY + memory': 'For memory the old rule ignores both the first token clock and what ran before the pass.',
    'early clock': 'The old rule silences prompt-clock-early for decode and memory only.',
    'covered stamp': 'The old rule can compare a stamp suffix again when the fact covering it did not change.',
    'reply flags': 'The old rule treats an absent warning as distinct from a reported one.',
    'thinking': 'The old rule checks thinking only when prompt lengths change and can compare an explicit on to silence.',
    'regime': 'The old rule separately checks which pass counted even with no shared state difference.',
    'out': 'The old own-past index tests measurement facts before the separate cache and memory exclusions.',
}


def audit(rows, evidence):
    doc = json.loads((SUMMARY / 'own-past.json').read_text())
    cells = defaultdict(lambda: defaultdict(list))
    for r in bench_common.in_cells(rows):
        if not watch.is_beside_capture(r['platform'], r['runtime'], r['model_id'], r['task'], r['source']):
            key = tuple(r[k] for k in sw.CELL)
            cells[key][Path(r['campaign']).name].append(r)
    assert sorted(cells) == [tuple(c[k] for k in sw.CELL) for c in doc['cells']]
    counts = Counter(cells=len(cells))
    groups = defaultdict(list)
    for cell, index in zip(sorted(cells), doc['cells']):
        runs = points(cells[cell], evidence)
        counts['points'] += len(runs)
        for kind, line in differences(cell, runs, index, doc, counts):
            groups[kind].append(line)

    stream = io.StringIO()
    writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
    writer.writerow('kind kind_pairs kind_decisions platform device processor model task runtime old_file new_file '
                    'old_set new_set measures today facts with_out differences old_reason explanation'.split())
    for kind, lines in sorted(groups.items()):
        pairs = len({line[:10] for line in lines})
        total = sum(1 + line[10].count(',') for line in lines)
        print(f'{kind}  {pairs} pairs  {total} decisions')
        for i, line in enumerate(sorted(lines)):
            writer.writerow((kind, pairs, total, *line, REASONS[kind] if not i else ''))
    print(dict(counts))
    return stream.getvalue(), counts


class Repository(unittest.TestCase):
    @unittest.skipUnless(rows_of_the_day(), OF_THE_DAY)
    def test_all_records_and_pairs(self):
        start = time.monotonic()
        with (SUMMARY / 'device-runs.csv').open(newline='') as f:
            rows = list(csv.DictReader(f))
        evidence = way.of_records(RAW, rows)
        print(f'\n{len(rows)} rows, {len(evidence)} records in {time.monotonic() - start:.2f}s', flush=True)
        self.assertEqual(len(rows), 30282)
        self.assertEqual(len(evidence), 28618)
        self.assertEqual(set(evidence), {way.record_id(RAW, r) for r in rows})
        for item in evidence.values():
            self.assertFalse(item.keys() - {'way', 'builds', 'false_stamp', 'out', 'guest', 'refused', 'lab'})
            self.assertNotEqual('builds' in item, item.get('false_stamp', False))
            self.assertTrue(all(v and isinstance(v, str) for v in item['way'].values()))
            if 'builds' in item:
                self.assertEqual(item['builds'], sorted(set(item['builds'])))
        told = Counter(k for item in evidence.values() for k in item['way'])
        self.assertEqual(set(told), FACTS)
        self.assertEqual({r['way']['gpu programs'] for r in evidence.values()
                          if 'gpu programs' in r['way']}, {'unknown'})
        print(f'{len(told)} fact names, {sum(told.values())} values')
        print('fields', sorted(Counter(k for item in evidence.values() for k in item).items()), flush=True)
        result, counts = audit(rows, evidence)
        self.assertEqual(counts['pairs'], 172358)
        self.assertEqual(counts['same file'], 164074)
        self.assertEqual(counts['decisions'], 656296)
        path = OUT / 'alike.tsv'
        if WRITE:
            temp = path.with_suffix('.tmp')
            temp.write_text(result, encoding='utf-8')
            temp.replace(path)
        if path.exists():
            self.assertEqual(path.read_bytes(), result.encode('utf-8'))


WRITE = __name__ == '__main__' and '--write' in sys.argv
if __name__ == "__main__":
    if WRITE:
        sys.argv.remove('--write')
    unittest.main()
