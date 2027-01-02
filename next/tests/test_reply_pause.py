"""Only the replies after a pause carry its duration."""
import itertools
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import read, read_lists
from next.check.table import faults
from next.choose import choose
from next.read import new
from next.tests import support
from next.tests.test_choose import LISTS, run, sample, D1, D2
from next.tests.test_read import record as old
from next.tests.test_withheld import counted, question
from next.watch import watch

MAC, OTHER, PHONE = 'Mac17,14', 'Mac16,9', 'iPhone19,2'
PAUSE = '0.2 s pause between replies'
MEMORY = {'memory_mb', 'memory_steady_mb'}
SPEEDS = {'decode_tps', 'prefill_tps', 'ttft_ms', 'total_ms'}


def pauses(x):
    return [s for s in x['asides'] if 'pause between replies' in s]


class Records(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = support.with_mac_firsts(read_lists.read(support.LISTS))

    def test_new_replies(self):
        for kind in ('Mac', 'Linux', 'iPhone'):
            for wait in (None, 0, .2, 1, -1, True, '0.2'):
                for task in ('short-chat', 'long-context-1024-gen256', 'endurance-chat-1', 'chat', 'native-benchmark-1024x256'):
                    with self.subTest(kind=kind, wait=wait, task=task):
                        d = dict(question(), kind=kind, task=task)
                        if wait is not None:
                            d['reply_wait'] = wait
                        later, first = new.launches([('x', 'x.json', d)], self.book)
                        self.assertEqual(pauses(first), [])
                        # An iPhone's record without the field comes from the app that always waited.
                        said = .2 if wait is None and kind == 'iPhone' else wait
                        yes = task != 'native-benchmark-1024x256' and type(said) in (float, int) and said > 0
                        self.assertEqual(pauses(later), [f'{said} s pause between replies'] if yes else [])

    def test_a_first_reply_of_a_fixed_length(self):
        for kind, before, timed in (('Mac', None, False), ('Mac', 'same', True), ('Linux', None, True)):
            d = dict(question(), kind=kind, task='native-benchmark-1024x256')
            if before: d['start_before'] = before
            later, first = new.launches([('x', 'x.json', d)], self.book)
            self.assertEqual([new.FIRST_ON_A_MAC in x['asides'] for x in (first, later)], [False, False])
            self.assertEqual([new.AFTER_ITS_OWN in x['asides'] for x in (first, later)], [before == 'same', False])
            for name in ('prefill_tps', 'ttft_ms', 'total_ms'):
                self.assertEqual(name in counted(first)['values'], timed, name)
                self.assertIn(name, counted(later)['values'])
            self.assertIn('decode_tps', counted(first)['values'])
        for kind, before, words in (('Mac', 'same', [new.AFTER_ITS_OWN]), ('Mac', None, []), ('Linux', 'same', [])):
            d = dict(question(asked_replies=2), kind=kind)
            if before: d['start_before'] = before
            later, first = new.launches([('x', 'x.json', d)], self.book)
            self.assertEqual([[w for w in x['asides'] if w in (new.AFTER_ITS_OWN, new.FIRST_ON_A_MAC)] for x in (first, later)], [words, []])
            self.assertEqual([new.NOT_OPENED_THAT_DAY in x['notes'] for x in (first, later)], [bool(words), False])

    def test_older_replies(self):
        # The app, MLX-LM, ONNX Runtime GenAI and ExecuTorch each wrote one record per reply.
        app = dict(runtime='litert-lm', parameters=dict(temperature=0, maxTokens=128, topP=1))
        mlx = dict(runtime='mlx-lm', harnessStamp='mlx-lm-mac-v2-first-text', engineVersion='0.32.5',
                   engineArtifact='mlx 0.32.5 + mlx-metal 0.32.5 + mlx-lm 0.32.2')
        ort = dict(runtime='onnxruntime-genai-webgpu', harnessStamp='ortgenai-mac-v1-2026-10-07')
        et = dict(runtime='executorch-mlx', harnessStamp='executorch-mac-v1-2026-10-08')
        for data, pause, expected in [(app, None, [PAUSE]), (mlx, None, []), (ort, 0., []), (et, None, []),
                                      (ort, 1, ['1 s pause between replies']), ({}, None, []), ({}, .2, [PAUSE]),
                                      (dict(app, task='native-benchmark-1024x256'), None, [])]:
            with self.subTest(data=data, pause=pause), tempfile.TemporaryDirectory() as folder:
                d = old(device=dict(systemName='macOS', modelIdentifier=OTHER), **data)
                d['conditions'] = dict(processor='gpu')
                if pause is not None:
                    d['conditions']['pauseBetweenRunsSeconds'] = pause
                rows = [dict(d, timestamp=f'2026-12-29T12:00:0{i}Z', metrics=dict(d['metrics'], coldRun=i == 1))
                        for i in (1, 2)]
                Path(folder, 'runs.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
                launches, _ = read.read(folder, self.book)
                first = [x for x in launches if x['conditions']['reply'] == 'first']
                later = [x for x in launches if x['conditions']['reply'] == 'later']
                self.assertEqual([pauses(x) for x in first], [[]])
                self.assertEqual([new.FIRST_ON_A_MAC in x['asides'] for x in first + later], [True, False])
                self.assertEqual([pauses(x) for x in later], [expected])

    def test_older_replies_of_an_iphone(self):
        for name, identifier, expected in (('iOS', PHONE, [PAUSE]), ('macOS', OTHER, [PAUSE]), ('Linux', 'box', [])):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                d = old(device=dict(systemName=name, modelIdentifier=identifier), runtime='mlx-swift', parameters=dict(temperature=0, maxTokens=128, topP=1))
                d['conditions'] = dict(processor='gpu')
                Path(folder, 'runs.jsonl').write_text(''.join(json.dumps(dict(d, timestamp=f'2026-12-29T12:00:0{i}Z', metrics=dict(d['metrics'], coldRun=i == 1)))+'\n' for i in (1, 2)))
                launches, _ = read.read(folder, self.book)
                self.assertEqual({x['conditions']['reply']: pauses(x) for x in launches}, {'first': [], 'later': expected})

    def test_older_replies_that_say_their_pause_or_failed(self):
        for name, machine, wait, tokens, expected in (('Linux', 'box', 1, 41, '1 s pause between replies'), ('Windows', 'box', .2, 41, PAUSE),
                                                      ('iOS', PHONE, None, 41, PAUSE), ('macOS', OTHER, .2, 0, PAUSE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                d = old(device=dict(systemName=name, modelIdentifier=machine), runtime='mlx-swift')
                d['conditions'] = dict(processor='gpu', **({} if wait is None else dict(pauseBetweenRunsSeconds=wait)))
                rows = [dict(d, timestamp=f'2026-12-29T12:00:0{i}Z', metrics=dict(d['metrics'], coldRun=i == 1)) for i in (1, 2)]
                rows[1]['metrics']['generatedTokenCount'] = tokens
                Path(folder, 'runs.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
                launches, _ = read.read(folder, self.book)
                self.assertEqual({x['conditions']['reply']: (pauses(x), bool(x.get('paused'))) for x in launches},
                                 {'first': ([], False), 'later': ([expected], True)})


class Comparisons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = read_lists.read(LISTS)
        shipped = read_lists.read(support.LISTS)
        for name in ('asides', 'cautions', 'ways'):
            cls.book[name] = shipped[name]
        for machine in (MAC, OTHER, PHONE):
            cls.book['machines'][machine] = dict(id=machine, label=machine, kind='iPhone' if machine == PHONE else 'Mac')
        cls.book['measures']['memory_steady_mb'] = dict(shipped['measures']['memory_steady_mb'], between=True)
        cls.book['options']['fastest_by']['value'] = 'reply'

    def launch(self, name, wait=0, speed=100, machine=OTHER, **more):
        p = sample(speed, 100000/speed, tokens=50, prefill_tps=speed*5, ttft_ms=5000/speed,
                   memory_mb=30000/speed, memory_steady_mb=20000/speed)
        p.update(n=2, prompt_tokens=160)
        d = run(name, machine=machine, task='short-chat', passes=[p], form=1, reply_wait=wait, **more)
        x, = new.launches([(name, d['source'][0], d)], self.book)
        x['bits_told'] = True
        return x

    def build(self, *xs, orders=True):
        options = dict(orders=orders)
        page, pairs, where = choose(xs, self.book, options, made={'at':'2027-01-01T00:00:00Z'})
        inputs = [dict(source=x['source'][0], record=None, went='number', why=None, to=where[x['id']]) for x in xs]
        self.assertEqual(faults(xs, self.book, page, pairs, inputs, options, today=False), [])
        row, = page['rows']
        return row['cells']['reed'], page, pairs

    def test_choice_in_each_view(self):
        for machine in (MAC, OTHER, PHONE):
            for release in (1, 2):
                with self.subTest(machine=machine, release=release):
                    cell, page, _ = self.build(self.launch('plain', machine=machine, set='one'),
                                               self.launch('wait', .2, 200, machine, set='two', hour=2, release=release),
                                               self.launch('other', machine=machine, runtime='ash'))
                    for view in self.book['views']:
                        n = page['numbers'][str(cell['show'][view]['decode_tps'])]
                        self.assertEqual(n['session'], 'two' if machine == OTHER else 'one')
                        self.assertEqual(PAUSE in cell.get('beside', {}).get(view, []), machine == OTHER)

    def test_word_on_a_first_reply_changes_no_order(self):
        xs = [self.launch(name, speed=speed, runtime=name) for name, speed in (('ash', 100), ('reed', 200))]
        xs = [dict(x, conditions=dict(x['conditions'], reply='first')) for x in xs]
        orders = []
        for words in ([], [new.FIRST_ON_A_MAC]):
            _, page, pairs = self.build(*(dict(x, asides=words) for x in xs))
            orders.append({(p['view'], p['measure']): p['order'] for p in pairs})
            self.assertEqual([n['asides'] if 'asides' in n else [] for n in page['numbers'].values()], [words] * 2)
        self.assertEqual(*orders)
        self.assertIn(orders[0]['newest', 'ttft_ms'], ('a', 'b'))

    def test_first_replies_after_different_starts(self):
        """One came right after a start of the same program, the other one after any program. Only their Decode and memory say the same."""
        times = {'prefill_tps', 'ttft_ms', 'total_ms'}
        for left, right in itertools.product((new.AFTER_ITS_OWN, new.FIRST_ON_A_MAC), repeat=2):
            xs = [self.launch(name, speed=speed, runtime=name) for name, speed in (('ash', 100), ('reed', 200))]
            xs = [dict(x, conditions=dict(x['conditions'], reply='first'), asides=[word]) for x, word in zip(xs, (left, right))]
            cell, page, pairs = self.build(*xs)
            found = {p['measure']: p for p in pairs if p['view'] == 'newest'}
            self.assertEqual(found.keys(), SPEEDS | MEMORY)
            for m, p in found.items():
                self.assertEqual(p['order'] == 'open', m in times and left != right, m)
                self.assertEqual(p['why'] == 'only one run followed a start of the same program', m in times and left != right, m)
            self.assertEqual(times <= set(cell['best']['newest']), left == right)
            self.assertIn('decode_tps', cell['best']['newest'])
            self.assertFalse(any(n.get('paused') for n in page['numbers'].values()))

    def test_a_release_is_not_compared_across_different_starts(self):
        for words in ((new.FIRST_ON_A_MAC, new.FIRST_ON_A_MAC), (new.FIRST_ON_A_MAC, new.AFTER_ITS_OWN)):
            xs = [self.launch(str(i), speed=200/r, release=r, hour=12+i, day=D1) for i, r in enumerate((1, 2, 2, 1, 1, 2))]
            xs = [dict(x, conditions=dict(x['conditions'], reply='first'), asides=[words[x['release'] == 'r2']]) for x in xs]
            _, page, _ = self.build(*xs)
            report = watch(page, self.book)
            lost = {'prefill_tps', 'ttft_ms', 'total_ms'} if words[0] != words[1] else set()
            self.assertEqual({p['measure'] for p in report['pairs']}, (SPEEDS | MEMORY) - lost)

    def test_same_day_without_the_pause(self):
        xs = [self.launch(name+day, wait, speed, MAC, runtime=name, day=day, hour=hour)
              for name, hour in (('reed', 1), ('ash', 2)) for day, wait, speed in ((D1, 0, 100), (D2, .2, 200))]
        cell, page, _ = self.build(*xs)
        self.assertEqual({v: page['numbers'][str(cell['show'][v]['decode_tps'])]['values']['decode_tps']['v'] for v in cell['show']},
                         dict.fromkeys(cell['show'], 100))

    def test_a_start_without_a_reply_that_counts_keeps_the_mark(self):
        d = question(asked_replies=2, reply_wait=.2)
        for p in d['passes']: p.update(counts=False, why='no text')
        self.assertTrue(any(x.get('paused') for x in new.launches([('x', 'x.json', d)], self.book)))

    def test_an_iphone_that_is_in_no_list(self):
        for system in ('iPhone 27.1', 'iOS 27.1'):
            xs = [self.launch(name, wait, speed, 'iPhone20,1', runtime=name, system=system, hour=hour)
                  for hour, (name, wait, speed) in enumerate((('reed', 0, 100), ('ash', .2, 200), ('birch', 0, 50)), 12)]
            self.assertEqual({x['kind'] for x in xs}, {'iPhone'})
            _, page, pairs = self.build(*xs)
            self.assertEqual({(p['a'], p['b']) for p in pairs if p['measure'] == 'decode_tps' and p['order'] in ('a', 'b')} & {('reed', 'ash'), ('ash', 'birch')}, set())
            self.assertEqual([bool(n.get('paused')) for n in page['numbers'].values()], [False, True, False])

    def test_a_faster_rival_stays_named_where_the_pause_changes_nothing(self):
        """Ash is timed by another clock, so nobody is compared with it. On this Mac a pause before its replies leaves Decode as it was."""
        found = []
        for wait in (0, .2):
            xs = [self.launch('reed'), self.launch('ash', wait, 200, runtime='ash'), self.launch('birch', speed=50, runtime='birch')]
            for v in (p['values'] for p in xs[1]['passes']): v['decode_tps'] = dict(v['decode_tps'], how='outside')
            cell, _, _ = self.build(*xs)
            found.append(('decode_tps' in cell.get('best', {}).get('newest', []), 'better one' in str(cell.get('beside'))))
        self.assertEqual(found, [(False, True)] * 2)

    def test_numbers_that_the_page_keeps_apart_in_colour(self):
        for machine, wait, apart in ((MAC, .2, True), (PHONE, .2, True), (OTHER, .2, False), (MAC, 0, False)):
            with self.subTest(machine=machine, wait=wait):
                _, page, _ = self.build(self.launch('x', wait, machine=machine))
                self.assertEqual([n.get('paused', False) for n in page['numbers'].values()], [apart])

    def test_pairs(self):
        for machine, left, right in itertools.product((MAC, OTHER, PHONE), (.2, 0), (0, 1)):
            with self.subTest(machine=machine, left=left, right=right):
                closed = {'prefill_tps', 'ttft_ms'} if machine == OTHER else SPEEDS      # this Mac writes as fast after a pause
                _, _, pairs = self.build(self.launch('one', left, machine=machine), self.launch('two', right, 200, machine, runtime='ash'))
                orders = {p['measure']:p['order'] for p in pairs if p['view'] == 'newest'}
                self.assertEqual(orders.keys(), SPEEDS | MEMORY)
                for m, order in orders.items():
                    self.assertEqual(order, 'open' if m in closed and bool(left) != bool(right) else 'b', m)

    def test_third_runtime_cannot_take_a_mark_across_a_pause(self):
        cell, _, _ = self.build(self.launch('plain', machine=MAC), self.launch('wait', .2, 200, MAC, runtime='ash'),
                                self.launch('slow', speed=50, machine=MAC, runtime='birch'))
        self.assertNotIn('better one', str(cell.get('beside')))
        self.assertIn('decode_tps', cell['best']['newest'])

    def test_equal_displayed_speeds_on_another_mac(self):
        cell, page, _ = self.build(self.launch('plain', set='one'), self.launch('wait', .2, 100.001, set='two', release=2))
        pick = page['numbers'][str(cell['show']['fastest']['decode_tps'])]
        self.assertEqual(pick['session'], 'two')
        self.assertIn(PAUSE, pick['words'])

    def test_one_set_keeps_separate_numbers(self):
        cell, page, _ = self.build(self.launch('plain'), self.launch('wait', .2, 200, hour=2))
        self.assertEqual(len(cell['all']), 2)
        speeds = {PAUSE in n['words']: n['values']['decode_tps']['v'] for n in page['numbers'].values()}
        self.assertEqual(speeds, {False:100, True:200})

    def test_different_files_do_not_suggest_a_loss(self):
        for orders in (True, False):
            with self.subTest(orders=orders):
                cell, page, _ = self.build(self.launch('old', .2, 200, mark='stem'),
                                           self.launch('new', day=D2, release=2), orders=orders)
                self.no_speed_claim(cell)
                report = watch(page, self.book)
                self.assertFalse(any(line['measure'] in SPEEDS for line in report['meta']['unsettled']))
                self.assertFalse(any(SPEEDS.intersection(line['olds']) for line in report['again']))

    def no_speed_claim(self, cell):
        for words in cell.get('beside', {}).values():
            for word in words:
                if isinstance(word, str) or word.get('measure') not in MEMORY:
                    self.assertNotIn('faster', str(word))

    def test_releases(self):
        for same_set in (True, False):
            for both in (True, False):
                with self.subTest(same_set=same_set, both=both):
                    xs = [self.launch(str(i), .2 if r == 1 else int(both), 200/r, release=r, hour=12+i,
                                      day=D1 if same_set or r == 1 else D2)
                          for i,r in enumerate((1,2,2,1,1,2))]
                    cell, page, _ = self.build(*xs)
                    report = watch(page, self.book)
                    self.assertEqual({p['measure'] for p in report['pairs']}, SPEEDS | MEMORY if both else MEMORY)
                    self.assertEqual(len(cell['history']), 2 if both else 1)
                    self.assertEqual(len(cell.get('memory_history', cell['history'])), 2)
                    if not both:
                        self.no_speed_claim(cell)
                        for line in report['changes'] + report['meta']['unsettled']:
                            self.assertIn(line['measure'], MEMORY)
                        for again in report['again']:
                            self.assertFalse(SPEEDS.intersection(again['olds']))


if __name__ == '__main__':
    unittest.main()
