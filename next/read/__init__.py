"""Translate raw records into launches and an input ledger."""
import json
import re
import importlib
from collections import defaultdict
from contextlib import closing
from functools import partial
from datetime import datetime, timezone
from . import logs
from pathlib import Path
from .fields import *
from .tables import say_made_for, read_lists
from .identity import (Files, label_facts, tables as lists_api, engine, hardware, mapping, annotate, release_order,
                       system_name, word, build_day, program_digest, release_and_build)
from .records import command, flat, details, records, time_of, moment, date_of, put_away, HELPED, HELPER, SPEED_TASK, NOT_TAKEN
from .records import PRIVATE, PRIVATE_WORD, holds_private, safe, Sessions, first_copies, listed, of_file
from .group import comparisons, join, selected, repeated
from .new import mark_first, mark_pause, reply_pause
from .checks import check
from .shares import parts, together
from . import wrong
from .measure import Public, measurements, integer, total, keep_named, named_by, UNUSABLE, BUILT_MARK
from .numbers import bring_back, without_cache

def one(path, d, entry, campaign, session, files, root):
    c, m = mapping(d.get('conditions')), mapping(d.get('metrics'))
    dev = mapping(d.get('device')) or {'modelIdentifier': word(d.get('device'))}
    model = mapping(d.get('model')) or {'id': word(d.get('model'))}
    mid, task = word(model.get('id')), word(d.get('task'))
    machine, unit, plat = hardware(d, dev, mapping(d.get('provenance')))
    family, arm, processor = engine(d, c, dev, plat,files.tables["arms"])
    release = word(d.get('engineVersion') or d.get('release') or d.get('runtime_version'))
    notes = [x for x in d.get('notes', []) if isinstance(x, str)] if isinstance(d.get('notes'), list) else []
    known = {}
    file, body, label = files.identify(d, model, c, mid, campaign, session, known, notes)
    facts, settings, extra = details(d, c, body, known, notes)
    release, variant = release_and_build(files.tables['engines'].get(family), arm, release, known, notes)
    if not variant:         # a runner can write the release alone and the whole name of the build beside it
        same, other = release_and_build(files.tables['engines'].get(family), '', word(c.get('engineBuild')), {}, [])
        if other and same == release: variant, known['settings.build'] = other, 'name'
    if variant: settings['build'] = variant
    purpose = word(d.get(PURPOSE) or c.get(PURPOSE) or session.get(PURPOSE)) or (TRIAL if c.get('settings') else CELL)
    if family != d.get(RUNTIME): known[RUNTIME]='name'
    if not d.get(PROGRAM): known[PROGRAM]='name'
    if dev.get('modelIdentifier')=='m4max': known[MACHINE]='name'
    if '-igpu' in arm or not (c.get(PROCESSOR) or d.get(PROCESSOR) or dev.get(PROCESSOR) or c.get('backend') or d.get('accelerator')):
        known[PROCESSOR]='name'
    info = mapping(file)
    entry_file = files.tables['find'](info.get(MARK)) or {}
    repo = info.get('repository') or mid
    mid_out = entry_file.get(MODEL) or next((result for name in (mid,repo+'/'+(info.get('path') or ''),repo)
                    if name and (result:=files.tables['model_of'](name))),None)
    if mid_out: known[MODEL]='list'
    elif repo:
        mid_out=repo
        notes.append('No model in the list names '+repo)
    machine_line = files.tables['devices'].get(machine)
    if machine_line:
        machine = machine_line['id']
        known[MACHINE]='list'
    kind = {'mac':'Mac','ios':'iPhone','linux':'Linux','android':'Android','windows':'Windows'}.get(
             plat,read_lists.platform_kind(word(dev.get('systemName') or d.get('kind') or d.get('platform'))))
    build = files.program.build_of(dev, path)
    # Formatting can replace a build in the version with a separate build field.
    version = word(dev.get('systemVersion') or dev.get('osVersion'))
    if TEST_BUILD.search(version):
        build = ''
    if build and build not in (str(dev.get('systemBuild')), *re.findall(r'[\w.]+', version)): known[SYSTEM]='list'
    if purpose == CELL and path.parent.name in ('profiles', 'diag', 'diagnostics', 'probe-records', 'probes'):
        purpose = TRIAL
    if purpose == CELL and path.parent.name == 'beside': purpose = COMPARISON
    length = integer(m.get('contextTokensConfigured')) or integer(c.get('contextTokens') or c.get('context'))
    if m.get('contextTokensConfigured') and c.get('contextTokens') and length!=integer(c['contextTokens']): extra['asked.context']=c['contextTokens']
    start = word(d.get('timestamp') or d.get('start') or c.get('launchTime') or d.get('date'))
    recorded_start = start
    date, naive, sort_time = time_of(start)
    if plat == 'mac' and family == 'litert-lm' and release == 'v0.18.0' and campaign in (
            '2026-10-12-dashboard-v1-m4max-mac', '2026-10-12-dashboard-v1-m4max-anchor-mac'):
        release = 'v0.16.0'
        known[RELEASE] = 'list'
        notes.append('The runner stamped v0.18.0, but the campaign used v0.16.0.')
    if naive and start and not start.endswith(('Z','z')): notes.append('The time has no UTC offset. It is read as UTC.')
    if start and not date: notes.append('The time could not be read.')
    if not date:
        start=''
        notes.append('The record does not say when it ran')
    campaign = campaign.strip()       # the path keeps its spelling
    if campaign: known[SET]='name'
    else: campaign = ' '.join(filter(None, (machine, start[:10])))
    key, source = entry[RECORD], entry[SOURCE]
    sid = re.sub(r'\.(?:ndjson|jsonl?)(?=\.[^.\/]+$|$)', '', source)
    if key: sid += '#' + key
    raw = next((obj[k] for obj,k in ((c,'launchPasses'),(d,'passes'),(m,'passes'),(d,'iterations'))
                if obj.get(k) is not None),None)
    warmup = mapping(c.get('warmupIteration')) if raw is None else {}
    if warmup: raw = [dict(warmup, counted=False), {}]
    embedded, last = isinstance(raw, list) and bool(raw), integer(c.get('countedPass'))
    passes = []
    for i, sub in enumerate(raw if embedded else [{}] if m and raw!=[] else [], 1):
        if not isinstance(sub, dict): continue
        p = measurements({} if warmup and i == 1 else m, sub, embedded and not warmup)
        if isinstance(d.get('iterations'), list):
            p[PROMPT] = integer(c.get('prefill_tokens'))
            p[REPLY] = integer(c.get('decode_tokens'))
        if sub.get('failed') or sub.get('exitCode') or sub.get('status') in ('failed','error'):
            p['_failure']='The run failed.'
        if sub.get('why'):
            p[WHY]=word(sub['why'])
            if re.search('fail|too short|error|empty|abort|wrong|incomplete',p[WHY],re.I): p['_failure']=p[WHY]
        n = integer(sub.get('pass', sub.get('n', sub.get('passNumber', i)))) if embedded else integer(
            c.get('passNumber') or c.get('pass') or
            (c.get('iterationIndex') if last or c.get('launchID') and not task.startswith('native-') else c.get('run')))
        role = word(sub.get('role') or c.get('passRole') or c.get('role') or d.get('passRole'))
        counted = sub.get('counts', sub.get('counted', c.get('counted')))
        p.update({N: n, ROLE: role, COUNTS: counted if isinstance(counted, bool) else None})
        if isinstance(d.get('iterations'),list) and 'warmup_iterations' in c:
            p[COUNTS] = i > (integer(c.get('warmup_iterations')) or 0)
        passes.append(p)
    if embedded and passes:
        passes.sort(key=lambda p: p[N] or 0)
        last = last or max(x[N] or 0 for x in passes)
    cold = m.get('coldRun')
    if not isinstance(cold, bool): cold = None
    if cold is None and c.get('ddp'): cold = not last or integer(c.get('iterationIndex')) == 1
    state = word(c.get('passState'))
    if state == 'after a start-up run' or not state and cold and (arm == 'litert-lm-npu' and plat!='mac' or
            family == 'llama.cpp' and plat in ('android', 'windows')):
        state = STARTUP
    reason = None
    if c.get('profiling'): reason = 'The profiler was on.'
    elif c.get('exitCode') or m.get('exitCode'): reason = 'The engine ended with an error.'
    elif mapping(c.get('textCheck')).get('status') == 'FAIL':
        text, flags = c['textCheck'], c['textCheck'].get('flags')
        if not flags or not text.get('alphanumericCount') and 'text-empty-or-degenerate' in flags:
            reason = 'The reply failed its check.'
        else: notes.append('The text screen flagged the reply.')
    aside = path.suffix.startswith(('.quarantine-', '.overlapped', '.gate-fail', '.warmup', '.busy'))
    if aside: reason = 'The runner set this record aside (' + re.sub(r'-\d+$','',path.suffix[1:]) + ').'
    if session.get('spread'): reason = 'This set measured only the spread between runs.'
    reason = put_away(source) or reason
    if (path.suffix.startswith('.attempt') or path.parent.name=='device-jsonl-flagged') and not files.program.made_again(path):
        reason = 'The runner set aside this retry or flagged attempt.'
    if '-not-in-table.' in source: reason = 'A later session replaced this attempt.'
    for k in ('warmup','flagged','quarantine','busyHost','overlap','archived'):
        if c.get(k) is True: reason = 'The runner set this record aside ('+k+').'
    not_taken = files.program.outside(path) or (None if SPEED_TASK.match(task) else NOT_TAKEN)
    reason = not_taken or reason
    named = re.search('-drafter-(on|adaptive)', word(d.get(RUNTIME)))
    spec = c.get('speculativeDecoding',c.get(DRAFT,named[1] if named else False))
    if '-drafter-' in word(d.get(RUNTIME)) and 'speculativeDecoding' not in c: known[DRAFT]='name'
    helper = mapping(c.get('drafter') or c.get('draftModel') or c.get(DRAFT) or spec)
    config=mapping(spec)
    mode = (word(helper.get('mode') or c.get('draftMode') or mapping(spec).get('mode') or spec) or named and named[1] or '').lower()
    if isinstance(spec,dict): spec=spec.get('enabled',spec.get('asked',mode in ('adaptive','on')))
    asked = str(spec).lower() not in ('off','false','0','none','')
    guessed = bool(integer(helper.get('guessedTokens') or config.get('guessedTokens') or m.get('guessedTokens') or c.get('guessedTokens')))
    adaptive = mode=='adaptive'
    facts[DRAFT] = asked and (guessed or adaptive)
    broken = word(d.get(BROKEN)) or None
    if asked and not adaptive:
        if not guessed: broken='A draft model was asked for and did not run'
        elif any(gave_up(x) for x in (helper,config,c,m)): broken='The draft model was given up during the reply'
    if guessed and not asked: broken='A draft model ran that was not asked for'
    broken = not_taken or broken
    draft = None
    if asked:
        name = word(helper.get('file') or helper.get(NAME) or c.get('draftModel') or helper.get('id')) or word(helper.get('repo')).rstrip('/').rpartition('/')[2]
        if word(helper.get('where')).lower()=='inside': draft = {'where':'inside', MARK:mapping(file).get(MARK)}
        else: draft = files.identify({}, dict(helper,file=name), {}, word(helper.get('id')),campaign,{}, {}, notes)[0] or {}
        most = integer(helper.get('most') or helper.get('maxDraftTokens') or config.get('most') or config.get('maxDraftTokens') or c.get('maxDraftTokens'))
        if most is not None or 'where' not in draft: draft['most'] = most
        draft['mode'] = 'adaptive' if adaptive else 'on'
        if not draft.get(NAME): draft.pop(NAME, None)
    program = re.sub(r'-(?:threads\d+|[xy]nnpack)$','',arm)
    exe = re.match(r'([^ /\\]+\.exe|litert_lm_advanced_main|asr_runner|llama_main)\b', word(d.get('engineArtifact')))
    if (family, program) not in files.tables['aliases']:
        if exe or '.whl' in word(d.get('engineArtifact')): program += ' ' + (exe[1] if exe else 'package')
        elif '-pregpu' in word(c.get('engineBuild')): program += ' pregpu'
        elif c.get('enginePackage'): program += ' package'
    package = re.fullmatch(r'([\w.-]+):v?(\d+(?:\.\d+)+)',release)
    if package:
        program,release=package[1],'v'+package[2]
        known[PROGRAM]=known[RELEASE]='name'
    if processor=='cpu' and (proof:=logs.helped(root,path,d)):
        facts['gpu_help']=True
        extra['gpu_help']=proof
    marks = [c.get('launchFirstEver'), m.get('firstEver')]
    cache = BUILT_MARK if any(marks) or c.get('weightCacheBuilt') else None
    row = {'kind':kind,'asides':[HELPER] * (task in HELPED),'known':known, 'details':extra, 'prompt':c.get('promptVersion'), 'command':command(d,c),
           DRAFT:draft, CONTEXT:length,'release_day':d.get('release_day') or build_day(release), ID: sid, SOURCE: [source], SET: campaign, START: start or None, DAY: date,
           MACHINE: machine or None, UNIT: unit, SYSTEM: system_name(dev, build) or word(d.get('os')) or None,
           PROCESSOR: processor, MODEL: mid_out, TASK: task or None,
           RUNTIME: family or None, PROGRAM: word(d.get('program')) or program or None,
           RELEASE: release or None, ORDER: d.get(ORDER,release_order(release)), FILE: file, CONDITIONS: facts,
           SETTINGS: settings, PASSES: passes, NOTES: notes, PURPOSE: purpose, BROKEN: broken}
    if recorded_start and (naive or not date) and wrong.start_time(recorded_start):
        row['recorded_start'] = recorded_start
    label_facts(row, label)
    row['_'] = dict(aside=aside, warmup=bool(warmup), entry=entry, time=sort_time, plat=plat, arm=arm, mid=mid, last=last, state=state,
                    cold=cold, reason=reason, cache=cache, marked=True if any(marks) else False if False in marks else None, embedded=embedded,
                    index=integer(c.get('launchIndex')), launch=c.get('launchID') or c.get('launchId'), stamp=word(m.get('harnessStamp')))
    if row[ORDER] and ORDER not in d: known[ORDER]='name'
    if row['release_day'] and not d.get('release_day'): known['release_day']='name'
    # Use the folder as evidence only for formats without a summary row.
    row['_']['session'] = session
    row['_']['pause'] = reply_pause(row, d, files.tables, older=True)
    for key in ('guest','refused','lab'):
        if d.get(key) is True or c.get(key) is True: row[key]=True
        facts.pop(key,None)
    if files.program.builder and (cores := files.program.builder.beside_cores_of(d, before='decode_tps')) is not None: row['look_before']=cores
    row['_']['forced']=task.startswith('native-benchmark-')
    row['_']['reason']=reason
    common(row,d)
    check(row, d, session)
    if reason: row['_']['reason']=reason
    return row

