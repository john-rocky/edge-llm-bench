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


@lru_cache(maxsize=1)
def history():
    return json.loads((Path(__file__).with_name('history.json')).read_text())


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
    """Warn when the file targets other processors. This warning alone does not affect ranking."""
    places = read_lists.made_elsewhere(line or {}, x.get('machine'), x.get('kind'), x.get('processor')) if x.get('processor') else ()
    names = [(lists.get('processors') or {}).get(p, {}).get('label') or p for p in places]
    if names and (said := 'ran with the file made for the ' + ' or the '.join(names)) not in x['asides']: x['asides'] = sorted([*x['asides'], said])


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
    tables['arms'] = {k:(x['id'],v) for x in entries(lists,'runtimes') for k,v in x.get('also',{}).items()}
    tables['engines'] = {x['id']:x for x in entries(lists,'runtimes')}
    tables['aliases'] = {(rt, p):p for rt, entry in tables['engines'].items() for p in read_lists.package_names(entry)}
    for line in entries(lists,'today_names'):
        rt, name = line.get('runtime'), line.get('name')
        if (rt,name) in tables['aliases'] and (alias := line.get('when',{}).get('program')):
            tables['aliases'][rt,alias] = name
            tables['arms'].setdefault(alias, (rt,line.get('processor')))
    tables['extra_files'] = {x['mark']:x for x in entries(lists,'files-more')}
    if hasattr(lists,'file_of'):
        tables['find'] = lists.file_of
    else:
        names = {}
        for x in entries(lists,'files'):
            for k in dict.fromkeys([x.get('mark') or 'sha256:'+x.get('sha256',''), *x.get('also',[])]):
                if k in names: raise ValueError('Duplicate file mark '+k)
                names[k]=x
        tables['find'] = names.get
    tables['model_of'] = getattr(lists,'model_of',lambda key:None)
    return tables


def package_error(tables, record, original):
    """Check each record before any passes are joined into a launch."""
    runtime = record.get('runtime')
    entry = tables['engines'].get(runtime, {})
    arm, aliases = record.get('_', {}).get('arm'), tables['aliases']
    if name := (arm != runtime and aliases.get((runtime, arm))) or aliases.get((runtime, record.get('program'))):
        record['program'] = name
    names = read_lists.package_names(entry, record)
    if not names:
        return
    tag = read_lists.release_text(record.get('release'))
    line = tables['packages'].get((runtime, tag))
    if not line:
        return (f"{runtime} {tag} has no settled packages yet. "
                f"Run python3 -B next/releases.py packages {runtime} --release {tag} --into next/lists/packages.jsonl and rebuild.")
    listed = set(map(engines.package_name, names))
    said = []
    for source in (original, original.get('details')):
        if isinstance(source, dict):
            for key in ('engineArtifact', 'engine_artifact'):
                said.extend(re.findall(r'(?<![\w.-])([\w.-]+)\s+(\d[\w.+!-]*)', str(source.get(key))))
    for versions in (original.get('packages'), (original.get('conditions') or {}).get('engines')):
        if isinstance(versions, dict):
            said.extend(versions.items())
    try:
        versions = engines.package_versions((p,v) for p,v in said if engines.package_name(p) in listed)
    except ValueError as why:
        return str(why)
    found = {p:versions.get(engines.package_name(p)) for p in names}
    if not all(isinstance(v,str) and v for v in found.values()):
        return f"The record does not name all the packages of {runtime} {tag}."
    if found != line['packages']:
        def show(versions):
            return ' and '.join(f"{p} {versions[p]}" for p in names)
        return f"The record names {show(found)} but {runtime} {tag} uses {show(line['packages'])}."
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
    match = tables['releases'].get((rt,row.get('release')),{})
    for k,j in [('order','order'),('release_day','day')]:
        if j in match:
            row[k],known[k]=match[j],'list'
    if match.get('own_build'): facts['own_build'],known['own_build']=True,'list'
    override = tables['sets'].get(row.get('set'),{})
    if override.get('purpose'):
        row['purpose'],known['purpose']=override['purpose'],'list'
    for k,v in override.get('conditions',{}).items():
        facts[k],known[k]=v,'list'


