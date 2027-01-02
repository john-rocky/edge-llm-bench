"""Read one JSON object at a time, keeping a stable address even for bad lines."""
import json
import math
import os
import shlex
from functools import lru_cache
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from .identity import digest, mapping, path_below, word, UNIT_KEYS
from .new import is_new
from .fields import *
HOME = re.compile(r'(?i)(?:[a-z]:)?[/\\]+(?:home|users)[/\\]+[^/\\\s"\']+')
# The publication check in check/plain.py keeps its own copy.
PRIVATE = re.compile(r"(?i)([/\\](?:home|users)[/\\]|serial[ _-]*(?:number|no|num|id)?\s*['\"]?[:=]|s/n:)")
PRIVATE_NEEDS = ('home/', 'home\\', 'users/', 'users\\', 'serial', 's/n:')     # one of these stands in every text that the pattern above finds
OTHER_PRIVATE = re.compile(r'(?i)\b(?:ssh|scp|adb(?= -))\s|host(?:name)?=(?!127\.0\.0\.1|localhost|0\.0\.0\.0)|(?<=[\w-])\.(?:local|lan)\b(?!\.)|\b[\w-]{1,40}@[a-z][\w-]*\.[a-z]+')

@lru_cache(maxsize=256)
def clean(text):
    if OTHER_PRIVATE.search(text): return '[private]'
    text = HOME.sub('~',text)
    return '[private]' if PRIVATE.search(text) else text

def safe(text): return clean(text) if isinstance(text,str) else text

def holds_private(text):
    """Is there a match of PRIVATE in the text? The pattern is tried at every place of a long text, so the words it needs are looked for first."""
    # Without its case the pattern takes three letters outside ASCII for an i or an s.
    plain = text.replace('\u0130', 'i').replace('\u0131', 'i').replace('\u017f', 's').lower()
    return any(word in plain for word in PRIVATE_NEEDS) and PRIVATE.search(text) is not None

def command(d,c):
    cmd=d.get('command') or c.get('engineCommand') or mapping(d.get('provenance')).get('command')
    text=shlex.join(cmd) if isinstance(cmd,list) else word(cmd)
    return safe(re.sub(r'\b(?:\d{1,3}\.){3}\d+(:\d+)?\b','[address]',text)) or None

def flat(data, prefix=''):
    out = {}
    for key, value in data.items():
        if key in UNIT_KEYS or 'serial' in key.lower() or key.lower() in ('user','username','host','hostname','remotehost','localhost','devicename'):
            continue
        if isinstance(value, dict) and value: out.update(flat(value, prefix + key + '.'))
        else:
            out[prefix + key] = safe(compact(value) if isinstance(value, (list, dict)) else value)
    return out

def compact(data): return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)

def time_of(value): return timestamp(word(value))

def date_of(value):
    """The date in a time as it was written, on the clock of its machine."""
    return moment(word(value))[0].date().isoformat() if time_of(value)[0] else None

@lru_cache(maxsize=128)
def moment(text):
    try:
        # Python 3.9 accepts a colon in the offset and 3 or 6 fractional digits.
        iso = text[:-1]+'+00:00' if text.endswith(('Z','z')) else text
        if not (iso[4:5]=='-' and iso[13:14]==':' and iso[-3:-2]==':' and '.' not in iso):
            iso = re.sub(r'^(\d{4})(\d\d)(\d\d)', r'\1-\2-\3', iso)
            iso = re.sub(r'([ Tt])(\d\d)(\d\d)(\d\d)', r'\1\2:\3:\4', iso)
            iso = re.sub(r'([ Tt])(\d\d)(\d\d)', r'\1\2:\3', iso)
            if len(iso) > 10: iso = re.sub(r'([+-]\d\d)$', r'\1:00', iso)
            iso = re.sub(r'([+-]\d\d)(\d\d)$', r'\1:\2', iso)
            iso = re.sub(r'(?<=\d)[.,](\d+)', lambda m: '.' + m[1][:6].ljust(6, '0'), iso)
            if re.match(r'^\d{4}-W\d\d-\d', iso):
                iso = datetime.strptime(iso[:10], '%G-W%V-%u').date().isoformat() + iso[10:]
        return datetime.fromisoformat(iso), iso
    except (ValueError, OverflowError): return None, ''