def gave_up(told):
    """A program also gives a reason when it lost only the state for a next turn, after the last token: that reply was drafted to its end."""
    reason=str(told.get('passthroughReason') or '')
    return bool(reason) and not reason.endswith('continuation discarded')


BLOCK = re.compile(r'(^|[._-])(args?|argv|arguments|command|launch|pass|exit|state|check|checks|status|'
                   r'seed|timestamp|start|port|path|mark|reply|log|result|digest|pid|uuid|time|run)($|[._-])'
                   r'|checkresult|resultof|sha256|argumentlist|passedcheck|exitcode|logfile|args$|arguments$|commandline|textcheck|portnumber|checkpassed',re.I)


def common(row,d):
    c,extra = mapping(d.get(CONDITIONS)),row['details']
    asked=word(d.get('asked_processor') or c.get('asked_processor') or c.get('askedProcessor')).lower()
    actual=word(d.get('actual_processor') or c.get('actualProcessor') or c.get('observedProcessor')).lower()
    if not actual and asked: actual=word(d.get(PROCESSOR) or c.get(PROCESSOR)).lower()
    if not actual and not d.get('form'):
        observed=word(c.get('backend') or c.get('executionProvider')).lower()
        actual={'cpu':'cpu','gpu':'gpu','npu':'npu','cpuexecutionprovider':'cpu',
                'webgpuexecutionprovider':'gpu'}.get(observed)
    if not actual and isinstance(c.get('backendRegistered'),list):
        for line in c['backendRegistered']:
            chosen=re.search(r'Choose backend: (cpu|gpu|npu)\b',word(line),re.I)
            if chosen:
                actual=chosen[1].lower()
                break
    if not asked: asked=row.get(PROCESSOR)
    if not actual:
        actual={'none':'cpu','CUDA0':'gpu','Vulkan0':'gpu','GPUOpenCL':'gpu','HTP0':'npu'}.get(word(c.get('ggmlDevice')))
    if actual=='gpu' and asked=='igpu': actual=asked      # the program does not say which GPU it means
    if actual:
        row[PROCESSOR]=actual
        if asked and actual!=asked: row[BROKEN]=f'ran on {actual}, asked for {asked}'
    else:
        row[PROCESSOR]=asked
        if asked and c.get('backendRegistered') is not True: extra['processor']='processor not proven'
    mark = word(d.get('program_mark') or d.get('engineSha256') or c.get('engineSha256'))
    if not mark:
        mark=program_digest(word(d.get('engineArtifact')))
    if re.fullmatch('[0-9a-fA-F]{64}',mark): mark='sha256:'+mark.lower()
    if mark: row['program_mark']=mark
    for k in ('actualProcessor','observedProcessor','askedProcessor','asked_processor','observedSettings',
              'passthroughReason','draftMode','maxDraftTokens','engineSha256'):
        for key in list(row[CONDITIONS]):
            if key.split('.')[0]==k: extra['conditions.'+key]=row[CONDITIONS].pop(key)
    settings=row[SETTINGS]=mapping(row.get(SETTINGS))
    for k,v in mapping(d.get('observed_settings') or c.get('observedSettings')).items():
        if k in settings and settings[k]!=v: extra['asked.'+k]=settings[k]
        settings[k]=v
    for k,v in list(settings.items()):
        v = settings[k] = safe(v)
        if v == '[private]': continue  # Keep it visible until we check the grouping fields.
        label=re.sub(r'([a-z])([A-Z])',r'\1_\2',k)
        if len(k)>80 or BLOCK.search(label) or BLOCK.search(k) or isinstance(v,(list,dict)) or len(str(v))>80 or str(v).startswith(('[','{','/')):
            extra['settings.'+k]=settings.pop(k)


