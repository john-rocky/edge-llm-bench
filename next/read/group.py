"""Find launch boundaries before deciding which passes count."""
from collections import defaultdict
import re
from .fields import *
from .identity import mapping, word
from .records import compact

def join(rows):
    buckets = defaultdict(list)
    for row in rows:
        meta = row['_']
        arm, plat = meta['arm'], meta['plat']
        if not row[PASSES] or meta['embedded']:
            yield [row]
            continue
        key = tuple(row.get(k) for k in (SET, MACHINE, UNIT, SYSTEM, PROCESSOR, PROGRAM, RELEASE, TASK, MODEL))
        key += (row[CONTEXT],row.get('program_mark'),compact(row[SETTINGS]),mapping(row[FILE]).get(MARK), compact(row[CONDITIONS]), meta['mid'])
        if meta['launch']: key += ('launch', str(meta['launch']))
        elif meta.get('index') is not None and plat in ('ios','mac'):
            key += ('index', meta['index'])
        elif meta['last'] or plat in ('android', 'windows'): key += ('start', meta['time'] or row[START])      # one instant in any spelling
        elif plat == 'mac' and arm.startswith('executorch') and '+passes' not in meta['stamp']:
            if meta['cold'] is False: row[PASSES][0][N] = 2
            yield [row]
            continue
        elif plat not in ('mac', 'ios', 'linux') and not row[PASSES][0][N]:
            yield [row]
            continue
        elif plat == 'mac' and '.jsonl' in row[SOURCE][0]: key += (row[SOURCE][0],)
        buckets[key].append(row)
    for bucket in buckets.values():
        def order(r):
            meta, n = r['_'], r[PASSES][0][N]
            if meta['launch'] or meta['last']: return '', n or 0
            same_file = meta['plat'] == 'mac' and '.jsonl' in r[SOURCE][0]
            return meta['time'], 0 if same_file or meta['cold'] else 1
        group = []
        for r in sorted(bucket, key=order):
            p, meta = r[PASSES][0], r['_']
            start = meta['cold'] is True or p[N] == 1 or p[ROLE] == FIRST
            if group and (start or p[N] and p[N] <= group[-1][PASSES][0][N] or
                          meta['cold'] is None and not p[N] and not meta['launch']):
                yield group
                group = []
            if not p[N]: p[N] = group[-1][PASSES][0][N] + 1 if group else 2 if meta['cold'] is False else 1
            group.append(r)
        if group: yield group

def selected(group):
    row = group[0]
    meta = row['_']
    plat, last = meta['plat'], meta['last']
    all_passes = [(r['_'], p) for r in group for p in r[PASSES]]
    cache, numbers = next((m['cache'] for m,p in all_passes if m['cache']), None), {p[N] for _,p in all_passes}
    native, later = meta['forced'], any(m['cold'] is False or (p[N] or 1) > 1 for m,p in all_passes)
    for i, (m, p) in enumerate(all_passes, 1):
        n = p[N] = p[N] or i
        role = p[ROLE]
        if role=='after start-up run': role=STARTUP
        p[ROLE] = role if role in (FIRST, LATER, STARTUP) else (
            STARTUP if m['state'] == STARTUP and n == 1 else LATER if n > 1 or m['cold'] is False and not m['embedded'] else FIRST)
        why = p.pop('_failure',None) or m['reason']
        if p[REPLY]==0 and not why: why='The reply was empty.'
        if cache and not why: why = cache
        p['_valid'] = not why
        if why: p[COUNTS] = False
        if p[COUNTS] is None:
            if role: use = role in (LATER, STARTUP, 'counted', 'measured') or role==FIRST and not later
            elif last and (plat != 'windows' or last >= 4 or native):
                use = n == last if last < 4 else 2 <= n <= 4 and {2,3,4} <= numbers
            elif native: use = not later or 2 <= n <= 4
            elif plat in ('windows', 'android'): use = n == 1 or not any(t['cold'] is True for t,_ in all_passes) and n <= 4
            elif plat in ('mac','ios','linux') and (m['cold'] is not None or len(group) > 1): use = not later or 2 <= n <= 4
            else: use = len(all_passes) == 1 or 2 <= n <= 4
            p[COUNTS] = bool(use and not why)
        if not p[COUNTS]:
            p[WHY] = why or p.get(WHY) or ('The first pass warmed up the engine.' if n == 1 else
                             'This pass was outside the counted passes.')
        yield p

def repeated(rows):
    """Apply the start-temperature test only when the runner kept a cooler retry."""
    cells = defaultdict(lambda: defaultdict(list))
    for row in rows:
        meta, path = row['_'], row[SOURCE][0]
        if meta['plat'] not in ('ios', 'android', 'mac'): continue
        key = tuple(row.get(k) for k in (SET, MACHINE, UNIT, PROGRAM, RELEASE, TASK, MODEL))
        key += meta['mid'], mapping(row[FILE]).get(NAME), row.get(CONTEXT)
        first = '/device-jsonl-flagged/' in path or path.endswith('.attempt1')
        cells[key][first, row[START] if meta['plat']=='android' else ''].append(row)
    for attempts in cells.values():
        if len({prior for prior, start in attempts}) < 2: continue
        hot = [batch for batch in attempts.values() if min(batch, key=lambda a: a['_']['time'])['_']['hot']]
        # Only a cooler, eligible run can displace a retry.
        if any(batch not in hot and any(not x['_']['reason'] and
                any(not p.get('_failure') for p in x[PASSES]) for x in batch)
               for batch in attempts.values()):
            for batch in hot:
                for row in batch:
                    row['_']['reason'] = row['_']['reason'] or 'This attempt started hot and a cooler attempt was available.'