@lru_cache(maxsize=128)
def timestamp(text):
    try:
        dt, iso = moment(text)
        if not dt: return None, False, ''
        return (dt - timedelta(hours=12)).date().isoformat(), dt.tzinfo is None, dt.astimezone(timezone.utc).isoformat() if dt.tzinfo else iso
    except (ValueError, OverflowError): return None, False, ''

def read_text(path):
    try: return path.read_text(encoding='utf-8', errors='replace')
    except OSError: return ''

def noted_builds(notes):
    codes = re.findall(r'(?i)\b(?:os\s*build\s*update|buildversion)\s*[:=]\s*(\w+)', notes)
    versions = re.findall(r'(?i)\b(?:os\s*version(?:\s*number)?|productversion)\s*[:=]\s*([\w.]+)', notes)
    if len(set(versions)) <= 1:
        return {(versions[0] if versions else None, code) for code in codes}
    # Each report gives one of each, in opposite orders on Mac and phone.
    return set(zip(versions, codes)) if len(versions) == len(codes) else set()

def session_info(folder):
    try: meta = mapping(json.loads(read_text(folder / 'SESSION.json')))
    except (ValueError, RecursionError): meta = {}
    info = {'purpose': word(meta.get('purpose')), 'hashes': {},
            'rejected': meta.get('admitted') is False or isinstance(meta.get('withdrawn'), dict)}
    missing = mapping(meta.get('cloud_week')).get('rows_without_number')
    if isinstance(missing, list): info['incomplete'] = [mapping(x).get('record') for x in missing]
    if (folder / 'compare.json').exists(): info['purpose'] = COMPARISON
    if (folder / 'SPREAD_ONLY.txt').exists() or meta.get('spread_only'):
        info['spread'] = True
        info['purpose'] = TRIAL
    cells = '\n'.join(read_text(f) for f in [folder/'cells.txt',*sorted(folder.glob('*.cells'))])
    cells += ' '+str(meta.get('list',''))+' '+str(meta.get('cells',''))+' '+str(meta.get('along',''))
    info['trial'] = bool(meta.get('trial') or meta.get('comparison') or info['purpose'] in (TRIAL,COMPARISON))
    info['options'] = set(re.findall(r'(?:^|\s)(forms|beside|pair|trial|compare|engine(?:-build)?|drafter|turns)=',cells))
    for k in ('beside','new_release_cells','forms','settings','builds','programs'):
        if meta.get(k): info['options'].add(k)
    if re.search(r'ctx-?ladder|context-lengths|ctx-ab|-[qg]-ctx\d+',cells): info['options'].add('context')
    # A single arm can be the only part of a comparison in this folder.
    sides = set(re.findall(r'(?:^|\s)(side|form|variant|mode|switch|trial)=([\w.-]+)',cells))
    if len(sides)==1: info['side']='='.join(sides.pop())
    if len(sides)>1:
        info['trial']=True
        info['arms']=dict(re.findall(r'(?m)^\s*(\S+\.json)\s+.*?\b((?:side|form|variant|mode|switch|trial)=[\w.-]+)',cells))
    if word(meta.get('side')): info['side']='side='+meta['side']
    notes = read_text(folder / 'session_provenance.txt')
    info['system_builds'] = noted_builds(notes)
    pairs = re.findall(r'(?m)^(?:core-ai|litert-local) bundle (\S+): .* (?:main.hash|sha256)=([a-f0-9]{64})', notes)
    for job in [x for at in (meta, mapping(meta.get('cloud_week'))) if isinstance(at.get('jobs'), list) for x in at['jobs']]:
        rows = mapping(job).get('model_files')
        if isinstance(rows, list):
            pairs.extend((word(x.get('model_id')), word(x.get('sha256'))) for x in rows if isinstance(x, dict))
    for mid, sha in pairs:
        if info['hashes'].setdefault(mid, sha) != sha: info['hashes'][mid] = None
    return info

