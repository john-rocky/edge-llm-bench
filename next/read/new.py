"""Convert form 1 records into launches."""
import json, math, re
from copy import deepcopy
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from .elapsed import clock_count, current_total, finish_totals
from .fields import ORDER, UNUSABLE, SHORT_REPLY, AFTER_ITS_OWN, FIRST_ON_A_MAC, NOT_OPENED_THAT_DAY
from .identity import label_facts, quantization
from .tables import file_lookup, say_made_for, read_lists

FIELDS = """id source day details set start machine unit system kind processor model task runtime
program packages commits MACOSX_DEPLOYMENT_TARGET release order release_day file draft conditions context settings passes asides broken
way builds out guest refused lab known purpose prompt notes command asked_context start_before started_before""".split()
REQUIRED = dict(machine=str, processor=str, model=str, task=str, runtime=str, file=dict, day=str, passes=list)
FILE = "name mark repository revision path bytes public bits".split()
JUDGED = "decode_tps", "prefill_tps", "ttft_ms"      # what an order is stated of
PASS = "n role counts why prompt_tokens reply_tokens values".split()

def is_new(obj):
    """An exported set has a form 1 of its own, with a count of its passes."""
    if not isinstance(obj, dict) or type(obj.get('form')) is not int or obj['form'] != 1: return False
    return isinstance(obj.get('passes'), list) or 'passes' in obj and 'runtime' in obj and 'task' in obj

def mapping(x): return x if isinstance(x, dict) else {}
def number(x): return type(x) is int or type(x) is float and math.isfinite(x)
def rows(lists, key): return table.values() if isinstance(table := (lists or {}).get(key,{}), dict) else table

def extract(d, fields, details, prefix=''):
    for k in list(d):
        if k in fields: continue
        v = d.pop(k)
        if isinstance(v, dict) and v: extract(v, (), details, prefix+k+'.')
        else: details[prefix+k] = json.dumps(v, sort_keys=True) if isinstance(v, (dict,list)) else v

def parse(text):
    try: return datetime.fromisoformat(re.sub(r'\.(\d+)', lambda m: '.'+m[1][:6].ljust(6,'0'), re.sub('[Zz]$','+00:00',text)))
    except (TypeError,ValueError): return None

def matches(d, path, test):
    """Test a field or any counted pass for a passes.* path. Null also matches missing fields. The any test accepts truthy values and numbers including zero."""
    if path.startswith('passes.'):
        passes = d.get('passes')
        return any(matches(p, path[7:], test) for p in passes if mapping(p).get('counts') is True) if isinstance(passes, list) else False
    for key in path.split('.'):
        if key not in mapping(d): return test is None
        d = d[key]
    if isinstance(test, dict) and 'any' in test: return bool(d) or number(d)
    if isinstance(test, dict): return number(d) and test.get('below', math.inf) > d > test.get('above', -math.inf)
    return d == test and isinstance(d, bool) == isinstance(test, bool)

def fits(d, when):
    """Match all conditions in at least one of the alternatives in when."""
    return any(all(matches(d, k, v) for k, v in part.items()) for part in (when if isinstance(when, list) else [when]))

def listed_asides(a, d, lists, *, by_measure):
    """Match general rules against the record and measure rules against each launch after withholding."""
    seen = {**d, 'file': {**mapping(d.get('file')), 'public': mapping(a.get('file')).get('public')}}
    for line in rows(lists, 'asides'):
        names = line.get('measures')
        if 'when' not in line or bool(names) != by_measure: continue
        if names:
            if not isinstance(d.get('passes'), list): continue      # another record can share the id
            seen['passes'] = [{**raw, **p} for raw, p in zip(d['passes'], a['passes'])
                              if p['counts'] and any(p['values'].get(m, {}).get('v') for m in names)]
            if not seen['passes']: continue
        if fits(seen, line['when']): told_by_a_line(a, line)

def told_by_a_line(a, line):
    """Attach the matching aside and any ranking restrictions to the launch."""
    if line['id'] not in a['asides']: a['asides'], a['known']['asides'] = a['asides'] + [line['id']], 'list'
    entries = [{'says': line['label'], 'measures': line.get('measures') or list(JUDGED), **entry} for entry in line.get('order') or ()]
    if entries: a['for_order'] = [*a.get('for_order', ()), *entries]