def module(name):
    try: return importlib.import_module('.'+name,__package__)
    except ModuleNotFoundError as e:
        if e.name!=__package__+'.'+name: raise


def attach(a,keys,asides,way):
    words=set(a.get('asides') or [])
    for k in keys:
        info=asides.get(k,{})
        words.update(info.get('asides',[]))
        a[CONDITIONS].update(info.get(CONDITIONS,{}))
    parts=[way[k] for k in keys if k in way]
    if parts:
        facts=defaultdict(set)
        for piece in parts:
            for k,v in piece.get('way',{}).items(): facts[k].add(str(v))
            for k,v in piece.get('out',{}).items(): a.setdefault('out',{}).setdefault(k,v)
        a['way']={k:' and '.join(sorted(v)) for k,v in facts.items()}
        a['builds']=sorted({b for x in parts for b in x['builds']}) if all('builds' in x for x in parts) else []
        if any(x.get('false_stamp') for x in parts): a['false_stamp']=True
    if not isinstance(a.get('builds'),list): a['builds']=[]
    if a.get('guest') and not a.get('apart'): words.add('measured beside another release')
    if a.get('refused'): words.add('set refused by its own check')
    if a[CONDITIONS].get('own_build'): words.add('own build')
    a['asides']=sorted(words)


def validate(a):
    ps=a.get(PASSES) or []
    missing=next((MISSING.format(k) for k in REQUIRED if not a.get(k)),None)
    if a.get(BROKEN) and not a[BROKEN].startswith('No pass of it counts:'): return
    if missing: a[BROKEN]=missing
    elif not ps: a[BROKEN]='No pass on record'
    elif not any(p.get(COUNTS) for p in ps):
        a[BROKEN]='No pass of it counts: '+(ps[0].get(WHY) or 'No positive measurement')
    elif not any(p.get(COUNTS) and any(v[V] for v in (p.get(VALUES) or {}).values()) for p in ps):
        a[BROKEN]='No pass of it has a usable value'
    else: a[BROKEN]=None


