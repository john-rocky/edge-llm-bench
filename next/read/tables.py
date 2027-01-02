"""Indices for historical evidence and caller-supplied lists."""
import json
import re
from functools import lru_cache
from pathlib import Path
try:
    from .. import engines, read_lists
except ImportError:
    import engines, read_lists

read = read_lists.read

def entries(lists,name):
    rows = lists.get(name, {})
    return rows.values() if isinstance(rows,dict) else rows


def usual(lists, fact, runtime, machine, default=None):
    rows = (x for x in entries(lists,'usuals') if x['fact']==fact and x['runtime'] in (runtime,'*')
            and x['machine'] in (machine,'*'))
    winner = max(rows,key=lambda x:(x['runtime']!='*',x['machine']!='*'),default={})
    return winner.get('usual',default)


RENEWED = Path(__file__).resolve().parents[2]/'models'/'files-of-old-records.json'


@lru_cache(maxsize=1)
def history():
    """What older files are known by. models/files-of-old-records.json has gone on since the copy here was made: it has every content that
    stood under a name up to a later time, so a later record whose file has only a name and a size is known by it too."""
    old = json.loads((Path(__file__).with_name('history.json')).read_text(encoding='utf-8'))
    if RENEWED.is_file():
        new = json.loads(RENEWED.read_text(encoding='utf-8'))
        if new['names_read'] > old['until']:
            old['until'] = new['names_read']
            old['names'] = [[x['repo'],x['file'],[[c['since'],c['bytes'],c['sha256']] for c in x['contents']]] for x in new['names']]
        old['sessions'] += [[x['session'],x['file'],x['sha256']] for x in new['sessions']]
        old['commits'] = [[x['repo'],x['file'],x['revision'],x['sha256']] for x in new['commits']] + old['commits']
    return old


class History:
    """Index the historical portions of the file list separately from current marks."""
    def __init__(self,lists):
        self.tables=lists
        old=history()
        self.commits={(repo,path,rev):sha for repo,path,rev,sha in old['commits']}
        self.sessions={(s,f):sha for s,f,sha in old['sessions']}
        self.names={(repo,path):items for repo,path,items in old['names']}
        self.until,self.sizes=old['until'],old['sizes']
        self.public=old.get('alias_grade',{})

    def lookup(self,repo,path,rev,campaign,when,size):
        if re.fullmatch('[a-f0-9]{40}',rev,re.I):
            return self.commits.get((repo,path,rev.lower()))
        key=campaign,path.split('/')[-1]
        if key in self.sessions:
            return self.sessions[key]
        if not rev and when and when<self.until:
            candidates={h for since,length,h in self.names.get((repo,path),[])
                        if since<=when[:10] and size in (None,length)}
            if len(candidates)==1:
                return candidates.pop()


def say_made_for(x, line, lists):
    """A warning about a different processor or program does not affect ranking."""
    if not (line and line.get('made_for') and x.get('processor')): return
    program = x.get('program') or x.get('runtime')
    runtime = next((r['id'] for r in entries(lists,'runtimes') if program == r['id'] or program in r.get('also',{})), x.get('runtime'))
    places = read_lists.made_elsewhere(line, x.get('machine'), x.get('kind'), x['processor'], runtime)
    if places:
        said = 'ran with the file made for ' + read_lists.made_for_words(lists, places)
        if said not in x['asides']: x['asides'] = sorted([*x['asides'], said])