def finite_float(text):
    n = float(text)
    if not math.isfinite(n):
        raise ValueError('Non-finite JSON number')
    return n


def parse(raw):
    return json.loads(raw, parse_float=finite_float, parse_constant=finite_float)

OTHER = 'Another kind of measurement'
PRIVATE_WORD = 'A word in this record is not for publication.'
NOT_TAKEN = 'A task that the speed tables do not take'


def put_away(source):
    """What the name of a folder says of the records in it: somebody looked for a cause there, or keeps a copy."""
    if set(source.split('/')[:-1]) & {'profiles','probes','probe-records','diagnostics','diag','smoke','native-gpu-crosscheck'}:
        return DIAGNOSTIC
    if re.search(r'/(archive[^/]*|incomplete-round\d+|attempt\d+)/|\.as-pulled$', '/'+source):
        return 'This is an archived copy.'


UNKNOWN_RESULT = 'No record that this program knows'
SUPPORT = re.compile(
    r'^(?:session|host|status|plan|events?|manifest|summary|state|screen|trace|header|args|'
    r'launch_order|round_state|round_completion|text_screen|reply_fell|beside_pairs|'
    r'operation|request|scrub|battery|probe-(?:before|after|hold)|set|lock|compare|'
    r'engine-pins|model_metadata|model_allowlist|hub-api|gate|survey|graph_nodes|template_baseline|'
    r'first-process|reply_words|device-|run\.json|host-|.*(?:summary|worker|turns|results-ui|'
    r'profile_|metadata|probe-before|probe-after|compare|inputs|logs|state|screen|trace|manifest))'
    r'(?:[.\-_]|$)',re.I)


def support(path, obj):
    if path.name in ('MODEL_FILES.json','ddp_session.json','profile.json','legs.json','row.json','EXPORT.json') or 'prefill_profile_' in path.name: return True
    if re.match('probe-.*-(before|after)',path.name) or {'before','after','command'}<=mapping(obj).keys(): return True
    if 'audio_hours' in mapping(obj) or 'asrProcessingSeconds' in mapping(obj): return True
    return (SUPPORT.search(path.name) or
            set(path.parts[:-1]).intersection(('host-logs','logs','summary','summaries','ortgenai-logs')) or
            path.name.startswith(('device-','weight-bytes-','prefill_profile_','decode_profile_')) or
            mapping(obj).get('type') in ('header','trailer','event','state','manifest','trace','log'))