def finish(group,tables,asides,way):
    a=group[0]
    meta=a['_']
    a['records']=[{SOURCE:r['_']['entry'][SOURCE], RECORD:r['_']['entry'][RECORD]} for r in group]
    a[SOURCE]=sorted({r[SOURCE][0] for r in group})
    a[NOTES]=list(dict.fromkeys(n for r in group for n in r[NOTES]))
    a[NOTES].extend(dict.fromkeys(r['_']['cache'] for r in group if r['_']['cache']))
    keys=[r[ID] for r in group for p in r[PASSES]]
    pauses={r[ID]:r['_']['pause'] for r in group if r['_'].get('pause')}
    for r in group:
        if r[ID] not in way:
            if 'beside' in r[SOURCE][0].split('/')[:-1]: a['guest'],a['apart'] = True,KEPT_BESIDE
            if r['_']['session'].get('rejected'): a['refused']=True
        else:
            for field in ('guest','refused','lab'):
                if way[r[ID]].get(field):
                    a[field] = True
            if way[r[ID]].get('apart'): a['apart'] = KEPT_BESIDE
    own=[r[PASSES] for r in group]
    ps=a[PASSES]=list(selected(group))
    lists_api.complete(tables,a)
    for r in group[1:]:
        a['details'].update({k:v for k,v in r['details'].items() if k.startswith('passes.')})
    for p in ps:
        a['details'].update({f'passes.{p[N]}.{k}':v for k,v in p.pop('_clocks',{}).items()})
        total(p)
        first=p[VALUES].get(TTFT,{})
        if '_sure' in first: first[V]=first.pop('_sure')
        if p.get(REPLY) and p[REPLY]<SHORT_REPLY: p[VALUES].pop(DECODE,None)      # after the total time, which stays
    cold=next((p for p in ps if p[ROLE] in (FIRST,STARTUP) and p.get('_valid') and
               p.get(REPLY)!=0 and p[VALUES] and (p.get(REPLY) or DECODE in p[VALUES])),None)
    later=[p for p in ps if p[ROLE]==LATER and p.get('_valid') and
           p.get(REPLY)!=0 and p[VALUES] and 2<=p[N]<=4]
    if cold and not any(p[COUNTS] for p in ps) and not any(p[ROLE]==LATER for p in ps):
        cold[COUNTS]=True
    if cold and cold[COUNTS] and later and not any(p[COUNTS] for p in later):
        a['details']['later promoted']=cold[ROLE]
        for p in later:
            p[COUNTS]=True
            p.pop(WHY,None)
    # Retain a valid opener even when the required later pass failed.
    split=cold and any(p[ROLE]==LATER and (p[COUNTS] and p[VALUES] or not cold[COUNTS] and not p['_valid']) for p in ps)
    # A record of failed passes alone belongs to the later replies. It is no part of the first one.
    sound=[e for e,mine in zip(a['records'],own) if not mine or any(p.get('_valid') for p in mine)]
    for p in ps:
        p.pop('_valid',None)
        if p[COUNTS]: p.pop(WHY,None)
    launches=[a]
    if split:
        first=dict(a,details=dict(a['details']),id=a[ID]+'#first',conditions=dict(a[CONDITIONS],reply=cold[ROLE]),
                   passes=[dict(p) for p in ps],records=sound,source=sorted({e[SOURCE] for e in sound}))
        launches.append(first)
        for p,q in zip(ps,first[PASSES]):
            if p is cold:
                why = next((t[WHY] for t in ps if t[ROLE]==LATER and t.get(WHY)), None)
                p.update(counts=False,why='The later replies count here' if later else why or 'No later reply')
                q[COUNTS]=True
                q.pop(WHY,None)
            elif q[COUNTS]: q.update(counts=False,why='The first reply counts here')
    if split and not any(p[COUNTS] for p in ps):        # the later replies failed: their own records alone are this launch
        a['records']=[e for e,mine in zip(a['records'],own) if any(p is not cold for p in mine)]
        a[SOURCE]=sorted({e[SOURCE] for e in a['records']})
    a[CONDITIONS]['reply']=LATER if split else next((p[ROLE] for p in ps if p[COUNTS]),ps[0][ROLE] if ps else FIRST)
    for x in launches:
        x.pop('_',None)
        counted = [key for key,p in zip(keys,x[PASSES]) if p[COUNTS]]
        for p in x[PASSES]:
            readings = p.pop('_observed', {})
            if p[COUNTS] or not counted:
                x['details'].update(readings)
        attach(x, list(dict.fromkeys(counted)), asides, way)
        mark_pause(x, next((pauses[k] for k in counted or keys if k in pauses), None))
        mark_first(x, tables)
        validate(x)
        keep_named(x)
    return launches