CLOCKS = 'timed', 'estimate', 'outside'

def measures(p, launch=None, outside=None, defer=False):
    launch = mapping(launch)
    if outside is None:
        outside = mapping(p.get('outside'))
    told = mapping(p.get('values'))
    vals = p['values'] = {k:v for k,v in told.items() if number(mapping(v).get('v')) and v['v'] > 0 and v.get('how') in CLOCKS}       # Require a positive reading and a recognized timing method.
    p[UNUSABLE] = {k:'estimate' if mapping(v).get('how')=='estimate' else 'timed' for k,v in told.items() if k not in vals}
    for v in vals.values():
        for end in ('low','high'):
            if v.get('how') == 'estimate' and (not number(v.get(end)) or v[end] < 0): v[end] = None
    # Only hide a short reply speed when the pass supplied a first token and no total.
    n = p.get('reply_tokens')
    hide = 'total_ms' not in vals and 'ttft_ms' in vals and type(n) is int and 0 < n < SHORT_REPLY
    current_total(p, launch.get('runtime'), launch.get('program'), outside, defer)
    if hide:
        from .wrong import remember_readings
        remember_readings(p)
        vals.pop('decode_tps', None)

def system_release(a):
    """Keep the plan's selectable package name in the record. The page compares
    the package and the installed framework together, including OS build changes."""
    tag, system = a.get('release'), a.get('system')
    if not tag or not str(system).startswith("macOS "): return
    a['release'] = f"{tag} + {system}"
    runner = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-(\d+)-g[a-f0-9]+)?', tag)
    mac = re.fullmatch(r'macOS (\d+)\.(\d+)(?:\.(\d+))?(?: \((\d+)([A-Z])(\d+)\))?', system)
    # Never order a commit by digits in its SHA. Unknown versions use the day.
    a['order'] = None
    if runner and mac:
        a['order'] = [int(x) for x in runner.groups('0') + mac.groups('0')[:4]] + [ord(mac[5] or '@'), int(mac[6] or 0)]


def enrich(a, lists, find):
    if 'order' in a and not isinstance(a['order'], list): a['order'] = None
    if type(a.get('context')) is float and a['context'].is_integer(): a['context'] = int(a['context'])
    rt, m, tag, ctx = (a.get(k) for k in ('runtime','machine','release','context'))
    if any(x['id'] == rt and x.get('system_release') for x in rows(lists, 'runtimes') or ()):
        system_release(a)
        tag = a.get('release')
    known, c = a['known'], a['conditions']
    rel = next((x for x in rows(lists,'releases') if (x['runtime'],x['release']) == (rt,tag)), {})
    if match := read_lists.package_release(lists, a):
        a['release'] = match['release']
        rel = read_lists.release_line(lists, a)
    version = re.match(r'(?!\d{4}-\d\d-\d\d)(?:[vb]\d+|\d{1,6})(?:\.\d+)*(?=$|[+ -])', tag or '')
    stamp = re.search(r'(?<!\d)(20\d\d)-?(\d\d)-?(\d\d)(?!\d)', tag or '')
    if stamp: stamp = parse('-'.join(stamp.groups()))
    for k, field, guess in [('order','order',version), ('release_day','day',stamp)]:
        if field in rel: a[k], known[k] = rel[field], 'list'
        elif k not in a:
            a[k] = guess and (list(map(int,re.findall(r'\d+',guess[0]))) if k=='order' else guess.date().isoformat())
            if guess: known[k] = 'name'
    usuals = (x for x in rows(lists,'usuals') if x['fact']=='context' and x['runtime'] in (rt,'*') and x['machine'] in (m,'*'))
    usual = max(usuals, key=lambda x:(x['runtime']!='*',x['machine']!='*'), default={}).get('usual')
    ctx = a.get('asked_context', ctx)       # the column goes by the length that was asked for
    said = c.get('context')
    c['context'] = ctx if ctx and usual is not None and ctx not in (usual if isinstance(usual,list) else [usual]) else 'usual'
    if usual is not None and ctx: known['context'] = 'list'
    if said not in (None, c['context']):
        a['notes'].append(f"The record calls its context {said}. The current lists classify it as {c['context']}.")
    if c.setdefault('draft', bool(a.get('draft'))) is True: known['draft'] = 'asked'
    # Only the current file list can confirm the record's width.
    if known.get('bits') == 'list': del known['bits']
    label = str(c.pop('bits',None) or mapping(a.get('file')).get('bits') or '')
    if label.strip(): a['bits_label'] = label
    if width := quantization(label): c['bits'] = width
    for key in ('file','draft'):
        f = mapping(a.get(key))
        line = find(f.get('mark')) or {}
        extract(f, FILE+['mode','most'], a['details'], key+'.')
        for k in FILE:
            value = line.get('make_up' if k=='bits' else k)
            if k != 'mark' and value is not None: f[k], known[key+'.'+k] = value, 'list'
        if f.get('public') is None and str(line.get('from')).startswith('hf:'): f['public'], known[key+'.public'] = True, 'list'
        if key=='file' and (bits := mapping(line.get('facts')).get('bits')) is not None:
            if c.get('bits',str(bits)) != str(bits):
                a['notes'].append(f"The record says {c['bits']} bit. The file list says {bits} bit.")
            c['bits'], known['bits'] = str(bits), 'list'