def entries(path):
    try: raw = path.read_bytes()
    except OSError as e:
        yield None, None, e.strerror
        return
    if raw[:100].lstrip().startswith(b'YARDSTICK_'): return
    lines = bool({'.jsonl','.ndjson'} & set(path.suffixes))
    try:
        if lines and b'}\n{' in raw: raise ValueError
        obj = parse(raw)
        items = [(1,obj,None)]
    except (ValueError, RecursionError):
        items = []
        for n,line in enumerate(raw.splitlines() if lines else [raw],1):
            if line.strip():
                try: items.append((n,parse(line),None))
                except (ValueError,RecursionError): items.append((n,None,'Invalid JSON'))
    if len(items)==1 and isinstance(items[0][1],list):
        array=items[0][1]
        if any(result(x) for x in array):
            items=[(n,x,None) for n,x in enumerate(array,1)]
    if len(items)==1 and isinstance(items[0][1],dict) and not result(items[0][1]):
        by_key=items[0][1]
        if by_key and all(result(x) for x in by_key.values()):
            numbered = any(PRIVATE.search(k) for k in by_key)
            for n,(key,x) in enumerate(by_key.items(), 1):
                yield f'item:{n}' if numbered else key, x, PRIVATE_WORD if PRIVATE.search(key) else None
            return
    ids=[word(mapping(o).get('id')) for _,o,_ in items]
    # Use positions throughout the file so that a real id such as "line:2" cannot collide with one.
    unique=all(ids) and len(ids)==len(set(ids)) and not any(PRIVATE.search(i) for i in ids)
    contains_record=any(result(o) for _,o,_ in items)
    found,other=False,[]
    for (n,obj,error),rid in zip(items,ids):
        d=mapping(obj)
        if d.get('form')!=1 and {'asrRealTimeFactor','ttsRealTimeFactor'} & mapping(d.get('metrics')).keys():
            other.append(d)
            continue
        if result(obj) or error and (contains_record or not support(path,obj)):
            found=True
            key = (rid if unique else 'line:'+str(n)) if lines or len(items)>1 else None
            yield key,obj,error
        elif (d.get('type') in ('warmup','utterance') or 'tag' in d and 'model' in d and
              {'windows','encode','accelerators'} & d.keys() or path.name.endswith('.sessions.ndjson')
              or path.name.startswith('mac_ladder.jsonl') or
              'profiles' in path.parts and path.name=='runs.jsonl'):
            other.append(d)
    if not found:
        if other: yield None,other,OTHER
        elif not support(path,items[0][1] if items else None): yield None,None,UNKNOWN_RESULT


# The tasks of the speed tables. HELPED = the four questions that were chosen to test a helper model. Pictures and long chats have reports of their own. A record in the new form is never asked by these names.
HELPER = 'measured to test a helper model'         # a line of `asides`: the runs of these questions are compared with nothing but their own other half
HELPED = tuple(f'short-chat-{k}-gen256' for k in ('from-text', 'code', 'sums', 'japanese'))
SPEED_TASK = re.compile(rf"^(short-chat|{'|'.join(HELPED)}|long-context(-.+)?|native-benchmark-\d+x\d+)$")


def result(obj):
    return isinstance(obj,dict) and (is_new(obj) or {'runtime','task','metrics'} <= obj.keys())


def listed(root, inputs, outside=lambda path: None):
    """The files that can hold records, in the order in which they count."""
    paths = []
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        if 'EXPORT.json' in names:        # it holds the records of a set once more
            inputs.append({SOURCE: (Path(folder)/'EXPORT.json').relative_to(root).as_posix(), RECORD: None, WENT: LEFT, TO: [], WHY: 'An exported copy of a set'})
            dirs.clear()
            continue
        for name in names:
            if re.search(r'\.(?:ndjson|jsonl?)(?:\.|$)', name):
                paths.append(Path(folder) / name)
    # The first copy of a record stands, so the places that count come first.
    return sorted(paths, key=lambda p: (bool(outside(p)), p.suffix not in ('.json','.jsonl'), p.parent == root, p))


class Sessions(dict):
    """What the folder of a file says about its set of runs. Each folder is read once."""
    def __init__(self, root):
        self.root, self.info = root, lru_cache(None)(session_info)

    def __missing__(self, folder):
        root, campaign = self.root, folder.relative_to(self.root).parts[:1]
        campaign = campaign[0] if campaign else ''
        # Only capture directories, not unrelated sets, inherit a note beside them.
        direct = campaign in ('device-jsonl','device-jsonl-flagged','beside') or campaign.startswith('app-path')
        boundary = root if direct else root / campaign
        parent = next(p for p in (folder, *folder.parents)
                      if p == boundary or (p / 'session_provenance.txt').is_file())
        self[folder] = dict(self.info(root / campaign), system_builds=self.info(parent)['system_builds'])
        return self[folder]


