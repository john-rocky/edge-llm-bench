"""The time of a whole reply: added up, clocked, or absent because the engine ran on."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.tests.test_v5 import Witness, cell, obj, TOTAL, estimate
from check.tests.test_table import launch, sample

SUM = "added up from the engine's own times"
ALL = 'the app did not stop the engine, so there is no time to the end of the reply'
SOME = 'the app did not stop the engine in some of the passes, so there is no time to the end of the reply'


def timed(v):
    return dict(v=v, how='timed')


class WholeReply(Witness):
    def other(self, **change):
        """The rest of a pass that has a speed beside its whole time."""
        p = dict(sample(), **change)
        p['values'] = dict(p['values'], decode_tps=timed(20))
        return p

    def test_a_sum_says_so(self):
        p = self.other(reply_tokens=3)
        p['values'].pop(TOTAL, None)
        p['values']['ttft_ms'] = timed(10)
        self.good(launch(1, passes=[p]))
        self.assertIs(obj(self.docs)['values'][TOTAL]['made'], True)
        self.assertIn(dict(measure=TOTAL, text=SUM), cell(self.view, 1)['beside']['newest'])
        self.spoil(lambda d: obj(d)['values'][TOTAL].pop('made'), 'shows made')

    def test_a_clock_does_not(self):
        p = dict(self.other(), outside=dict(end_ms=70))
        p['values'][TOTAL] = dict(timed(60), made=True)
        self.good(launch(1, passes=[p]))
        self.assertNotIn('made', obj(self.docs)['values'][TOTAL])
        p['values']['decode_tps'] = dict(timed(20), made=True)
        self.good(launch(1, passes=[p]))
        self.assertNotIn('made', obj(self.docs)['values']['decode_tps'])

    def test_an_estimate_says_both(self):
        p = self.other()
        p['values'][TOTAL] = dict(estimate(50, 40, 60), made=True)
        self.good(launch(1, passes=[p]))
        self.assertEqual([w['text'] for w in cell(self.view, 1)['beside']['newest'] if isinstance(w, dict) and w['measure'] == TOTAL], ['estimate', SUM])

    def test_an_engine_that_ran_on(self):
        cut, whole = self.other(ran_on=True), self.other()
        for passes, text in (([cut, cut], ALL), ([cut, whole], SOME), ([whole, dict(cut, counts=False)], None)):
            self.good(launch(1, passes=passes))
            n = obj(self.docs)
            self.assertEqual(TOTAL in n['values'], text is None)
            self.assertIn('decode_tps', n['values'])
            self.assertEqual([w for w in n.get('words', []) if 'did not stop' in w], [f'total_ms: {text}'] if text else [])
            why = str(cell(self.view, 1).get('why'))
            self.assertEqual(text[1:] in why if text else 'did not stop' in why, bool(text))
        self.good(launch(1, passes=[cut]))
        self.spoil(lambda d: cell(d[0], 1).update(why={'*': 'Not part of this measurement'}), 'why')

    def test_length_of_a_timed_reply(self):
        self.data['tasks'][0]['tokens'] = 100
        for size in (89, 90, 110, 111, None):
            with self.subTest(size=size):
                p = self.other(reply_tokens=size)
                self.good(launch(1, passes=[p]))
                words = [f'total_ms: for a reply of {size} tokens (100 asked)'] if size in (89, 111) else []
                self.assertEqual(obj(self.docs).get('words', []), words)
                self.spoil(lambda d: obj(d).update(words=['wrong length']), 'shows words')

    def test_unavailable_total(self):
        p = self.other(reply_tokens=3, total_unavailable=True)
        p['values'].pop(TOTAL)
        p['values']['ttft_ms'] = timed(10)
        self.good(launch(1, passes=[p]))
        self.assertNotIn(TOTAL, obj(self.docs)['values'])
        self.spoil(lambda d: obj(d)['values'].update(total_ms=dict(v=110, low=110, high=110)), 'shows measures')

    def test_single_token(self):
        p = self.other(reply_tokens=1)
        p['values'].pop(TOTAL)
        p['values']['ttft_ms'] = timed(10)
        self.good(launch(1, passes=[p]))
        value = obj(self.docs)['values'][TOTAL]
        self.assertEqual((value['v'], value['how'], value['made']), (10, 'timed', True))
        self.spoil(lambda d: obj(d)['values'][TOTAL].update(how='estimate'), 'shows how')


if __name__ == "__main__":
    unittest.main()