def place(a, lists):
    machine = a.get('machine')
    device = (lists or {}).get('devices', {}).get(machine, {})
    return device.get('id', machine), read_lists.platform_kind(device.get('kind') or a['kind'])


def reply_pause(a, record, lists, *, older=False):
    """Seconds before a later reply. Our app waited on a Mac and an iPhone without writing it down. On an iPhone its record gives 0 where it did not."""
    task, kind = a.get('task'), place(a, lists)[1]
    if not isinstance(task, str) or task.startswith('native-benchmark'):
        return
    if not older:
        seconds = record.get('reply_wait', .2 if kind == 'iPhone' else None)
    else:
        seconds = mapping(record.get('conditions')).get('pauseBetweenRunsSeconds')
        ours = kind == 'iPhone' or kind == 'Mac' and 'parameters' in record and 'harnessStamp' not in record
        if seconds is None and ours and (task == 'chat' or task.startswith(('short-chat', 'long-context', 'endurance-chat-'))):
            return .2
    if number(seconds) and seconds > 0:
        return seconds


def mark_pause(a, seconds):
    later = [p for p in a['passes'] if (p.get('role') or a['conditions'].get('reply')) == 'later']
    # A start without a reply that counts keeps the mark too: it may keep another one of the same kind out.
    if seconds and later and (any(p['counts'] for p in later) or not any(p['counts'] for p in a['passes'])):
        a['paused'] = True
        a['asides'] = sorted({*a['asides'], f'{seconds} s pause between replies'})


def mark_first(a, lists, same=False):
    """What ran before a first reply of a Mac: another start of the same program, or nobody watched it. Its times keep their place, with a word."""
    task = a.get('task')
    if (isinstance(task, str) and (task == 'chat' or task.startswith(('short-chat', 'long-context', 'endurance-chat-', 'native-benchmark-')))
            and place(a, lists)[1] == 'Mac' and a['conditions'].get('reply') in ('first', 'after start-up')):
        a['asides'] = sorted({*a['asides'], AFTER_ITS_OWN if same else FIRST_ON_A_MAC})
        if same: a['notes'] = [*a['notes'], NOT_OPENED_THAT_DAY]


def use_first_text(a, lists):
    return read_lists.first_text(lists, *place(a, lists), a.get('task'))


LOG_READ = datetime(2027, 1, 2, 9, tzinfo=timezone.utc)       # records from this time on were written by a bench that had read the log


def saved_after_all(a, record, lists, root):
    """A Mac gives a saved file a new time when a program only reads it, and a start like that was written down as one that made the file until the bench was mended.
    Its log is beside the record and says whether every part came from the saved files. In a later record "made" stands, as the bench has read the log itself."""
    if record.get('kept_files') != 'made' or a.get('runtime') != 'litert-lm' or place(a, lists)[1] != 'Mac': return record
    began = parse(record.get('start'))
    if not began or not began.tzinfo or began >= LOG_READ: return record
    try: log = Path(root, a['source'][0]).with_suffix('.err.txt').read_text('utf-8', errors='replace')
    except (OSError, ValueError, TypeError, LookupError): return record
    return dict(record, kept_files='read') if read_lists.engines.all_from_saved(log) else record