def of_file(root, path):
    """Each record of a file, its entry, and the name that a second copy of it has too. Without a name the entry says why it is left out."""
    src = path_below(path, root)
    for key, d, error in entries(path):
        entry = {SOURCE: src, RECORD: key, WENT: UNREADABLE, TO: [], WHY: error}
        ref = None
        if error == PRIVATE_WORD or PRIVATE.search(word(mapping(d).get(ID))):
            entry.update(went=LEFT, why=PRIVATE_WORD)
        elif error:
            if error==OTHER: entry.update({WENT:LEFT, CONTENT:d})
        else:
            try: ref = word(d.get('id')) or digest(compact(d))
            except (ValueError, RecursionError):
                entry[WHY] = 'Invalid JSON value'
            # The first set of runs of a day has the same name on every machine, so its records have the same ids there.
            if ref and is_new(d): ref = ref, word(d.get('machine')), word(d.get('start'))
        yield d, entry, ref


def first_copies(found, inputs):
    """Put every entry in the ledger. Pass on each record the first time it comes."""
    seen = {}
    for item in found:
        entry, ref = item[:2]
        if ref is not None and ref in seen:       # whatever else its entry says by now
            inputs.append({SOURCE: entry[SOURCE], RECORD: entry[RECORD], WENT: DUPLICATE, TO: seen[ref][TO], WHY: 'Duplicate of ' + seen[ref][SOURCE]})
            continue
        inputs.append(entry)
        if ref is not None:
            seen[ref] = entry
            yield item


def records(root, inputs, outside=lambda path: None):
    sessions, paths = Sessions(root), listed(root, inputs, outside)
    for entry, _, d, path in first_copies(((e, ref, d, path) for path in paths for d, e, ref in of_file(root, path)), inputs):
        campaign = path.relative_to(root).parts[0] if path.parent != root else ''
        yield path, d, entry, campaign, sessions[path.parent]
RULES = dict(line.split('\t') for line in Path(__file__).with_name('known.tsv').read_text(encoding='utf-8').splitlines()[1:])
ALIASES = {'cpuThreads':'threads','intraOpThreads':'threads','-t':'threads','--cpu_threads':'threads',
           'thread_count':'threads','-tb':'threadsPrompt','-ngl':'nGpuLayers','-ub':'ubatch','-fa':'flashAttn',
           'cache_prompt':'promptCache','prefill_step_size':'prefillStepSize','nativeSampler':'sampler',
           '--temp':'temperature','--temperature':'temperature','--top-p':'topP','top_k':'topK'}

@lru_cache(maxsize=1024)
def classify(prefix,k):
    path = prefix+k
    role = RULES.get(path,'condition' if prefix=='conditions.' else 'setting' if prefix.endswith('engineSettings.') else 'detail')
    if k in UNIT_KEYS or k.lower() in ('user','host','username','hostname','provenance') or 'serial' in k.lower(): role='ignored'
    return path,role

