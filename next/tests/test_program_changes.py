"""Release comparisons require the same program, including tentative losses."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import support
from next import make, selection
from next.check import table
from next.tests.test_choose import LISTS, run, sample
from next.choose import choose
from next.watch import watch


class Programs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = support.read_lists.read(LISTS)
        shipped = support.read_lists.read(support.LISTS)
        cls.book['ways'] = shipped['ways']
        cls.book['measures']['memory_steady_mb'] = shipped['measures']['memory_steady_mb']

    def compare(self, before, after, faster=False, other_file=False):
        launches = []
        for i, release in enumerate([1, 2, 2, 1, 1, 2]):
            factor = 3 - release if faster else release
            p = sample(100 / factor, 100 * factor, 64, prefill_tps=600 / factor,
                       ttft_ms=80 * factor, memory_mb=50 * factor, memory_steady_mb=40 * factor)
            name, way = before if release == 1 else after
            launches.append(run(str(i), release=release, passes=[p], hour=i+1, builds=[str(release)],
                                mark='other' if other_file and release==1 else 'leaf', program=name, way=way))
        launches.append(run('other', 'ash', speed=40, hour=7))
        page, pairs, _ = choose(launches, self.book)
        self.assertEqual(len(page['numbers']), 3)
        pair = next(p for p in pairs if p['measure']=='decode_tps' and p['view']=='newest' and not p.get('strongest'))
        self.assertEqual(page['numbers'][str(pair[pair['order']])]['runtime'], 'reed')
        return page['rows'][0]['cells']['reed'], watch(page, self.book)

    def test_release_in_another_program(self):
        for old, new in (('llama.cpp', 'llama_server_replies.py'), ('mlx-swift', 'mlx-lm'),
                         ('litert-lm package', 'litert_lm_replies.py')):
            for faster in (False, True):
                cell, doc = self.compare((old, {}), (new, {}), faster)
                self.assertFalse(doc['changes'] or doc['pairs'] or doc['meta']['unsettled'] or doc['again'])
                self.assertNotIn('version faster', str(cell.get('beside')))
                self.assertEqual(len(cell.get('history', [])), 1)

    def test_program_in_the_method(self):
        for field in ('program', 'runner'):
            for other_file in (True, False):
                old, new = ('driver', {field:'app'}), ('driver', {field:'server'})
                cell, doc = self.compare(old, new, other_file=other_file)
                self.assertFalse(doc['changes'] or doc['pairs'] or doc['meta']['unsettled'] or doc['again'])
                self.assertNotIn('version faster', str(cell.get('beside')))

    def test_same_program(self):
        driver = ('mlx-lm', dict(program='mlx_replies.py', runner='next/run.py'))
        for faster in (False, True):
            cell, doc = self.compare(driver, driver, faster)
            self.assertEqual({p['measure'] for p in doc['pairs']}, self.book['measures'].keys())
            self.assertEqual(doc['changes'][0]['way'], 'faster' if faster else 'slower')
            if not faster: self.assertIn('older version faster', str(cell.get('beside')))

    def checked(self, starts):
        page, pairs, where = choose(starts, self.book, made=dict(at='2027-01-01T00:00:00Z', source='demo'))
        inputs = [dict(source=x['source'][0], record=None, went='number', to=where[x['id']], why=None)
                  for x in starts]
        return page, table.faults(starts, self.book, page, pairs, inputs, where=where)

    def test_history_checks_the_driver_and_runner_independently(self):
        # Change the function itself so every imported alias sees the fault.
        compare = selection.same_program
        self.addCleanup(setattr, compare, '__code__', compare.__code__)
        compare.__code__ = (lambda a,b,facts: True).__code__
        for field in ('program', 'runner'):
            starts = [run(str(r), hour=r, release=r, speed=300/r, total=100*r, way={field:str(r)})
                      for r in (1,2)]
            page, errors = self.checked(starts)
            self.assertEqual(len(page['rows'][0]['cells']['reed']['history']), 2)
            self.assertIn('history', str(errors))

    def test_two_methods_in_one_set(self):
        for field in ('program', 'runner'):
            with self.subTest(field=field):
                starts = [run(str(i), release=r, hour=i+1, speed=100 if app else 10,
                              way={field:'app' if app else 'server'})
                          for i,(r,app) in enumerate([(1,1),(2,0),(2,1),(1,0),(1,1),(2,0)])]
                page, review = self.checked(starts)
                self.assertEqual(review, [])
                numbers = list(page['numbers'].values())
                self.assertEqual(sorted(n['values']['decode_tps']['v'] for n in numbers), [10,10,100,100])
                doc = watch(page, self.book)
                self.assertFalse(doc['changes'] or doc['meta']['unsettled'])
                self.assertEqual(list(review.check_watch(doc)), [])
                with patch('next.fields.driver', return_value=(None,None)):
                    _, errors = self.checked(starts)
                self.assertTrue(errors)

    def test_watch_is_checked_against_launches(self):
        starts = [run(str(i), release=r, hour=i+1, builds=[str(r)],
                      passes=[sample(100/r, 100*r, 64, memory_mb=50*r)])
                  for i,r in enumerate([1, 2, 2, 1, 1, 2])]
        page, review = self.checked(starts)
        self.assertEqual(review, [])
        good = watch(page, self.book)
        self.assertEqual(list(review.check_watch(good)), [])
        for edit in (lambda w: w['pairs'].pop(), lambda w: w['pairs'].append(w['pairs'][0]),
                     lambda w: w['pairs'][0].update(pct=98), lambda w: w['pairs'][0].update(call='faster'),
                     lambda w: w['pairs'][0].update(confirmed=False), lambda w: w['pairs'][0].update(drop='regression'),
                     lambda w: w['pairs'][0].update(spread_n=4), lambda w: w['pairs'][0].update(days=[5,5]),
                     lambda w: w['pairs'][0].update(build_changed=False), lambda w: w['pairs'][0].update(enough=False),
                     lambda w: w['pairs'][0].update(spread=12), lambda w: w['pairs'][0].update(spread_from='cell'),
                     lambda w: w['meta'].update(pairs=0), lambda w: w['meta']['calls'].update(open=9),
                     lambda w: w['meta']['drops'].update(regression=9),
                     lambda w: w['meta']['changes']['reed'].update(slower=9),
                     lambda w: w['changes'][0]['facts'].update(releases=['a','b']),
                     lambda w: w['changes'][0]['facts'].update(machine='elsewhere'),
                     lambda w: w['changes'][0].update(clock='engine'),
                     lambda w: w['pairs'][0].update(clock='launches'),
                     lambda w: w['changes'].clear(), lambda w: w['changes'][0].update(way='faster'),
                     lambda w: w['changes'][0].update(percent=50), lambda w: w['changes'][0].update(to=99)):
            bad = deepcopy(good)
            edit(bad)
            with self.subTest(edit=edit):
                self.assertTrue(list(review.check_watch(bad)))

    def test_variants_share_alternating_evidence(self):
        starts = [run(str(i), release=r, hour=i+1, passes=[sample(memory_mb=50*r)])
                  for i,r in enumerate([1, 2, 2, 1, 1, 2])]
        starts.extend(run(f'{t}-{i}', release=2, day='2026-02-02', hour=t+i, settings=dict(threads=t),
                          passes=[sample(memory_mb=100)]) for t in (8, 9) for i in range(3))
        page, review = self.checked(starts)
        doc = watch(page, self.book)
        self.assertEqual(len(doc['changes']), 2)
        self.assertEqual(list(review.check_watch(doc)), [])

    def test_name_alone_across_sets(self):
        starts = [run(str(i), release=r, hour=i+1, mark='name:leaf', passes=[sample(memory_mb=50*r)])
                  for i,r in enumerate([1, 2, 2, 1, 1, 2])]
        later = run('later', release=2, day='2026-02-02', mark='name:leaf', passes=[sample(memory_mb=100)])
        page, review = self.checked([starts[0], later])
        doc = watch(page, self.book)
        self.assertFalse(doc['pairs'])
        loss, = doc['meta']['unsettled']
        self.assertEqual(loss['changed'], 'unsure')
        self.assertEqual(list(review.check_watch(doc)), [])
        loss['changed'] = None
        self.assertTrue(list(review.check_watch(doc)))
        page, review = self.checked(starts + [later])
        doc = watch(page, self.book)
        self.assertTrue(doc['changes'][0]['in_turns'])
        self.assertEqual(list(review.check_watch(doc)), [])

    def test_program_comparison_uses_the_watch_rules(self):
        from next.check import changes, rank
        self.assertIs(getattr(changes, 'same_program', None), rank.same_program)
        _, review = self.checked([run(str(r), hour=r, release=r, way=dict(runner=str(r))) for r in (1,2)])
        a,b = review.book.numbers
        self.assertFalse(rank.same_program(a,b))
        self.assertTrue(rank.same_program(a,b,{'program'}))
        b.data['program'] = 'another'
        self.assertFalse(rank.same_program(a,b,{'program'}))

    @patch('next.check.diagnostics.STOP_ON_RECORD_CHECKS', True)
    def test_build_stops_before_writing_an_invented_loss(self):
        from next.tests.test_withheld import question
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, 'records')
            root.mkdir()
            for i,r in enumerate([1, 2, 2, 1, 1, 2]):
                d = question(machine='desk', system='macOS 26', id=str(i), release=f'v2.{r}', order=[2,r],
                             runtime='litert-lm', asked_replies=2, reply_wait=.2, kept_files='read',
                             start=f'2026-12-29T{10+i}:00:00Z')
                (root/f'{i}.json').write_text(json.dumps(d))

            def invented(*args, **kwargs):
                result = watch(*args, **kwargs)
                p = result['pairs'][0]
                result['changes'].append(dict(row=p['row'], runtime=p['runtime'], measure=p['measure'],
                                              to=p['new'], way='slower', percent=98.7654, **{'from':p['old']}))
                return result

            out = Path(tmp, 'page')
            with patch('next.watch.watch', invented), patch.object(make, 'checkpoint', wraps=make.checkpoint) as write:
                status = make.main(['--records', str(root), '--out', str(out), '--made-at', '2027-01-01T00:00:00Z'])
            self.assertEqual(write.call_count, 0)
            self.assertEqual(status, 1)
            self.assertIn('release', Path(tmp, 'page.left-out.json').read_text())
            self.assertFalse((out/'watch.json').exists())

    def test_record_checks_report_without_removing_rows(self):
        from io import StringIO
        from next.tests.test_withheld import question

        def readings(originals, sources, lists, errors, groups, kinds):
            errors.add('passes', 'A different reading')
            raise ValueError('reading failed')

        def changes(*args):
            yield dict(text='A different release')
            raise ValueError('watch failed')

        with tempfile.TemporaryDirectory() as tmp:
            root, out = Path(tmp, 'records'), Path(tmp, 'page')
            root.mkdir()
            (root/'one.json').write_text(json.dumps(question(machine='desk', system='macOS 26')))
            with patch('next.check.diagnostics.STOP_ON_RECORD_CHECKS', False), \
                    patch.object(table, 'check_passes', readings), patch.object(table.changes, 'faults', changes), \
                    patch('sys.stderr', new_callable=StringIO) as log:
                status = make.main(['--records', str(root), '--out', str(out), '--made-at', '2027-01-01T00:00:00Z'])
            self.assertEqual(status, 0, log.getvalue())
            self.assertTrue((out/'index.html').is_file())
            data = json.loads(Path(tmp, 'page.left-out.json').read_text())
            self.assertEqual(data['passes'], [[]])
            lines = log.getvalue().split('The page was still published. These findings need a look.\n')[1].splitlines()
            self.assertEqual(lines[:4], [f['text'] for f in data['advisories']])
            for n,text in enumerate(('A different reading', 'reading failed', 'A different release', 'watch failed')):
                self.assertIn(text, lines[n])

    def test_swift_release_labels_after_placement(self):
        from next.for_page import place
        starts = [run(str(r), hour=r, release=r, speed=300/r, program='mlx-swift',
                      way=dict(runner='next/run.py')) for r in (1,2)]
        page, review = self.checked(starts)
        names = {('reed','*'):dict(runtime='reed', release='*', label='Swift *')}
        lists = dict(self.book, short_names=names)
        placed = place(page, lists)
        self.assertFalse(list(table.placed(page, placed, lists)))
        doc = watch(placed, lists)
        loss, = doc['meta']['unsettled']
        self.assertEqual(loss['facts']['releases'], ['Swift r1','Swift r2'])
        self.assertEqual(list(review.check_watch(doc, placed['numbers'])), [])
        loss['facts']['releases'] = ['r1','r2']
        self.assertTrue(list(review.check_watch(doc, placed['numbers'])))

    def test_possible_loss_uses_the_two_releases(self):
        page, review = self.checked([run(str(r), hour=r, release=r, speed=300/r) for r in (1,2)])
        self.assertEqual(review, [])
        doc = watch(page, self.book)
        self.assertEqual(list(review.check_watch(doc)), [])
        loss, = doc['meta']['unsettled']
        self.assertEqual(loss['percent'], 50)
        for field in ('machine', 'releases'):
            bad = deepcopy(doc)
            bad['meta']['unsettled'][0]['facts'][field] = 'invented'
            self.assertTrue(list(review.check_watch(bad)))
        loss['percent'] = 98
        self.assertTrue(list(review.check_watch(doc)))


if __name__ == '__main__':
    unittest.main()
