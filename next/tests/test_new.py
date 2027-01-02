"""Exercise the public API directly, with no runner or external data."""
import copy
import json
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import support
from next import choose, fields, read, read_lists
from next.read import tables
from next.read.new import is_new, launches

# This example follows the runner’s record format and uses placeholder values.
EXAMPLE = r'''{"form": 1, "id": "2026-12-29-example/0007", "set": "2026-12-29-example", "launch": "r2.1", "start": "2026-12-29T20:15:00+09:00",
 "machine": "...", "unit": "10 digits of a hash", "system": "...", "processor": "cpu", "asked_processor": "cpu",
 "model": "qwen3-0.6b", "task": "short-chat", "prompt_mark": "sha256:...",
 "runtime": "example-engine", "program": "example", "program_mark": "sha256:...", "release": "v2.1", "order": [2, 1], "release_day": "2026-12-20", "own_build": false,
 "file": {"id": "qwen3-0.6b/gguf/Q8_0", "mark": "sha256:...", "name": "...", "repository": "...", "revision": "...", "path": "...", "bytes": 639446688, "public": true, "bits": "8 bit 1.00; 8.5 bits per weight"},
 "draft": null,
 "conditions": {"bits": "8", "draft": false, "context": "usual", "reply": "first"}, "context": null, "settings": {"threads": 4},
 "passes": [{"n": 1, "role": "first", "counts": true, "prompt_tokens": 19, "reply_tokens": 128, "values": {"decode_tps": {"v": 41.2, "how": "timed"}}}],
 "broken": null, "notes": [], "purpose": "cell", "state": {"before": {}, "after": {}}, "command": ["..."], "exit": 0, "reply": "the first 2,000 letters"}'''

def record(**changes):
    data = json.loads(EXAMPLE)
    data.update(changes)
    return data


def one(data, lists=None):
    row, = launches([('single', 'single.json', data)], lists or {})
    return row


def timed(v):
    return {'v': v, 'how': 'timed'}


def estimate(v, low, high):
    return {'v': v, 'how': 'estimate', 'low': low, 'high': high}


def ten():
    # Pair the two runtimes five times, reversing their order in every even pair.
    turns = ['alpha', 'unlisted', 'unlisted', 'alpha'] * 2 + ['alpha', 'unlisted']
    data = [record(id=f'set/{i:02}', launch=f'r{1 + (rt != "alpha")}.{1+i//2}',
                   start=f'2026-12-30T11:{50+i}:00+09:00', runtime=rt,
                   machine='desk', system='NewOS 1', context=1024, file={'mark': 'rev:R@x'})
            for i, rt in enumerate(turns)]
    # This date sorts earlier as text but is later in absolute time.
    data[-1]['start'] = '2026-12-29T23:59:00-04:00'
    data[0]['passes'][0].update(counts=False, why='The reply was empty')
    data[1]['conditions']['stream_shape'] = 'ring'
    data[1]['settings']['tiles'] = 7
    data[1]['unexpected'] = {'a': 'value'}
    data[2]['draft'] = dict(mark='name:helper', mode='adaptive', most=3)
    data[2]['conditions']['draft'] = True
    data[3]['conditions']['reply'] = 'later'
    for n in (2, 3):
        data[3]['passes'].append(dict(n=n, role='later', counts=True, values={'speed': timed(n)}))
    del data[4]['start']
    data[5]['passes'][0].update(reply_tokens=3, values={'ttft_ms': estimate(100, 80, None),
                                                      'decode_tps': estimate(20, 10, 40)})
    data[6].update(release='v5.9-beta', order=[5, 9])
    data[7]['state']['after'] = {'ceiling': 30, 'plugged': True}
    data[8].update(way={'mode': 'steady'}, builds=['z','a'], out={'*':'too short'},
                   guest=True, refused=True, lab=True, details={'comment':'read'}, prompt='p1')
    data[9]['context'] = 8192
    return [(d['id'], d['id']+'.json', d) for d in data]


