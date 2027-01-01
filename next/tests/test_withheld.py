"""Withhold individual readings before making the table and watching releases."""
import copy
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import read, read_lists
from next.check.readings import readings
from next.choose import choose
from next.measurements import measurements
from next.read import new
from next.tests import support
from next.tests.test_choose import LISTS, run, sample
from next.tests.test_new import one, record, timed
from next.tests.test_read import record as old
from next.watch import watch

PROMPT = {'prefill_tps', 'ttft_ms'}
REST = {'decode_tps', 'memory_mb'}


def question(**changes):
    p = sample(10, 3000, tokens=50, prefill_tps=500, ttft_ms=60, memory_mb=400)
    p['outside'] = dict(first_text_ms=125, end_ms=3000)
    return record(kind='Mac', passes=[dict(copy.deepcopy(p), role='first'), dict(p, n=2)], **changes)


def counted(x):
    p, = [p for p in x['passes'] if p['counts']]
    return p


class Withheld(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = read_lists.read(support.LISTS)

    def test_wait_files_and_order_are_independent(self):
        for wait, files, order in itertools.product((None, .1, '0.2', .2), (None, 'made', 'none', 'read'), (None, 'same')):
            d = question(runtime='litert-lm', asked_replies=2)
            for name, value in dict(reply_wait=wait, kept_files=files, start_before=order).items():
                if value is not None: d[name] = value
            before = copy.deepcopy(d)
            later, first = new.launches([('x', 'x.json', d)], self.book)
            saved = files in ('none', 'read')
            for x in (first, later):
                self.assertIsNone(x['broken'])
                expected = REST.copy() if saved else {'decode_tps'}
                if wait == .2 and (x is later or order):
                    expected.add('total_ms')
                    if x is later or saved: expected.update(PROMPT)
                self.assertEqual(set(counted(x)['values']), expected)
                self.assertEqual(len(x['notes']), (wait != .2) + (x is first and not order) + (x is first and not saved) + (not saved))
            self.assertEqual(d, before)

    def test_first_reply_on_a_mac_keeps_only_decode_for_every_runtime(self):
        for runtime in ('litert-lm', 'llama.cpp', 'mlx'):
            for task in ('short-chat', 'long-context-1024-gen256'):
                later, first = new.launches([('x', 'x.json', dict(question(runtime=runtime, asked_replies=2), task=task, reply_wait=.2, kept_files='read'))], self.book)
                self.assertEqual(set(counted(first)['values']), REST)
                self.assertEqual(set(counted(later)['values']), REST | PROMPT | {'total_ms'})

    def test_desktop_files(self):
        for kind in ('Linux', 'Windows'):
            for processor in ('cpu', 'gpu'):
                for files in (None, 'made', 'none', 'read'):
                    d = dict(question(runtime='litert-lm', asked_replies=2), kind=kind, processor=processor)
                    if files: d['kept_files'] = files
                    later, first = new.launches([('x', 'x.json', d)], self.book)
                    all_values = PROMPT | REST | {'total_ms'}
                    saved = files in ('none', 'read')
                    self.assertEqual(set(counted(later)['values']), all_values if saved else all_values - {'memory_mb'})
                    self.assertEqual(set(counted(first)['values']), all_values if saved else {'decode_tps'})
                    for x, notes in ((later, 1), (first, 2)):
                        self.assertIsNone(x['broken'])
                        self.assertEqual(len(x['notes']), 0 if saved else notes)
                for change in (dict(runtime='llama.cpp'), dict(task='native-benchmark-1024x256')):
                    other = dict(d, kept_files='made', **change)
                    rows = new.launches([('x', 'x.json', other)], self.book)
                    self.assertFalse(any(x['notes'] for x in rows))
                    self.assertTrue({'prefill_tps', 'memory_mb'} <= counted(rows[1])['values'].keys())

    def test_total_cannot_return_as_a_sum(self):
        rule = dict(machine='desk', tasks=['short-*'], measures=['total_ms'], reply='later',
                    unless={'settings.flag':True}, says='The end was not timed.')
        book = {'withheld':[rule]}
        d = question(machine='desk', settings={'flag':1})
        later, first = new.launches([('x', 'x.json', d)], book)
        p = counted(later)
        self.assertIn('total_ms', counted(first)['values'])
        self.assertNotIn(rule['says'], first['notes'])
        for values in (p['values'], measurements(p), readings(p, None)):
            self.assertEqual(set(values), PROMPT | REST)
        self.assertEqual(later['notes'], [rule['says']])
        for other in (dict(d, machine='laptop'), dict(d, task='other'), dict(d, settings={'flag':True})):
            self.assertEqual(new.launches([('x', 'x.json', other)], book), new.launches([('x', 'x.json', other)], {}))

    def test_no_hidden_measure_reaches_a_pair(self):
        book = read_lists.read(LISTS)
        rule = dict(machine='tulip', tasks=['verse'], measures=['prefill_tps'], unless={'kept_files':'read'},
                    says='No prompt speed was recorded with saved files.')
        book['withheld'] = [rule]
        launches = []
        for i, release in enumerate([1, 2, 2, 1, 1, 2]):
            p = sample(10, 3000, tokens=50, prefill_tps=release * 500, ttft_ms=60)
            d = run(str(i), release=release, passes=[p], hour=12+i, builds=[str(release)])
            if release == 1: d['kept_files'] = 'read'
            launches.append((d['id'], d['source'][0], d))
        page, _, _ = choose(new.launches(launches, book), book)
        latest, = [n for n in page['numbers'].values() if n['release']=='r2']
        self.assertEqual(latest['notes'], [rule['says']])
        self.assertNotIn('prefill_tps', latest['values'])
        pairs = {p['measure'] for p in watch(page, book)['pairs']}
        self.assertIn('decode_tps', pairs)
        self.assertNotIn('prefill_tps', pairs)

    def test_full_reader_keeps_a_valid_launch_and_ignores_legacy_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            d = record(machine='desk', kind='Mac', system='macOS 26')
            d['passes'][0].update(values={'ttft_ms':timed(80)}, outside=dict(first_text_ms=120, end_ms=3500))
            (root/'1.json').write_text(json.dumps(d))
            (root/'2.jsonl').write_text(json.dumps(old(device=dict(systemName='macOS', modelIdentifier='desk'))))
            public = read.Public(root)
            # Exercise the raw reader without the optional summary scripts.
            with patch.object(read, 'module', lambda name: new if name == 'new' else None), \
                 patch.object(public, 'builder', None), patch.object(public, 'finish', return_value=({}, {})):
                launches, ledger = read._read(root, self.book, public, None, {}, datetime(2027, 1, 1, tzinfo=timezone.utc))
            fresh, legacy = launches
            self.assertIsNone(fresh['broken'])
            self.assertFalse(counted(fresh)['values'])
            self.assertIn('0.2 seconds', ' '.join(fresh['notes']))
            self.assertTrue(PROMPT <= counted(legacy)['values'].keys())
            self.assertTrue(all(entry['went']=='number' for entry in ledger))


if __name__ == '__main__':
    unittest.main()
