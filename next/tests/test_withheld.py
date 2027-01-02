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
from next.check import table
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


@patch('next.check.diagnostics.STOP_ON_RECORD_CHECKS', True)
class Withheld(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = support.with_mac_firsts(read_lists.read(support.LISTS))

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

    def test_shared_list_asks_for_the_same_start_on_a_mac(self):
        """Without it a first reply keeps the speed of writing. The later replies go on."""
        book = read_lists.read(support.LISTS)
        for order in (None, "same"):
            d = dict(question(runtime="mlx", asked_replies=2), reply_wait=.2, kept_files="read")
            if order: d["start_before"] = order
            later, first = new.launches([("x", "x.json", d)], book)
            self.assertEqual(set(counted(first)["values"]), REST | PROMPT | {"total_ms"} if order else REST)
            self.assertEqual(set(counted(later)["values"]), REST | PROMPT | {"total_ms"})
            self.assertEqual(book["withheld"]["mac-first-order"]["says"] in first["notes"], not order)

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


    def test_kind_is_known_before_clocks_and_withholding(self):
        from next.tests.test_not_a_number import read_records
        d = question(machine='desk', system=None, runtime='litert-lm', asked_replies=2)
        rows = [dict(d, id=str(i), kind='Mac' if i == 1 else None) for i in range(3)]
        rows[2].update(reply_wait=.2, kept_files='read', start_before='same')
        launches, _ = read_records(*rows, lists=self.book)
        self.assertEqual(len(launches), 6)
        for x in launches:
            self.assertEqual(x['kind'], 'Mac')
            values = counted(x)['values']
            if x['conditions']['reply'] == 'later' or x['id'].endswith('2#first'):
                self.assertEqual(values['prefill_tps'], dict(timed(240), order=500))
                self.assertEqual(values['ttft_ms'], timed(125))
            else:
                self.assertEqual(values.keys(), {'decode_tps'})

    def test_unknown_role_obeys_the_first_reply_rule(self):
        d = question(runtime='litert-lm', asked_replies=1, reply_wait=.2, kept_files='made')
        d['passes'] = [dict(d['passes'][0], role='cold')]
        x = one(d, self.book)
        self.assertEqual(counted(x)['role'], 'first')
        self.assertEqual(counted(x)['values'].keys(), {'decode_tps'})

    def test_bad_field_does_not_reach_the_page(self):
        from next.tests.test_not_a_number import read_records
        d = question(machine='desk', system='macOS 26')
        d['passes'][0]['values'].update(prefill_tps=1234.567, ttft_ms=8765.432)
        xs, ledger = read_records(d, lists=self.book)
        page, _, _ = choose(xs, self.book)
        self.assertTrue(page['numbers'])
        self.assertIn('not an object', str(page))
        for text in ('1234.567', '8765.432', 'passes.values.'):
            self.assertNotIn(text, str((xs, ledger, page)))

    def test_check_each_original_pass_before_the_median(self):
        d = question(machine='desk', system='macOS 26', id='one', runtime='litert-lm',
                     asked_replies=2, reply_wait=.2, kept_files='made')
        for p in d['passes']:
            del p['values']['total_ms'], p['outside']['end_ms']
        d['passes'].extend(dict(copy.deepcopy(p), n=n) for n in (3, 4))
        # A peak on its own drops out when another counted pass supplies both readings.
        d['passes'][2]['values']['memory_steady_mb'] = timed(300)
        other = copy.deepcopy(dict(d, id='two', reply_wait=.1))
        other['passes'][0]['values'] = {'ttft_ms':1234.567}
        other['passes'][-1]['reply_tokens'] = '5.0'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'runs.jsonl')
            path.write_text(json.dumps(d) + '\n' + json.dumps(other))
            launches, records = read.read(folder, self.book)

            def check(xs):
                view, pairs, where = choose(xs, self.book, made=dict(at='2027-01-01T00:00:00Z', source='demo'))
                return table.faults(xs, self.book, view, pairs, read.went(records, where),
                                    dict(session_roots={'':path.parent}), where=where, records=records)

            self.assertEqual(check(launches), [])
            for name, n, field, change in (
                    ('runs', 3, 'decode_tps', lambda v: v.pop('decode_tps')),
                    ('runs', 3, 'prefill_tps', lambda v: v['prefill_tps'].update(order=998)),
                    ('runs', 3, 'ttft_ms', lambda v: v.update(ttft_ms=timed(60))),
                    ('runs', 3, 'total_ms', lambda v: v['total_ms'].update(v=5025)),
                    ('runs#first', 3, 'decode_tps', lambda v: v.pop('decode_tps')),
                    ('runs#first', 1, 'prefill_tps', lambda v: v.update(prefill_tps=timed(500))),
                    ('runs#2', 2, 'total_ms', lambda v: v.update(total_ms=timed(5000)))):
                with self.subTest(name=name, field=field):
                    xs = copy.deepcopy(launches)
                    p = next(x for x in xs if x['id'] == name)['passes'][n-1]
                    change(p['values'])
                    p.pop('total_unavailable', None)
                    found = check(xs)
                    self.assertTrue(any(f.get('launch') == name and f'pass {n}' in f['text']
                                        and field in f['text'] for f in found), found)

    def checked(self, *rows, edit=None, speeds=None, moves=None, name='runs.jsonl'):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, name).write_text('\n'.join(map(json.dumps, rows)))
            xs, records = read.read(folder, self.book)
            if edit: edit(xs)
            page, pairs, where = choose(xs, self.book, made=dict(at='2027-01-01T00:00:00Z', source='demo'))
            if moves is not None:
                self.assertEqual([round(p['pct']) for p in watch(page, self.book)['pairs']], moves)
            if speeds is not None:
                self.assertEqual(sorted(n['values']['decode_tps']['v'] for n in page['numbers'].values()), speeds)
            return table.faults(xs, self.book, page, pairs, read.went(records, where),
                                dict(session_roots={'':Path(folder)}), where=where, records=records)

    def test_last_text_raises_timed_ends(self):
        p = sample(10, dict(timed(3000), low=3000, high=3000))
        p['outside'] = dict(last_text_ms=3150)
        self.assertEqual(self.checked(record(machine='desk', passes=[p])), [])

    def test_exact_prompt_time(self):
        p = sample(total=24.2, tokens=1, prefill_tps=10000)
        p['prompt_tokens'] = 242
        self.assertEqual(self.checked(record(machine='desk', passes=[p])), [])

    def test_withheld_pair_cannot_displace_a_peak(self):
        for kind in ('Mac', 'Linux', 'Windows'):
            d = record(machine='desk', system=kind, kind=kind, runtime='litert-lm', asked_replies=1,
                       passes=[sample(10, memory_mb=400, memory_steady_mb=300)])
            kept = dict(d, id='kept', kept_files='read', passes=[sample(10, memory_mb=500)])
            with self.subTest(kind=kind):
                self.assertEqual(self.checked(d, kept), [])
                def drop(xs):
                    counted(xs[1])['values'].pop('memory_mb')
                self.assertIn('memory_mb', str(self.checked(d, kept, edit=drop)))
                machine = dict(id='desk', label='Desk', kind=kind, public=False)
                with patch.dict(self.book['machines'], desk=machine):
                    self.assertEqual(self.checked(d, kept, record(machine='other', id='public')), [])

    def test_one_reply_without_an_engine_clock(self):
        d = question(machine='desk', asked_replies=1, start_before='same')
        d['passes'] = d['passes'][:1]
        p, = d['passes']
        p['values'] = dict(decode_tps=timed(10))
        del p['outside']['end_ms']
        for asked in (1, True, '1', 2):
            self.assertEqual(self.checked(dict(d, asked_replies=asked)), [])
        for edit, field in (
                (lambda x: counted(x).pop('first_text'), 'first_text'),
                (lambda x: counted(x).pop('total_unavailable'), 'total_unavailable'),
                (lambda x: counted(x)['values']['prefill_tps'].pop('no_engine'), 'prefill_tps'),
                (lambda x: x['asides'].clear(), 'too few prompt tokens'),
                (lambda x: x['for_order'].clear(), 'too few prompt tokens')):
            with self.subTest(field=field):
                self.assertIn(field, str(self.checked(d, edit=lambda xs: edit(xs[0]))))

    def test_aside_after_splitting_and_withholding(self):
        d = question(machine='desk', asked_replies=2, reply_wait=.2)
        word = 'too few prompt tokens for a speed'
        self.assertEqual(self.checked(d), [])
        self.assertIn(word, str(self.checked(d, edit=lambda xs: xs[1]['asides'].append(word))))
        self.assertIn('missing launch', str(self.checked(d, edit=lambda xs: xs.pop())))
        self.assertEqual(self.checked(d, dict(d, id='empty', passes=None)), [])

    def test_reply_from_set(self):
        d = question(machine='desk', reply_wait=.2, asked_replies=1)
        d['passes'] = [d['passes'][0]]
        del d['passes'][0]['role']
        line = dict(set=d['set'], conditions=dict(reply='later'))
        with patch.dict(self.book['sets'], {d['set']:line}):
            self.assertEqual(self.checked(d), [])

    def test_deferred_end_does_not_choose_the_opener(self):
        d = question(machine='desk', reply_wait=.2)
        d['passes'].insert(0, dict(sample(), role='first', outside=dict(end_ms=3000)))
        for n,p in enumerate(d['passes'], 1):
            p['n'] = n
        self.assertEqual(self.checked(d), [])

    def test_first_in_filename(self):
        with patch.dict(self.book['options']['source_base'], value=''):
            self.assertEqual(self.checked(question(machine='desk'), name='runs#first.json'), [])

    def test_legacy_kind_on_blank_name_and_tied_starts(self):
        d = dict(question(machine='desk', system=None, asked_replies=2, reply_wait=.2), kind='Linux')
        mac = old(device=dict(systemName='macOS', modelIdentifier='desk'), timestamp='2026-12-30T00:00:00Z')
        blank = old(device=dict(systemName='  ', modelIdentifier='desk'), timestamp='2026-12-31T00:00:00Z')
        embedded = old(device=dict(systemName='Linux', modelIdentifier='desk'), timestamp=mac['timestamp'],
                       passes=[mac['metrics']])
        for other in (blank, embedded):
            with self.subTest(device=other['device']):
                self.assertEqual(self.checked(d, mac, other), [])

    def test_public_program_and_release(self):
        path = '/home/example/bin/driver'
        d = record(machine='desk', program=path, release=path, way=dict(program=path))
        self.assertEqual(self.checked(d), [])

    def test_scalar_order(self):
        d = record(machine='desk', order=2)
        self.assertEqual(self.checked(d), [])
        self.assertIsNone(one(d)['order'])

    def test_saved_file_messages(self):
        for rule in self.book['withheld'].values():
            if 'kept_files' in rule['unless']:
                self.assertEqual(rule['unless']['kept_files'], ['read', 'none'])
                words = 'Its memory counts only when it read them' if 'memory_mb' in rule['measures'] else 'read its saved files or needed none'
                self.assertIn(words, rule['says'])

    def test_excluded_memory_pair(self):
        ps = [sample(10, memory_mb=400, memory_steady_mb=300), dict(sample(15, memory_mb=500), n=2)]
        self.assertEqual(self.checked(record(machine='iPhone19,2', passes=ps)), [])

    def test_legacy_start_supplies_kind(self):
        d = question(machine='desk', system='Version 26.1', runtime='litert-lm', asked_replies=2)
        del d['kind']
        prior = old(device=dict(systemName='macOS', modelIdentifier='desk'))
        for when in (prior['timestamp'], d['start'], '2026-12-30T00:00:00Z', '2035-01-01T00:00:00Z'):
            with self.subTest(when=when):
                self.assertEqual(self.checked(d, dict(prior, timestamp=when)), [])
        unnamed = old(device=dict(modelIdentifier='desk'), timestamp='2026-12-31T12:00:00Z', os='macOS 26')
        self.assertEqual(self.checked(d, unnamed), [])

    def test_release_evidence(self):
        rt = 'litert-lm'
        rows = [record(id=str(r), machine='desk', system='Linux', runtime=rt, asked_replies=1,
                       release=f'v2.{r}', order=[2,r], passes=[sample(100/r)]) for r in (1,2)]
        self.assertEqual(self.checked(*rows, moves=[-50]), [])
        for field, value in (('order', [2,3]), ('release', 'v9'), ('refused', True)):
            with self.subTest(field=field):
                found = self.checked(*rows, edit=lambda xs: xs[0].update({field:value}),
                                     moves=[100] if field == 'order' else None)
                self.assertIn(field, str(found))
        tag = next(tag for (name,tag), v in self.book['releases'].items() if name == rt and v.get('order'))
        self.assertEqual(self.checked(dict(rows[0], release=tag, order=[99])), [])

    def test_recorded_programs(self):
        d = record(machine='desk', system='Linux', way=dict(runner='next/run.py', program=''))
        self.assertEqual(self.checked(d), [])
        for field in ('program', 'driver', 'runner'):
            def merge(xs):
                if field == 'program':
                    xs[0]['program'] = xs[1]['program']
                else:
                    xs[0]['way'] = xs[1]['way']
            def row(speed):
                name = str(speed)
                return record(id=name, machine='desk', system='Linux', passes=[sample(speed)],
                              program=name if field == 'program' else 'app',
                              way={} if field == 'program' else {'runner' if field == 'runner' else 'program':name})
            rows = row(13), row(83)
            with self.subTest(field=field):
                self.assertEqual(self.checked(*rows, speeds=[13,83]), [])
                self.assertIn(field, str(self.checked(*rows, edit=merge, speeds=[48])))

    def test_driver_cannot_disappear(self):
        rows = [record(id=str(r), machine='desk', system='Linux', runtime='litert-lm', asked_replies=1,
                       release=f'v2.{r}', order=[2,r], passes=[sample(speed)], way=dict(program=str(r)))
                for r,speed in enumerate((13,83),1)]
        self.assertEqual(self.checked(*rows, moves=[]), [])
        found = self.checked(*rows, edit=lambda xs: xs[0]['way'].clear(), moves=[538])
        self.assertIn('driver', str(found))

    def test_native_passes(self):
        def native(n, speed):
            return dict(sample(speed, tokens=256, prefill_tps=500, ttft_ms=80), n=n,
                        prompt_tokens=1024, outside=dict(end_ms=3000))
        d = record(machine='desk', system='Linux', task='native-benchmark-1024x256',
                   program='litert_lm_replies.py', way=dict(runner='next/run.py'),
                   passes=[native(1,10), native(2,70), dict(native(3,90), prompt_split='512+1')])
        self.assertEqual(self.checked(d, speeds=[40]), [])
        def disable(xs):
            xs[0]['passes'][1]['counts'] = False
        self.assertIn('counts', str(self.checked(d, edit=disable, speeds=[10])))

    def test_first_reply_column(self):
        def relabel(xs):
            first = next(x for x in xs if x['id'].endswith('#first'))
            first['conditions']['reply'] = 'later'
        d = question(machine='desk', system='macOS 26', asked_replies=2, reply_wait=.2)
        self.assertEqual(self.checked(d), [])
        self.assertIn('reply', str(self.checked(d, edit=relabel)))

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
