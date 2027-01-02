"""Exercise the published table, including the data the page actually reads."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
NEXT = HERE.parent
sys.path.insert(0, str(NEXT.parent))
from next import make

M4, M5 = 'Mac16,9', 'Mac17,14'
LABEL = 'Mac Studio (M5 Max)'
TAGS = {M4: 'cedar', M5: 'birch'}
LONG, SHORT = 'native-benchmark-1024x256', 'native-benchmark-20x128'
LITE, LLAMA, MLX = 'litert-lm', 'llama.cpp', 'mlx-swift'
DECODE = 'decode_tps'
ALTERNATE = 'ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a'
FILES = ('view.json', 'pairs.json', 'watch.json', 'inputs.json', 'index.html')


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding='utf-8')


def records(folder, machine, edge=False, context=False):
    # Each runtime in fixtures/two_macs/mac.json has four measured passes
    # stored in one record. Keep the device, model and timings as starting values.
    seeds = json.loads((HERE / 'fixtures/two_macs/mac.json').read_bytes())
    seeds = {r['runtime']: r for r in seeds}
    tag = TAGS[machine]
    sources = set()

    def launch(session, name, rt, minute, *, cpu=False, short=False, gain=1,
               version=None, refused=False, failed=False, alternate=False, hour=15):
        r = copy.deepcopy(seeds[MLX if rt == 'executorch' else rt])
        r['runtime'] = rt
        r['device']['modelIdentifier'] = machine
        r['id'] += '-' + tag + '-' + name
        r['timestamp'] = f'2026-12-29T{hour:02}:{minute:02}:00Z'
        r['processor'] = 'cpu' if cpu else 'gpu'
        if version:
            r['engineVersion'] = version
        if refused:
            r['refused'] = True
        if failed:
            r['status'] = 'failed'
        if alternate:
            r['model'] = dict(sha256=ALTERNATE, id='unsloth/Qwen3-0.6B-GGUF',
                              hfRepoId='unsloth/Qwen3-0.6B-GGUF', primaryFile='Qwen3-0.6B-Q4_K_M.gguf')
            r['modelRevision'] = 'f2d6f9ca53a254cc379437c49e4b2eb447f779df'
        if rt == 'executorch':
            repo = 'mlboydaisuke/edge-llm-bench-executorch'
            path = 'Qwen3-0.6B/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte'
            r['model'] = dict(id=repo + '/' + path, hfRepoId=repo, primaryFile=path,
                              sha256='2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3')
            r['modelRevision'] = 'fcacbc3037230a48d8bc9eef0a4534d4669b8d1e'
        if cpu or short:
            r['passes'] = r['passes'][1:]  # later replies suffice here
        if context and rt == LITE:
            r['metrics']['contextTokensConfigured'] = 2304
        if short:
            r['task'] = SHORT
            r['metrics'].update(promptTokenCount=20, generatedTokenCount=128)
        factor = gain * (0.32 if cpu else 1)
        if machine == M5:
            factor *= 1.6 * (1.21 if rt == LLAMA else 1)
        for p in r['passes']:
            p['decodeTokensPerSecond'] *= factor
            p['promptTokensPerSecond'] *= factor
            p['firstTokenLatencyMS'] *= (20 / 1024 if short else 1) / factor
            if short and rt == LITE:
                t = p['firstTokenLatencyMS']
                p.update(ttftHow='estimate', ttft_least_ms=t * .88, ttft_most_ms=t * 1.12)
        source = f'2026-12-29-{session}/{tag}-{name}.jsonl'
        write(folder / source, json.dumps(r) + '\n')
        sources.add(source)

    if context:
        launch('gpu-short', 'gpu-short-lite', LITE, 10, short=True)
        launch('gpu-short', 'gpu-short-llama', LLAMA, 12, short=True)
        return sources

    for cpu in (False, True):
        for short in (False, True):
            session = ('cpu' if cpu else 'gpu') + ('-short' if short else '-long')
            launch(session, session + '-lite', LITE, 10, cpu=cpu, short=short)
            if not cpu:
                launch(session, session + '-mlx', MLX, 11, short=short)
            if short:
                launch(session, session + '-llama', LLAMA, 12, cpu=cpu, short=True)
                continue
            # Interleaved releases give watch enough evidence for a real change.
            for i in range(3):
                launch(session, f'{session}-old-{i}', LLAMA, 12 + 2*i, cpu=cpu,
                       version='b13367', gain=1.35 if cpu else .75)
                launch(session, f'{session}-new-{i}', LLAMA, 13 + 2*i, cpu=cpu)
    launch('check', 'check', LITE, 25, gain=1.12, refused=machine == M4)
    launch('broken', 'broken', LLAMA, 26, failed=True)
    if machine == M5:
        launch('extra', 'extra-file', LLAMA, 30, short=True, alternate=True, gain=.90, version='b13369')
        launch('extra', 'extra-runtime', 'executorch', 31, short=True, cpu=True, version='v1.6.0')
        if edge:
            launch('cpu-short', 'early', LLAMA, 58, cpu=True, short=True, hour=11, failed=True)
    return sources


def legacy_imports(root):
    # Even records with embedded passes import modules from scripts/.
    # If the checkout lacks those modules, provide stubs that fail if the
    # reader calls a legacy CSV or leaderboard calculation.
    scripts = root / 'scripts'
    names = {
        'bench_common': 'of_sessions_that_count',
        'build_summary': 'as_csv_row',
        'render_leaderboard': '_release_numbers _first_steps _cooled_lists _launches_of_sets '
                              '_first_runs _last_runs _revisions load arm_row _raw_file',
        'validate_cells': 'sampler_of',
        'parsers': 'cut_aggregated _work_window RE_BENCHMARK_INFO RE_AGGREGATED_BENCHMARK_INFO',
        'cpu_library': 'of_log', 'stored_reply': 'one_word',
    }
    for module in 'prompt_clock regression_rule regression_watch render_dashboard run_flags same_way'.split():
        names[module] = ''
    for module, attrs in names.items():
        code = 'def unused(*a, **kw): raise AssertionError("legacy calculation requested")\n'
        code += ''.join(f'{name} = unused\n' for name in attrs.split())
        if module == 'build_summary':
            code += """from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
