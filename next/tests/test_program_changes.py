"""Release comparisons require the same program, including tentative losses."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import support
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


if __name__ == '__main__':
    unittest.main()
