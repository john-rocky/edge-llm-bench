"""Test small independent records. Run python3 -B -m unittest discover next/tests from the repository root."""
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from hashlib import sha256
from unittest import mock

OUT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(OUT))
from next.tests.support import LISTS
from next import read_lists
import next.read as next_read
from next.read import read
from next.read import numbers, shares, tables
from next.read.identity import content_key, release_order
from next.read_lists import column_of as match_column

def column_of(tables,*args):
    keyed={name:{(r["fact"],r["runtime"],r["machine"]) if name=="usuals" else r["id"]:r for r in rows} for name,rows in tables.items()}
    return match_column(keyed,*args)

PHONE = 'litert-lm'
APPLE = 'mlx'+'-swift'


def record(**change):
    return dict({'runtime':'future','engineVersion':'v0.21.0','task':'short-chat',
                 'model':dict(id='new/model',file='weights.bin',quantization='Q4_K_M'),
                 'timestamp':'2026-03-03T11:00:00+05:30',
                 'device':dict(systemName='New OS',modelIdentifier='new-machine',systemBuild='a'),
                 'conditions':dict(processor='tensor-grid',contextTokens=2048),
                 'metrics':dict(promptTokenCount=80,generatedTokenCount=41,
                                promptTokensPerSecond=100,decodeTokensPerSecond=20,
                                firstTokenLatencyMS=800,newSpeed=7)},**change)


def modern(**change):
    return dict(dict(form=1,id='example/1',launch='r2',set='example',machine='new',system='os',
                     start='2026-03-03T10:00:00Z',day='2026-03-02',runtime='engine',program='prog',
                     processor='cpu',model='machine-learning',task='test',file={'mark':'name:one'},
                     command=['go','two words'],conditions=dict(context='usual',draft=False,bits='8'),
                     settings={'threads':4},passes=[dict(n=1,role='first',counts=True,prompt_tokens=19,
                     reply_tokens=3,values={'decode_tps':dict(v=20,how='timed')})]),**change)