TRIAL_REASON = 'A trial; its records do not say what was different'
# A change of measurement procedure can be invisible in the runtime options.
ARM = re.compile(r'(?:^|-)(gpuread|gpuwait|wait|tmpdir|[\w]+-switch)-(on|off|poll|session|nv|int)(?:-|$)')
TEST = re.compile(r'(?:^|-)(trials?|ab|compare|comparison|sweep|forms|two-(?:forms|programs|builds|settings|versions|prompts|samplers)|onoff|versus|vs|paired)(?:-|$)')
# These comparisons span folders. Look for their evidence in the launches themselves.
SERIES = {'context':r'ctx-?ladder|context-lengths|ctx-ab|-[qg]-ctx\d+', 'release':r'gpu-ab|versions|pregpu|builds',
          'program':r'package|crossarm|two-pass|beside|swap|fusion|gpu-flags|qos|stress',
          'file':r'composite|pairs?|groups-of|same-bits|int4-vs-int8', 'settings':r'threads|sampler|cores|nomask|affinity',
          'conditions':r'kernels|ynnpack|xnnpack'}

def trial_info(name,rows,session,override):
    if override is not None: return 'sets.jsonl', ', '.join(override.get(CONDITIONS,{})), 'override'
    options = session.get('options',set())
    explicit = session.get('trial') or session.get('side') or options
    source = 'set list or session ('+', '.join(sorted(options))+')' if options else 'session' if explicit else 'set name'
    if '-anchor-' in name and not explicit: return
    series = next((k for k,pattern in SERIES.items() if re.search(pattern,name)),None)
    def fact(x,k):
        if k==FILE: return mapping(x[k]).get(MARK)
        if k==CONDITIONS: return compact({a:b for a,b in x[k].items() if a!='reply'})
        return compact(x[k])
    keys = [RELEASE,PROGRAM,RUNTIME,PROCESSOR,FILE,CONTEXT,SETTINGS,CONDITIONS]
    changes = [k for k in keys if len({fact(x,k) for x in rows})>1]
    if (hint:=ARM.search(name)): return 'set name',hint[1]+'='+hint[2],'setting'
    if explicit or series or TEST.search(name):
        arms = session.get('arms',{})
        if arms and all(x[SOURCE][0].split('/')[-1] in arms for x in rows) and not set(changes)-{CONDITIONS}:
            return 'set list',', '.join(sorted(set(arms.values()))),'by record'
        if changes: return source,', '.join(changes),'ordinary'
        if session.get('side'): return source,session['side'],'setting'
        side = re.search(r'(?:trial|ab|compare)-(\w+)-(on|off|low|high|a|b)(?:-|$)',name)
        if side: return 'set name','unreported','broken'
        if series and not re.search(r'(?:^|-)trials?(?:-|$)',name) and any(x.get(series) for x in rows): return source,series+' across sets','ordinary'
        return source,'unreported','broken'
    if RELEASE in changes and len({(x[RUNTIME],x[MODEL],x[PROCESSOR],x[TASK],x[RELEASE]) for x in rows}) > len({
            (x[RUNTIME],x[MODEL],x[PROCESSOR],x[TASK]) for x in rows}):
        return 'records','release','ordinary'

def paired_prompts(rows):
    """A set that read a text and the filled prompt in one cell did so on purpose. The prompt is what it changed: a setting of its launches."""
    def prompt(row): return 'text' if row['details'].get('conditions.nativePrompt')=='text' else 'filled'
    cells=defaultdict(set)
    for row in rows:
        if word(row[TASK]).startswith('native-'):
            cells[row[RUNTIME],row[MACHINE],row[PROCESSOR],row[TASK],mapping(row[FILE]).get(MARK),row.get(CONTEXT)].add(prompt(row))
    both={cell[0] for cell,kinds in cells.items() if len(kinds)>1}
    for row in rows:
        if row[RUNTIME] in both and word(row[TASK]).startswith('native-'):
            row[SETTINGS]['nativePrompt'],row['known']['nativePrompt']=prompt(row),'record'

def comparisons(launches,sessions,overrides,inputs):
    sets,broken = defaultdict(list),{}
    for row in launches:
        sets[row[SET]].append(row)
    for name,rows in sets.items():
        paired_prompts(rows)
        trial = trial_info(name,rows,sessions.get(name,{}),overrides.get(name))
        if not trial: continue
        source,change,action = trial
        for row in rows:
            if row[PURPOSE]==CELL and action!='override':
                row[PURPOSE],row['known'][PURPOSE]=COMPARISON,'name' if source=='set name' else 'list'
            if action in ('setting','by record'):
                k,v = (change if action=='setting' else sessions[name]['arms'][row[SOURCE][0].split('/')[-1]]).split('=',1)
                row[SETTINGS][k],row['known'][k]=v,'name'
            if action=='broken' and not row[BROKEN]:
                broken[row[ID]]=row[BROKEN]=TRIAL_REASON
                for p in row[PASSES]:
                    p.update(counts=False,why=TRIAL_REASON)
    for e in inputs:
        if e[WENT]==NUMBER and e[TO][0] in broken: e.update(went=LEFT,why=TRIAL_REASON)