def index(lists):
    if not isinstance(lists,dict):
        lists = read(*(lists if isinstance(lists,(list,tuple)) else [lists] if lists else []))
    tables = dict(lists)
    tables['systems'] = read_lists.system_builds()
    tables['_notes']=getattr(lists,'notes',[])
    tables['sets'] = {x['set']:x for x in entries(lists,'sets')}
    tables['releases'] = {(x['runtime'],x['release']):x for x in entries(lists,'releases')}
    tables['packages'] = {(x['runtime'],read_lists.release_text(x['release'])):x for x in entries(lists,'packages')}
    tables['devices'] = {k:x for x in entries(lists,'machines') for k in x.get('also',[])}
    tables['devices'].update({x['id']:x for x in entries(lists,'machines')})
    tables['arms'] = {k:(x.get('runtime',x['id']),v) for x in entries(lists,'runtimes') for k,v in x.get('also',{}).items()}
    tables['runtimes'] = tables['engines'] = {x['id']:x for x in entries(lists,'runtimes')}
    tables['aliases'] = {(entry.get('runtime',rt), p):p for rt, entry in tables['engines'].items() for p in read_lists.package_names(entry)}
    tables['aliases'].update({(rt, p+' package'):p for rt,p in tables['aliases']})
    for line in entries(lists,'today_names'):
        rt, name = line.get('runtime'), line.get('name')
        if (rt,name) in tables['aliases'] and (alias := line.get('when',{}).get('program')):
            tables['aliases'][rt,alias] = name
            tables['arms'].setdefault(alias, (rt,line.get('processor')))
    tables['extra_files'] = {x['mark']:x for x in entries(lists,'files-more')}
    tables['find'] = file_lookup(lists)
    tables['model_of'] = getattr(lists,'model_of',lambda key:None)
    return tables


def file_lookup(lists):
    """Use the list reader's decisions, including unresolved aliases."""
    if hasattr(lists, 'file_of'): return lists.file_of
    if 'find' in lists: return lists['find']
    names = {}
    for x in entries(lists,'files'):
        for k in dict.fromkeys([x.get('mark') or 'sha256:'+x.get('sha256',''), *x.get('also',[])]):
            if k in names: raise ValueError('Duplicate file mark '+k)
            names[k]=x
    return names.get


def runner_error(record, launch, entry, platform, devices):
    """Check identity before treating an incomplete launch as an app record."""
    way = launch.get('way') or {}
    name, runtime = entry['id'], entry['runtime']
    program = entry['programs'].get(platform, {}).get('program')
    if not (launch.get('program') == name or record.get('program') == name or launch.get('runtime') == name
            or name in (launch.get('packages') or {}) or name in (launch.get('commits') or {})
            or name in (launch.get('repeat') or []) or launch.get('runtime') == runtime and
            (launch.get('program') == program or isinstance(way,dict) and way.get('program') == program)):
        return
    if (launch.get('program') != name or record.get('program') != name
            or launch.get('runtime') != runtime or record.get('runtime') != runtime
            or launch.get('release') != record.get('release') or not isinstance(way,dict)
            or way.get('runner') != 'next/run.py' or not program or way.get('program') != program):
        return f"The {name} program, runtime, release and runner must agree with next/run.py."
    system = launch.get('system')
    if (platform == 'ios-arm64') != str(system).startswith('iOS ') or way.get('system', system) != system:
        return f"The {name} program and system do not agree."
    kind = 'iPhone' if platform == 'ios-arm64' else 'Mac'
    for row in (launch, record):
        if devices.get(row.get('machine'), {}).get('kind') not in (None, kind):
            return f"The {name} program for {kind} does not match the listed machine."


def declared(original, names, swift, found):
    pattern = r'(?<![\w.-])([\w.-]+)\s+(\d[\w.+!-]*)'
    if swift:
        pattern = r'(?i)(?<![\w.-])(mlx[-_.]swift(?:[-_.]lm)?)\s+([\w.+!-]+)'
    pairs = []
    for data in (original, original.get('details')):
        for key in ('engineArtifact', 'engine_artifact') if isinstance(data,dict) else ():
            artifact = str(data.get(key, ''))
            pairs.extend(re.findall(pattern, artifact.split('; beside')[0] if swift else artifact))
    for versions in (found, None if swift else (original.get('conditions') or {}).get('engines')):
        if isinstance(versions,dict): pairs.extend(versions.items())
    listed = set(map(engines.package_name, names))
    versions = engines.package_versions((p,v) for p,v in pairs if engines.package_name(p) in listed)
    return {p:versions.get(engines.package_name(p)) for p in names}


