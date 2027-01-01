"""Check how the reader handles older records and unusual fields."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from next.tests.support import read, read_lists


def old(**kw):
    return {**dict(runtime='example',task='short-chat',machine='One',processor='cpu',
                   timestamp='2026-12-15T16:10:00Z',model=dict(id='repo/model',file='m.bin'),
                   conditions={},metrics=dict(decodeTokensPerSecond=20, generatedTokenCount=40)), **kw}


class Contract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[3])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root/'2026-12-15-test'
        self.raw.mkdir()

    def put(self, obj, name='a.json'):
        # Legacy records live under app-path-* and new records live directly in the set folder.
        f=self.raw/('app-path-new/'+name if 'metrics' in obj and '/' not in name else name)
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(obj))

    def one(self, obj, lists=None):
        self.put(obj)
        return read.read(self.root,lists or {})[0][0]

    def test_memory(self):
        a=self.one(old(metrics=dict(memoryPeakDuringDecodeMB=53,memoryMedianMB=42)))
        v=a['passes'][0]['values']
        self.assertEqual([v[k]['v'] for k in ('memory_mb','memory_steady_mb')],[53,42])

    def test_backwards_and_forwards(self):
        for first in (True,False):
            ps=[dict(n=i,counts=first==(i==1),decode_tps=i,reply_tokens=5) for i in range(1,4)]
            self.put(old(passes=ps))
            rows,ledger=read.read(self.root,{})
            self.assertEqual([a['conditions']['reply'] for a in rows],['later','first'])
            self.assertEqual(rows[1]['id'],rows[0]['id']+'#first')
            self.assertEqual([[p['n'] for p in a['passes'] if p['counts']] for a in rows],[[2,3],[1]])
            self.assertEqual(read.went(ledger,{x['id']:[i] for i,x in enumerate(rows,1)})[0]['to'],[1,2])

    def test_stream(self):
        (self.raw/'a.ndjson.probe').write_text(json.dumps(old())+'\nbad\n'+json.dumps(old(id='2')))
        self.put({},'what.json')
        self.put({'type':'utterance'},'speech.json')
        self.put({},'manifest.json')
        entries=read.read(self.root,{})[1]
        self.assertEqual(len(entries),5)
        self.assertIn('Another kind of measurement',[x['why'] for x in entries])
        self.assertIn('No record that this program knows',[x['why'] for x in entries])

    def test_estimate(self):
        a=self.one(old(metrics=dict(ttft_ms=dict(v=44,how='estimate',low=None,high=None),generatedTokenCount=1)))
        self.assertEqual(a['passes'][0]['values']['total_ms'],dict(v=44,how='estimate',low=None,high=None,made=True))

    def test_release(self):
        tables=dict(releases=[dict(runtime='example',release='v1.0-build',order=None,day='2020-02-01')])
        a=self.one(old(engineVersion='v1.0-build'),tables)
        self.assertIsNone(a['order'])
        self.assertEqual(a['release_day'],'2020-02-01')
        a=self.one(old(engineVersion='abc:3.4'))
        self.assertEqual((a['release'],a['program'],a['order']),('v3.4','abc',[3,4]))

    def test_draft(self):
        for mode,guesses,why in [('adaptive',0,None),('on',0,'A draft model was asked for and did not run'),
                                  ('on',3,'The draft model was given up during the reply')]:
            a=self.one(old(conditions=dict(speculativeDecoding=mode,drafter=dict(id='a/b',file='d',most=5,
                         guessedTokens=guesses,passthroughReason='slow'))))
            self.assertEqual(a['broken'],why)
            if not why:
                self.assertEqual((a['draft']['mode'],a['draft']['most']),('adaptive',5))
                self.assertIn('link',a['draft'])
        self.assertIsNone(self.one(old(conditions=dict(drafter=dict(id='x'))))['draft'])
        a=self.one(old(runtime='litert-lm-drafter-adaptive',conditions=dict(speculativeDecoding=True)))       # the name alone says how, and it never guessed
        self.assertEqual((a['broken'],a['runtime'],a['conditions']['draft'],a['draft']['mode'],a['passes'][0]['counts']),(None,'litert-lm',True,'adaptive',True))

    def test_joins(self):
        self.put(old(schemaVersion=1,device=dict(modelIdentifier='One',systemName='Linux')),'beside/a.json')
        def fake(root, rows):
            return {r['source'].removesuffix('.json'):dict(guest=True,refused=True,asides=['s'],
                                                         conditions={'cooled':True}) for r in rows}
        with patch.dict(sys.modules,{'next.read.way':SimpleNamespace(of_records=fake),
                                     'next.read.asides':SimpleNamespace(of_records=fake)}):
            a=read.read(self.root,{})[0][0]
        self.assertFalse(a['broken'])
        self.assertEqual(set(a['asides']),{'s','measured beside another release','set refused by its own check'})
        self.assertTrue(a['conditions']['cooled'])

    def test_gpu(self):
        (self.raw/'app-path-new').mkdir()
        for s in ('Metal','MTL0','Vulkan0','OpenCL'):
            for part,expected in [('buffer size = 0 MiB',False),('compute buffer size = 2.0 MiB',True),
                                  ('looked up compute pipeline',False),('used compute pipeline',True),('compiled in',False)]:
                (self.raw/'app-path-new/run.log').write_text(s+' '+part)
                a=self.one(old(runtime='llama.cpp-cpu',provenance=dict(rawLog='run.log')))
                self.assertEqual(bool(a['conditions'].get('gpu_help')),expected,part)

    def test_machine(self):
        tables=dict(machines=[dict(id='a',label='One',kind='Android'),dict(id='b',also=['One'],label='One',kind='Linux')])
        a=self.one(old(),tables)
        self.assertEqual((a['machine'],a['kind']),('b','Linux'))

    def test_clockless(self):
        a=self.one(old(timestamp=None,settings={'args':['x'],'a':'x'*81,'checkResult':'yes','water':3}))
        self.assertEqual(a['settings'],{'water':3})
        self.assertEqual(a['day'],'2026-12-15')
        self.assertIsNone(a['broken'])
        self.assertIn('link',a['file'])

    def test_switches(self):
        a=self.one(old(conditions=dict(cpuKernels='ynnpack',thinking=False,nativePrompt='text',openclFaGmem=True,
                                       threadsAsked={'reply':3},threads=7,gpuwait='on')))
        self.assertEqual(a['settings']['threads'],7)
        self.assertIn('cpuKernels',a['settings'])
        self.assertFalse({'cpuKernels','prompt','openclFaGmem','gpuwait'} & a['conditions'].keys())
        self.assertEqual(a['conditions']['context'],'usual')

    def test_mix(self):
        line=dict(mark='name:repo/model/m.bin',model='small',facts={'bits':'4'},make_up='2 bit 0.36, 4 bit 0.64; 3 bits per weight')
        a=self.one(old(program_mark='sha256:abc'),dict(files=[line]))
        self.assertEqual(a['file']['mix'],'2 bit 0.36, 4 bit 0.64')
        self.assertEqual(a['program_mark'],'sha256:abc')

    def test_proof_and_empty(self):
        self.assertIn('processor not proven',str(self.one(old())['details']))
        self.assertEqual(self.one(old(processor='gpu',asked_processor='cpu'))['broken'],'ran on gpu, asked for cpu')
        self.assertEqual(self.one(old(metrics={}))['broken'],'No pass on record')
        self.assertEqual(self.one(old(metrics=dict(decode_tps=0)))['broken'],'No pass of it has a usable value')

    def test_system(self):
        for i in range(2):
            self.put(old(device=dict(systemName='Mac',systemBuild='a' if i else '',serial='X'),id=str(i)),str(i)+'.json')
        rows,_=read.read(self.root,{})
        self.assertEqual([x['system'] for x in rows],['Mac','Mac (a)'])       # none borrows the build of another

    def test_directory_and_download_names(self):
        for remote,kind in [('sub/model.bin','blob'),('onnx/cpu/','tree')]:
            line=dict(mark='name:repo/model/m.bin',model='small',revision='abc',**{'from':'hf:repo/model/'+remote})
            a=self.one(old(),dict(files=[line]))
            self.assertEqual(a['file']['link'],'https://huggingface.co/repo/model/'+kind+'/abc/'+remote.rstrip('/'))

    def test_old_empty_and_single_pass_clock(self):
        self.assertEqual(self.one(old(passes=[]))['broken'],'No pass on record')
        self.assertEqual(self.one(old(conditions=dict(launchPasses=[])))['broken'],'No pass on record')
        a=self.one(old(metrics=dict(total_ms=2,reply_tokens=1)))
        self.assertEqual(a['passes'][0]['values']['total_ms']['v'],2)

    def test_split_without_decode(self):
        self.put(old(passes=[dict(n=1,reply_tokens=16,ttft_ms=10),dict(n=2,decode_tps=30)]))
        self.assertEqual(len(read.read(self.root,{})[0]),2)

    def test_keyed(self):
        self.put({'x':old(),'y':old(id='y')})
        self.assertEqual({r['record'] for r in read.read(self.root,{})[1]},{'x','y'})

    def test_proof(self):
        self.assertEqual(self.one(old(processor=None,runtime='custom-gpu',conditions={'backend':'cpu'}),
            dict(runtimes=[dict(id='custom',also={'custom-gpu':'gpu'})]))['broken'],'ran on cpu, asked for gpu')
        a=self.one(old(conditions={'backendRegistered':['Choose backend: gpu']}))
        self.assertEqual(a['broken'],'ran on gpu, asked for cpu')

    def test_observed(self):
        a=self.one(old(conditions={'threads':6,'threadsAsked':{'reply':3},'threadsFrom':'console',
                                  'engineSettings':{'-t':3}}))
        self.assertEqual(a['settings']['threads'],6)
        self.assertEqual(a['details']['asked.threads'],3)

    def test_counted_joins(self):
        for i in (1,2,3):
            self.put(old(id=str(i),schemaVersion=1,device=dict(modelIdentifier='One',systemName='Linux'),
                         conditions={'launchID':'one','run':i},metrics=dict(decodeTokensPerSecond=20,
                         coldRun=i==1,generatedTokenCount=40)),str(i)+'.json')
        def evidence(root,objects):
            result = {}
            for row in objects:
                k = row['source'].removesuffix('.json')
                n = Path(k).name
                result[k] = dict(way={'text':str(4-int(n))},asides=[n],out={'*':n},
                                 conditions={'key'+n:True},builds=[n])
            return result
        with patch.dict(sys.modules,{'next.read.way':SimpleNamespace(of_records=evidence),
                                     'next.read.asides':SimpleNamespace(of_records=evidence)}):
            later,first=read.read(self.root,{})[0]
        self.assertEqual(later['way'],{'text':'1 and 2'})
        self.assertEqual(later['out'],{'*':'2'})
        self.assertEqual(later['builds'],['2','3'])
        self.assertEqual(first['asides'],['1'])
        self.assertNotIn('key1',later['conditions'])

    def fresh(self,**kw):
        return {**dict(form=1,machine='alt',model='m',task='t',runtime='custom',processor='cpu',
                       set='2026-12-10-run',unit='0123456789',file={'mark':'name:m','mix':'2 bit 0.99',
                       'link':'https://example.org/m'},passes=[dict(n=1,role='first',counts=True,
                       values=dict(speed={'v':4,'how':'timed'}))]),**kw}

    def test_current(self):
        for i in range(2):
            self.put(self.fresh(id=str(i),system='Android 16'+(', build JOB' if i else ''),guest=True,refused=True,
                                program_mark='mark',settings={'engineArgs':'-a 2','textCheck':'ok','portNumber':90}),str(i)+'.json')
        tables=dict(machines=[dict(id='real',also=['alt'],kind='Linux')],**{'files-more':[dict(mark='name:m',facts={'bits':'4'})]})
        a,b=read.read(self.root,tables)[0]
        self.assertEqual((a['system'],b['system']),('Android 16','Android 16, build JOB'))      # each record tells its own
        self.assertEqual(a['machine'],'real')
        self.assertEqual(a['file']['link'],'https://example.org/m')
        self.assertEqual(a['file']['mix'],'2 bit 0.99')
        self.assertEqual(a['program_mark'],'mark')
        self.assertEqual(a['conditions']['bits'],'4')
        self.assertEqual(a['settings'],{})
        self.assertEqual(a['asides'],['measured beside another release','set refused by its own check'])

    def test_bad(self):
        for k,v in [('known',None),('broken',{'x':1}),('asides',[{}]),('conditions',None),('file',{'mark':{}})]:
            a=self.one(self.fresh(**{k:v}))
            self.assertTrue(a.get('broken'))

    def test_record_conditions_from_public_queries(self):
        from next.read import asides
        page=SimpleNamespace(one_token_prompt=lambda *args:'reads one',_cooled_alone=lambda rows:True)
        with patch.object(asides,'board',page):
            self.assertEqual(asides._facts({'task':'t','runtime':'r'}), {'cooled':True})

    def test_new_fields_survive_wrapper(self):
        d=self.fresh(asked_processor='npu',processor=None,program_mark='sha256:abc',state={'thermal':'warm'})
        a=self.one(d)
        self.assertIsNone(a['broken'])
        self.assertEqual(a['processor'],'npu')
        self.assertEqual(a['details']['processor'],'processor not proven')
        self.assertEqual(a['details']['state.thermal'],'warm')
        a=self.one(self.fresh(passes=[]))
        self.assertEqual(a['broken'],'No pass on record')
        a=self.one(self.fresh(passes=[dict(n=1,counts=True,role='first',values={})]))
        self.assertEqual(a['broken'],'No pass of it has a usable value')

    def test_multiple_pass_rejection(self):
        self.put(old(passes=[dict(n=1,counts=True,role='first',decode_tps=2),
                             dict(n=2,counts=False,role='later',decode_tps=3,why='Too short'),
                             dict(n=3,counts=False,role='later',decode_tps=4,failed=True)]))
        a,=read.read(self.root,{})[0]
        self.assertEqual(a['conditions']['reply'],'first')
        self.assertEqual([p['counts'] for p in a['passes']],[True,False,False])

    def test_new_public_mark_alias(self):
        line=dict(mark='sha256:abc',also=['name:m'],model='m',facts={'bits':'8'},make_up='6 bit 1.00; 6.4 bits per weight')
        a=self.one(self.fresh(file={'mark':'name:m'}),dict(files=[line]))
        self.assertEqual(a['file']['mark'],'sha256:abc')
        self.assertEqual(a['file']['mix'],'6 bit 1.00')

    def test_old_seen_draft(self):
        a=self.one(old(conditions={'speculativeDecoding':{'mode':'on','guessedTokens':5,
                       'passthroughReason':'aborted'},'draftModel':{'id':'org/d','file':'m'}}))
        self.assertEqual(a['broken'],'The draft model was given up during the reply')
        a=self.one(old(conditions={'speculativeDecoding':False,'guessedTokens':5}))
        self.assertEqual(a['broken'],'A draft model ran that was not asked for')

    def test_stream_with_one_bad_line(self):
        (self.raw/'screening.jsonl').write_text(json.dumps(old())+'\nbroken\n')
        r=read.read(self.root,{})[1]
        self.assertEqual([e['record'] for e in r],['line:1','line:2'])

    def test_file_only_overlay(self):
        a=self.one(old(),{'files-more':[dict(mark='name:repo/model/m.bin',facts=dict(bits='4'))]})
        self.assertEqual(a['conditions']['bits'],'4')

    def test_recorded_day_from_shared_set(self):
        self.put(self.fresh(id='new',set=self.raw.name,start='2026-12-15T08:00:00+02:00'))
        machine=self.fresh()['machine']
        self.put(old(timestamp=None,machine=machine),'old.json')
        a,b=read.read(self.root,{})[0]
        self.assertEqual(a['day'],b['day'])
        self.assertEqual(a['day'],'2026-12-14')
        # Another machine has a set of its own, dated by the name of the folder.
        self.put(old(timestamp=None),'old.json')
        a,b=read.read(self.root,{})[0]
        self.assertEqual((a['day'],b['day']),('2026-12-14','2026-12-15'))

    def test_false_proof(self):
        a=self.one(old(conditions=dict(backendRegistered=['GPU compiled in'])))
        self.assertEqual(a['details']['processor'],'processor not proven')

    def test_compact_frame(self):
        self.put(old(conditions={'launchPasses':[dict(n=1,role='first',reply_tokens=10,decode_tps=1),
                                                dict(n=2,role='later',reply_tokens=10,decode_tps=2)]}))
        self.assertEqual(len(read.read(self.root,{})[0]),2)

    def test_diagnostic_clocks_per_pass(self):
        from next.read.measure import Public
        public=object.__new__(Public)
        public.public=False
        public.page=SimpleNamespace(pass_state=lambda r: '',START_UP_RUN='startup',_counts=lambda r,**kw:True)
        public.clock=None
        row={'_':{'cache':True},'details':{},'context':None}
        raw=dict(prompt_tokens=30,gen_tokens=10,context_tokens=1024,model_sha256='',prompt_version='',first_ever='False')
        with patch.object(Public,'readings',return_value={}):
            for n in (1,2):
                public.apply(row,{'n':n},dict(raw,decode_tps_wall=str(n),first_step_ms=str(6+n)))
        self.assertEqual(row['details']['passes.1.decode_tps_wall'],'1')
        self.assertEqual(row['details']['passes.2.first_step_ms'],'8')
        self.assertFalse(row['_']['cache'])

    def test_first_text_needs_its_time(self):
        from next.read.measure import Public
        public=object.__new__(Public)
        public.page,public.clock=None,SimpleNamespace(FIRST_TEXT='text',clock_of=lambda r:'text')
        for values,named in ((dict(prefill_tps={'v':9}),False),(dict(prefill_tps={'v':9},ttft_ms={'v':5}),True)):
            p={}
            with patch('next.read.measure.printed',return_value=values):
                self.assertEqual(public.readings(p,{}),values)
            self.assertEqual(p,{'first_text':True} if named else {})

    def test_genuine_record_in_support_path(self):
        (self.raw/'summary.jsonl').write_text('bad\n'+json.dumps(old()))
        ledger=read.read(self.root,{})[1]
        self.assertEqual([e['went'] for e in ledger],['unreadable','number'])

    def test_settings_and_time_without_named_set(self):
        (self.root/'r.jsonl').write_text(json.dumps(old(settings={'seed':1,'outputPath':'tmp/a',
                               'run_id':'run1','wait':True,'checkPassed':False,'timingLog':'some.log'})))
        a=read.read(self.root,{})[0][0]
        self.assertEqual(a['settings'],{'wait':True})
        self.assertEqual(a['set'],'One 2026-12-15')

    def test_observed_counted_words(self):
        self.put(old(conditions={'guest':True,'refused':True}))
        a=read.read(self.root,{})[0][0]
        self.assertTrue(a['guest'] and a['refused'])
        self.assertFalse({'guest','refused'}&set(a['conditions']))

    def test_artifact_names_the_program(self):
        a,b='a'*64,'b'*64
        for text,want in [('program sha256:'+a+'; beside v1 program sha256:'+b,a),
                          ('asr_runner sha256:'+a+'; libLiteRtMetalAccelerator.dylib sha256:'+b,a),
                          ('package.whl sha256:'+a+' / litert-lm.dll sha256:'+b,b),
                          ('package.zip sha256:'+a+', ios-arm64 binary sha256:'+b,b),
                          ('library sha256:'+a+'; app-debug.apk sha256:'+b,b)]:
            self.assertEqual(self.one(old(engineArtifact=text))['program_mark'],'sha256:'+want)


if __name__ == "__main__":
    unittest.main()