def withhold(a, record, lists, root=''):
    """Apply the record's exceptions after checking and splitting its passes."""
    if not a.get('passes') or not isinstance(a.get('task'), str): return
    record = saved_after_all(a, record, lists, root)
    machine, kind = place(a, lists)
    for line in rows(lists, 'withheld'):
        if (line['machine'] not in (machine, f'kind:{kind}')
                or line.get('runtime', a.get('runtime')) != a.get('runtime')
                or not any(fnmatchcase(a['task'], pattern) for pattern in line['tasks'])
                or fits(record, [{k: x} for k, v in line['unless'].items() for x in (v if isinstance(v, list) else [v])])):
            continue
        for p in a['passes']:
            role = p.get('role') or a['conditions'].get('reply')
            if 'reply' in line and line['reply'] != ('first' if role == 'after start-up' else role):
                continue
            for name in line['measures']:
                p['values'].pop(name, None)
                p.get(UNUSABLE, {}).pop(name, None)
                p.get('reported', {}).pop(name, None)
                if name == 'total_ms':
                    # Neither the deferred sum nor a fresh sum in the table may restore it.
                    p.pop('_total', None)
                    p['total_unavailable'] = True
            if p['counts'] and line['says'] not in a['notes']:
                a['notes'].append(line['says'])
    listed_asides(a, record, lists, by_measure=True)


def first_text(p, outside):
    """Replace both prompt readings together. A timed reading also supplies the release comparisons."""
    vals = p['values']
    engine = vals.get('prefill_tps', {})
    for key in ('prefill_tps', 'ttft_ms'):
        vals.pop(key, None)
        p[UNUSABLE].pop(key, None)
    ms, tokens = outside.get('first_text_ms'), clock_count(p.get('prompt_tokens'))
    if not number(ms) or ms <= 0:
        return 'no time to the first text (outside.first_text_ms)'
    # The decode clock starts at the first token. Adding it to the first text time would count some steps twice.
    if not p.get('_total'): p['total_unavailable'] = True
    p['first_text'] = True
    vals['ttft_ms'] = dict(v=ms, how='timed')
    if type(tokens) is not int or tokens <= 0:
        return 'no prompt token count for the speed to the first text'
    speed = tokens / ms * 1000
    if not number(speed) or speed <= 0:
        return 'no usable prompt speed to the first text'
    vals['prefill_tps'] = dict(v=speed, how='timed')
    if engine.get('how') != 'timed':
        vals['prefill_tps']['no_engine'] = True
    elif engine['v'] != speed:
        vals['prefill_tps'][ORDER] = engine['v']


def split(a, record, lists):
    ps, c = a['passes'], a['conditions']
    use_text = use_first_text(a, lists)
    for i,p in enumerate(ps):
        outside = mapping(record['passes'][i].get('outside'))
        measures(p, a, outside, defer=True)
        # Keep the total and the reply speed on their original clocks.
        if use_text and (why := first_text(p, outside)):
            a['notes'].append(f"Pass {p.get('n') or i+1} has {why}.")
        if not isinstance(p.get('counts'), bool): p.pop('_total', None)       # a time is added up only for a pass that says whether it counts
        p.setdefault('n')
        if not isinstance(p.get('counts'), bool): p.update(counts=False, why=p.get('why') or 'The record does not say whether it counts')
        if p.get('role') == 'after start-up run':
            p['role'] = 'after start-up'
        if p.get('role') not in ('first','later','after start-up'):
            p['role'] = c.get('reply') if c.get('reply') in ('later','after start-up') else 'first'
    counted = [p.get('role') for p in ps if p.get('counts') is True]
    first = next((p for p in ps if (p['counts'] or p.get('why') == 'Only the later replies count')
                  and p.get('role') in ('first', 'after start-up') and p['values'] and p.get('reply_tokens')!=0), None)
    if 'later' in counted: c['reply'] = 'later'
    elif c.get('reply') not in ('first','later','after start-up'): c['reply'] = next(iter(counted), 'later')
    if 'later' in counted and first:
        first.update(counts=False, why=first.get('why') or 'The later replies count here')
        cold = deepcopy(dict(a, id=a['id']+'#first', conditions=dict(c,reply=first['role'])))
        for original, p in zip(ps,cold['passes']):
            p['counts'] = original is first
            if p['counts']: p.pop('why',None)
            elif original.get('counts'): p['why'] = 'The first reply counts here'
        yield cold
    if not any(p.get('counts') is True and p['values'] for p in ps):
        why = ps and ps[0].get('why') or 'No positive measurement'
        a['broken'] = a['broken'] or f'No pass of it counts: {why}'
    yield a

