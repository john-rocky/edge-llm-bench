"""Regression tests for shared rows, record addresses and long answers."""
import gc
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests.support import read, LISTS, read_lists
from next.read import asides, way
from next.read.summary import local_tables, Rows
import render_leaderboard as board
from next.tests.test_contract import old


class Join(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[3])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root/'2026-12-15-example'
        self.folder.mkdir()

    def put(self, *items):
        path = self.folder/'measure.jsonl'
        path.write_text(''.join(json.dumps(x)+'\n' for x in items))

    def sample(self, n):
        return old(schemaVersion=1, id='s'+str(n),
                   device={'modelIdentifier':'One','systemName':'Linux'},
                   conditions={'launchID':'one','run':n,'iterationIndex':n},
                   metrics={'decodeTokensPerSecond':n*10,'generatedTokenCount':256,'promptTokenCount':3072,
                            'coldRun':n==1})

    def test_shared_rows_and_addresses(self):
        self.put(self.sample(2), self.sample(1), self.sample(3))
        with patch.object(asides,'of_records',wraps=asides.of_records) as before, \
             patch.object(way,'of_records',wraps=way.of_records) as after:
            (later,first),ledger = read.read(self.root,{})
        self.assertIs(before.call_args.args[1], after.call_args.args[1])
        rows = before.call_args.args[1]
        self.assertEqual(len(rows),3)
        self.assertTrue(all(isinstance(v,str) for row in rows for v in row.values()))
        self.assertEqual(first['records'], later['records'])
        self.assertEqual([x['record'] for x in later['records']],['s1','s2','s3'])
        self.assertEqual(len(later['source']),1)
        where = {first['id']:4,later['id']:3}
        for entry in read.went(ledger,where):
            self.assertEqual(entry['to'],[3,4])
        self.assertEqual([p['n'] for p in first['passes'] if p['counts']],[1])
        self.assertEqual([p['n'] for p in later['passes'] if p['counts']],[2,3])

    def test_same_arm_once(self):
        rows = Rows([{'cpu_capped':''}])
        with patch.object(board,'arm_row',return_value={}) as make:
            with local_tables(rows):
                board.arm_row(rows,include_cpu_capped=True)
                board.arm_row(list(rows))
            make.assert_called_once()

    def test_restore_on_failure(self):
        self.put(self.sample(1))
        before = (gc.get_threshold(), board.load, board.arm_row, board._first_steps)
        with patch.object(asides,'of_records',side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                read.read(self.root,{})
        self.assertEqual(before,(gc.get_threshold(),board.load,board.arm_row,board._first_steps))

    def test_missing_long_answer(self):
        self.put(old(id='only',task='native-benchmark-3072x128'))
        (a,),entries = read.read(self.root,{})
        self.assertEqual(entries[0]['record'],'only')
        self.assertEqual(a['details']['long_answer'],'no answer at this length')
        self.assertIn('answer at this length not checked',a['asides'])
        self.assertIsNone(a['broken'])

    def test_length_check_per_number(self):
        self.put(*(dict(self.sample(1), id='a'+str(i), task='native-benchmark-3072x256',
                        timestamp=f'2026-12-15T16:1{i}:00Z') for i in (1,2)))
        for shown,opened in ((True,{}),(True,{'speed':True}),(False,{})):
            verdict = {'shown':shown,'open':opened,'answer':'test result'}
            with patch.object(board,'long_answer',return_value=verdict) as check:
                launches,ledger = read.read(self.root,{})
            self.assertEqual(len(launches),2)
            check.assert_called_once()
            self.assertEqual(len(check.call_args.args[0]),2)
            for a in launches:
                self.assertEqual('answer at this length not checked' in a['asides'],bool(opened))
                self.assertEqual(a['broken'],None if shown else
                                 'The answer to a text of this length failed its check: test result')
            self.assertTrue(all(e['went']==('number' if shown else 'left-out') for e in ledger))



if __name__ == "__main__":
    unittest.main()