def whose(record,tables):
    """(the machine as the list calls it, the set): two machines can run sets of one name, and each has days of its own"""
    machine=word(record.get(MACHINE))
    return tables['devices'].get(machine,{}).get(ID,machine),word(record.get(SET))


def fix_clocks(rows):
    """A start without an offset is read as UTC. It takes nothing from the records beside it."""
    for row in rows:
        s=row[START]
        if s and time_of(s)[1]:
            row[START]=s+'+00:00'
            day,naive,_=time_of(row[START])
            if not day or naive: row[START]=moment(s)[0].isoformat()+'+00:00'      # a bare date holds no offset
        row['_']['time']=time_of(row[START])[2]


def calendar(rows,groups,tables,fresh,impossible):
    """Date a machine's set by the first possible start of its launches. A launch with an impossible or no start receives that date."""
    days={}
    # A launch starts with its first record. The checker sees no other start.
    for record in [*fresh,*(group[0] for group in groups)]:
        name,s=whose(record,tables),word(record.get(START))
        day,naive,stamp=time_of(s)
        if not name[1] or not day or naive or id(record) in impossible: continue
        if name not in days or stamp<days[name][0]: days[name]=stamp,day,date_of(s)
    for row in rows:
        _,row[DAY],began=days.get(whose(row,tables),(None,None,None))
        if began: row[BEGAN]=began
        if not row[DAY] and (fallback := date_of(row[SET][:10])):
            row[DAY]=fallback
            row['known'][DAY]='name'
    return {name:(day,began) for name,(_,day,began) in days.items()}


def distinct(stream, originals, copies):
    """Exclude records already read from other folders before calculating local dates, groups and summaries."""
    from .identity import digest
    from .records import compact
    for args in stream:
        _, data, entry, _, _ = args
        try:
            key = digest(compact(data))
        except (ValueError, RecursionError):
            yield args
            continue
        original = originals.setdefault(key, entry)
        if original is entry:
            yield args
        else:
            # records() gives local copies the same destination list. Redirect
            # the entire family together once local launch ids are final.
            copies[id(entry[TO])] = original


def qualify(launches, inputs, prefix, scope, copies):
    """Only now are we done looking up files and sets by their local names."""
    for launch in launches:
        launch[ID] = scope + launch[ID]
        launch[SOURCE] = [prefix + path for path in launch[SOURCE]]
        # First and later replies can share record objects.
        launch['records'] = [dict(r, source=prefix + r[SOURCE]) for r in launch['records']]
        if scope:
            launch[SET] = scope + (launch.get(SET) or '')
    for entry in inputs:
        if scope and SET in entry:
            entry[SET] = scope + (entry[SET] or '')
        entry[SOURCE] = prefix + entry[SOURCE]
        original = copies.get(id(entry[TO]))
        if original is not None:
            entry.update(went=DUPLICATE, why='Duplicate of ' + original[SOURCE], to=original[TO])
        else:
            entry[TO] = [scope + key for key in entry[TO]]
            if entry[WENT] == DUPLICATE:
                entry[WHY] = 'Duplicate of ' + prefix + entry[WHY].removeprefix('Duplicate of ')


def read(folder,lists=None, *, originals=None, prefix='', scope='', tree=None, made_at=None):
    """Read a checkout or its raw tree. The ledger contains launch ids until went().
    made_at is the ISO timestamp of the build. A standalone read uses its own start time.
    The tree prefix identifies launches relative to results/raw for list lookups via known_as. Use an empty prefix at the root and None for external records."""
    clock = moment(made_at)[0] if made_at else datetime.now(timezone.utc)
    if not clock or not clock.tzinfo: raise ValueError('The build time needs a date, time and UTC offset.')
    root=Path(folder).resolve()
    if (root/'results/raw').is_dir(): root=root/'results/raw'
    public = Public(root)
    from .summary import reading
    with reading():
        copies = {}
        launches, inputs = _read(root, lists, public, originals, copies, clock)
        if tree is not None:
            for x in launches: x[KNOWN_AS] = tree + x[ID]
        if originals is not None:
            qualify(launches, inputs, prefix, scope, copies)
        return launches, inputs


class Ids:
    """The id of a start: its file without .json or .jsonl at the end, then #2, #3 for the later starts of one file."""
    def __init__(self): self.taken, self.starts = set(), defaultdict(int)

    def of(self, source):
        self.starts[source] += 1
        name = re.sub(r'\.jsonl?$', '', source) + (f'#{self.starts[source]}' if self.starts[source] > 1 else '')
        while name in self.taken: name += '#'
        self.taken.add(name)
        return name


def part(fresh):
    """Two sets of one machine can have one name: each was the first of its day in a folder of results of its own. The second one is then known by its folder."""
    first, again = {}, set()
    for _, entry, data, _ in fresh:
        folder = Path(entry[SOURCE]).parent
        if first.setdefault((word(data.get(MACHINE)), word(data.get(ID))), folder) != folder and word(data.get(ID)): again.add((folder, data[SET]))
    for _, entry, data, _ in fresh:
        if (folder := Path(entry[SOURCE]).parent, data[SET]) in again: data[SET] = folder.as_posix()