class KnownByItsSize(unittest.TestCase):
    """A record names a file and its size, and neither a commit nor a digest."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'files-of-old-records.json'
        tables.history.cache_clear()
        self.addCleanup(tables.history.cache_clear)
        patched = mock.patch.object(tables,'RENEWED',self.path)
        patched.start()
        self.addCleanup(patched.stop)

    def mark(self, size, day='2027-02-03', **said):
        contents = [dict(since='2026-10-11',bytes=10,sha256='a'*64), dict(since='2026-10-31',bytes=20,sha256='b'*64), dict(since='2027-01-05',bytes=20,sha256='c'*64)]
        self.path.write_text(json.dumps(dict(dict(names_read='2027-03-01T00:00',names=[dict(repo='new/model',file='weights.bin',contents=contents)],
                                                  sessions=[],commits=[]),**said)),encoding='utf-8')
        tables.history.cache_clear()
        one = record(timestamp=day+'T11:00:00Z')
        one['model'] = dict(one['model'],onDiskSizeBytes=size)
        with tempfile.TemporaryDirectory() as raw:
            Path(raw,'2027-02-03-set').mkdir()
            Path(raw,'2027-02-03-set','one.json').write_text(json.dumps(one),encoding='utf-8')
            launch, = read(raw,LISTS,tree='')[0]
        return launch['file']['mark'][:10]

    def test_one_content_of_that_size_is_the_file(self):
        self.assertEqual(self.mark(10),'sha256:aaa')
        self.assertEqual(self.mark(20,'2026-12-01'),'sha256:bbb')     # the third one came later

    def test_a_name_alone_proves_nothing(self):
        self.assertEqual(self.mark(20),'name:new/m')      # two contents of this size
        self.assertEqual(self.mark(30),'name:new/m')      # none of this size
        self.assertEqual(self.mark(10,names_read='2027-01-31T00:00'),'name:new/m')        # the names were read before this record

    def test_a_set_that_says_it(self):
        said = [dict(session='2027-02-03-set',file='weights.bin',sha256='d'*64)]
        self.assertEqual(self.mark(20,sessions=said),'sha256:ddd')


class Reader(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=OUT.parent)
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.raw=self.root/'results/raw'
        self.folder=self.raw/'sample'
        self.folder.mkdir(parents=True)

    def put(self,name,row):
        # Legacy records live under app-path-*. Session files, lists and new records live directly in the set folder.
        if 'metrics' in row and '/' not in name: name='app-path-new/'+name
        path=self.folder/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(row))

    def load(self,*rows,lists=None):
        for i,row in enumerate(rows):
            self.put(f'{i}.json',row)
        return read(self.root,{} if lists is None else lists)[0]

    def test_unknowns_and_six_only(self):
        d=record(futureOption=42)
        d['conditions']['kv_cache']='8bit'
        d['metrics'].update(totalGenerationTimeSeconds=3,total_ms=2990,memoryMedianMB=9,memoryPeakDuringDecodeMB=12)
        a,=self.load(d)
        self.assertIsNone(a['broken'])
        self.assertEqual((a['runtime'],a['processor'],a['model']),('future','tensor-grid','new/model'))
        self.assertEqual(a['details']['futureOption'],42)
        self.assertEqual(a['conditions'],dict(bits='4',context='usual',draft=False,kv_cache='8bit',reply='first'))
        v=a['passes'][0]['values']
        self.assertEqual(set(v),{'prefill_tps','decode_tps','ttft_ms','total_ms','memory_mb','memory_steady_mb'})
        self.assertEqual((v['total_ms']['v'],v['memory_mb']['v']),(2990,12))
        self.assertEqual(a['order'],[0,21,0])
        self.assertEqual(read(self.raw,{}),read(self.root,{}))

    def test_one_name_for_the_first_sitting_of_two_machines(self):
        """Each machine names its first set of runs of a day after the day alone. Only a record of the same launch is a copy."""
        one=modern(id='2026-03-03-plan/0001',set='2026-03-03-plan')
        for name,change in (('1-mac',{}),('2-copy',dict(notes=['added later'])),('3-phone',dict(machine='other')),
                            ('4-twin',dict(start='2026-03-03T10:00:09Z')),('5-no-start',dict(start=None)),('6-no-start',dict(start=None,machine='other'))):
            self.put(name+'.json',dict(one,**change))
        launches,entries=read(self.raw,{})
        self.assertEqual(['number','duplicate','number','number'],[x['went'] for x in entries][:4])
        self.assertEqual(['Duplicate of '+entries[0]['source']],[x['why'] for x in entries if x['went']=='duplicate'])
        self.assertEqual(5,len({x['id'] for x in launches}))

    def test_two_sets_of_one_name_on_one_machine(self):
        """Their launches are no copies of each other, and no number joins them. A true copy in a third folder adds nothing."""
        for folder,start in (('a','2026-03-03T10:00:00Z'),('b','2026-03-03T12:00:00Z'),('c','2026-03-03T12:00:00Z')):
            for n in (1,2):
                path=self.raw/folder/'2026-03-03-plan'/f'000{n}.json'
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(modern(id=f'2026-03-03-plan/000{n}',set='2026-03-03-plan',start=start.replace(':00Z',f':0{n}Z'))))
        launches,entries=read(self.raw,{})
        self.assertEqual(['2026-03-03-plan']*2+['b/2026-03-03-plan']*2,[x['set'] for x in sorted(launches,key=lambda x:x['source'])])
        self.assertEqual(['c/2026-03-03-plan/0001.json','c/2026-03-03-plan/0002.json'],[x['source'] for x in entries if x['went']=='duplicate'])

    def many(self):
        """Ordinary launches, a second copy of some, files that are no records, and records that are left out, also twice."""
        for n in range(60):
            at=f'2026-03-03T{n//60+10}:{n%60:02}:00Z'
            row=record(timestamp=at) if n%3 else modern(id=f'2026-03-03-plan/{n:04}',set='2026-03-03-plan',start=at)
            if n%12==4: row['device']=dict(row['device'],systemName='macOS',systemVersion='Version 27.0 (Build 26A5378j)')
            if n==31: row['conditions']=dict(row['conditions'],deep=json.loads('['*600+']'*600))      # too deep to be read, and no reason to stop
            self.put(f'{n:03}.json',row)
            if n%4==0: self.put(f'later/{n:03}.json',row)
            if n%15==0: (self.folder/f'{n:03}.cut.json').write_bytes(b'{"metrics":\xff')

    def test_several_processes_read_what_one_reads(self):
        """The same launches and the same ledger, in the same order, to the last field."""
        self.many()
        small=lambda items,size: shares.parts(items,7)
        started=[]
        class Pool(shares.ProcessPoolExecutor):
            def __init__(pool,count,*rest): started.append(count); super().__init__(count,*rest)
        with mock.patch.object(next_read,'parts',small), mock.patch.object(numbers,'parts',small), mock.patch.object(shares,'ProcessPoolExecutor',Pool):
            with mock.patch.object(shares,'cores',lambda: 1): one=read(self.raw,{})
            self.assertEqual(started,[])
            with mock.patch.object(shares,'cores',lambda: 3): several=read(self.raw,{})
        if hasattr(os,'fork'): self.assertEqual(started[0],3)
        self.assertEqual(repr(several),repr(one))
        self.assertEqual({'number','left-out','duplicate','unreadable'},{x['went'] for x in one[1]})
        if sys.version_info<(3,12): self.assertIn('Invalid record data (RecursionError)',{x['why'] for x in one[1]})
        copies=[x for x in one[1] if x['went']=='duplicate']
        self.assertTrue(any(x['to']==[] for x in copies),'a second copy of a record that is left out')
        for x in copies: self.assertEqual(list(x),['source','record','went','to','why',*['set'][:not x['to']]])        # it says no more than whose copy it is

    @unittest.skipUnless(hasattr(os,'sched_getaffinity'),'one process reads everything here')
    def test_a_process_that_dies_is_no_record_less(self):
        self.many()
        parent,whole=os.getpid(),next_read.Alone.read
        def die(*args):
            if os.getpid()!=parent: os._exit(0)
            return whole(*args)
        with mock.patch.object(next_read,'parts',lambda items,size: shares.parts(items,7)), mock.patch.object(shares,'cores',lambda: 2), \
                mock.patch.object(next_read.Alone,'read',die), self.assertRaises(shares.BrokenProcessPool):
            read(self.raw,{})

    @unittest.skipUnless(hasattr(os,'sched_getaffinity'),'one process reads everything here')
    def test_an_error_ends_the_other_processes(self):
        """Nobody waits for the files that are still to be read."""
        self.many()
        read_one=next_read.one
        def one(path,*rest):
            if path.name=='001.json': raise OSError(5,'the disk')
            return read_one(path,*rest)
        with mock.patch.object(next_read,'parts',lambda items,size: shares.parts(items,3)), mock.patch.object(shares,'cores',lambda: 2), \
                mock.patch.object(next_read,'one',one):
            try: read(self.raw,{})
            except OSError as err: self.assertEqual(('the disk',[]),(err.strerror,multiprocessing.active_children()))
            else: self.fail('no error')

    def test_an_error_in_the_words_ends_the_other_processes(self):
        """The same where the launches are told what their numbers say."""
        self.many()
        with mock.patch.object(numbers,'parts',lambda items,size: shares.parts(items,1)), mock.patch.object(shares,'cores',lambda: 3), \
                mock.patch.object(numbers,'said_of',lambda *_: [(5,(),None)]):
            try: read(self.raw,{})
            except TypeError: self.assertEqual([],multiprocessing.active_children())
            else: self.fail('no error')

    def test_bad_line_duplicate_and_runner(self):
        text=json.dumps(record())
        (self.folder/'a.jsonl').write_text('\n'.join([text,'{"runtime":',text,json.dumps(record(task='long-context',timestamp=None))]))
        self.put('SESSION.json',dict(device='lab'))
        self.put('status.json',dict(ready=True))
        (self.folder/'cut.json').write_bytes(b'{"metrics":\xff')
        launches,entries=read(self.raw,{})
        self.assertEqual(len(launches),2)
        self.assertEqual([x['went'] for x in entries],['number','unreadable','duplicate','number','unreadable'])
        self.assertEqual(entries[0]['to'],entries[2]['to'])
        self.assertEqual(len({x['id'] for x in launches}),2)
        self.assertEqual(launches[1]['day'],'2026-03-02')

    def test_missing_fields(self):
        for key,field in [('device','machine'),('model','model'),
                          ('conditions','processor'),('timestamp','day')]:
            d=record()
            d.pop(key)
            self.assertEqual(self.load(d)[0]['broken'],'The record does not say its '+field)
            self.assertEqual(read(self.raw,{})[1][0]['went'],'left-out')
        self.assertEqual(self.load(record(model=dict(id='one')))[0]['broken'],'The record does not say its file')
        a,=self.load(record(metrics={'decodeTokensPerSecond':9,'firstTokenLatencyMS':4}))
        self.assertNotIn('total_ms',a['passes'][0]['values'])
        self.assertIsNone(a['passes'][0]['prompt_tokens'])

    def test_digest_and_list_priority(self):
        a,b,c=record(),record(),record()
        a['model']['sha256']='1'*64
        b['model']['sha256']=c['model']['sha256']='1'*63+'2'
        c['model']['file']='alias'
        listing={'id':'one','mark':'sha256:'+'1'*64,'facts':{'bits':'8'},'public':True,'make_up':'8 bit 1.00'}
        rows=self.load(a,b,c,lists={'files':[listing]})
        f,g,h=[x['file'] for x in rows]
        self.assertNotEqual(f['mark'],g['mark'])
        self.assertEqual(g['mark'],h['mark'])
        self.assertIsNone(g['public'])
        self.assertEqual((f['bits'],rows[0]['conditions']['bits']),('8 bit 1.00','8'))
        self.assertEqual(rows[0]['known']['bits'],'list')
        self.assertTrue(rows[0]['notes'])
        with self.assertRaisesRegex(ValueError,'1{64}'):
            read(self.raw,{'files':[listing]*2})
        again=dict(listing,also=[listing['mark']])          # its own mark once more in the same line is one mark
        self.assertEqual(self.load(a,lists={'files':[again]})[0]['conditions']['bits'],'8')

    def test_folder_and_revision(self):
        d=record(model=dict(id='group/folder',primaryFile='model.safetensors',hfFilePatterns=['*'],revision='commit'))
        x,=self.load(d)
        self.assertEqual((x['file']['name'],x['file']['mark']),('folder','rev:group/folder@commit'))
        d['model']=dict(id='org/repo',file='dir/a',revision='rev')
        x,=self.load(d)
        self.assertEqual((x['file']['name'],x['file']['mark']),('a','rev:org/repo@rev/dir/a'))
        d['conditions']['openedFiles']=[dict(name=k,sha256=k*64) for k in 'ba']
        x,=self.load(d)
        expected=sha256(('a '+'a'*64+'\nb '+'b'*64).encode()).hexdigest()
        self.assertEqual(x['file']['mark'],'sha256:'+expected)
        self.assertEqual(content_key({'x':'abc'}),'abc')

    def test_two_marks_of_one_download(self):
        """What an older tool wrote of the opened files and what a newer one wrote of all of them lead to one line, so that both sets of runs are of one file."""
        files = read_lists.read(LISTS)["files"].values()
        for model, *marks in (("gemma-4-12b-it", "4bf215d898a1", "0d58feed0c98"), ("gemma-4-26b-a4b-it", "a0dac12b3c2d", "29ec335f7506"), ("qwen3.8-27b", "34e53093d6a2", "32cb2ca6477d")):
            with self.subTest(model):
                self.assertEqual([[f["model"] for f in files if any(m.startswith("sha256:" + mark) for m in (f["mark"], *f.get("also", ())))] for mark in marks], [[model]] * 2)

    def test_public_by_digest_and_external_lists(self):
        d=record()
        d['model']['sha256']='b'*64
        self.put('models.jsonl',dict(id='new',label='new'))
        self.put('files.jsonl',dict(id='m',model='new',kind='weight',**{'from':'hf:new/model'},mark='sha256:'+'b'*64,facts=dict(bits='16'),public=False))
        x,=self.load(d,lists=self.folder)
        self.assertEqual(x['conditions']['bits'],'16')
        self.assertIs(x['file']['public'],False)
        path=self.folder/'files.jsonl'
        path.write_text(path.read_text()+'\n'+path.read_text())
        with self.assertRaisesRegex(ValueError,'files.jsonl:2'):
            read(self.root,self.folder)
        path.write_text('{}\nx')
        with self.assertRaisesRegex(ValueError,'files.jsonl:2'):
            read(self.root,self.folder)

    def test_a_file_made_for_another_processor(self):
        """Older records say it too, and an engine that ran where its file's page says does not."""
        files=dict(file=dict(mark='sha256:'+'b'*64,model='new',kind='weight',made_for=[dict(processor='gpu')]))
        for processor,said in (('cpu',['ran with the file made for the gpu']),('gpu',[])):
            d=record(id=processor)
            d['model']['sha256']='b'*64
            d['conditions']['processor']=processor
            x,=self.load(d,lists=dict(files=files))
            self.assertEqual([w for w in x['asides'] if 'made for' in w],said)

    def test_body_width(self):
        """Match the legacy leaderboard by inferring only 4 or 8 bits from the start of the label. Preserve the full label and flag inferred widths."""
        for label in ('mixed int4/int8','int2/int4/int8','fp16','body 4-bit group 64','own export: int8 weights','8da4w: int8 x int4','unrecorded',''):
            with self.subTest(label):
                x,=self.load(record(model=dict(id='new',file='q4.bin',quantization=label)))
                self.assertEqual((x['conditions'].get('bits'),x.get('bits_told'),x.get('bits_label')),(None,None,label or None))
        for label,expected in [('int8','8'),('4-bit','4'),('INT4 (int4 in the large matrices, int8 in the others)','4'),('Q8_0','8'),('UD-Q4_K_XL','4')]:
            with self.subTest(label):
                x,=self.load(record(model=dict(id='new',file='f',quantization=label)))
                self.assertEqual((x['conditions']['bits'],x['bits_told'],x['bits_label']),(expected,True,label))

    def test_width_pattern_matches_legacy_leaderboard(self):
        from next.read.identity import SAID_WIDTH
        import render_leaderboard as page
        self.assertEqual((SAID_WIDTH.pattern,SAID_WIDTH.flags),(page._SAID_SIZE.pattern,page._SAID_SIZE.flags))

    def test_corrected_label_preserves_original_in_notes(self):
        from bench_common import REWORDED_LABELS
        said=f'The record itself labels the file "{REWORDED_LABELS[0][0]}".'
        d=record(); d['model']['quantization']=REWORDED_LABELS[0][0]; a,=self.load(d)
        self.assertEqual((a['bits_label'],a['conditions'].get('bits'),a.get('bits_told')),(REWORDED_LABELS[0][1],'4',True))
        self.assertEqual(a['notes'].count(said),1)
        d['model']['quantization']='INT4'; self.assertFalse([n for n in self.load(d)[0]['notes'] if 'labels the file' in n])

    def test_a_reworded_label_of_a_record_of_the_new_form(self):
        from bench_common import REWORDED_LABELS
        old,now=REWORDED_LABELS[0]
        d=modern(file={'mark':'name:new','bits':old}); d['conditions'].pop('bits'); a,=self.load(d)
        self.assertEqual((a['bits_label'],a['conditions'].get('bits'),a.get('bits_told')),(now,'4',True))
        self.assertEqual([n for n in a['notes'] if 'label' in n],[f'The record itself labels the file "{old}".'])

    def test_unit_and_system(self):
        a,b,c=record(),record(),record()
        for d in a,b,c:
            d['device'].update(serial='not for display',modelIdentifier='SM-S942Q',systemName='Android',
                               systemVersion='16',systemBuild='A/B',securityPatch='2026-01-01')
        b['device'].update(modelIdentifier='SM-S942U1',serial='different')
        c['device'].update(ddp={'deviceId':'lab'},systemBuild='A/C')
        a,b,c=self.load(a,b,c)
        self.assertNotEqual(a['machine'],b['machine'])
        self.assertEqual(c['machine'],'SM-S942Q (DDP lab)')
        self.assertEqual(a['system'],'Android 16 (A/B)')
        self.assertNotEqual(a['unit'],b['unit'])
        self.assertEqual(a['unit'],c['unit'])
        self.assertRegex(a['unit'],r'^[0-9a-f]{10}$')
        self.assertNotEqual(a['system'],c['system'])
        self.assertNotIn('not for display',json.dumps([a,b,c]))

    def test_system_spellings(self):
        for system,v,expected in [('macOS','Version 26.2 (Build 25C56)','macOS 26.2 (25C56)'),
                ('Windows','Microsoft Windows 11 Home 10.0.26300.10251','Windows 11 (26300.10251)')]:
            x,=self.load(record(device=dict(modelIdentifier='x',systemName=system,systemVersion=v)))
            self.assertEqual(x['system'],expected)

    def test_draft(self):
        for ask,ran,reason in [(True,0,'A draft model was asked for and did not run'),
                               (False,3,'A draft model ran that was not asked for'),(False,0,None),(True,2,None)]:
            d=record()
            d['conditions'].update(speculativeDecoding=ask,drafter=dict(file='helper',guessedTokens=ran,most=5))
            x,=self.load(d)
            self.assertEqual(x['broken'],reason)
            self.assertIs(x['conditions']['draft'],bool(ask and ran))
            if ask:
                self.assertEqual((x['draft']['name'],x['draft']['most']),('helper',5))
            else:
                self.assertIsNone(x['draft'])

    def test_clock_and_night(self):
        a,b=self.load(record(timestamp='20260302T010101+05'),record(timestamp='2026-03-01T22:00:00Z'))
        self.assertEqual(a['day'],'2026-03-01')
        self.assertEqual(a['day'],b['day'])
        self.folder=self.folder.rename(self.raw/'2026-02-28-campaign')
        self.assertEqual({x['day'] for x in read(self.root,{})[0]},{'2026-03-01'})
        when='2026-03-02T03:04:05.1234567'
        a,b=self.load(record(timestamp=when),record(timestamp='2026-03-02T22:00Z'))
        self.assertEqual((a['day'],a['start']),('2026-03-01',when+'+00:00'))
        self.assertIn('offset',' '.join(a['notes']))

    def test_package_identity(self):
        wrong = 'mlx 0.33.0 + mlx-lm 0.32.3'
        right = 'mlx 0.33.0 + mlx-lm 0.32.2'
        old = record(runtime='mlx-lm', engineVersion='0.33.0', engineArtifact=wrong)
        cases = {
            'twice': dict(old, engineArtifact=wrong+' + mlx-lm 0.32.2'),
            'spaces': dict(old, engineArtifact='mlx-lm  \t0.32.3 + '+right),
            'artifact': dict(old, engineArtifact=right, engine_artifact=wrong),
            'details': dict(old, engineArtifact=right, details=dict(engine_artifact=wrong)),
            'packages': modern(id='example/3', runtime='mlx', program='mlx-lm', release='0.33.0',
                               packages={'mlx':'0.33.0','mlx-lm':'0.32.2','MLX__lm':'0.32.3'}),
            'override': dict(old, engineVersion='mlx:0.33.0', program='other'),
            'normalized': dict(old, engineArtifact='mlx 0.33.0 + MLX_LM 0.32.3 + mlx-lm 0.32.2'),
            'wheel': dict(old, engineArtifact=wrong+' + file.whl'),
            'fields': dict(old, engineArtifact='mlx 0.33.0 + mlx-lm 0.32.2', conditions=dict(old.get('conditions') or {}, engines={'mlx':'0.33.0','mlx-lm':'0.32.3'})),
            'alias': dict(old, program='mlx_lm.generate'),
            'arm': dict(old, runtime='mlx_lm.generate'),
            'runner': modern(runtime='mlx', program='mlx_lm.generate', release='0.33.0',
                             packages={'mlx':'0.33.0','mlx-lm':'0.32.3'}),
            'both': modern(id='example/2', launch='r3', runtime='mlx', program='mlx-lm', release='0.33.0',
                           packages={'mlx':'0.33.0','mlx-lm':'0.32.2'}, engine_artifact=wrong+' + mlx-lm 0.32.2'),
        }
        for case, row in cases.items():
            self.put(case+'.json', row)
        self.put('script.json', modern(id='example/4', runtime='mlx', program='mlx_replies.py', release='0.33.0'))
        found, inputs = read(self.root, read_lists.read(LISTS))
        omitted = {Path(x['source']).stem:x['why'] for x in inputs if x['went']=='left-out'}
        for name in cases:
            with self.subTest(name=name):
                self.assertIn('mlx-lm 0.32.3', omitted.get(name,''))
                self.assertIn('mlx-lm 0.32.2', omitted[name])
        self.assertIn('does not name', omitted.get('script',''))
        self.assertFalse(found)

    def test_a_count_named_repeat(self):
        """An older record counts its turns under the word that names the command in a new one."""
        for turn in (1, [], None):
            with self.subTest(turn=turn): self.assertTrue(self.load(record(repeat=turn), lists=read_lists.read(LISTS)))
        self.assertTrue(self.load(record(repeat=None, way='gpu'), lists=read_lists.read(LISTS)))

    def test_swift_with_python_packages(self):
        row = modern(runtime='mlx', program='mlx-swift', release='0.33.0',
                     packages={'mlx':'0.33.0','mlx-lm':'0.33.1'})
        lists = read_lists.read(LISTS)
        self.assertFalse(self.load(row, lists=lists))
        self.assertFalse(read_lists.package_set(lists, row))

    def test_other_packages(self):
        lists = read_lists.read(LISTS)
        tag = '0.33.0'
        right = {'mlx':tag, 'mlx-lm':'0.32.2'}
        old = record(runtime='mlx-lm', engineVersion=tag)
        new = modern(runtime='mlx', program='mlx-lm', release=tag)
        good = dict(old, engineArtifact='mlx 0.33.0 + mlx-metal 0.33.0 + mlx-lm 0.32.2',
                    packages={'MLX_LM':'0.32.2', 'mlx_metal':'0.33.1'})
        self.put('good.json', good)
        self.put('other.json', dict(new, packages=dict(right, **{'mlx-lm':'0.32.1'})))
        self.put('alone.json', dict(old, engineArtifact='mlx 0.33.0 + mlx-lm 0.32.3'))
        self.put('partial.json', dict(old, engineArtifact='mlx-lm 0.32.2'))
        self.put('missing.json', dict(new, id='missing'))
        self.put('early.json', dict(new, id='early', release='0.34.0', packages=dict(right, mlx='0.34.0')))
        found, inputs = read(self.root, lists)
        omitted = {Path(x['source']).stem:x['why'] for x in inputs if x['went']=='left-out' and not x['to']}
        self.assertEqual(set(omitted), {'other','alone','missing','partial','early'})
        for name,version in [('other','0.32.1'), ('alone','0.32.3')]:
            self.assertIn('mlx-lm '+version, omitted[name])
            self.assertIn('mlx-lm 0.32.2', omitted[name])
            self.assertIn('mlx 0.33.0', omitted[name])
        for name in ('missing','partial'):
            self.assertIn('does not name', omitted[name])
        self.assertIn('no settled packages', omitted['early'])
        self.assertIn('python3 -B next/releases.py packages mlx --release 0.34.0 --into next/lists/packages.jsonl', omitted['early'])
        self.assertEqual([x['packages'] for x in found], [right])
        lists.pop('packages')
        found, inputs = read(self.root, lists)
        self.assertEqual([], found)
        self.assertTrue(all('no settled packages' in x['why'] for x in inputs))

    def test_mlx_releases(self):
        """The two record formats count the same engine releases. Only the script belongs in the way."""
        from next.choose import choose
        from next.check.table import faults
        from next.for_page import place
        from next.read import went
        from next.watch import watch
        lists = read_lists.read(LISTS)
        version = '0.32.2'
        for tag in ('0.32.5','0.33.0'):
            artifact = 'mlx '+tag+' + mlx-metal '+tag+ ' + mlx-lm '+version
            d = record(runtime='mlx-lm',engineVersion=tag,engineArtifact=artifact)
            d['conditions']['processor'] = 'gpu'
            d['device'].update(systemName='macOS',modelIdentifier='Mac16,9')
            d['model']['sha256'] = '1'*64
            self.put(tag+'.json',d)
            self.put('new'+tag+'.json', modern(id=tag,runtime='mlx',program='mlx-lm',release=tag,builds=[tag],
                     packages={'mlx':tag,'mlx-lm':version},way={'runner':'next/run.py','program':'mlx_replies.py'},
                     machine='Mac16,9',processor='gpu',model='new/model',task='short-chat',file={'mark':'sha256:'+'1'*64},
                     conditions=dict(bits='4',reply='first'),settings={},context=2048,
                     passes=[dict(n=1,role='first',counts=True,prompt_tokens=80,reply_tokens=41,
                                  values={k:dict(v=v,how='timed') for k,v in [('decode_tps',21),('ttft_ms',700),('prefill_tps',110)]})]))
        listed, = (r for r in lists['releases'].values() if r['runtime']=='mlx' and r['order']==[0,33,0])
        self.put('by-hash.json',dict(d,runtime='mlx-swift',engineVersion=listed['release']))
        xs,records = read(self.root,lists)
        view,pairs,where = choose(xs,lists,made=dict(at='2026-03-03T11:00:00Z'))
        self.assertEqual([],faults(xs,lists,view,pairs,list(went(records,where)),where=where,records=records,today=False))
        number = next(n for n in view['numbers'].values() if n['program']=='mlx-lm')
        with mock.patch.dict(number, packages={'mlx':number['release'], 'mlx-lm':'0.32.1'}):
            errors = faults(xs,lists,view,pairs,list(went(records,where)),where=where,records=records,today=False)
            self.assertIn('packages', str(errors))
        row, = view['rows']
        numbers = place(view,lists,pairs)['numbers']
        top = [numbers[str(i)] for i in row['cells']['mlx']['all']]
        self.assertEqual([n['order'] for n in top],[[0,33,0]]*2+[[0,32,5]]*2+[[0,33,0]])
        self.assertCountEqual([n['label'] for n in top],['0.33.0']+['py 0.33.0']*2+['py 0.32.5']*2)
        w = watch(view,lists)
        line, = (c for c in w['meta']['compared'] if c.get('program')=='mlx-lm')
        self.assertEqual((line['program'],line['release']),('mlx-lm','0.33.0'))
        ids = {int(i) for i,n in numbers.items() if n['session']=='example'}
        self.assertTrue(any({p['old'],p['new']}==ids for p in w['pairs']))
        self.assertIn(dict(text='with mlx-lm 0.32.2', details=True),
                      place(view,lists,pairs)['rows'][0]['cells']['mlx']['beside']['newest'])
        for n in top:
            version = '0.32.2' if n['program']=='mlx-lm' else None
            if version:
                self.assertEqual(n['packages'], {'mlx':n['release'], 'mlx-lm':version})
            self.assertEqual([s for s in n['words'] if s.startswith('with ')],['with mlx-lm '+version] if version else [])

    def test_swift_releases(self):
        from next.choose import choose
        from next.check.table import faults
        from next.for_page import place
        from next.read import went
        from next.watch import watch
        lists = read_lists.read(LISTS)
        pins = {'mlx-swift':'0.33.0','mlx-swift-lm':'3.33.0'}
        commit = 'ca661dc6885f8603e911746838b60d312439a368'
        earlier = '60bd0d7880c82980f9481f8be78862e9b63c58a3'
        d = record(runtime=APPLE,timestamp='2026-03-03T11:00:00Z')
        d['conditions']['processor'] = 'gpu'
        d['device'].update(systemName='macOS',modelIdentifier='Mac16,9')
        d['model']['sha256'] = '1'*64
        for tag in (commit, earlier, '0.33.1'):
            artifact = 'mlx-swift 0.33.1 with mlx-swift-lm '+commit if tag=='0.33.1' else ''
            self.put(tag+'.json',dict(d,engineVersion=tag,engineArtifact=artifact))
        xs,records = read(self.root,lists)
        view,_,_ = choose(xs,lists)
        before = watch(view,lists)
        numbers = view['numbers']
        self.assertEqual({commit:[0,33,0,3], earlier:None, '0.33.1':[0,33,1]},
                         {n['release']:n['order'] for n in numbers.values()})
        original = dict(lists, runtimes={k:v for k,v in lists['runtimes'].items() if k != APPLE})
        old,_ = read(self.root,original)
        table,_,_ = choose(old,original)
        self.assertEqual(watch(table,original),before)
        for row in view['rows']:
            for words in row['cells']['mlx'].get('beside',{}).values():
                if 'with mlx-swift-lm 3.33.0' in words: words.remove('with mlx-swift-lm 3.33.0')
        self.assertEqual(table['rows'],view['rows'])
        for key,n in numbers.items():
            for field in ('release','program','order','runtime','file','watch'):
                self.assertEqual(table['numbers'][key].get(field),n.get(field))
        self.assertNotIn(APPLE,before['meta']['changes'])
        for n in numbers.values():
            if n['release']!=earlier: self.assertIn('with mlx-swift-lm 3.33.0',n['words'])
            else: self.assertFalse(any(w.startswith('with mlx') for w in n['words']))
        self.put('new.json',modern(runtime='mlx',program=APPLE,release='0.33.0',order=[0,33,0],packages=pins,
                 commits=lists['packages'][APPLE,'0.33.0']['commits'], MACOSX_DEPLOYMENT_TARGET='27.0',
                 way={'runner':'next/run.py','program':'replies','sampler':'greedy'},asked_replies=1,builds=['new'],
                 machine='Mac16,9',processor='gpu',model='new/model',task='short-chat',file={'mark':'sha256:'+'1'*64},
                 conditions=dict(bits='4',reply='first'),settings={'sampler':'greedy'},context=2048,
                 passes=[dict(n=1,role='first',counts=True,prompt_tokens=80,reply_tokens=41,
                              values={k:dict(v=v,how='timed') for k,v in [('decode_tps',21),('ttft_ms',700),('prefill_tps',110)]})]))
        xs,records = read(self.root,lists)
        self.assertEqual(4,len(xs))
        self.assertEqual('2026-10-27', next(x['release_day'] for x in xs if x.get('commits')))
        view,pairs,where = choose(xs,lists,made=dict(at='2026-03-03T11:00:00Z'))
        self.assertEqual([],faults(xs,lists,view,pairs,list(went(records,where)),where=where,records=records,today=False))
        self.assertNotIn(APPLE,[r['id'] for r in view['runtimes']])
        nums = list(place(view,lists,pairs)['numbers'].values())
        self.assertEqual(4,len(nums))
        both = [n for n in nums if n['order']==[0,33,0,3]]
        self.assertEqual(2,len(both))
        self.assertEqual({'0.33.0'},{n.get('label',n['release']) for n in both})
        for n in both: self.assertIn('with mlx-swift-lm 3.33.0',n['words'])

    def test_swift_packages(self):
        lists = read_lists.read(LISTS)
        lm = 'mlx-swift-lm'
        commit = lists['packages'][APPLE,'0.33.1']['commits'][lm]
        d = record(runtime=APPLE, engineVersion='0.33.1')
        self.put('good.json', dict(d,engineArtifact='mlx-swift 0.33.1 with mlx-swift-lm '+commit+'; beside mlx-swift 0.33.0'))
        self.put('wrong.json', dict(d,engineArtifact='mlx-swift 0.33.1 with mlx-swift-lm '+'a'*40))
        self.put('old.json', dict(d,engineArtifact='mlx-swift 0.33.1 with mlx-swift-lm 3.32.3'))
        self.put('commit.json', dict(d,engineVersion=commit))
        new = modern(runtime='mlx', program=APPLE, release='0.33.1', way={'runner':'next/run.py','program':'replies'})
        self.put('absent.json', new)
        self.put('bad.json', dict(new, id='bad', packages={APPLE:'0.33.1', lm:'3.32.3'}))
        found, inputs = read(self.root, lists)
        omitted = {Path(x['source']).stem:x['why'] for x in inputs if x['went']=='left-out' and not x['to']}
        self.assertEqual({'wrong','old','absent','bad'}, set(omitted))
        for k in ('wrong','old','bad'): self.assertIn('mlx-swift-lm 3.33.0', omitted[k])
        self.assertIn('does not name', omitted['absent'])
        self.assertEqual({x['release']:x['packages'] for x in found},
                         {commit:{APPLE:'0.33.0',lm:'3.33.0'},'0.33.1':{APPLE:'0.33.1',lm:'3.33.0'}})
        lists.pop('packages')
        found, inputs = read(self.root, lists)
        self.assertEqual([commit], [x['release'] for x in found])
        self.assertNotIn('packages', found[0])

    def test_swift_evidence(self):
        lists = read_lists.read(LISTS)
        line = lists['packages'][APPLE,'0.33.1']
        way = dict(runner='next/run.py',program='replies',sampler='greedy')
        good = modern(runtime='mlx', program=APPLE, release='0.33.1', way=way, commits=line['commits'],
                      MACOSX_DEPLOYMENT_TARGET='27.0', settings=dict(sampler='greedy'), packages=line['packages'])
        cases = dict(absent={'program':None}, alias={'program':'replies'}, runtime={'runtime':'other'},
                     suffix={'program':'mlx-swift package'}, other={'program':'mlx-lm'}, missing=dict(way=None),
                     runner=dict(way=dict(way,runner='elsewhere')),
                     executable=dict(way=dict(way,program='other')), target=dict(MACOSX_DEPLOYMENT_TARGET='14.0'),
                     sampler=dict(settings=dict(sampler='random')), commits=dict(commits={}))
        for package in line['commits']:
            cases[package] = dict(commits={**line['commits'],package:'a'*40})
        for key, fields in cases.items():
            obj = {k:v for k,v in dict(good, id=key, launch=key, **fields).items() if v is not None}
            self.put(key+'.json', obj)
            exported = record(runtime=APPLE, engineVersion='0.33.1')
            exported['conditions']['next'] = dict(launch=obj)
            self.put('embedded-'+key+'.json', exported)
        self.put('empty.json', record(runtime=APPLE, engineVersion='0.33.1', provenance={'harness':'next/run.py'}))
        self.put('good.json', good)
        launches, inputs = read(self.root, lists)
        omitted = {Path(x['source']).stem for x in inputs if x['went']=='left-out' and 'mlx-swift' in x['why']}
        self.assertEqual({'empty'} | set(cases) | {'embedded-'+k for k in cases}, omitted)
        self.assertEqual([x['commits'] for x in launches], [line['commits']])

    def test_swift_declarations(self):
        lists = read_lists.read(LISTS)
        line = lists['packages'][APPLE,'0.33.0']
        commit = line['commits']['mlx-swift-lm']
        right = 'mlx-swift 0.33.0 and mlx-swift-lm 3.33.0'
        d = record(runtime=APPLE,engineVersion=commit,engineArtifact=right)
        self.put('right.json',d)
        self.put('duplicate.json',dict(d,engineArtifact=right+' + MLX_SWIFT_LM 3.30.0'))
        self.put('another.json',dict(d,engine_artifact='mlx-swift 0.34.0'))
        self.put('wheel.json',dict(d,engineArtifact=right.replace('3.33.0','3.29.0')+' one.whl'))
        self.put('suffix.json',dict(d,program='mlx-swift package',engineArtifact=right.replace('3.33.0','3.29.0')))
        found,inputs = read(self.root, lists)
        self.assertEqual([x['packages'] for x in found], [line['packages']])
        self.assertEqual({'duplicate','another','wheel','suffix'},
                         {Path(x['source']).stem for x in inputs if x['went']=='left-out'})

    def test_release(self):
        rows=[dict(runtime='future',release='60bd0d78',order=[0,3,1,3],day='2026-01-01',label='tag')]
        a,b,c=self.load(record(engineVersion='60bd0d78'),record(engineVersion='b13642-x'),
                        record(engineVersion='nightly-20260203'),lists={'releases':rows})
        self.assertEqual(a['order'],[0,3,1,3])
        self.assertEqual(a['known']['order'],'list')
        self.assertEqual(b['order'],[13642])
        self.assertIsNone(c['order'])
        self.assertEqual(c['release_day'],'2026-02-03')
        self.assertEqual(a['conditions'],b['conditions'])
        self.assertEqual(b['purpose'],'comparison')
        for label in ('main-2345678','1.2.3-1-gba54321','deadbeef','nightly'):
            self.assertIsNone(release_order(label))

    def test_corrected_stamp(self):
        self.folder=self.folder.rename(self.raw/'2026-10-12-dashboard-v1-m4max-mac')
        x,=self.load(record(runtime=PHONE,device=dict(systemName='macOS',modelIdentifier='m4max'),engineVersion='v0.18.0'))
        self.assertEqual((x['release'],x['known']['release'],x['machine']),('v0.16.0','list','Mac16,9'))
        self.assertIn('v0.18.0',' '.join(x['notes']))

    def test_explicit_launch(self):
        ds=[record(runtime='future-vulkan',conditions=dict(launchID='shared',countedPass=5,iterationIndex=i)) for i in range(1,6)]
        a,cold=self.load(*reversed(ds))
        self.assertEqual(a['processor'],'gpu')
        self.assertEqual(a['known']['processor'],'name')
        self.assertEqual(len(a['source']),5)
        self.assertTrue(all(x['to']==[a['id'],cold['id']] for x in read(self.root,{})[1]))
        self.assertEqual([p['counts'] for p in a['passes']],[False,True,True,True,False])
        self.assertEqual(a['conditions']['reply'],'later')

    def test_phone_and_explicit_choice(self):
        ds=[]
        for i in [1,2]:
            d=record(runtime=PHONE+'-cpu',conditions=dict(iterationIndex=i,launchID='start'))
            d['device']['systemName']='Android'
            d['metrics']['coldRun']=i==1
            ds.append(d)
        a,cold=self.load(*ds)
        self.assertEqual([p['counts'] for p in cold['passes']],[True,False])
        for x in ds:
            x['conditions']['countedPass']=2
        a,cold=self.load(*ds)
        self.assertEqual([p['counts'] for p in a['passes']],[False,True])
        self.assertEqual(a['source'],['sample/app-path-new/0.json','sample/app-path-new/1.json'])

    def test_embedded(self):
        d=record()
        d['conditions']['launchPasses']=[dict(passNumber=i,decodeTokensPerSecond=i) for i in range(1,6)]
        a,cold=self.load(d)
        self.assertEqual([p['values']['decode_tps']['v'] for p in a['passes']],[1,2,3,4,5])
        self.assertEqual([p['counts'] for p in a['passes']],[False,True,True,True,False])
        self.assertIn('why',a['passes'][0])

    def test_explicit_vote(self):
        a,b=record(),record()
        a['conditions'].update(counted=False,passRole='later')
        b['conditions'].update(counted=True,passRole='first')
        b['metrics']['firstEver']=True
        a,b=self.load(a,b)
        self.assertFalse(a['passes'][0]['counts'])
        self.assertTrue(a['broken'])
        self.assertFalse(b['passes'][0]['counts'])

    def test_bad_optional_fields(self):
        odd=record(runtime=PHONE+'-cpu')
        odd['metrics']['coldRun']=[]
        odd['metrics']['ttftEstimated']=True
        odd['conditions']['protocolFlags']=7
        a,b=self.load(odd,record())
        self.assertIsNone(b['broken'])
        self.assertEqual(a['passes'][0]['values']['ttft_ms']['how'],'estimate')

    def test_warmup_and_startup(self):
        d=record()
        d['conditions']['warmupIteration']={'decodeTokensPerSecond':10}
        a,cold=self.load(d)
        self.assertEqual([p['counts'] for p in a['passes']],[False,True])
        self.assertEqual([p['values']['decode_tps']['v'] for p in a['passes']],[10,20])
        self.assertNotIn('ttft_ms',a['passes'][0]['values'])
        self.assertEqual(a['conditions']['reply'],'later')
        d=record()
        d['conditions']['passState']='after a start-up run'
        a,=self.load(d)
        self.assertEqual(a['conditions']['reply'],'after start-up')

    def test_later_and_boundaries(self):
        ds=[]
        for n in range(6):
            d=record(runtime=APPLE,id=str(n))
            d['device']['systemName']='macOS'
            d['metrics']['coldRun']=n in (0,5)
            ds.append(d)
        ds[-1]['conditions']['passRole']='later'
        (self.folder/'app.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in ds))
        a,cold,b=read(self.root,{})[0]
        self.assertEqual([p['counts'] for p in a['passes']],[False,True,True,True,False])
        self.assertTrue(b['passes'][0]['counts'])

    def test_no_pooling(self):
        a,b,c=[record(id=k,runtime=APPLE) for k in 'abc']
        for r in (a,b,c):
            r['conditions']={'launchID':'same'}
            r['device']['systemName']='iOS'
            r['metrics']['coldRun']=False
        b['device']['serialNumber']='fake'
        c['model']['file']='other'
        self.assertEqual(len(self.load(a,b,c)),3)

    def test_context_and_prompt(self):
        d=record(runtime='future-gpu-igpu',conditions={'contextTokens':8192,'promptVersion':'words',
                 'campaignNote':'Day one.','settings':{'kv':{'width':8}},'enableYnnpack':False})
        x,=self.load(d)
        self.assertEqual((x['context'],x['conditions']['context']),(8192,'usual'))
        self.assertEqual((x['processor'],x['prompt'],x['settings']['kv.width']),('igpu','words',8))
        self.assertEqual(x['settings']['cpuKernels'],'xnnpack')
        self.assertIn('Day one.',x['notes'])
        self.assertNotIn('promptVersion',x['conditions'])
        for usual,expected in [(2048,8192),([2048,8192],'usual')]:
            x,=self.load(d,lists={'usuals':[dict(runtime='future',fact='context',machine='new-machine',usual=usual)]})
            self.assertEqual(x['conditions']['context'],expected)
            self.assertEqual(x['known']['context'],'list')

    def test_public_words(self):
        from next.check import plain
        from next.read.records import PRIVATE, clean
        self.assertEqual((PRIVATE.pattern, PRIVATE.flags), (plain.PRIVATE.pattern, plain.PRIVATE.flags))
        for text in ('serial:', 'serial number: ', 'SERIAL_NO=', 'serial-Num =', "serial id':", 'serial":', 'S/N:'):
            self.assertEqual(clean(text+'zq77341'), '[private]', text)
        for home in ('/home/ana', '/Users/ana', r'C:\Users\ana'):
            d=record(program=home+'/tool', engineVersion=home+'/build', task='long-context-'+home+'/a')
            d['conditions'].update(sampler='file '+home+'/settings', campaignNote='read '+home+'/model')
            d['device']['systemVersion']='16 '+home
            new,old=self.load(modern(system='16 '+home, release=home+'/build', program=home+'/tool',
                                     task='long-context-'+home+'/a', observed_settings={'sampler':'file '+home+'/settings'}),d)
            for x in (old,new):
                self.assertEqual((x['release'],x['program'],x['task']),('~/build','~/tool','long-context-~/a'))
                self.assertIn('16 ~',x['system'])
                self.assertEqual(x['settings']['sampler'],'file ~/settings')
            self.assertIn('read ~/model',old['notes'])

    def test_cleaning_notes_preserves_the_measurements(self):
        notes=['read /home/ana/a',r'read C:\Users\ana\b','serial number: zq77341','kept']
        original=self.load(record(),modern())
        changed=self.load(record(notes=notes),modern(notes=notes))
        self.assertEqual(len(original),2)
        self.assertEqual(len(changed),2)
        for before,after in zip(original,changed):
            self.assertIsNone(after['broken'])
            self.assertEqual(after.pop('notes'),['read ~/a',r'read ~\b','[private]','kept']+before.pop('notes'))
            self.assertEqual(after,before)

    def test_private_record_has_its_own_receipt(self):
        from next.check import plain, stand_in
        from next.check.tests.test_table import catalog
        from next.read import went
        secret='serial: zq77341'
        rows=[modern(id='good')]
        for field in ('system','release','program','task','runtime'):
            rows.append(modern(id=field,start='2026-03-03T11:00:00Z',**{field:secret}))
        rows.extend([modern(id='one',settings={'sampler':secret}),
                     modern(id='two',settings={'sampler':'s/n: zq77342'}),
                     record(id='three',conditions={'sampler':secret}),
                     record(id='four',conditions={'promptVersion':'/Users/ana/prompt'})])
        launches,entries=self.write_and_read(*rows)
        self.assertEqual(len(launches),1)
        self.assertEqual(launches[0]['kind'],'os')
        self.assertEqual(entries[0]['to'],[launches[0]['id']])
        self.assertEqual(len(entries),len(rows))
        for e in entries[1:]:
            self.assertEqual((e['went'],e['to'],e['set']),('left-out',[],'sample'))
            self.assertEqual(e['why'],'A word in this record is not for publication.')
        for token in ('zq7734','/Users/ana'):
            self.assertNotIn(token,json.dumps([launches,entries]))
        # The independent check can also read these receipts without the reader's ledger.
        lists=catalog()
        view,pairs,_=stand_in.produce([],lists)
        inputs=went(entries[1:],{})
        self.assertEqual(plain.faults([],lists,view,pairs,inputs),[])
        inputs[0]['why']='Other'
        self.assertTrue(plain.faults([],lists,view,pairs,inputs))

    def test_settings_vs_details(self):
        a,b=record(engineArtifact='one'),record(engineArtifact='two')
        a['conditions'].update(threads=4,sampler='greedy',regime='cold',cpusAllowedList='2-3',
                               engineSettings={'--backend':'cpu','--max_num_tokens':'2048','--num_iterations':'2'})
        b['conditions'].update(cpuThreads=4,sampler='greedy',regime='warm',restBeforeLaunch={'time':3},
                               engineQos={'readBack':{'controlMask':1}})
        a,b=self.load(a,b)
        self.assertEqual(a['settings'],dict(threads=4,sampler='greedy'))
        self.assertEqual(a['settings'],b['settings'])
        self.assertNotEqual(a['details'],b['details'])
        self.assertEqual(a['details']['engineArtifact'],'one')

    def test_aside_and_spread(self):
        self.put('backup.json.attempt1',record())
        self.put('cut.json.quarantine-busy-host',record(id='b'))
        self.put('hot.json.overlapped',record(id='c'))
        self.put('pre.json.warmup',record(id='d'))
        self.put('kept.json',record(id='e'))
        (self.folder/'SPREAD_ONLY.txt').touch()
        xs,entries=read(self.root,{})
        self.assertEqual(len(xs),5)
        self.assertTrue(all(x['broken'] for x in xs))
        self.assertTrue(all(x['went']=='left-out' for x in entries))

    def test_a_launch_that_was_made_again(self):
        """Other programs disturbed a launch and it was made again: the first one lies beside the row's file, and nothing counts it."""
        for name in ('row.jsonl','row.jsonl.busy'): (self.folder/name).write_text(json.dumps(record(id=name)))
        xs,entries=read(self.root,{})
        self.assertEqual({x['records'][0]['source'].rsplit('/',1)[-1]:x['broken'] for x in xs},
                         {'row.jsonl':None,'row.jsonl.busy':'No pass of it counts: The runner set this record aside (busy).'})
        self.assertEqual(sorted(x['went'] for x in entries),['left-out','number'])

    def test_trial_and_override(self):
        self.folder=self.folder.rename(self.raw/'trial')
        a,=self.load(record())
        self.assertEqual(a['broken'],'A trial; its records do not say what was different')
        a,=self.load(record(),lists={'sets':[{'set':'trial','conditions':{'cache':'off'}}]})
        self.assertIsNone(a['broken'])
        self.assertEqual((a['known']['cache'],a['conditions']['cache']),('list','off'))
        a,b=self.load(record(settings={'threads':2}),record(settings={'threads':4}))
        self.assertIsNone(a['broken'])
        self.assertNotIn('threads',a['conditions'])
        self.folder=self.folder.rename(self.raw/'trial-wait-poll')
        a,b=read(self.raw,{})[0]
        self.assertEqual((a['known']['wait'],a['settings']['wait']),('name','poll'))

    def test_one_token_and_invalid_values(self):
        x,=self.load(record(metrics=dict(generatedTokenCount=1,firstTokenLatencyMS=300,decodeTokensPerSecond=0)))
        v=x['passes'][0]['values']
        self.assertEqual(v['total_ms']['v'],300)
        self.assertEqual(v['decode_tps'],{'v':None,'how':'timed'})      # named, and no speed
        self.assertNotIn('prefill_tps',v)
        x,=self.load(record(metrics=dict(decodeTokensPerSecond=-3)))
        self.assertTrue(x['broken'])

    def test_new_form(self):
        d=modern(extra='plain',state={'before':{'foo':1}},settings={'new_setting':9},conditions={'precision':'new'})
        d['passes'][0]['values'].update(joules={'v':1.5,'how':'timed'},bad={'v':-1},total_ms={'v':77,'how':'timed'})
        a,=self.load(d)
        self.assertEqual((a['id'],a['details']['id']),('sample/0',d['id']))
        self.assertEqual(a['conditions']['precision'],'new')
        self.assertEqual(a['settings'],{'new_setting':9})
        self.assertEqual((a['details']['extra'],a['details']['state.before.foo']),('plain',1))
        self.assertEqual(a['command'],d['command'])
        v=a['passes'][0]['values']
        self.assertEqual(v['bad'],{'v':None,'how':'timed'})
        self.assertEqual((v['joules']['v'],v['total_ms']['v']),(1.5,77))

    def test_estimate_ends(self):
        d=modern()
        d['passes'][0]['values']=dict(ttft_ms=dict(v=100,how='estimate',low=80,high=200),
                                        decode_tps=dict(v=20,how='estimate',low=10,high=40))
        x,=self.load(d)
        self.assertEqual(x['passes'][0]['values']['total_ms'],dict(v=200,low=130,high=400,how='estimate',made=True))
        d=record()
        d['metrics'].update(ttftEstimated=True)
        x=next(x for x in self.load(d) if 'app-path' in x['id'])
        self.assertEqual(x['passes'][0]['values']['total_ms']['how'],'estimate')
        d['metrics'].update(totalGenerationTimeSeconds=4)       # the call came back then, whatever is known of its first token
        x=next(x for x in self.load(d) if 'app-path' in x['id'])
        self.assertEqual(x['passes'][0]['values']['total_ms'],dict(v=4000,how='timed'))

    def test_peak_precedes_whole_run_resident_median(self):
        d=record()
        d['metrics'].update(memoryMedianResidentMB=30,memoryPeakResidentMB=80)
        x,=self.load(d)
        self.assertEqual(x['passes'][0]['values']['memory_mb']['v'],80)

    def test_pass_never_borrows_a_clock(self):
        d=record()
        d['conditions']['launchPasses']=[dict(passNumber=1,firstTokenLatencyMS=100),
                                        dict(passNumber=2,decodeTokensPerSecond=2)]
        a,cold=self.load(d)
        self.assertTrue(cold['passes'][0]['counts'])
        self.assertNotIn('decode_tps',a['passes'][0]['values'])
        self.assertNotIn('ttft_ms',a['passes'][1]['values'])
        self.assertTrue(all('total_ms' not in p['values'] for p in a['passes']))

    def test_context_column_is_normalized_once(self):
        tables=dict(facts=[dict(id='context',apart=True,usual='usual')],
                    usuals=[dict(fact='context',runtime='r',machine='m',usual=[64,128])],
                    columns=[dict(id='plain',label='plain',when={})])
        self.assertTrue(column_of(tables,dict(context='usual'),'r','m').listed)
        self.assertFalse(column_of(tables,dict(context=256),'r','m').listed)

    def test_a_draft_that_the_name_of_the_runtime_or_the_repository_tells(self):
        """`-drafter-adaptive` asks for one as `-drafter-on` does, and a helper that has no name but the end of its repository's name has that one."""
        for ending,asked in (('on',True),('adaptive',True),('off',False)):
            d=record(runtime='engine-drafter-'+ending)
            d['conditions']['drafter']=dict(repo='maker/little-helper',guessedTokens=3 if asked else 0)
            with self.subTest(ending):
                x,=self.load(d)
                self.assertEqual((x['runtime'],x['conditions']['draft']),('engine',asked))
                self.assertEqual(x['draft'] and x['draft']['name'],'little-helper' if asked else None)

    def test_a_record_is_named_below_the_folder_that_is_read(self):
        """Resolve absolute and checkout-relative paths against the records folder, including folders beside the checkout."""
        from next.read import summary
        home=Path(summary.build_summary.ROOT)
        for root in (home/'results/raw',home.parent/'raw',home/'other',self.raw.resolve()):
            file=root/'set/a.json'
            for name in (str(file),os.path.relpath(file,home)):
                with self.subTest(name): self.assertEqual(summary.below(root,name),'set/a.json')
        self.assertEqual(summary.below(home.parent/'raw','set/a.json'),'set/a.json')

    def test_a_launch_kept_beside_its_set_makes_no_words_of_the_set(self):
        x,=self.load(record())
        self.assertNotEqual(numbers.key(x),numbers.key(dict(x,apart='kept beside its set, not counted in it')))

    def test_two_clocks_never_share_a_middle(self):
        """Of three prompt speeds two end at a first text that was timed: the third is by another clock and says nothing. Where none does, all of them stay."""
        def part(*timed): return [dict(passes=[dict(counts=True,values=dict(prefill_tps=dict(v=v,how='timed',**({numbers.ONE_CLOCK:True} if one else {}))))]) for v,one in timed]
        left=lambda xs: [p['values']['prefill_tps']['v'] for x in xs for p in x['passes'] if 'prefill_tps' in p['values']]
        for given,wanted in ((((25.5,True),(25.8,True),(30.7,False)),[25.5,25.8]),(((25.5,False),(30.7,False)),[25.5,30.7])):
            xs=part(*given); numbers.one_clock(xs)
            self.assertEqual(left(xs),wanted)

    def test_named_draft_and_odd_fields(self):
        d=record()
        d['conditions'].update(protocolFlags=4,special={'beta':1},draft={'name':'little'})
        d['metrics'].update(units='samples',cycles={'v':47,'how':'estimate'})
        xs,ledger=self.write_and_read(d,d)
        self.assertEqual([x['went'] for x in ledger],['number','duplicate'])
        self.assertEqual(xs[0]['conditions']['special.beta'],1)
        self.assertIsNone(xs[0]['draft'])
        self.assertNotIn('cycles',xs[0]['passes'][0]['values'])

    def test_new_pass_extensions(self):
        d=modern(details={'stated':True})
        d['file']['futureField']=12
        d['passes'][0]['futureField']='a'
        x,=self.load(d)
        self.assertEqual(x['details']['passes.0.futureField'],'a')
        self.assertEqual(x['details']['file.futureField'],12)
        self.assertTrue(x['details']['stated'])
        self.assertNotIn('futureField',x['passes'][0])

    def test_build_list(self):
        from next.read_lists import read as load_lists
        builds=[x for x in load_lists(LISTS)['releases'].values() if x['runtime']=='mlx' and (x.get('day') or x['order'] is None)]
        self.assertEqual(len(builds),2)
        tag,next_build=sorted(builds,key=lambda x:x['order'] is None)
        self.assertEqual((tag['order'],tag['day']),([0,33,0,3],'2026-11-17'))
        self.assertIsNone(next_build['order'])
        a,b=self.load(*(record(runtime=APPLE,engineVersion=x['release']) for x in (tag,next_build)),
                      lists={'releases':builds})
        self.assertEqual(a['order'],tag['order'])
        self.assertEqual(a['known']['release_day'],'list')
        self.assertIsNone(b['order'])

    def test_hash_that_the_session_lists(self):
        listed=[dict(model_files=[dict(model_id='group/folder',sha256='a'*64)])]
        d=record(model=dict(id='group/folder',hfRepoId='group/folder',primaryFile='',hfFilePatterns=['*']))
        for meta in ({'jobs':listed},{'cloud_week':{'jobs':listed}}):
            self.put('SESSION.json',meta)
            self.assertEqual(self.load(d)[0]['file']['mark'],'sha256:'+'a'*64)
        self.put('SESSION.json',{'cloud_week':{'jobs':[*listed,dict(model_files=[dict(model_id='group/folder',sha256='b'*64)])]}})
        self.assertEqual(self.load(d)[0]['file']['mark'],'name:group/folder')

    def test_name_and_session_trial(self):
        self.put('SESSION.json',{'trial': True})
        x,=self.load(record())
        self.assertIn('A trial',x['broken'])
        (self.folder/'list.cells').write_text('test side=light\n')
        x,=self.load(record())
        self.assertEqual((x['settings']['side'],x['known']['side']),('light','name'))
        self.assertFalse(x['broken'])
        x,y=self.load(record(program='a'),record(program='b'))
        self.assertNotIn('side',x['conditions'])
        self.assertIsNone(y['broken'])

    def test_switch_from_list_per_record(self):
        (self.folder/'list.cells').write_text('0.json variant=fast\n1.json variant=small\n')
        a,b=self.load(record(id='a'),record(id='b'))
        self.assertEqual((a['settings']['variant'],b['settings']['variant']),('fast','small'))
        self.assertEqual(a['known']['variant'],'name')

    def test_cache_switch_and_recorded_observations(self):
        a,b=record(),record()
        a['conditions'].update(weightCache='kept',engineCommand='start --cache folder')
        b['conditions'].update(weightCache='none',engineCommand='start')
        a['settings']={'--port':42,'runnerVersion':'v9','regime':'cold'}
        a,b=self.load(a,b)
        self.assertEqual(a['settings'],{'weightCache':True})
        self.assertEqual(b['settings'],{'weightCache':False})
        self.assertEqual(a['details']['settings.--port'],42)
        self.assertEqual(a['command'],'start --cache folder')

    def test_thinking_as_reported(self):
        a,b,c=record(),record(),record()
        a['model']['thinkingDefault']=True
        a['conditions']['thinking']=True
        b['model']['thinkingDefault']=False
        b['conditions']['thinking']=True
        c['conditions']['thinking']=False
        a,b,c=self.load(a,b,c)
        self.assertTrue(a['conditions']['thinking'])
        self.assertTrue(b['conditions']['thinking'])
        self.assertFalse(c['conditions']['thinking'])

    def test_archived_flagged_and_nested_diagnostic(self):
        for i,k in enumerate(['archive','beside','diag/section','device-jsonl-flagged']):
            p=self.folder/k
            p.mkdir(parents=True)
            (p/'r.json').write_text(json.dumps(record(id=str(i))))
        xs,ledger=read(self.root,{})
        self.assertEqual(len(xs),4)
        self.assertEqual(sum(x['went']=='left-out' for x in ledger),3)
        self.assertEqual([x['guest'] for x in xs if not x['broken']],[True])
        self.assertEqual(len({x['broken'] for x in xs}),4)

    def test_files_that_no_run_left_in_place(self):
        # The legacy reader skips these files. Each control contains a copy of the counted record.
        want={'probe-evidence/p.jsonl.probe':'A probe before the set','controls/r.json':'A control or smoke run',
              'collected/sessions.jsonl':'Collected by an earlier way','loose.json':'It lies where no set of runs keeps its records'}
        for i,name in enumerate([*want,'app-path-new/r.json.attempt1','beside/r.json.attempt1']):
            p=self.folder/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(json.dumps(record(id='kept' if 'controls' in name else str(i))))
        smoke=self.raw/'2026-03-03-new-smoke-mac'
        smoke.mkdir()
        (smoke/'r.json').write_text(json.dumps(record(id='smoke')))
        (self.folder/'device-jsonl').mkdir()
        (self.folder/'device-jsonl/kept.json').write_text(json.dumps(record(id='kept')))
        xs,ledger=read(self.root,{})
        self.assertEqual([x['source'] for x in xs if not x['broken']],[['sample/device-jsonl/kept.json']])
        want['2026-03-03-new-smoke-mac/r.json']='A control or smoke run'
        want.update({k:'No pass of it counts: The runner set aside this retry or flagged attempt.' for k in
                     ('app-path-new/r.json.attempt1','beside/r.json.attempt1')})
        del want['controls/r.json']
        want={k if k.startswith('2026') else 'sample/'+k:v for k,v in want.items()}
        self.assertEqual({x['source'][0]:x['broken'] for x in xs if x['broken']},want)
        said={e['source']:(e['went'],e['why']) for e in ledger}
        for name,why in want.items(): self.assertEqual(said[name],('left-out',why))
        self.assertEqual(said['sample/controls/r.json'],('duplicate','Duplicate of sample/device-jsonl/kept.json'))

    def test_tasks_with_reports_of_their_own(self):
        for i,task in enumerate(['vl-describe-catcouch-gen64','endurance-chat-30m']):
            self.put(f'{i}.json',record(id=str(i),task=task))
        speech=[record(id=k+str(n),task=k+'-rtf',metrics={k+'RealTimeFactor':.1,'memoryPeakResidentMB':90}) for k in ('asr','tts') for n in (1,2)]
        (self.folder/'speech.jsonl').write_text(''.join(json.dumps(d)+'\n' for d in speech))
        xs,ledger=read(self.root,{})
        self.assertEqual([x['broken'] for x in xs],['A task that the speed tables do not take']*2)
        self.assertEqual(sorted((str(e['record']),e['went'],e['why']) for e in ledger),
                         [('None','left-out','A task that the speed tables do not take')]*2+[('None','left-out','Another kind of measurement')])

    def test_the_records_are_the_same_by_every_name_of_their_folder(self):
        """A set's own list says that its two forms were run for a comparison alone. That is found for the checkout and for the folder itself, which may be a link to a folder of another name."""
        source = OUT/'results/raw/2026-12-26-sampler-mac'
        if not source.is_dir(): self.skipTest('needs the records of the checkout')
        top, other = self.root/'checkout', self.root/'elsewhere/raw'
        (top/'results').mkdir(parents=True)
        for p in OUT.iterdir():
            if p.name not in ('results','next','.git'): (top/p.name).symlink_to(p.resolve())
        shutil.copytree(OUT/'next', top/'next', ignore=shutil.ignore_patterns('tests','__pycache__'))
        shutil.copytree(source, other/source.name)
        (top/'results/raw').symlink_to(other)
        code = ('import json,sys; from next.read import read; from next import read_lists; found=read(sys.argv[1],read_lists.read("next/lists"))[0]; '
                'print(json.dumps(sorted((x["id"],x["broken"],x["asides"]) for x in found)))')
        said = [json.loads(subprocess.run([sys.executable,'-B','-c',code,str(p)],cwd=top,capture_output=True,text=True,check=True).stdout) for p in (top, top/'results/raw')]
        self.assertEqual(*said)
        self.assertTrue(any(broken for _,broken,_ in said[0]))

    def test_the_tasks_of_the_speed_tables(self):
        """Written out here: a question that the public tools add later does not change what this program reads."""
        from next.read.records import SPEED_TASK
        taken=('short-chat','short-chat-from-text-gen256','short-chat-code-gen256','short-chat-sums-gen256','short-chat-japanese-gen256','long-context',
               'long-context-1024-gen256','long-context-2048-gen256-noref','native-benchmark-20x128','native-benchmark-1024x256')
        left=('short-chat-poem-gen256','short-chat-code-gen128','endurance-chat-2m','asr-rtf-librispeech-82s','vl-describe-catcouch-gen64','native-benchmark-1024','')
        self.assertEqual([t for t in taken+left if SPEED_TASK.match(t)],list(taken))
        listed={json.loads(line)['id'] for line in (Path(__file__).parents[1]/'lists/tasks.jsonl').read_text(encoding='utf-8').splitlines()}
        self.assertEqual(set(taken)-listed,set())

    def test_the_questions_that_test_a_helper_model(self):
        """They are read, and a line of the list keeps them out of every comparison of two programs."""
        from next.read.records import HELPED,HELPER
        a,b,c=self.load(record(id='a',task='short-chat-code-gen256'),record(id='b'),record(id='c',task='short-chat-poem-gen256'))
        self.assertEqual([(x['task'],HELPER in x['asides'],x['broken']) for x in (a,b,c)],[('short-chat-code-gen256',True,None),('short-chat',False,None),
            ('short-chat-poem-gen256',False,'A task that the speed tables do not take')])
        line,=[x for x in map(json.loads,(Path(__file__).parents[1]/'lists/asides.jsonl').read_text(encoding='utf-8').splitlines()) if x['id']==HELPER]
        self.assertEqual((line['compare'],[w['task'] for w in line['when']]),(False,list(HELPED)))

    def test_rows_that_the_published_tables_make_no_number_of(self):
        """They are read all the same; what those tables would say of a number is not said."""
        x=dict(broken=None,conditions={'reply':'later'},file={},asides=['own'])
        page=mock.Mock(**{'_sets_in_use.return_value':[],'before_repair.return_value':None,'_repairs.return_value':[],'sampler_settings.return_value':False,
                          'arm_row.side_effect':ValueError('not enough values to unpack')})
        numbers.say(page,None,[x],lambda launch,first: [{'platform':'android'}])
        self.assertEqual((x['asides'],x['broken']),(['own'],None))

    def test_what_was_seen_beside_a_run_is_no_condition_of_it(self):
        """Two runs of one cell stay one number, whatever each of them saw beside itself."""
        def row(i,**seen):
            d=record(id=str(i),timestamp=f'2026-03-03T11:0{i}:00Z')
            d['conditions'].update(seen)
            return d
        xs=self.load(row(0,besideCores=.43,besideOver=False,besideEngineCores=.4,besideNames=['a:9%'],besideNamesSeconds=5.8,besideBenchPercent=1,
                         besideOnEngineCores=[{'name':'a','percent':9}],engineCores=[4,5],engineMajorFaults=12,coreBusyPercent={'4':90},gpuState={'mhz':900},
                         gpuPrograms=3,memoryParts={'a':1}),row(1))
        self.assertEqual(len({numbers.key(x) for x in xs}),1)
        self.assertEqual([[k for k in x['conditions'] if k.startswith(('beside','engine','core','gpu','memory'))] for x in xs],[[],[]])

    def test_two_prompts_of_one_cell(self):
        def row(i,prompt):
            d=record(id=str(i),task='native-benchmark-1024x256',timestamp=f'2026-03-03T11:0{i}:00Z')
            if prompt: d['conditions']['nativePrompt']=prompt
            return d
        xs=self.load(row(0,'text'),row(1,None))
        self.assertEqual({x['settings'].get('nativePrompt') for x in xs},{'text','filled'})
        self.assertEqual([x['broken'] for x in xs],[None]*len(xs))
        self.folder=self.raw/'one-prompt'
        xs=[x for x in self.load(row(2,'text'),row(3,'text')) if x['set']=='one-prompt']
        self.assertEqual([x['settings'].get('nativePrompt') for x in xs],[None]*len(xs))
        self.assertTrue(xs)

    def test_laboratory_iterations(self):
        d=record(iterations=[{'decode_tok_s':n} for n in range(1,6)],metrics={})
        d['conditions']['warmup_iterations']=1
        x,cold=self.load(d)
        self.assertEqual([p['counts'] for p in x['passes']],[False,True,True,True,True])

    def test_invalid_new_record_does_not_stop_next(self):
        bad=modern(id='bad',runtime={})
        good=modern(id='good',unit='test-unit',serialNumber='synthetic-secret',extra=42)
        xs,ledger=self.write_and_read(bad,good)
        self.assertEqual([x['went'] for x in ledger],['left-out','number'])
        self.assertNotIn('synthetic-secret',json.dumps(xs))
        self.assertEqual(next(x for x in xs if not x["broken"])["unit"],sha256(b'test-unit').hexdigest()[:10])

    def write_and_read(self,*rows):
        (self.folder/'lines.jsonl').write_text('\n'.join(map(json.dumps,rows)))
        return read(self.raw,{})

    def test_reply_flags_follow_the_pass(self):
        def reply(start,n,tokens):
            d=record(schemaVersion=1,id=start+str(n))
            d['device']['systemName']='Linux'
            d['conditions'].update(launchID=start,iterationIndex=n,run=n,protocolFlags=['warm-start'])
            d['metrics'].update(coldRun=n==1,generatedTokenCount=tokens,promptTokensPerSecond=100*n)
            return d
        last=reply('b',1,128)
        last['conditions']['protocolFlags']+=['reply-stopped-70-of-128','reply-over-133-of-128']
        xs,_=self.write_and_read(reply('a',3,200),last,reply('a',1,79),reply('a',2,128))
        self.assertEqual(len(xs),3)
        for x in xs:
            ps=x['passes']
            if len(ps)==1:
                self.assertEqual(ps[0]['run_flags'],'reply-stopped-70-of-128,reply-over-133-of-128')
            else:
                self.assertEqual([p.get('run_flags') for p in ps],['reply-stopped-79-of-128',None,'reply-over-200-of-128'])
                self.assertNotIn('run_flags',ps[1])
                self.assertEqual([p['values']['prefill_tps']['engine'] for p in ps],[100,200,300])
        self.assertCountEqual([[p['n'] for p in x['passes'] if p['counts']] for x in xs],[[1],[1],[2,3]])

    def test_windows_embedded_clocks(self):
        d=record(schemaVersion=1,task='native-benchmark-1024x256')
        d['device']['systemName']='Windows'
        d['metrics'].update(promptTokenCount=1024,generatedTokenCount=256,harnessStamp='onchip-attention')
        d['conditions']['launchPasses']=[{'pass':i,'promptTokensPerSecond':80*i,'decodeTokensPerSecond':10*i}
                                         for i in range(1,5)]
        later,first=self.load(d)
        for x,want in [(later,[160,240,320]),(first,[80])]:
            self.assertEqual([p['values']['prefill_tps']['engine'] for p in x['passes'] if p['counts']],want)
            self.assertEqual(x['way']['stamp'],'none')
            self.assertEqual(x['way']['prompt clock early'],'no')

    def test_iphone_clock(self):
        d=record(schemaVersion=1,runtime='llama.cpp')
        d['device']['systemName']='iOS'
        d['metrics'].update(harnessStamp='z+app+z',generatedTokenCount=128)
        early,late=self.load(d,dict(d,timestamp='2026-12-10T10:00:00Z'))
        for x,flag in [(early,'yes'),(late,'no')]:
            w=x['way']
            self.assertEqual((w['runner'],w['stamp'],w['prompt clock early']),("today's programs",'app+z',flag))
            self.assertNotIn('run_flags',x['passes'][0])
        self.assertNotIn('prefill_tps',early['passes'][0]['values'])
        self.assertEqual(late['passes'][0]['values']['prefill_tps']['engine'],100)

    def test_profile_and_missing_stamp(self):
        profile=record(schemaVersion=1)
        profile['conditions'].update(profiling=True,protocolFlags=['warm-start','reply-over-133-of-128'])
        profile['metrics']['harnessStamp']='tool+profiling'
        phone=record(schemaVersion=1,runtime='llama.cpp')
        phone['device']['systemName']='iOS'
        a,b=self.load(profile,phone)
        self.assertEqual(a['way'],{'runner':"today's programs",'stamp':'profiling+tool','prompt clock early':'no'})
        self.assertEqual(a['passes'][0]['run_flags'],'reply-over-133-of-128')
        self.assertEqual((b['way']['stamp'],b['way']['prompt clock early']),('no stamp','yes'))

    def test_runner_and_exports(self):
        from next import export
        way={'runner':'next/run.py','program':'prog','release file':'a path','prompt version':'original',
             'sampler':'greedy','system':'Linux'}
        d=modern(release='v1',system='Linux',way=dict(way,replies='one slot'))
        rows=[d]
        for i,how in enumerate(('timed','outside')):
            p=dict(d['passes'][0],values={'decode_tps':dict(v=20,how=how)},reply_tokens=128)
            row=export.row({}, {'new':'new'},d,p,str(i),{'decode_tps':20},1,set())
            row['conditions']['protocolFlags']=['reply-off-task']
            rows.append(row)
        xs=self.load(*rows)
        self.assertEqual([x['way'] for x in xs],[way]*3)

    def test_bare_stamps(self):
        def stamped(i,stamp):
            d=record(schemaVersion=1,id=str(i),timestamp=f'2026-03-03T11:0{i}:00Z')
            d['device']['systemName']='Linux'
            d['metrics'].update(harnessStamp=stamp,generatedTokenCount=128)
            return d
        stamps=['','prompt-clock-early','next-run-10','next-run-1','next-run-1+outside-clock']
        a,b,c,*exports=self.load(*(stamped(i,s) for i,s in enumerate(stamps)))
        self.assertEqual([x['way']['stamp'] for x in (a,b,c)],['no stamp','none','next-run-10'])
        self.assertEqual(b['way']['prompt clock early'],'yes')
        self.assertEqual(c['way']['runner'],"today's programs")
        for x in exports:
            self.assertEqual(x['way']['runner'],'next/run.py')
            self.assertEqual(len(x['way']),6)
            self.assertFalse({'stamp','prompt clock early'} & x['way'].keys())

    def test_engine_is_not_the_estimate_bound(self):
        from next.read.measure import printed
        import prompt_clock, render_leaderboard
        row=dict(runtime='litert-lm',platform='windows',prompt_tokens=1024,prefill_tps=1000,
                 decode_tps=20,first_step_ms=60,ttft_ms=1084)
        for inside,how in [(5,'estimate'),(50,'timed')]:
            v=printed(dict(row,first_step_in_reply_ms=inside),render_leaderboard,prompt_clock)['prefill_tps']
            self.assertEqual((v['engine'],v['how']),(1000,how))
            self.assertLess(v.get('high',v['v']),v['engine'])

    def test_unknown_new_fields_and_no_legacy_rewrite(self):
        d=modern(release='v4.0',order=[4,0],day='2000-01-01',engineVersion='old',
                 own_build=True,conditions={'bits':'13','novel':'high'},settings={'knob':7})
        x,=self.load(d)
        self.assertEqual((x['release'],x['day'],x['details']['engineVersion']),('v4.0','2026-03-02','old'))
        self.assertTrue(x['conditions']['own_build'])
        self.assertEqual(x['conditions']['novel'],'high')
        self.assertNotIn('form',x)
        self.assertEqual(x['settings'],{'knob':7})

    def test_internal_name_and_digest_provenance(self):
        from next.read.identity import CONFIG
        d=record(model=dict(id='example/collection',file='part/'+CONFIG,sha256='a'*64))
        listing={'mark':'sha256:'+'b'*64,'also':['sha256:'+'a'*64],'facts':{'bits':'4'}}
        x,=self.load(d,lists={'files':[listing]})
        self.assertEqual((x['file']['name'],x['file']['mark']),('part','sha256:'+'a'*64))
        self.assertEqual((x['conditions']['bits'],x['known']['bits']),('4','list'))

    def test_broken_nonfinite_and_empty_inputs(self):
        (self.folder/'empty.jsonl').touch()
        (self.folder/'bad.json').write_text('{"runtime":"x","metrics":{"bad":1e999}}')
        self.put('last.json',record())
        xs,ledger=read(self.raw,{})
        self.assertEqual(len(xs),1)
        self.assertEqual(sorted(e['went'] for e in ledger),['number','unreadable','unreadable'])

    def test_column_selection(self):
        tables=dict(facts=[dict(id='bits',apart=True),dict(id='reply',usual='later',apart=True)],
                    columns=[dict(id='any',label='any',when={'bits':'*'}),dict(id='exact',label='8',when={'bits':'8'})])
        self.assertEqual(column_of(tables,dict(bits='8',reply='later')).id,'exact')
        self.assertFalse(column_of(tables,{}).listed)
        self.assertFalse(column_of(tables,dict(bits='4',novel=1)).listed)

    def test_cli_and_api(self):
        self.put('a.json',record())
        dest,log=self.root/'out.jsonl',self.root/'inputs.json'
        subprocess.run([sys.executable,'-B','-m','next.read',str(self.root),'--out',str(dest),'--inputs',str(log),
                        '--lists',str(LISTS)],cwd=OUT,check=True,env=dict(os.environ,PYTHONPATH=str(LISTS.parent)))
        self.assertEqual(([json.loads(dest.read_text())],json.loads(log.read_text())),read(self.root))


class Watch(unittest.TestCase):
    def number(self,*groups):
        from next.tests.test_choose import run, sample, LISTS, choose, read_lists
        launches=[run(str(i),passes=[sample(17,counts=counts,**({'prefill_tps':speed} if speed else {}))
                                     for counts,speed in group]) for i,group in enumerate(groups)]
        view=choose(launches,read_lists.read(LISTS))[0]
        n,=view['numbers'].values()
        return n['values']['prefill_tps'],n['watch']

    def test_mixed_prompt_clocks(self):
        timed=dict(how='timed',v=70,engine=100)
        estimate=dict(how='estimate',v=60,low=55,high=87,engine=180)
        shown,w=self.number([(True,timed)],[(True,estimate),(False,dict(timed,engine=999)),(True,timed)],
                            [(True,timed),(True,None)],[(True,estimate),(True,dict(timed,engine=None))])
        self.assertEqual((shown['how'],shown['v'],shown['high']),('estimate',67.5,74.25))
        self.assertNotIn('engine',shown)
        self.assertEqual(w['own'],['prefill_tps'])
        self.assertEqual([r['values'] for r in w['launches']],
                         [dict(decode_tps=17,prefill_tps=100),dict(decode_tps=17,prefill_tps=140),
                          dict(decode_tps=17),dict(decode_tps=17)])

    def test_no_engine_vote(self):
        timed=dict(how='timed',v=70,engine=100)
        estimate=dict(how='estimate',v=60,low=55,high=87)
        for counts in (True,False):
            shown,w=self.number([(True,timed),(counts,estimate)])
            self.assertNotIn('own',w)
            self.assertEqual(w['launches'][0]['values'].get('prefill_tps'),None if counts else 70)


if __name__ == "__main__":
    unittest.main()