def package_error(tables, record, original):
    """Check each record before any passes are joined into a launch."""
    runtime = record.get('runtime')
    arm, aliases = record.get('_', {}).get('arm'), tables['aliases']
    if name := (arm != runtime and aliases.get((runtime, arm))) or aliases.get((runtime, record.get('program'))):
        record['program'] = name
    launch = ((original.get('conditions') or {}).get('next') or {}).get('launch')
    way = original.get('way')
    if original.get('form') == 1 or isinstance(original.get('repeat'),list) or isinstance(way,dict) and way.get('runner') == 'next/run.py':
        launch = original
    elif (original.get('provenance') or {}).get('harness') == 'next/run.py' and not launch:
        launch = {}
    swift = tables['engines'].get('mlx-swift')
    if launch is not None and not isinstance(launch,dict): launch = {}
    platform = 'ios-arm64' if (launch or {}).get('kind') == 'iPhone' else 'mac-arm64'
    if swift and launch is not None and (why := runner_error(record, launch, swift, platform, tables['devices'])): return why
    entry = read_lists.program_entry(tables['engines'], record)
    code = entry.get('programs', {}).get(platform, {}).get('built_from', {})
    pinned = code.get('pinned')
    if pinned and (not launch or (launch.get('way') or {}).get('runner') != 'next/run.py'):
        return  # Historical app records used their own package sets.
    names = read_lists.package_names(entry, record)
    if not names: return
    runtime = entry['id']
    tag = read_lists.release_of(tables, runtime, record.get('release'))[0]
    line = tables['packages'].get((runtime, tag))
    companion = any('built_from' in spec for spec in entry['programs'].values())
    found = (launch or original).get('packages')
    try:
        versions = declared(original, names, companion, found)
    except ValueError as why:
        return str(why)
    if launch is None or not companion:
        found = versions
        if companion and not all(found.values()):
            if not line or line.get('commits',{}).get(names[1]) != record.get('release'): return
            found = {p:v or line['packages'][p] for p,v in found.items()}
    if not line or 'packages' not in line:
        return (f"{runtime} {tag} has no settled packages yet. "
                f"Run python3 -B next/releases.py packages {runtime} --release {tag} --into next/lists/packages.jsonl and rebuild.")
    if not isinstance(found,dict) or not all(isinstance(found.get(p),str) and found[p] for p in names):
        return f"The record does not name all the packages of {runtime} {tag}."
    found = {p:found[p] for p in names}
    if companion and launch is None and found[names[1]] == line['commits'][names[1]]:
        found[names[1]] = line['packages'][names[1]]
    if found != line['packages']:
        def show(versions):
            return ' and '.join(f"{p} {versions[p]}" for p in names)
        return f"The record names {show(found)} but {runtime} {tag} uses {show(line['packages'])}."
    if (companion or pinned) and launch is not None:
        if not code: return f"There is no {runtime} program for {platform}."
        if launch.get('commits') != line['commits']:
            return f"The commits do not match the saved set for {runtime} {tag}."
        target = code.get('macos')
        if launch.get('MACOSX_DEPLOYMENT_TARGET') != target:
            if not target: return "An iPhone app cannot target macOS."
            return f"The program for {runtime} {tag} must target macOS {target}."
        if any((launch.get('settings') or {}).get(k) != v or launch['way'].get(k) != v for k,v in entry.get('fixed',{}).items()):
            return f"The settings of {runtime} {tag} do not match its sampler."
        record['commits'] = launch['commits']
        record['release_day'] = line['day'] if pinned else line['published_at'][names[0]][:10]
    record['packages'] = found


def complete(tables,row):
    """Add the matching list facts, with explicit set overrides last."""
    rt,dev,ctx = row.get('runtime'),row.get('machine'),row.get('asked_context',row.get('context'))      # the length that was asked for parts the columns
    facts,known = row['conditions'],row['known']
    base=usual(tables,'context',rt,dev)
    common=base if isinstance(base,list) else [base]
    facts['context']=ctx if ctx and base is not None and ctx not in common else 'usual'
    if base and ctx:
        known['context']='list'
    match = read_lists.release_line(tables,row)
    for k,j in [('order','order'),('release_day','day')]:
        if j in match:
            row[k],known[k]=match[j],'list'
    if match.get('own_build'): facts['own_build'],known['own_build']=True,'list'
    override = tables['sets'].get(row.get('set'),{})
    if override.get('purpose'):
        row['purpose'],known['purpose']=override['purpose'],'list'
    for k,v in override.get('conditions',{}).items():
        facts[k],known[k]=v,'list'