def record_paths(roots):
    return [str(p) for root in roots for p in root.rglob('*.jsonl')]
class device_system:
    def build_of(dev, path): return dev.get('systemBuild')
"""
        write(scripts / (module + '.py'), code)


def configure(root):
    lists = root / 'lists'
    shutil.copytree(NEXT / 'lists', lists)
    # The shipped lists may hold lines for the second Mac, and they are counted again every day. Here it has only those that this test writes.
    def names(line):
        machine = json.loads(line).get('machine')
        return machine if isinstance(machine, list) else [machine]
    for path in lists.rglob('*.jsonl'):
        kept = [line for line in path.read_text(encoding='utf-8').splitlines()
                if path.name == 'machines.jsonl' or not line.strip() or M5 not in names(line)]
        write(path, '\n'.join(kept) + '\n')
    files = [json.loads(line) for line in (lists / 'files.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    for r in files:
        if 'first_on' in r: r['first_on'] = [x for x in r['first_on'] if x.get('machine') != M5]
    write(lists / 'files.jsonl', '\n'.join(json.dumps(r, ensure_ascii=False) for r in files) + '\n')
    # Run an unchanged copy with an empty default list layer. Otherwise
    # --lists overwrites the M4 value but keeps its original position.
    code = root / 'next'
    code.mkdir()
    for path in NEXT.glob('*.py'):
        if not path.name.startswith('test_'):
            shutil.copyfile(path, code / path.name)
    for name in ('read', 'check', 'page'):
        shutil.copytree(NEXT / name, code / name, ignore=shutil.ignore_patterns('__pycache__', 'samples'))
    (code / 'lists').mkdir()
    # The reader and checker need their fixed limits even with no default overlay entries.
    shutil.copyfile(lists / 'launch_limits.json', code / 'lists/launch_limits.json')
    # Copy the first Mac's settings to the second, replacing any existing entry.
    # Remove the behind links so the test treats the two machines independently.
    # Every machine is shown here, so both views start with the same machines. Other lists name the hidden ones too.
    lines = (lists / 'machines.jsonl').read_text(encoding='utf-8').splitlines()
    machines = [{k: v for k, v in r.items() if k not in ('behind', 'public')} for r in map(json.loads, lines)
                if r['id'] != M5]
    lines = [json.dumps(r) for r in machines]
    write(root / 'one_mac.jsonl', '\n'.join(lines) + '\n')
    ids = [json.loads(line)['id'] for line in lines]
    index = ids.index(M4)
    mac = dict(json.loads(lines[index]), id=M5, label=LABEL, also=[LABEL, 'm5max'], about='M5 Max')
    lines.insert(index, json.dumps(mac))
    write(lists / 'machines.jsonl', '\n'.join(lines) + '\n')
    # Give the second Mac its own variability thresholds in swings.jsonl.
    # Without a local place limit, watch can use the largest threshold for that processor across machines.
    # Changing the first Mac's threshold must leave the second Mac's results unchanged.
    swings = (lists / 'swings.jsonl').read_text(encoding='utf-8').splitlines()
    own = [json.dumps(dict(r, id=r['id'].replace(M4, M5), machine=M5))
           for r in map(json.loads, filter(None, swings)) if r.get('machine') == M4]
    write(lists / 'swings.jsonl', '\n'.join(swings + own) + '\n')
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    env.pop('BENCH_MINE', None)
    env.setdefault('BENCH_SOURCE', str(NEXT.parent))
    if not (Path(env['BENCH_SOURCE']) / 'scripts/build_summary.py').is_file():
        legacy_imports(root)
        env['BENCH_SOURCE'] = str(root)
    return env


def build(root, env, case, machines, **options):
    folder, out = root / case / 'records', root / case / 'table'
    sources = {m: records(folder, m, **options) for m in machines}
    run = subprocess.run([sys.executable, '-B', 'next/make.py', '--records', str(folder),
                          '--out', str(out), '--lists', str(root / 'lists'),
                          '--made-at', '2026-12-30T00:00:00Z'],
                         cwd=root, env=env, capture_output=True, encoding='utf-8')
    if run.returncode:
        errors = [line for line in run.stderr.splitlines() if not line.startswith('read_lists.read:')]
        detail = '\n'.join(errors[-4:]) or run.stderr[-650:] or run.stdout[-500:]
        raise AssertionError(f'{case}: make exited {run.returncode}\n{detail}')
    return out, sources


def change(root, name, key, **edits):
    path = root / 'lists' / (name + '.jsonl')
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    next(r for r in rows if r['id'] == key).update(edits)
    write(path, ''.join(json.dumps(r) + '\n' for r in rows))


def cases(root, env):
    both = [M4, M5]
    yield 'both', build(root, env, 'both', both)
    change(root, 'options', 'orders', value=True)
    yield 'ordered', build(root, env, 'ordered', both)
    change(root, 'options', 'orders', value=False)
    yield 'old', build(root, env, 'old', [M4])
    yield 'new', build(root, env, 'new', [M5])
    # Change just one M4 place limit. The M5 has a line of its own: if watch borrows M4's,
    # even a clean +33% speedup will no longer look significant.
    change(root, 'swings', 'place Mac16,9 gpu long llama.cpp decode_tps', percent=90)
    yield 'swing', build(root, env, 'swing', [M5])
    change(root, 'swings', 'place Mac16,9 gpu long llama.cpp decode_tps', percent=4.0)
    # The outside control has neither the new machine line nor its records.
    machines = root / 'lists/machines.jsonl'
    with_m5 = machines.read_bytes()
    shutil.copyfile(root / 'one_mac.jsonl', machines)
    yield 'baseline', build(root, env, 'baseline', [M4])
    machines.write_bytes(with_m5)
    change(root, 'machines', M5, public=False)
    yield 'outside', build(root, env, 'outside', both)
    change(root, 'options', 'inside', value=True)
    yield 'inside', build(root, env, 'inside', both)
    yield 'edge', build(root, env, 'edge', both, edge=True)
    shutil.copyfile(NEXT / 'lists/options.jsonl', root / 'lists/options.jsonl')
    change(root, 'machines', M5, public=True)


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def same(left, right, path):
    """Report one precise difference, even for large nested page entries."""
    if type(left) is type(right) and left == right:
        return
    if isinstance(left, dict) and isinstance(right, dict):
        require(left.keys() == right.keys(), f'{path}: different keys {left.keys() ^ right.keys()}')
        for k in left:
            same(left[k], right[k], f'{path}.{k}')
    elif isinstance(left, list) and isinstance(right, list):
        require(len(left) == len(right), f'{path}: {len(left)} entries vs {len(right)}')
        for j, (a, b) in enumerate(zip(left, right)):
            same(a, b, f'{path}[{j}]')
    else:
        raise AssertionError(f'{path}: {str(left)[:160]} vs {str(right)[:160]}')


def quantity(path):
    # Exceptions for *literals*, not a list of reference fields. Never
    # exempt a whole subtree. In particular bool is not an integer ID.
    return (path in {
        'numbers.*.passes', 'numbers.*.records', 'numbers.*.runs',
        'numbers.*.context', 'numbers.*.reply_tokens', 'numbers.*.conditions.bits',
        'numbers.*.order[]', 'left_out[].launches', 'kept_beside[].launches',
        'kept_beside[].numbers', 'rows[].coverage.day[]',
        'pairs[].factor', 'pairs[].width', 'watch.pairs[].days[]', 'watch.again[].nights',
        'watch.pairs[].spread_n', 'watch.pairs[].spread', 'watch.pairs[].pct',
        'changes[].percent', 'watch.changes[].percent',
    } or re.fullmatch(r'numbers\.\*\.values\.[^.]+\.(v|low|high|passes|runs)', path))


class Result:
    def __init__(self, out, sources):
        self.raw = {name: (out / name).read_bytes() for name in FILES}
        self.view, self.pairs, self.watch, self.inputs = (json.loads(self.raw[k]) for k in FILES[:-1])
        match = re.search(rb'<script type="application/json" id="view">(.*?)</script>',
                          self.raw['index.html'], re.S)
        require(match, 'missing embedded view')
        self.page = make.unfolded(json.loads(match[1]))
        self.sources = {s: m for m, paths in sources.items() for s in paths}
        self.projections = {}
        self.rows = {r['id']: r['machine'] for r in self.view['rows']}
        self.owner = {int(i): self.origin(n) for i, n in self.view['numbers'].items()}

    def origin(self, entry):
        # Independent of the cell/row claiming this number. Number sources
        # are links; inputs use the same path relative to the records root.
        return self.sources['/'.join(entry['source'].split('/')[-2:])]

    def project(self, target):
        """Check all references and keep one machine in publication order."""
        if target in self.projections:
            return self.projections[target]
        # IDs are allocated in table order. JSON serializes the dictionary
        # keys lexically ("10" before "2"), so use their numeric order.
        local = {}
        for m in TAGS:
            ids = sorted(i for i, owner in self.owner.items() if owner == m)
            local.update({i: j for j, i in enumerate(ids, 1)})
        omit = object()

        def walk(x, path, owner=None):
            if isinstance(x, list):
                return [item for child in x if (item := walk(child, path + '[]', owner)) is not omit]
            if isinstance(x, dict):
                if path == 'numbers':
                    return {str(local[int(k)]): walk(n, 'numbers.*', self.owner[int(k)])
                            for k, n in x.items() if self.owner[int(k)] == target}
                # Establish ownership at the record boundary. A nested
                # machine, row or source cannot override an existing owner.
                anchors = []
                if 'machine' in x:
                    anchors.append(x['machine'])
                if 'row' in x:
                    anchors.append(self.rows[x['row']])
                if path == 'machines[]':
                    anchors.append(x['id'])
                if path in ('inputs[]', 'left_out[]', 'kept_beside[]', 'numbers.*'):
                    anchors.append(self.origin(x))
                if anchors:
                    owner = owner or anchors[0]
                    require(all(a == owner for a in anchors), f'{path}: {owner} vs {anchors}')
                    if owner != target:
                        return omit
                result = {}
                for k, child in x.items():
                    key = walk(k, path + '.<key>', owner) if owner else k
                    value = walk(child, (path + '.' if path else '') + k, owner)
                    if value is not omit:
                        result[key] = value
                return result
            if owner and isinstance(x, str):
                if x in self.rows:
                    require(self.rows[x] == owner, f'{path}: foreign row {x} on {owner}')
                for m, tag in TAGS.items():
                    if m != owner:
                        require(m not in x and tag + '-' not in x, f'{path}: {owner} names {x[:100]}')
            numeric = type(x) is int or (isinstance(x, str) and x.isdecimal())
            if owner and numeric and not quantity(path):
                i = int(x)
                require(self.owner.get(i) == owner,
                        f'{path}: {owner} refers to #{i} of {self.owner.get(i)}')
                return str(local[i]) if isinstance(x, str) else local[i]
            return x

        # The global runtime selector and aggregate counters have no one
        # owner. Check them separately. "new" indexes changes, not numbers.
        doc = walk(dict(self.view, watch=self.watch, pairs=self.pairs, inputs=self.inputs), '')
        for field in ('compared', 'unordered', 'compares', 'withheld_of'):
            doc.pop(field, None)
        del doc['watch']['meta'], doc['watch']['new']
        self.projections[target] = doc
        return doc

    def check_references(self, expected):
        for label, data in [('table', self.view), ('page', self.page)]:
            # Rows and catalog must both preserve machine order, with
            # no second block of the first Mac after the next one.
            order = []
            for row in data['rows']:
                if not order or order[-1] != row['machine']:
                    order.append(row['machine'])
            same(order, expected, label + ' row order')
            listed = [e['id'] for e in data['machines'] if e['id'] in expected]
            same(listed, expected, label + ' machine order')
        same(self.page, self.view, 'embedded view')
        require(all(p.get('row') in self.rows for p in self.pairs + self.watch['pairs']),
                'pair without a known row')
        same(len(self.rows), len(self.view['rows']), 'unique row IDs')
        same(set(self.owner.values()), set(expected), 'number sources')
        claimed = [i for row in self.view['rows'] for cell in row['cells'].values() for i in cell['all']]
        same(sorted(claimed), sorted(self.owner), 'one cell per number')
        # A table without orders has nothing of the watch: next/week.py reads it from watch.json.
        told = self.view.get('orders', False)
        same(self.watch['changes'] if told else [], self.view['changes'], 'changes')
        same(self.watch['new'], list(range(len(self.watch['changes']))), 'new change indexes')
        for field in ('compared', 'unordered'):
            same(self.watch['meta'][field] if told else None, self.view.get(field), field)
        for m in expected:
            self.project(m)
        same(sorted(e['source'] for e in self.inputs if self.origin(e) in expected),
             sorted(s for s, m in self.sources.items() if m in expected), 'input coverage')
        same({i for e in self.inputs for i in e['to']}, set(self.owner), 'input destinations')

    def check_evidence(self, m, ordered):
        rows = [r for r in self.view['rows'] if r['machine'] == m and r['condition'] == '4bit']
        by_task = {(r['processor'], r['task']): r['cells'] for r in rows}
        same(set(by_task), {(p, t) for p in ('cpu', 'gpu') for t in (LONG, SHORT)}, 'tasks')
        numbers = self.view['numbers']
        short = by_task['gpu', SHORT]
        long = by_task['gpu', LONG]
        require({LITE, LLAMA, 'mlx'} <= set(long), 'three shared runtimes')
        same('executorch' in by_task['cpu', SHORT], m == M5, 'exclusive runtime')
        same(any(numbers[str(i)]['file']['mark'] == 'sha256:' + ALTERNATE
                 for i in short[LLAMA]['all']), m == M5, 'exclusive file')
        same({numbers[str(i)]['release'] for i in long[LLAMA]['all']},
             {'b13367', 'b13368'}, 'shared releases')

        def shown(cells, rt):
            return numbers[str(cells[rt]['show']['newest'][DECODE])]

        same(shown(short, LLAMA)['release'], 'b13369' if m == M5 else 'b13368', 'newest file')
        same(shown(short, LITE)['values']['ttft_ms']['how'], 'estimate', 'estimated latency')
        speeds = {rt: shown(short, rt)['values'][DECODE]['v'] for rt in short}
        same(max(speeds, key=speeds.get), LLAMA if m == M5 else LITE, 'short GPU leader')
        green = {rt for rt, cell in short.items() if DECODE in cell.get('best', {}).get('newest', [])}
        same(green, set() if not ordered else {LITE, LLAMA} if m == M4 else {LLAMA}, 'green reply speeds')
        same(round(speeds[LITE], 3), 406.038 if m == M4 else 649.660, 'measured LiteRT median')
        same('another public form was measured here' in json.dumps(rows), ordered and m == M4, 'local form evidence')
        checked = next(i for i in long[LITE]['all'] if numbers[str(i)]['session'].endswith('-check'))
        same('set refused by its own check' in numbers[str(checked)].get('asides', []),
             m == M4, 'one-sided caution')
        for values in long[LITE]['show'].values():
            if m == M4:
                require(checked not in values.values(), 'refused set shown')
        same(long[LITE]['show']['newest'][DECODE] == checked, m == M5, 'caution affects choice')
        require(any(e['machine'] == m for e in self.view['left_out']), 'missing failed launch')
        moves = {(c['facts']['processor'], c['way']) for c in self.watch['changes']
                 if c['facts']['machine'] == m and c['measure'] == DECODE}
        require({('gpu', 'faster'), ('cpu', 'slower')} <= moves, f'{m} missing release changes {moves}')
        same('older version faster' in json.dumps(rows), ordered, 'faster alternative')
        if not ordered:
            return same(self.pairs, [], 'no comparisons')
        widths = set()
        for pair in self.pairs:
            if self.rows[pair['row']] != m:
                continue
            if m == M5:
                same(pair['width'], 5.0, 'M5 width')
                require(pair['width_key'].split('/')[0] in ('kind:Mac', '*'), 'M5 width source')
            widths.add(pair['width'])
        # The other widths of the M4 are counted from its records, so only their number is asked for.
        require(widths == {5.0} if m == M5 else 5.0 in widths and len(widths) > 1, f'width coverage: {sorted(widths)}')


def totals(*results):
    """Count even places whose newest release is older on the other Mac."""
    counts = {}
    for result in results:
        for entry in result.watch['meta']['compared']:
            for measure, summary in entry['measures'].items():
                key = (entry['runtime'], entry.get('program'), entry['release'], measure)
                counts[key] = counts.get(key, 0) + summary['of']
    return counts


class TwoMacs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.env = configure(cls.root)
        cls.tables = {case: Result(*args) for case, args in cases(cls.root, cls.env)}

    def test_structure(self):
        for case, result in self.tables.items():
            expected = ([M4] if case in ('old', 'outside', 'baseline') else
                        [M5] if case in ('new', 'swing') else [M5, M4])
            with self.subTest(case=case):
                result.check_references(expected)

    def test_evidence(self):
        for m in (M4, M5):
            for case in ('both', 'ordered'):
                with self.subTest(machine=m, case=case):
                    self.tables[case].check_evidence(m, case == 'ordered')

    def test_alone(self):
        for m, solo in ((M5, 'new'), (M4, 'old')):
            cases_for_mac = ('both', 'inside', 'outside', 'baseline') if m == M4 else ('both', 'inside')
            for case in cases_for_mac:
                with self.subTest(machine=m, case=case):
                    same(self.tables[solo].project(m), self.tables[case].project(m), m)

    def test_context_allowances(self):
        # Both requested lengths are usual here. A missing allowance can
        # rule out a comparison but must still leave a publishable page.
        change(self.root, 'options', 'orders', value=True)
        data = Result(*build(self.root, self.env, 'context', [M5], context=True))
        change(self.root, 'options', 'orders', value=False)
        data.check_references([M5])
        lines = (NEXT / 'lists/allowances.jsonl').read_text(encoding='utf-8').splitlines()
        specific = {r['id'] for r in map(json.loads, lines) if r.get('machine') == M4}
        require(data.pairs, 'no unequal-context comparisons')
        for p in data.pairs:
            require(specific.isdisjoint(p.get('by', [])), 'borrowed M4 allowance')

    def test_inside(self):
        for name in FILES:
            with self.subTest(file=name):
                require(self.tables['both'].raw[name] == self.tables['inside'].raw[name],
                        f'{name} differs between public and inside views of both machines')

    def test_order_and_counts(self):
        def add(a, b):
            if isinstance(a, dict):
                return {k: add(a[k], b[k]) for k in a}
            return a + b

        old, new, both = (self.tables[k] for k in ('old', 'new', 'both'))
        meta = [r.watch['meta'] for r in (old, new, both)]
        for field in ('points', 'pairs', 'without_watch', 'calls', 'drops', 'changes'):
            with self.subTest(field=field):
                same(add(meta[0][field], meta[1][field]), meta[2][field], field)
        same(add(old.view['withheld_of'], new.view['withheld_of']), both.view['withheld_of'], 'rows of each view')
        selectors = {c['id'] for result in (old, new) for c in result.view['compares']}
        same(selectors, {c['id'] for c in both.view['compares']}, 'comparison selector')
        same(totals(old, new), totals(both), 'compared by release')

    def test_set_day(self):
        same(self.tables['inside'].project(M4), self.tables['edge'].project(M4), 'M4 after early M5 failure')

    def test_swing(self):
        same(self.tables['new'].project(M5), self.tables['swing'].project(M5), 'M5 after M4 swing edit')

    def test_public(self):
        # Same source name and fixed build time. Byte equality catches
        # re-used integer IDs, changed counts and even anonymous prose.
        for name in FILES:
            if name == 'inputs.json':
                continue
            with self.subTest(file=name):
                actual = self.tables['outside'].raw[name]
                expected = self.tables['baseline'].raw[name]
                leaks = [s for s in (M5, 'M5 Max', 'm5max', TAGS[M5] + '-', ALTERNATE)
                         if s.encode() in actual and s.encode() not in expected]       # a note of the page can name the machine
                require(not leaks, f'{name} exposes {leaks}')
                require(actual == expected, f'{name} changed with hidden records: '
                        f'{len(expected)} vs {len(actual)} bytes')
        # Even with public=false, each test record must appear in inputs.json.
        # Expect no destination and only the generic reason "Not part of this table".
        actual, expected = (json.loads(self.tables[x].raw['inputs.json']) for x in ('outside', 'baseline'))
        hidden = [line for line in actual if (TAGS[M5] + '-') in line['source']]
        require(hidden, 'no line for the records of the hidden machine')
        require([line for line in actual if line not in hidden] == expected,
                'the lines of the other machine changed with hidden records')
        said = {(line['went'], line['why'], tuple(line['to'])) for line in hidden}
        require(said == {('left-out', 'Not part of this table', ())}, f'the hidden lines say {sorted(said)}')


if __name__ == "__main__":
    unittest.main()