def parts_early(entry):
    """Whether this engine's own clocks part before the first token: its entry then tells how the first token is read."""
    return any('first_token' in mapping(mapping(x).get('reads')) for x in [entry, *mapping(entry.get('programs')).values()])

def kind_of(d):
    kind = d.get('kind') or (str(d.get('system') or '').split() or [None])[0]
    return read_lists.platform_kind(kind) if isinstance(kind, str) else kind


def starts(objects, lists):
    times, kinds, prepared = {}, {}, []
    for rid, source, obj, *said in sorted(objects, key=lambda row: str(row[0])):
        d = mapping(obj)
        if (t := parse(d.get('start'))) and not t.tzinfo: t = None
        s, m = str(d.get('set') or f'#{rid}'), str(d.get('machine'))
        # The full reader can share dates and kinds only after it has checked both formats for private words.
        if not said:
            if t and ((m,s) not in times or t < times[m,s]): times[m,s] = t
            kind = kind_of(d)
            if kind and (m not in kinds or t and (not kinds[m][0] or t > kinds[m][0])): kinds[m] = t, kind
        prepared.append((rid,source,obj,d,t,s,m,bool(said),*(said[0] if said else ((),None))))
    return converted(prepared, times, kinds, lists)


def replies(a, record, lists, full_reader=False):
    try:
        made = list(split(a, record, lists))
        mark_pause(a, reply_pause(a, record, lists))
        # Without that start the list `withheld` takes them away (`mac-first-order`).
        same = record.get('start_before') == 'same'
        if same:
            for x in made: mark_first(x, lists, same)
        if not full_reader:
            for x in made: withhold(x, record, lists)
            finish_totals(made)
        for x in made:
            for p in x['passes']:
                for k,how in p.pop(UNUSABLE,{}).items(): p['values'].setdefault(k,{'v':None,'how':how})
        return made
    except (ValueError, TypeError, AttributeError, LookupError, ArithmeticError, RecursionError):
        a.update(broken='The record has invalid fields', passes=[])
        return [a]


def launches(objects, lists):
    return sorted((x for a,d in starts(objects, lists) for x in replies(a, d, lists)), key=lambda a:a['id'])


@lru_cache(maxsize=None)
def asked(path):
    """What a plan asked for: the line of the table that each of its launches belongs to, and the programs of each such line."""
    lines, programs = {}, {}
    try:
        for row in json.loads(path.read_bytes())['rows']:
            wish = row['asked']
            line = json.dumps([*(wish[k] for k in ('model','task','processor')), mapping(wish.get('conditions')).get('bits')])
            programs.setdefault(line, set()).add(wish['runtime'])
            lines.update((x['id'], line) for x in row['launches'])
    except (OSError, ValueError, TypeError, LookupError, RecursionError):
        return {}, {}           # a record without a plan that can be read says nothing of its company
    return lines, programs


def alone(folder, record, engines):
    """Did the plan beside a record ask for no other runtime, for its model, task, processor and width? The programs of one runtime are one."""
    lines, programs = asked(folder/'plan.json')
    launch = record.get('launch')
    found = programs.get(lines.get(launch), ()) if isinstance(launch, str) else ()
    return len({mapping(engines.get(rt)).get('runtime', rt) for rt in found}) == 1


def swift_driver(a):
    return a.get('program') == 'mlx-swift' or (a.get('runtime') == 'core-ai' and a.get('program') == 'replies')


