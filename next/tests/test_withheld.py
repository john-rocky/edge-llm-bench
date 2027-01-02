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
        for wait, files, order in itertools.product((None, 0, .1, '0.2', .2), (None, 'made', 'none', 'read'), (None, 'other', 'same')):
            d = question(runtime='litert-lm', asked_replies=2)
            for name, value in dict(reply_wait=wait, kept_files=files, start_before=order).items():
                if value is not None: d[name] = value
            before = copy.deepcopy(d)
            later, first = new.launches([('x', 'x.json', d)], self.book)
            saved = files in ('none', 'read')
            for x in (first, later):
                self.assertIsNone(x['broken'])
                expected = REST.copy() if saved else {'decode_tps'}
                if x is later or order == 'same' and saved:
                    expected.update(PROMPT | {'total_ms'})
                self.assertEqual(set(counted(x)['values']), expected)
                self.assertEqual(len(x['notes']), (x is first) + (x is first and not saved) + (not saved))        # one says what ran before the first reply
            self.assertEqual(d, before)

    def test_first_reply_on_a_mac_keeps_only_decode_for_every_runtime(self):
        for runtime in ('litert-lm', 'llama.cpp', 'mlx'):
            for task in ('short-chat', 'long-context-1024-gen256'):
                later, first = new.launches([('x', 'x.json', dict(question(runtime=runtime, asked_replies=2), task=task, reply_wait=.2, kept_files='read'))], self.book)
                self.assertEqual(set(counted(first)['values']), REST)
                self.assertEqual(set(counted(later)['values']), REST | PROMPT | {'total_ms'})

    def test_only_counted_passes_with_a_speed_can_match_an_aside(self):
        d = question(runtime='litert-lm', asked_replies=3)
        first, later = d['passes']
        later['prompt_tokens'] = 300
        d['passes'].append(dict(first, n=3, role='later', outside={}))
        word = 'too few prompt tokens for a speed'
        line = self.book['asides'][word]
        book = dict(self.book, asides=[dict(id='short', when=line['when']), line])
        for files in ('made', 'read'):
            warm, cold = new.launches([('x', 'x.json', dict(d, kept_files=files, start_before='same'))], book)
            self.assertEqual(warm['asides'], ['short'])
            self.assertEqual(cold['asides'], [new.AFTER_ITS_OWN, 'short', *[word] * (files == 'read')])

    def test_record_without_passes_under_the_same_id(self):
        d = question(runtime='litert-lm', reply_wait=.2, asked_replies=2, kept_files='read')
        for x in new.launches([('x', 'x.json', d)], self.book):
            before = copy.deepcopy(x)
            new.listed_asides(x, dict(d, passes=None), self.book, by_measure=True)
            self.assertEqual(x, before)

    def test_a_launch_without_a_wait_keeps_its_times(self):
        d = question(runtime='executorch', asked_replies=1, reply_wait=0, start_before='same')
        first = dict(d, passes=d['passes'][:1])
        for asked in (1, 2, None):
            x = one(dict(first, asked_replies=asked), self.book)
            self.assertEqual(counted(x)['values']['ttft_ms'], timed(125))
            self.assertEqual(set(counted(x)['values']), PROMPT | REST | {'total_ms'})
            self.assertEqual(x['notes'], [new.NOT_OPENED_THAT_DAY])
        lite = one(dict(first, runtime='litert-lm', kept_files='made'), self.book)
        self.assertEqual(set(counted(lite)['values']), {'decode_tps'})
        self.assertEqual(len(lite['notes']), 3)

    def test_start_fields_stay_with_the_launch(self):
        book = read_lists.read(LISTS)
        previous = dict(runtime="reed", release="r1", file="leaf", counted=False, seconds=12.3)
        a = run("a", form=1)
        b = dict(a, id="b", start_before="same", started_before=previous)
        launches = new.launches([("a","a.json",a), ("b","b.json",b)], book)
        first, second = launches
        self.assertEqual(second["start_before"], "same")
        self.assertEqual(second["started_before"], previous)
        self.assertEqual(first["conditions"], second["conditions"])
        self.assertFalse(second["broken"])
        page, _, where = choose(launches, book)
        self.assertEqual(len(page["rows"]), 1)
        self.assertEqual(len(page["numbers"]), 1)
        self.assertEqual(where["a"], where["b"])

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

    def test_a_start_that_only_read_its_files(self):
        """The record says that they were made, as the Mac gave them a new time. The log beside it says of each part that it came from the saved one."""
        d = question(runtime='litert-lm', asked_replies=2, kept_files='made', reply_wait=.2, start_before='same', start='2027-01-02T12:09:16+09:00')
        read_one = 'INFO: OpenCL-based API from serialized data\nINFO: Initialized InferenceContext from serialized data\n'
        made_one = 'INFO: external tensors are used for delegate inputs and outputs\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'0001.json'
            def memory(d, log):
                path.with_suffix('.err.txt').unlink(missing_ok=True)
                if log is not None: path.with_suffix('.err.txt').write_text(log)
                before = copy.deepcopy(d)
                later, first = new.launches([('x', str(path), d)], self.book)
                self.assertEqual(before, d)
                self.assertEqual('memory_mb' in counted(later)['values'], 'memory_mb' in counted(first)['values'])
                return 'memory_mb' in counted(later)['values']
            self.assertTrue(memory(d, read_one*3))
            for log in (None, '', made_one*2, read_one+made_one*2): self.assertFalse(memory(d, log), log)
            for change in (dict(kept_files='unknown'), dict(kind='Linux'), dict(start='2027-01-02T12:09:16'), dict(start='2027-01-02T18:00:00+09:00')):
                self.assertFalse(memory(dict(d, **change), read_one), change)

    def test_first_total_includes_time_spent_making_files(self):
        for kind in ('Mac', 'Linux', 'Windows'):
            for clock in ('end', 'stated', 'sum', 'prompt rate', 'one token'):
                with self.subTest(kind=kind, clock=clock):
                    d = dict(question(runtime='litert-lm', asked_replies=2, kept_files='made', reply_wait=.2, start_before='same'), kind=kind)
                    p = d['passes'][0]
                    if clock != 'end': del p['outside']['end_ms']
                    if clock != 'stated': del p['values']['total_ms']
                    if clock == 'prompt rate': del p['values']['ttft_ms']
                    if clock == 'one token': p['reply_tokens'] = 1
                    later, first = new.launches([('x', 'x.json', d)], self.book)
                    self.assertIn('total_ms', counted(later)['values'])
                    hidden = counted(first)
                    for values in (hidden['values'], measurements(hidden), readings(hidden, None)):
                        self.assertNotIn('total_ms', values)
                    d['kept_files'] = 'read'
                    _, first = new.launches([('x', 'x.json', d)], self.book)
                    self.assertIn('total_ms', counted(first)['values'])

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
            self.assertEqual(fresh['notes'], [self.book['withheld']['mac-first-order']['says']])
            self.assertTrue(PROMPT <= counted(legacy)['values'].keys())
            self.assertTrue(all(entry['went']=='number' for entry in ledger))


if __name__ == '__main__':
    unittest.main()