def current_launches(new, fresh, tables, groups=(), made_at=None):
    pending,originals=[],{k:(e,d) for k,e,d,_ in fresh}
    if fresh:
        for x,d in new.starts([(k,e[SOURCE],d,said) for k,e,d,said in fresh],tables):
            e=originals[x[ID]][0]
            x['records']=[{k:e[k] for k in (SOURCE,RECORD)}]
            recorded = word(d.get(START))
            if recorded and not x.get(START) and wrong.start_time(recorded):
                x['recorded_start'] = recorded
            if isinstance(x.get(MACHINE),str):
                x[MACHINE]=tables['devices'].get(x[MACHINE],{}).get(ID,x[MACHINE])
            if (not isinstance(x.get('known'),dict) or not isinstance(x.get(CONDITIONS),dict)
                    or not isinstance(x.get('asides'),list) or not all(isinstance(v,str) for v in x['asides'])
                    or x.get(BROKEN) is not None and not isinstance(x[BROKEN],str)):
                x.update(broken='The record has invalid fields',known={},passes=[])
            if x.get(BROKEN)!='The record has invalid fields':
                for k in (FILE,DRAFT):
                    f=mapping(x.get(k))
                    if not f: continue
                    mark=word(f.get(MARK))
                    line=tables['find'](mark) or {}
                    if line.get(MARK,'').startswith('sha256:') and not mark.startswith('sha256:'):
                        f[MARK]=line[MARK]
                        x['known'][k+'.mark']='list'
                    more=tables['extra_files'].get(mark) or tables['extra_files'].get(line.get(MARK)) or {}
                    if k==FILE and (width:=more.get('facts',{}).get(BITS)):
                        x[CONDITIONS][BITS]=str(width)
                        x['known'][BITS]='list'
                    for field in ('link','mix'):
                        if word(mapping(d.get(k)).get(field)): f[field]=d[k][field]
                    annotate(f,line,x[CONDITIONS].get(BITS) if k==FILE else None)
                    if line and f.get('mix'): x['known'][k+'.mix']='list'
                if x.get('bits_label'): label_facts(x,x['bits_label'])
                x['details']=flat(mapping(x.get('details')))
                x[SETTINGS]=flat(mapping(x.get(SETTINGS)))
                if x.get(UNIT) and not re.fullmatch('[a-fA-F0-9]{10}',word(x[UNIT])):
                    x[UNIT]=hardware(x,{}, {})[1]
                if d.get('own_build'): x[CONDITIONS]['own_build']=True
                if x.get(MACHINE) != d.get(MACHINE): x['known'][MACHINE]='list'
                common(x,d)
                if x.get(PROCESSOR) and x.get(BROKEN)=='The record does not say its processor': x[BROKEN]=None
                lists_api.complete(tables,x)
                attach(x,[],{}, {})
            if publishable(x,e): pending.append(x)

    # Only public starts can supply another record's kind. The last possible start decides.
    def priority(x):
        when = x.get('recorded_start', x.get(START))
        return not (made_at and wrong.start_reason(when, made_at)), time_of(x.get(START))[2]
    starts = [g[0] for g in groups] + pending
    kinds = {x[MACHINE]:x['kind'] for x in sorted(starts,key=priority)
             if x.get('kind') and isinstance(x.get(MACHINE),str)}
    for x in starts:
        name=word(x.get(MACHINE))
        kind=tables['devices'].get(name,{}).get('kind')
        if kind: x['known']['kind']='list'
        x['kind']=kind or kinds.get(name)

    recent=[]
    for x in pending:
        e,d=originals[x[ID]]
        for launch in reversed(new.replies(x,d,tables,full_reader=True)):
            e[TO].append(launch[ID])
            recent.append(launch)
    return sorted(recent,key=lambda x:x[ID]), originals


class Got:
    """What one record says by itself."""
    named = whole = False      # named: it takes the next name of its file. whole: nothing in it stopped the reading
    record = row = summary = error = None


class Alone:
    """The part of the reading in which no record depends on another one."""
    def __init__(self, root, tables, files, new):
        self.root, self.tables, self.files, self.new, self.sessions = root, tables, files, new, Sessions(root)

    def read(self, path, d, e, campaign, session):
        got = Got()
        try: self._read(got, path, d, e, campaign, session)
        except BAD as err:
            e.update({WHY:'Invalid record data ('+type(err).__name__+')',CONTENT:[d]})
        except Exception as err: got.error = err       # of a second copy it stops nothing
        return got

    def _read(self, got, path, d, e, campaign, session):
        new, tables, public = self.new, self.tables, self.files.program
        current=new.is_new(d) if new and hasattr(new,'is_new') else type(d.get('form')) is int and d['form']==1
        if current:
            if not new: e[WHY]='Missing next/read/new.py'; return
            got.named = True
            out,said,no_launch=wrong.mended(d)
            if not public_names(out,e,flat(mapping(out.get(SETTINGS))),tables,session,out.get('way')): return
            out = out.copy()
            out.update({k:out[k].strip() for k in (MACHINE,SET) if isinstance(out.get(k),str)})       # as in the older form
            if said: wrong.lost(d,out)
            if not word(out.get(SET)):       # as a record of the older tools: without a name of its set it is one of its machine and date
                out=dict(out,**{SET:' '.join(filter(None,(word(out.get(MACHINE)),word(out.get(START))[:10])))})
            if why := lists_api.package_error(tables,out,d):
                e.update({WENT:LEFT,WHY:why,CONTENT:[d]})
                return
            got.record = out,(list(said.values()),no_launch)
            return
        d,said,no_launch=wrong.mended(d)
        row=one(path,d,e,campaign,session,self.files,self.root)
        if not public_names(row,e,row[SETTINGS],tables,session,d.get('way')): return
        if why := lists_api.package_error(tables,row,d):
            e.update({WENT:LEFT,WHY:why,CONTENT:[d]})
            return
        row[NOTES].extend(said.values())
        if no_launch: row[BROKEN]=no_launch
        for p in row[PASSES]:
            if said and not p[VALUES]: p['_failure']=next(iter(said.values()))
        got.row = row
        with public.apart() as got.summary:
            for p in row[PASSES]:
                wrong.remember_readings(p)
            public.add(row,path,d)
        got.whole = True

    def of_files(self, paths):
        """Every record of these files with its entry, the name that a second copy has too, and the notes of its set."""
        return [(e, ref, *self._of(path, d, e, ref)) for path in paths for d, e, ref in of_file(self.root, path)]

    def _of(self, path, d, e, ref):
        if ref is None: return None, None
        campaign = path.relative_to(self.root).parts[0] if path.parent != self.root else ''
        session = self.sessions[path.parent]
        return session, self.read(path, d, e, campaign, session)

    def all(self, paths):
        with closing(together([partial(self.of_files, some) for some in parts(paths, 100)])) as shares:
            for found in shares: yield from found