def prepare(a, rid, d, early, said, no_launch):
    a.update(deepcopy({k:v for k,v in d.items() if k not in ('form','id','source')}))
    if swift_driver(a) and a.get('repeat'):
        a['command'] = a.pop('repeat')
    extract(a, FIELDS, a.setdefault('details',{}))
    if mapping(a.get('known')).get('broken') == 'list':
        del a['known']['broken']
    if d.get('id',rid)!=rid: a['details']['id'] = d['id']
    a['builds'] = sorted(a['builds']) if isinstance(a.get('builds'),list) else []
    if marks := [b for b in a['builds'] if isinstance(b,str)]: a['ran_as'] = ' | '.join(marks)
    if a.get('runtime') in early and 'asked_replies' not in d:
        # The runner took these clocks as the engine prints them until it asked for several replies in one start.
        for p in a['passes'] if isinstance(a.get('passes'), list) else []:
            for k in ('prefill_tps','decode_tps','ttft_ms','total_ms'): mapping(mapping(p).get('values')).pop(k, None)
        a['broken'] = a.get('broken') or 'Its speeds were taken before they were parted at the first token. Measure it again'
    a['notes'], a['broken'] = [*(a.get('notes') or ()), *said], no_launch or a.get('broken')


def whole_native(a, lists):
    """A native reply counts when it has the length of its task. A short first pass stays out of the separate first-reply result."""
    if not swift_driver(a) and a.get('program') not in ('litert_lm_advanced_main', 'litert_lm_replies.py', 'llama_server_replies.py', 'BenchmarkAppDDP.app'): return
    if (a.get('way') or {}).get('runner') != 'next/run.py': return
    task = next((t for t in rows(lists, 'tasks') if t['id']==a['task']), {})
    if task.get('family') != 'native': return
    for p in a['passes']:
        if why := read_lists.engines.native_error(p, task['prompt_tokens'], task['tokens'], a.get('program') == 'litert_lm_advanced_main'):
            p.update(counts=False, why=why, values={})


def converted(prepared, times, kinds, lists):
    find = file_lookup(lists or {})
    machines = {x['id']:x.get('kind') for x in rows(lists,'machines')}
    early = {x['id'] for x in rows(lists,'runtimes') if parts_early(x)}
    for rid, source, obj, d, t, s, m, full_reader, said, no_launch in prepared:
        a = dict(id=str(rid),source=[str(source)],conditions={},notes=[],known={},asides=[],broken=None)
        try:
            prepare(a, rid, d, early, said, no_launch)
            a['start'] = d.get('start') if t else None
            if not t: a['notes'].append('The record does not say when it ran')
            day = times[m,s]-timedelta(hours=12) if (m,s) in times else parse(s[:10])
            a['day'] = day.date().isoformat() if day else None
            if day and (m,s) not in times: a['known']['day'] = 'name'
            a['kind'] = machines.get(m) or (kind_of(d) if full_reader else kinds.get(m,(None,None))[1])
            if machines.get(m): a['known']['kind'] = 'list'
            enrich(a, lists, find)
            listed_asides(a, d, lists, by_measure=False)
            if not full_reader:
                if a.get('bits_label'): label_facts(a, a['bits_label'])
                say_made_for(a, find(mapping(a.get('file')).get('mark')), lists)
            if isinstance(a.get('way'), dict): a['way'] = {k:v for k,v in a['way'].items() if v is not None}
            if not a['broken'] and isinstance(a.get('file'), dict) and not a['file'].get('mark'): a['broken'] = 'The record does not say which file it ran'
            missing = next((k for k,typ in REQUIRED.items() if not isinstance(a.get(k),typ)), None)
            if not isinstance(obj,dict): a['broken'] = 'The record is not an object'
            elif missing=='passes' and a.get('passes') is not None: a['broken'] = 'The passes of the record are not a list'
            elif missing: a['broken'] = a['broken'] or 'The record does not say its '+missing
            if not isinstance(a.get('passes'),list): a['passes'] = []
            whole_native(a, lists)
            for i,p in enumerate(a['passes']):
                extract(p, PASS, a['details'], f'passes.{i}.')
        except (ValueError, TypeError, AttributeError, LookupError, ArithmeticError, RecursionError):
            a.update(broken='The record has invalid fields', passes=[])
        yield a, d