def details(d,c,body,known,notes):
    facts, settings, extra = {},{},{}
    for prefix,obj in [('',d),('conditions.',c),('parameters.',mapping(d.get('parameters'))),
                       ('conditions.engineSettings.',mapping(c.get('engineSettings')))]:
        for k,v in obj.items():
            path,role = classify(prefix,k)
            if role=='detail':
                if isinstance(v,(list,dict)): extra.update(flat({path:v}))
                else: extra[path] = safe(v)
            elif role=='setting' and v is not None and not isinstance(v,dict): settings[ALIASES.get(k,k)] = safe(v)
            elif role=='condition' and path not in RULES: facts.update(flat({k:v}))
            elif role=='note' and word(v): notes.append(clean(v))
    for obj in [mapping(d.get('settings')),mapping(c.get('settings'))]:
        for k,v in flat(obj).items():
            if RULES.get('conditions.engineSettings.'+k)=='detail': extra['settings.'+k]=v
            else: settings[ALIASES.get(k,k)]=v
    arm, opts = word(d.get('runtime')),mapping(c.get('engineSettings'))
    if c.get('weightCache') in ('kept','none') and c.get('engineCommand'):
        settings['weightCache']='--cache ' in word(c['engineCommand'])
    match = re.search(r'-threads(\d+)$',arm)
    if match and not settings.get('threads'): settings['threads'],known['threads'] = match[1],'name'
    # Observed counts take precedence over flags copied from the command.
    for k in ('threads','threadsPrompt'):
        if type(c.get(k)) is int and c[k]>0:
            if k in settings and str(settings[k])!=str(c[k]): extra['asked.'+k]=settings[k]
            settings[k]=c[k]
    asked = mapping(c.get('threadsAsked'))
    for k,j in [('threads','reply'),('threadsPrompt','prompt')]:
        if asked.get(j):
            if k in settings and str(settings[k])!=str(asked[j]): extra['asked.'+k]=asked[j]
            else: settings[k] = asked[j]
    for k,v in list(settings.items()):
        if word(v).isdigit(): settings[k] = int(v)
        elif word(v).lower() in ('true','false'): settings[k] = v.lower()=='true'
    if settings.get('threads')=='engine default' or 'default' in word(c.get('threadsFrom')) or ('heuristic' in word(c.get('cpuThreadsPolicy')) and not isinstance(c.get('threads'),int)):
        settings.pop('threads',None)
    if settings.get('threadsPrompt')==settings.get('threads'): settings.pop('threadsPrompt',None)
    for k in ('ubatch','hexagonOpPoll'):
        if 'default' in word(settings.get(k)): extra[k]=settings.pop(k)
    if 'onchip-attention' in word(mapping(d.get('metrics')).get('harnessStamp')).split('+'):
        settings['on_chip'] = True
    if 'auto' in word(settings.get('flashAttn')): extra['flashAttn'] = settings.pop('flashAttn')
    if settings.pop('--no-cache-prompt',False): settings['promptCache'] = False
    sample = word(settings.get('sampler'))
    if sample and d.get('parameters'):
        for k in ('temperature','topP'): settings.pop(k,None)
    if sample.startswith('topK40/topP0.9/temp0.7'):
        settings.update(topK=40,topP=0.9,temperature=0.7)
        settings.pop('sampler')
    elif 'sets none' in sample or sample.startswith(('n/a','engine default')):
        settings.pop('sampler')
    elif sample.startswith(('greedy','temperature 0 ')) or not sample and settings.get('temperature')==0:
        settings['sampler'] = 'greedy'
        settings.pop('temperature',None)
        if settings.get('topP')==1: settings.pop('topP')
    flag = opts.get('--enable_ynnpack',c.get('enableYnnpack',c.get('ynnpackRequested',c.get('ynnpackMode'))))
    kernel = word(c.get('cpuKernels')).lower()
    if kernel not in ('ynnpack','xnnpack') and str(flag).lower() in ('true','false','on','off','0','1'):
        kernel = 'ynnpack' if kernel not in ('ynnpack','xnnpack') and str(flag).lower() in ('true','on','1') else 'xnnpack'
    if kernel not in ('ynnpack','xnnpack') and arm.endswith(('-ynnpack','-xnnpack')):
        kernel,known['cpuKernels'] = arm.split('-')[-1],'name'
    if kernel in ('ynnpack','xnnpack'): settings['cpuKernels'] = kernel
    think = opts.get('--enable_thinking',opts.get('enable_thinking',c.get('thinking')))
    if str(think).lower() in ('true','false'): facts['thinking']=str(think).lower()=='true'
    for k in ('gpuwait','gpuread','wait','tmpdir','openclFaGmem'):
        if k in c: settings[k]=c[k]
        facts.pop(k,None)
    if c.get('prompt') in ('text','filled'): facts.pop('prompt',None)
    if re.search('selfbuilt|static-inputs-patch',word(d.get('engineVersion'))): known['own_build']='name'
    if d.get('own_build') or c.get('own_build') or 'own_build' in known: facts['own_build']=True
    if body: facts[BITS]=body
    extra.update(flat({k:v for k,v in mapping(d.get('provenance')).items() if k in ('harness','runnerForm','engineBuild','manifestSha256','wrapperSha256')}))
    return facts,settings,extra