def _read(root, lists, public, originals, copies, made_at):
    tables=lists_api.index(lists)
    files=Files(tables)
    files.program=public
    logs.evidence.cache_clear()
    inputs,rows,fresh=[],[],[]
    sessions,keys,ledger,names={},set(),{},Ids()
    new,asides,way,told=map(module,('new','asides','way','told'))
    for name,plugin in [('new',new),('asides',asides),('way',way),('told',told)]:
        if not plugin:
            notice='Missing next/read/'+name+'.py'
            if notice not in tables['_notes']: tables['_notes'].append(notice)
    if new: new.asked.cache_clear()
    alone = Alone(root, tables, files, new)
    if originals is None:
        stream = alone.all(listed(root, inputs, public.outside))
        found = first_copies(stream, inputs)
    else:
        stream = distinct(records(root, inputs, public.outside), originals, copies)
        found = ((e, None, session, alone.read(path, d, e, campaign, session)) for path, d, e, campaign, session in stream)
    with closing(stream):       # an error ends the other processes too. Python 3.12.3 does not close what a closed generator reads from
        for e, _, session, got in found:
            if got.error: raise got.error
            if got.named: key=names.of(e[SOURCE])
            if got.record: fresh.append((key,e,*got.record))
            if not got.row: continue
            key=got.row[ID]                # of one record, until its start has a name
            while key in keys: key+='#'
            keys.add(key)
            ledger[key]=e
            got.row[ID]=key
            public.take(got.summary)
            if got.whole:
                sessions[got.row[SET]]=session
                rows.append(got.row)
    words,facts=public.finish(asides,way)
    lost=sorted((words.keys()|facts.keys())-keys)
    if lost: raise LookupError(f'{len(lost)} records of the summary have no launch here, the first is {lost[0]}')
    rows = [r for r in rows if publishable(r, ledger[r[ID]], words.get(r[ID]), facts.get(r[ID]))]
    part(fresh)
    # A rejected record must not supply a date or kind, even to a record in the other format.
    impossible = {id(r) for r in rows if wrong.start_reason(r.get('recorded_start', r.get(START)), made_at)}
    fix_clocks(rows)
    # Different repository names can refer to one measured file. Resolve
    # unknown spellings only from a unique listed model for the same digest.
    models = defaultdict(set)
    for r in rows:
        mark = mapping(r[FILE]).get(MARK, '')
        if mark.startswith('sha256:') and r['known'].get(MODEL)=='list':
            models[mark].add(r[MODEL])
    for r in rows:
        choices = models.get(mapping(r[FILE]).get(MARK))
        if choices and len(choices)==1 and MODEL not in r['known']:
            r[MODEL] = next(iter(choices))
            r['known'][MODEL] = 'list'
            r[NOTES] = [s for s in r[NOTES] if not s.startswith('No model in the list names ')]
    repeated(rows)
    launches,groups,again,mine=[],list(join(rows)),{},defaultdict(list)
    recent, originals = current_launches(new, fresh, tables, groups, made_at)
    impossible.update(id(r) for r in recent if wrong.start_reason(r.get('recorded_start', r.get(START)), made_at))
    set_days = calendar(rows, groups, tables, recent, impossible)
    for x in recent:
        if x.get(BROKEN) != 'The record has invalid fields':
            if (name:=(x.get(MACHINE),x.get(SET))) in set_days:
                x[DAY],x[BEGAN]=set_days[name]
                x['known'].pop(DAY,None)
                if x.get(BROKEN)==MISSING.format(DAY): x[BROKEN]=None
            validate(x)
    order={id(r):n for n,r in enumerate(rows)}
    first=[min((r[SOURCE][0],order[id(r)]) for r in group) for group in groups]
    called={n:names.of(first[n][0]) for n in sorted(range(len(groups)),key=first.__getitem__)}
    def named(group,n):
        batch=finish(group,tables,words,facts)
        for x in batch: x[ID]=called[n]+('#first' if x[ID].endswith('#first') else '')
        return batch
    for n,group in enumerate(groups):
        for r in group: mine[called[n]].append(ledger[r[ID]])
        spare=without_cache(group)
        batch=named(group,n)
        launches.extend(batch)
        if spare and len(batch)==1 and batch[0][BROKEN]: again[called[n]]=named(spare,n)
    back=bring_back(launches,again)
    launches=[y for x in launches for y in back.get(x[ID],(x,))]
    for x in launches:
        for e in mine[x[ID].removesuffix('#first')]:
            if {SOURCE:e[SOURCE],RECORD:e[RECORD]} in x['records']: e[TO].append(x[ID])
    comparisons(launches,sessions,tables['sets'],inputs)
    old = len(launches)
    launches.extend(recent)
    current = [(x, originals[x[ID] if x[ID] in originals else x[ID].removesuffix('#first')][1]) for x in recent]
    for x, record in current:
        new.withhold(x, record, tables, root)
        if new.alone((root/x[SOURCE][0]).parent, record, tables['engines']): x['alone']=True
    public.check_numbers(launches)
    for n,x in enumerate(launches):
        clock_error = wrong.start_reason(x.get('recorded_start', x.get(START)), made_at)
        if reason := clock_error or wrong.speed_reason(x[PASSES]):
            x[BROKEN] = reason
            x['known'] = dict(x['known'], broken='list')
        # A failed reply can still have a place in its set. An impossible clock cannot.
        if x.get(BROKEN) and x.get(START) and not clock_error:
            if public.in_sequence(x) if n < old else not put_away(x[SOURCE][0]): x['in_sequence']=True
    byid={x[ID]:x for x in launches}
    for x in launches:
        if not x.get(RELEASE):
            x[RELEASE] = 'not told'
        say_made_for(x, tables['find'](mapping(x.get(FILE)).get(MARK)), tables)
    if told:
        told.say(current)
        told.just_before(launches, current)
    for e in inputs:
        content=e.pop(CONTENT,())
        if not e[TO]: e.update(receipt(e,content,root,files))
        elif e[WENT]!=DUPLICATE:
            reason=byid[e[TO][0]].get(BROKEN) if all(byid[k].get(BROKEN) for k in e[TO]) else None
            e.update(went=LEFT if reason else NUMBER,why=reason)
    return sorted(launches,key=lambda x:x[ID]),inputs