TABLES = {
    'runtimes': {'alpha': {'id': 'alpha'}},
    'machines': {'desk': {'id':'desk', 'kind':'workstation'}},
    'releases': {('unlisted','v5.9-beta'): dict(runtime='unlisted', release='v5.9-beta',
                                               order=None, day='2026-11-01', label='snapshot')},
    'usuals': {('context','*','*'): dict(fact='context',runtime='*',machine='*',usual=8192),
               ('context','unlisted','desk'): dict(fact='context',runtime='unlisted',machine='desk',
                                                   usual=[1024,2048])},
    'files': {'f': dict(id='f',mark='sha256:abc',also=['rev:R@x'],facts={'bits':'4'},
                        bytes=500, public=False, make_up='4 bit 0.75, 8 bit 0.25'),
              'd': dict(id='d',mark='name:helper',bytes=15,make_up='small')},
    'asides': {'slow': dict(id='slow',when={'state.after.ceiling':{'below':31},
                                           'state.after.plugged':True, 'context': {'above':512}}),
               'manual': dict(id='manual'), 'edge': dict(id='edge',when={'state.after.ceiling':{'above':30}}),
               'missing': dict(id='missing',when={'state.after.unknown':True})}
}


class NewRecords(unittest.TestCase):
    def test_first_text_by_machine_and_task(self):
        data = record(kind='Mac', machine='desk')
        p = data['passes'][0]
        p['values'].update(prefill_tps=timed(400), ttft_ms=estimate(55, 45, 70))
        p['outside'] = dict(first_text_ms=125, last_text_ms=3160, end_ms=3200, texts=100)
        original = copy.deepcopy(data)
        rules = dict(platforms=[dict(machine='kind:Mac', setting='first_text', value=['short-chat*', 'long-context-*'])])
        before, after = one(data), one(data, rules)
        self.assertEqual(original, data)
        self.assertEqual(before['passes'][0]['values']['ttft_ms'], estimate(55, 45, 70))
        self.assertEqual(after['passes'][0]['values'], dict(before['passes'][0]['values'],
                         prefill_tps=dict(timed(152), order=400), ttft_ms=timed(125)))
        from next.read import current_launches, lists_api, new, SOURCE, RECORD, TO
        entry = {SOURCE:'example.json', RECORD:1, TO:[]}
        fresh = [('record', entry, dict(data, kind=None, system='macOS 27'), ((),None))]
        recent, _ = current_launches(new, fresh, lists_api.index(rules))
        new.finish_totals(recent)
        self.assertEqual(recent[0]['passes'][0]['values'], after['passes'][0]['values'])
        self.assertEqual(before, one(data, dict(platforms=[])))
        for other in (dict(data, kind='Linux'), dict(data, task='other')):
            self.assertEqual(one(other), one(other, rules))
        rules['platforms'][0]['value'] = ['*']
        for task in ('native-benchmark-20x128', 'fixed'):
            other = dict(data, task=task)
            self.assertEqual(one(other), one(other, dict(rules, tasks=[dict(id='fixed', family='native')])))

    def test_first_text_missing_in_one_pass(self):
        rules = dict(platforms=[dict(machine='desk', setting='first_text', value=['*'])])
        data = record(machine='desk', task='long-context-1024-gen256')
        first = data['passes'][0]
        first['values'].update(prefill_tps=timed(200), ttft_ms=timed(100))
        first['outside'] = dict(first_text_ms=250)
        for bad in ({}, dict(first_text_ms=0), dict(first_text_ms=True), dict(first_text_ms=float('inf'))):
            data['passes'] = [first, dict(first, n=2, role='later', outside=bad)]
            later, cold = launches([('x', 'x.json', data)], rules)
            self.assertEqual(cold['passes'][0]['values']['prefill_tps'], dict(timed(76), order=200))
            second = later['passes'][1]
            self.assertTrue(second['counts'])
            self.assertEqual(second['values']['decode_tps'], timed(41.2))
            self.assertFalse({'prefill_tps','ttft_ms'} & second['values'].keys())
            self.assertIn('Pass 2 has no time to the first text', ' '.join(later['notes']))
        row = one(dict(data, passes=[dict(first, prompt_tokens=None)]), rules)
        self.assertEqual(row['passes'][0]['values']['ttft_ms'], timed(250))
        self.assertNotIn('prefill_tps', row['passes'][0]['values'])
        from next.measurements import pass_total
        only_decode = dict(first, values=dict(decode_tps=timed(41.2)))
        row = one(dict(data, passes=[only_decode]), rules)
        self.assertIsNone(pass_total(row['passes'][0]))

    def test_shipped_text_clocks(self):
        book = support.with_mac_firsts(support.read_lists.read(support.LISTS))
        for kind in ('Mac', 'iPhone', 'Linux'):
            data = record(kind=kind, reply_wait=.2, start_before='same')
            p = data['passes'][0]
            p['values'].update(prefill_tps=timed(200), ttft_ms=timed(95))
            p['outside'] = dict(first_text_ms=125)
            for task in ('short-chat', 'long-context-1024-gen256', 'native-benchmark-20x128', 'vl-describe-catcouch-gen64'):
                values = one(dict(data, task=task), book)['passes'][0]['values']
                text = kind != 'Linux' and task.startswith(('short-chat', 'long-context'))
                self.assertEqual(values['prefill_tps'], dict(timed(152), order=200) if text else timed(200))
                self.assertEqual(values['ttft_ms'], timed(125 if text else 95))

    def test_rank_is_by_engine_when_the_displayed_order_is_reversed(self):
        from next.choose import choose
        from next.tests.test_choose import LISTS, run, sample
        book = support.read_lists.read(LISTS)
        book['platforms'] = [dict(machine='tulip', setting='first_text', value=['verse'])]
        records = []
        for runtime, rate, ms in [('reed', 600, 200), ('ash', 400, 100)]:
            p = sample(10, 3000, tokens=30, prefill_tps=rate, ttft_ms=60)
            p['outside'] = dict(first_text_ms=ms)
            d = run(runtime, runtime, passes=[p])
            records.append((runtime, d['source'][0], d))
        page, pairs, _ = choose(launches(records, book), book)
        pair = next(p for p in pairs if p['measure']=='prefill_tps' and p['view']=='newest')
        winner = page['numbers'][str(pair[pair['order']])]
        self.assertEqual(winner['runtime'], 'reed')
        self.assertEqual(winner['values']['prefill_tps']['v'], 150)
        self.assertEqual(winner['values']['prefill_tps']['order']['v'], 600)
        self.assertEqual(page['numbers'][str(pair[pair['for_best']])]['runtime'], 'ash')

    def test_only_measured_engine_rates_can_order_first_text_speeds(self):
        from next.check.stand_in import produce
        from next.choose import choose
        from next.tests.test_choose import LISTS, run, sample, estimate
        book = support.read_lists.read(LISTS)
        book['platforms'] = [dict(machine='tulip', setting='first_text', value=['verse'])]

        def start(runtime, rates, ms):
            passes = [dict(sample(10, 3000, tokens=50, prefill_tps=rate, ttft_ms=60),
                           n=i, outside=dict(first_text_ms=ms)) for i, rate in enumerate(rates, 1)]
            return runtime, runtime + '.json', run(runtime, runtime, passes=passes)

        for rates in ([None], [estimate(600, 1, 2000)], [500, None], [estimate(800, 1, 2000)],
                      [dict(v=800, how='outside')], [600]):
            with self.subTest(rates=rates):
                other = start('ash', [400, None], 100)
                other[2]['passes'][1]['counts'] = False
                xs = launches([start('reed', rates, 50), other], book)
                for page, pairs, _ in (choose(xs, book), produce(xs, book)):
                    reed = next(n for n in page['numbers'].values() if n['runtime'] == 'reed')
                    speed = reed['values']['prefill_tps']
                    self.assertEqual(speed['v'], 600)
                    self.assertNotIn('no_engine', speed)
                    self.assertNotIn('order', speed)
                    prompt = [p for p in pairs if p['measure'] == 'prefill_tps']
                    self.assertTrue(prompt)
                    for pair in prompt:
                        self.assertEqual(pair['may'], rates == [600])
                        self.assertEqual(pair['order'], 'a' if rates == [600] else 'open')
                    self.assertTrue(any(p['may'] for p in pairs if p['measure'] == 'ttft_ms'))

    def test_same_row_across_a_change_of_wait(self):
        from next.choose import choose
        from next.watch import watch
        from next.tests.test_choose import LISTS, run, sample
        book = support.read_lists.read(LISTS)
        book['platforms'] = [dict(machine='tulip', setting='first_text', value=['verse'])]
        for waits in (False, True):
            records = []
            for i, release in enumerate([1, 2, 2, 1, 1, 2]):
                p = sample(10, 3000, tokens=30, prefill_tps=500, ttft_ms=60)
                p['outside'] = dict(first_text_ms=100 * release, end_ms=3000)
                d = run(str(i), release=release, passes=[p], hour=12+i, form=1, builds=[str(release)])
                if waits and i >= 2: d['reply_wait'] = .2
                records.append((d['id'], d['source'][0], d))
            page, _, _ = choose(launches(records, book), book)
            self.assertEqual(len(page['rows']), 1)
            pairs = {p['measure']:p for p in watch(page, book)['pairs']}
            if waits:          # a pause before the reply keeps two numbers of one release apart
                self.assertEqual(sorted((n['release'], n.get('asides', [])) for n in page['numbers'].values()),
                                 [(r, words) for r in ('r1', 'r2') for words in ([], ['0.2 s pause between replies'])])
                for p in pairs.values():          # two releases are compared only where both or neither followed it
                    self.assertEqual(*(page['numbers'][str(p[k])].get('asides') for k in ('old', 'new')))
                continue
            self.assertEqual(len(page['numbers']), 2)
            for n in page['numbers'].values():
                rate = 300 if n['release']=='r1' else 150
                self.assertEqual(n['values']['prefill_tps']['v'], rate)
                self.assertEqual([x['values']['prefill_tps'] for x in n['watch']['launches']], [rate]*3)
            self.assertTrue(pairs['prefill_tps']['in_turns'])
            self.assertEqual(pairs['prefill_tps']['pct'], -50)
            self.assertEqual(pairs['decode_tps']['pct'], 0)

    def test_short_native_first_pass(self):
        task = dict(id='native-benchmark-1024x256', family='native', prompt_tokens=1024, tokens=256)
        first = dict(n=1, role='first', counts=False, prompt_tokens=1024, reply_tokens=255,
                     values=dict(prefill_tps=timed(1024), decode_tps=timed(25), ttft_ms=timed(1000)))
        data = record(task=task['id'], program='litert_lm_advanced_main', way=dict(runner='next/run.py'),
                      conditions={}, passes=[first, dict(first, n=2, role='later', counts=True, reply_tokens=256)])
        row = one(data, dict(tasks=[task]))
        self.assertIsNone(row['broken'])
        self.assertEqual(row['conditions']['reply'], 'later')
        self.assertFalse(row['passes'][0]['values'])

    def test_example(self):
        d = record()
        self.assertTrue(is_new(d))
        for obj in [[], None, 1, 'form', {}, {'form':'1'}, {'form':True}, {'form':2}]:
            self.assertIs(is_new(obj), False)
        row, = launches([(d['id'], d['id']+'.json', d)], {})
        for k in ('id set start machine unit system processor model task runtime program release '
                  'order release_day draft conditions context settings passes broken notes purpose').split():
            self.assertEqual(row[k], d[k], k)
        self.assertEqual(dict(row['file'], id=row['details']['file.id']), d['file'])
        self.assertEqual(row['source'], [d['id']+'.json'])
        self.assertEqual(row['day'], '2026-12-29')
        self.assertEqual(row['command'], ['...'])
        self.assertEqual(row['asides'], [])
        for k in 'launch asked_processor program_mark prompt_mark exit own_build reply'.split():
            self.assertEqual(row['details'][k], d[k])
        self.assertNotIn('form', row)

    def test_the_script_of_a_package(self):
        packages = {'mlx':'0.33.0', 'mlx-lm':'0.32.2'}
        way = dict(program='mlx_replies.py')
        row = one(record(program='mlx-lm', packages=packages, way=way))
        self.assertEqual((row['program'],row['way'],row['packages']), ('mlx-lm',way,packages))

    def test_rounds(self):
        data = ten()
        snapshot = copy.deepcopy((data,TABLES))
        result = launches(data,TABLES)
        self.assertEqual((data,TABLES),snapshot)
        self.assertEqual(len(result), 11)
        self.assertEqual([r['broken'] for r in result if r['broken']], ['No pass of it counts: The reply was empty'])
        self.assertEqual({r['day'] for r in result}, {'2026-12-29'})
        self.assertEqual([r['id'] for r in result], sorted([i for i,_,_ in data] + ['set/03#first']))
        for r in result:
            self.assertEqual(r['kind'],'workstation')
            self.assertEqual(r['file'],dict(mark='rev:R@x',bytes=500,public=False,bits='4 bit 0.75, 8 bit 0.25'))
            self.assertEqual(r['conditions']['bits'],'4')
            self.assertTrue(any('8' in n and '4' in n for n in r['notes']))
            for k in ['kind','context','bits','file.bytes','file.bits','file.public']:
                self.assertEqual(r['known'][k],'list')
        a,b,c,d,first,e,f,g,h,i,j = result
        self.assertEqual(b['runtime'],'unlisted')
        self.assertEqual(b['conditions']['stream_shape'],'ring')
        self.assertEqual(b['settings']['tiles'],7)
        self.assertEqual(b['details']['unexpected.a'],'value')
        self.assertEqual(c['draft'],dict(mark='name:helper',mode='adaptive',most=3,bytes=15,bits='small'))
        self.assertTrue(c['conditions']['draft'])
        self.assertEqual(c['known']['draft.bytes'],'list')
        self.assertEqual(d['source'],first['source'])
        self.assertEqual(d['conditions']['reply'],'later')
        self.assertEqual(first['conditions']['reply'],'first')
        self.assertEqual([p['counts'] for p in d['passes']],[False,True,True])
        self.assertEqual([p['counts'] for p in first['passes']],[True,False,False])
        self.assertTrue(all(p.get('why') for p in first['passes'] if not p['counts']))
        self.assertNotIn('why',first['passes'][0])
        self.assertIsNone(e['start'])
        self.assertIn('The record does not say when it ran',e['notes'])
        self.assertEqual(f['passes'][0]['values']['total_ms'],dict(estimate(200,130,None), made=True))
        self.assertEqual((g['release'],g['order'],g['release_day']),('v5.9-beta',None,'2026-11-01'))
        self.assertEqual((g['known']['order'],g['known']['release_day']),('list','list'))
        self.assertEqual([r['asides'] for r in result if r['asides']],[['slow']])
        self.assertEqual(h['known']['asides'],'list')
        self.assertEqual(h['details']['state.after.ceiling'],30)
        for k in ['way','out','guest','refused','lab','prompt']:
            self.assertEqual(i[k],data[8][2][k])
        self.assertEqual(i['details']['comment'],'read')
        self.assertEqual(i['builds'],['a','z'])
        self.assertEqual([x['conditions']['context'] for x in (a,b,j)],[1024,'usual',8192])

    def test_bytes(self):
        data = ten()
        def render():
            return json.dumps(launches(data,TABLES),allow_nan=False).encode()
        expected = render()
        data.reverse()
        rng = random.Random(17)
        for _ in range(50):
            self.assertEqual(render(),expected)
            rng.shuffle(data)

    def test_bad_and_good_together(self):
        items = [None, [], 'text', record(passes={}), record(passes='bad'), record(passes=[None]), record()]
        rows = launches([(str(i),'file',d) for i,d in enumerate(items)], {})
        self.assertEqual(len(rows),len(items))
        for r in rows[:-1]:
            self.assertTrue(r['broken'])
        self.assertIsNone(rows[-1]['broken'])
        for k in 'machine processor model task runtime file passes'.split():
            d = record()
            del d[k]
            for obj in (d,dict(d,**{k:None})):
                self.assertEqual(one(obj)['broken'],'The record does not say its '+k)
        self.assertEqual(one(record(start=None,set='unknown'))['broken'],'The record does not say its day')
        self.assertEqual(one(record(broken='Wrong processor'))['broken'],'Wrong processor')

    def test_clocks(self):
        a = one(record(start=None))
        self.assertEqual((a['day'],a['known']['day']),('2026-12-29','name'))
        self.assertEqual(one(record(start='2025-01-01T11:59:59Z'))['day'],'2024-12-31')
        self.assertEqual(one(record(start='2025-01-01T12:00:00Z'))['day'],'2025-01-01')
        self.assertTrue(one(record(set='2025-02-29-invalid',start=None))['broken'])
        # The first instant has a different *local noon date* than either UTC or text order would give.
        a,b,c = launches([('a','a',record(start='2025-01-02T13:00:00+14:00',kind='first')),
                          ('b','b',record(start='2025-01-01T20:00:00-06:00',kind='last')),
                          ('c','c',record(start=None,kind=None,system=None))],{})
        for r in [a,b,c]:
            self.assertEqual((r['day'],r['kind']),('2025-01-02','last'))

    def test_unusable_start_cannot_stop_the_set(self):
        stamps = ['2025-01-02T01:00:00', '2025-01-01', 'bad', 123, {}, '2025-05-06T11:59:59.1Z']
        rows = launches([(str(i),'one.jsonl',record(start=t)) for i,t in enumerate(stamps)],{})
        self.assertEqual(len(rows),len(stamps))
        self.assertEqual({r['day'] for r in rows},{'2025-05-05'})
        self.assertEqual([r['start'] for r in rows],[None]*5+[stamps[-1]])
        self.assertTrue(all(not r['broken'] for r in rows))

    def test_reply_classes_and_pass_details(self):
        d = record(conditions={}, passes=[dict(n=1,role='after start-up run',counts=True,reply='sample',
                                               values={'novel':timed(2)})])
        row = one(d)
        self.assertEqual(row['conditions']['reply'],'after start-up')
        self.assertEqual(row['details']['passes.0.reply'],'sample')
        d['passes'][0].update(role='first',counts=False,why='No reply',reply_tokens=0)
        d['passes'].append(dict(n=2,role='later',counts=True,values={'novel':timed(5)}))
        self.assertEqual(one(d)['conditions']['reply'],'later')
        for role in ('first','after start-up run'):
            for count in (None,12):
                d['passes'][0].update(role=role,reply_tokens=count)
                row = one(d)
                self.assertEqual(row['conditions']['reply'],'later')
                self.assertEqual(row['passes'][0]['why'],'No reply')
        d['passes'][0].update(reply_tokens=12,counts=True)
        del d['passes'][0]['why']
        rows = launches([('x','file',d)],{})
        self.assertEqual([[p['counts'] for p in r['passes']] for r in rows],[[False,True],[True,False]])

    def test_later_after_failure(self):
        d = ten()[3][2]
        d['conditions']['reply'] = 'first'
        d['passes'][0].update(counts=False, why='No reply')
        self.assertEqual(one(d)['conditions']['reply'], 'later')

    def test_first_saved_apart(self):
        item = ten()[3]
        item[2]['passes'][0].update(counts=False, why='Only the later replies count')
        later, first = launches([item], {})
        self.assertEqual(('later', 'first'), (later['conditions']['reply'], first['conditions']['reply']))
        self.assertEqual(timed(41.2), first['passes'][0]['values']['decode_tps'])

    def test_value_filter_and_total(self):
        def values(n, **vals):
            row = one(record(passes=[dict(role='first',n=1,counts=True,reply_tokens=n,values=vals)]))
            return row['passes'][0]['values']
        bad = [None, True, False, 0, -2, '2', [], {}, float('nan'), float('inf'), -float('inf')]
        v = values(3,**{str(k):timed(x) for k,x in enumerate(bad)}, energy=timed(3.5))
        # A measure that the record names and nobody can use stays, without a value.
        self.assertEqual(v,{'energy':timed(3.5),**{str(k):timed(None) for k in range(len(bad))}})
        self.assertEqual(values(3,ttft_ms=timed(100),decode_tps=timed(20),total_ms=timed(0))['total_ms'],dict(timed(200), made=True))
        self.assertEqual(values(3,ttft_ms=timed(100),decode_tps=timed(20),total_ms=timed(177))['total_ms'],timed(177))
        self.assertEqual(values(1,ttft_ms=estimate(10,None,20))['total_ms'],dict(estimate(10,None,20), made=True))
        self.assertEqual(values(3,ttft_ms=timed(100),decode_tps=estimate(20,None,40))['total_ms'],dict(estimate(200,150,None), made=True))
        # A stated time that ends before its own first token is no time of this reply.
        self.assertNotIn('total_ms',values(3,ttft_ms=timed(100),decode_tps=timed(20),total_ms=timed(77)))
        self.assertEqual(values(3,ttft_ms=estimate(100,80,200),decode_tps=estimate(20,10,40))['total_ms'],
                         dict(estimate(200,130,400), made=True))
        self.assertNotIn('total_ms',values(None,ttft_ms=timed(100),decode_tps=timed(50)))
        self.assertIn('No pass of it counts',one(record(passes=[dict(counts=True,values={'bad':timed(0)})]))['broken'])

    def test_lists_and_name_fallback(self):
        d = record(release='b13642-x',command=['prog','two words'])
        del d['order'], d['release_day']
        r = one(d)
        self.assertEqual((r['order'],r['known']['order'],r['command']),([13642],'name',['prog','two words']))
        self.assertIsNone(r['release_day'])
        d['release'] = 'v0.21.0-20261212'
        r = one(d)
        self.assertEqual((r['order'],r['release_day'],r['known']['release_day']),([0,21,0],'2026-12-12','name'))
        d['release'] = 'e908bb2'
        r = one(d)
        self.assertIsNone(r['order'])
        d['order'] = [3]
        r = one(d, {'releases':[dict(runtime=d['runtime'],release=d['release'],day='2026-01-01')]})
        self.assertEqual((r['order'],r['release_day']),([3],'2026-01-01'))

    def test_what_a_line_of_asides_may_ask(self):
        """Test alternative aside conditions, presence checks and fields of counted passes."""
        def words(when, **more): return one(record(**more), {'asides': [dict(id='w', label='the word', when=when)]})['asides']
        for when, holds in ([{'exit': 1}, {'exit': 0}], True), ([{'exit': 1}, {'exit': 2}], False), ({'state.before.warm': {'any': True}}, False), ({'release': None}, False), ({'passes.prompt_tokens': {'below': 100}}, True):
            with self.subTest(when=when): self.assertEqual(words(when), ['w'] if holds else [])
        warm = dict(state={'before': {'warm': 'Battery is at 41 C.', 'busy': 0}})
        self.assertEqual([words({'state.before.' + k: {'any': True}}, **warm) for k in ('warm', 'busy', 'none')], [['w'], ['w'], []])
        short = record()['passes']
        self.assertEqual([words({'passes.prompt_tokens': {'below': 100}}, passes=[dict(p, prompt_tokens=n, counts=c) for p in short]) for n, c in ((99, True), (100, True), (99, False))], [['w'], [], []])

    def test_a_library_for_the_cpu_that_somebody_chose(self):
        """The line of the public list: a setting in the record is one that somebody gave."""
        lists = {'asides': [line for line in support.read_lists.read(support.LISTS)['asides'].values() if line['id'] == 'trial setting']}
        for runtime, settings, words in (('litert-lm', dict(ynnpack='off'), ['trial setting']), ('litert-lm', dict(ynnpack='on', threads=4), ['trial setting']),
                                         ('litert-lm', dict(ynnpack='auto'), []), ('litert-lm', dict(threads=4), []), ('other', dict(ynnpack='off'), [])):
            with self.subTest(runtime=runtime, settings=settings):
                self.assertEqual(one(record(runtime=runtime, settings=settings), lists)['asides'], words)

    def test_what_a_word_holds_against_an_order(self):
        line = dict(id='w', label='the word', when={'exit': 0}, order=[{'as': 'behind', 'percent': 10}, {'measures': ['ttft_ms']}])
        every = ['decode_tps', 'prefill_tps', 'ttft_ms']
        self.assertEqual(one(record(), {'asides': [line]})['for_order'], [{'says': 'the word', 'measures': every, 'as': 'behind', 'percent': 10}, {'says': 'the word', 'measures': ['ttft_ms']}])
        self.assertEqual(one(record(), {'asides': [dict(line, measures=['decode_tps'], order=[{}])]})['for_order'], [{'says': 'the word', 'measures': ['decode_tps']}])

    def test_who_may_download_the_file(self):
        """Prefer the file list's access setting when present. Match warnings against the resolved value."""
        d = record(); d['file'].pop('public', None)
        asides = [dict(id='nobody knows', label='', when={'file.public': None}), dict(id='not public', label='', when={'file.public': False})]
        said = lambda **line: one(d, {'asides': asides, 'files': [dict(mark=d['file']['mark'], **line)]})['asides']
        self.assertEqual([said(), said(public=False), said(public=True), said(**{'from': 'hf:somebody/a-model'})], [['nobody knows'], ['not public'], [], []])

    def test_asides_match_raw_fields(self):
        d = record(asides=['original'], custom=None, known={'task':'list'})
        tables = {'asides': [dict(id='raw',when={'conditions.bits':'8','custom':None}),
                             dict(id='rewritten',when={'conditions.bits':'4'}),
                             dict(id='no',when={'conditions.draft':0}),
                             dict(id='missing',when={'custom.sub':None}),
                             dict(id='original',when={'exit':0})],
                  'files': [dict(mark=d['file']['mark'],facts={'bits':'4'})]}
        row = one(d,tables)
        self.assertEqual(row['asides'],['original','raw','missing'])       # null: also a field that is not there
        self.assertEqual(row['conditions']['bits'],'4')
        self.assertEqual(row['known']['task'],'list')
        self.assertEqual(row['details']['id'],d['id'])

    def test_list_context_and_release_precedence(self):
        d = record(runtime='alpha',machine='desk',context=1200)
        tables = {'usuals': [dict(fact='context',machine='desk',runtime='*',usual=512),
                             dict(fact='context',machine='*',runtime='alpha',usual=1200)],
                  'releases': [dict(runtime='alpha',release='v2.1',order=[9])]}
        r = one(d,tables)
        self.assertEqual((r['conditions']['context'],r['context']),('usual',1200))
        self.assertEqual((r['order'],r['release_day']),([9],d['release_day']))
        self.assertEqual(r['known']['order'],'list')
        self.assertNotIn('release_day',r['known'])
        self.assertEqual(one(dict(d, context=2048))['conditions']['context'],'usual')

    def test_repeated_mark_and_ambiguous_alias(self):
        mark = 'sha256:' + 'a' * 64
        first = {'id':'a', 'model':'m', 'kind':'gguf', 'from':'local', 'mark':mark,
                 'also':['name:shared'], 'facts':{'bits':'4'}, 'make_up':'4 bit 1.00'}
        second = dict(first, id='b', facts={'bits':'8'}, make_up='8 bit 1.00')
        with TemporaryDirectory() as folder:
            Path(folder, 'models.jsonl').write_text('{"id":"m","label":"Model"}\n')
            Path(folder, 'files.jsonl').write_text(json.dumps(first) + '\n' + json.dumps(second) + '\n')
            lists = read_lists.read(folder)
        self.assertEqual(lists.faults, [])
        self.assertEqual(list(lists['files'].values()), [first, second])
        self.assertEqual(lists.file_of(mark), first)
        self.assertIsNone(lists.file_of('name:shared'))
        for book in (lists, tables.index(lists)):
            with self.subTest(indexed='find' in book):
                row = one(record(conditions={}, file={'mark':mark}, draft={'mark':'name:shared'}), book)
                self.assertEqual(row['conditions']['bits'], '4')
                self.assertEqual(row['file']['bits'], first['make_up'])
                self.assertNotIn('bits', row['draft'])

    def test_unmeasured_width_on_page(self):
        mark = 'sha256:' + 'b' * 64
        line = {'id':'example', 'model':'qwen3-0.6b', 'kind':'gguf', 'from':'local', 'mark':mark}
        with TemporaryDirectory() as folder, TemporaryDirectory() as raw:
            def check(label, facts, expected, warned, known=None):
                Path(folder, 'files.jsonl').write_text(json.dumps(dict(line, facts=facts)))
                lists = read_lists.read(support.LISTS, folder)
                self.assertEqual(lists.file_of(mark)['facts'], facts)
                data = record(conditions={}, file={'mark':mark, 'bits':label}, known=known or {})
                Path(raw, 'one.json').write_text(json.dumps(data))
                (full,), _ = read.read(raw, lists)
                for row in (full, one(data, lists)):
                    with self.subTest(full=row is full, label=label, facts=facts, known=known):
                        column = read_lists.column_of(lists, row['conditions'], row['runtime'], row['machine'])
                        self.assertEqual(column.label, expected)
                        view, _, _ = choose.choose([row], lists)
                        page_row, = view['rows']
                        self.assertEqual(page_row['condition'], column.id)
                        cell = page_row['cells'][data['runtime']]
                        self.assertEqual(fields.TOLD_WIDTH in cell['beside']['newest'], warned)

            check('', {}, 'bits not told, first reply', False)
            check('Q4_K_M', {}, '4 bit, first reply', True)
            check('Q4_K_M', {}, '4 bit, first reply', True, known={'bits':'list'})
            check('Q4_K_M', {'bits':'8'}, '8 bit, first reply', False)

    def test_widths(self):
        for label, width in [('4-bit','4'), ('int8','8'), ('Q8_0','8'), ('4','4'), ('fp16',None), ('2 bit',None),
                             ('mixed int4/int8',None), ('',None)]:
            d = record(conditions={},file={'mark':'name:q','name':'Q8_0','bits':label})
            r = one(d, {'files':[dict(mark='name:q',public=True)]})
            self.assertEqual(r['conditions'].get('bits'),width)
            self.assertNotIn('bits',r['known'])
            self.assertEqual(r.get('bits_label'), label or None)
            self.assertEqual(r['conditions']['reply'],'first')
        self.assertEqual(one(record(conditions={'bits':'4'}), {'files':[dict(mark='sha256:...', facts={})]})
                         ['conditions']['bits'],'4')


if __name__ == "__main__":
    unittest.main()