TOLD = (MACHINE,PROCESSOR,MODEL,TASK,RUNTIME)
TEST_SYSTEM = "Measured on a test version of the system, or not known to be a released one."
TEST_BUILD = re.compile(r'\b[0-9]{2}[A-Z][0-9]{4}[a-z]\b')
RELEASE_BUILD = re.compile(r'\b[0-9]{2}[A-Z][0-9]+\b')
VERSION = re.compile(r'(?:(?:macOS|iOS|iPadOS)\s+)?(?:Version\s+)?([0-9]+(?:\.[0-9]+)*)')
BAD = (TypeError,AttributeError,ValueError,LookupError,ArithmeticError,RecursionError)


def public_names(row, entry, settings, tables, session, way):
    """Check before a record can supply the system name or date for another record."""
    for k in (RELEASE, PROGRAM, SYSTEM, TASK):
        if k in row: row[k] = safe(row[k])
        if row.get(k) == '[private]': return omit_private(row,entry)
    if '[private]' in settings.values() or PRIVATE.search(word(row.get('kind'))):
        return omit_private(row,entry)
    system = word(row.get(SYSTEM))
    observed = word(mapping(way).get(SYSTEM))
    machine, _ = whose(row, tables)
    if TEST_BUILD.search(system) or TEST_BUILD.search(observed):
        return omit_test(row, entry, machine)
    if RELEASE_BUILD.search(system):
        return True
    match = VERSION.fullmatch(system) or VERSION.fullmatch(observed)
    version = match[1] if match else None
    codes = set(RELEASE_BUILD.findall(observed))
    if (version or not system or system.startswith(('macOS','iOS','iPadOS'))
            or row.get('kind') in ('Mac','iPhone','iPad') or machine.startswith(('Mac','iPhone','iPad'))):
        codes.update(code for noted, code in session['system_builds'] if noted in (None, version))
    if any(TEST_BUILD.fullmatch(code) for code in codes):
        return omit_test(row, entry, machine)
    releases = sorted(code for code in codes if RELEASE_BUILD.fullmatch(code))
    if releases:
        if not system and RELEASE_BUILD.search(observed):
            row[SYSTEM] = observed
        else:
            row[SYSTEM] = f"{system or observed} ({' or '.join(releases)})".strip()
        row.setdefault('known', {})[SYSTEM] = 'list'
        return True
    if version:
        # The system list can name a rented phone by its hardware id alone.
        aliases = tables['devices'].get(machine, {}).get('also', ())
        for device in (machine, *aliases):
            builds = tables['systems'].get((device, version), ())
            if any(TEST_BUILD.fullmatch(code) for code in builds):
                return omit_test(row, entry, machine)
    return True


def omit_test(row, entry, machine):
    return omit_private(dict(row, machine=machine), entry, TEST_SYSTEM)


def publishable(row, entry, *evidence):
    """Check the text of one record, including the notes and settings added by the reader."""
    row[NOTES] = [safe(s) for s in row.get(NOTES) or ()]
    if isinstance(row.get('command'),list):
        row['command'] = [safe(s) for s in row['command']]
    way = mapping(row.get('way'))
    for k in ('program', 'release file', 'sampler', 'system'):
        if k in way:
            way[k] = safe(way[k])
            if way[k] == '[private]': return omit_private(row,entry)
    # The reader's bookkeeping and the clocks used to calculate totals are not page fields.
    fields = {k:v for k,v in row.items() if k != '_'}
    fields[PASSES] = [{k:v for k,v in p.items() if k != '_elapsed'} for p in row[PASSES]]
    if ('[private]' in mapping(row.get(SETTINGS)).values()
            or holds_private(json.dumps((fields,evidence),ensure_ascii=False))):
        return omit_private(row,entry)
    return True


def omit_private(row,entry,why=PRIVATE_WORD):
    """Keep only public identifiers on the receipt. Hidden settings must never group unrelated runs."""
    entry.update(went=LEFT, why=why)
    for k in TOLD:
        value = safe(word(row.get(k)))
        if value and value != '[private]' and not PRIVATE.search(value): entry[k] = value
    return False


def receipt(e,content,root,files):
    """What a file without a launch says of itself: its set, and each of TOLD on which all that it says agrees. A machine only from the device that the file names."""
    said=defaultdict(set)
    for d in content:
        try: row=d if d.get('form') else one(root/e[SOURCE],d,e,'',{},files,root)
        except BAD: continue
        for k in TOLD:
            if word(row.get(k)) and (k!=MACHINE or d.get('form') or mapping(d.get('device')).get('modelIdentifier')): said[k].add(row[k])
    return {SET:e[SOURCE].split('/')[0] if '/' in e[SOURCE] else None, **{k:min(v) for k,v in said.items() if len(v)==1}}


def went(records,where):
    """Replace launch ids with number ids without modifying the reader's ledger."""
    result=[]
    for e in records:
        dest=[]
        reason=e[WHY]
        for key in e[TO]:
            item=where.get(key)
            if isinstance(item,(tuple,list)): dest.extend(item)
            elif isinstance(item,int): dest.append(item)
            elif item in ('Not a machine of this table','Not part of this table'): reason='Not part of this table'
            elif item and not reason: reason=item
        state=e[WENT]
        if state not in (DUPLICATE,UNREADABLE):
            state=NUMBER if dest else LEFT
            reason=None if dest else reason or 'Not part of this table'
        result.append({SOURCE:e[SOURCE],RECORD:e[RECORD] or None,WENT:state,TO:sorted(set(dest)),WHY:reason})
    return result
