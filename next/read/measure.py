"""One pass at a time. Never combine measurements from different passes."""
import math
import os
import re
from collections import defaultdict
from contextlib import contextmanager
from functools import partial
import sys
from pathlib import Path
from . import logs
from .elapsed import finish_totals, remember, total, verified_rows
from .fields import *
from .records import put_away
from .shares import together
from .identity import mapping, path_below, word
from .numbers import ONE_CLOCK, SPEEDS, UNCHECKED, memory, numbers, one_clock, say

def number(x):
    if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x): return x
    if isinstance(x, str):
        try: return number(float(x))
        except ValueError: pass

def integer(x):
    n = number(x)
    return int(n) if n is not None and 0 <= n < 2**63 else None

def value(v, how=TIMED): return {V: v, HOW: how}
RECORD_FILES = ('.json', '.jsonl', '.ndjson')
STAMP, BEFORE = 'harnessStamp', 'wallSecondsBeforeRequest'
SECOND_CLOCK = ('promptTokenCount', 'promptTokensPerSecond', 'generatedTokenCount', 'decodeTokensPerSecond', STAMP, 'wallSeconds', BEFORE,
                'promptTokensPerSecondWallClock')       # Fields used by render_leaderboard._call_times.
AMOUNT = re.compile(r'_(tps|ms|mb|s|pct|tokens)$')      # Legacy summary columns that contain numeric values.
NAMES = { TOTAL: (TOTAL,), PREFILL: (PREFILL, 'promptTokensPerSecond', 'prefillTokensPerSecond', 'prefill_tok_s'),
    DECODE: (DECODE, 'decodeTokensPerSecond', 'decode_tok_s'),
    TTFT: (TTFT, 'firstTokenLatencyMS'),
    MEMORY: (MEMORY,'memoryPeakDuringDecodeMB','memoryPeakResidentMB','memoryPeakMB','peak_mem_mb'),
    'memory_steady_mb': ('memory_steady_mb','memoryMedianMB'),

}

def amount_field(key):
    """Does a column of a summary row hold a number? A read asks once for each column (summary.reading)."""
    return AMOUNT.search(key) is not None


def outside_clock(m):
    """Keep valid inputs for the wall clock calculation. Treat invalid values as missing."""
    fine = {k:m[k] for k in SECOND_CLOCK if k in m and (word(m[k]) if k==STAMP else number(m[k]) is not None and (k==BEFORE or m[k]>0))}
    if BEFORE in m and BEFORE not in fine: fine.pop('wallSeconds',None)       # An invalid wait time makes the total wall time unusable.
    return fine

def readings(values):
    out = {}
    for key, raw in values.items():
        v = number(mapping(raw).get(V,raw))
        if v and v > 0:
            x = out[key] = value(v)
            if mapping(raw).get(HOW) == ESTIMATE:
                x.update(how=ESTIMATE, low=number(raw.get('low')), high=number(raw.get('high')))
    return out

def measurements(m, p, embedded=False):
    # A launch can supply common counts and memory, never another pass's clock.
    if embedded: m={k:v for k,v in m.items() if k in NAMES[MEMORY] or k in (PROMPT,REPLY,'promptTokenCount','generatedTokenCount')}
    metrics, vals = {**m, **mapping(p.get('metrics')), **p, **mapping(p.get(VALUES))}, {}
    for name, keys in NAMES.items():
        for key in keys:
            if key in metrics and (got := readings({name:metrics[key]})):
                vals.update(got)
                break
    extra = {}
    if TTFT not in vals and (seconds := number(metrics.get('ttft_s')) or 0) > 0:
        if math.isfinite(float(seconds) * 1000):
            vals[TTFT] = value(seconds * 1000)
        else:
            # Preserve the finite source for the checker, never the infinite result.
            extra['ttft_s'] = seconds
    if metrics.get('ttftHow') == ESTIMATE or metrics.get('firstTokenLatencyEstimated') or metrics.get('ttftEstimated') or metrics.get('firstTokenEstimated') or metrics.get('ttft_how') == ESTIMATE:
        if TTFT in vals:
            vals[TTFT].update(how=ESTIMATE,low=number(metrics.get('ttft_least_ms')) or 0,high=number(metrics.get('ttft_most_ms')))
    named = {name:TIMED for name, keys in NAMES.items()
             if name not in vals and any(metrics.get(k) not in (None,'') for k in keys+('ttft_s',)*(name==TTFT))}
    return {PROMPT: integer(metrics.get('promptTokenCount', metrics.get(PROMPT, metrics.get('prefill_tokens')))),
            REPLY: integer(metrics.get('generatedTokenCount', metrics.get(REPLY, metrics.get('decode_tokens')))),
            VALUES: vals, UNUSABLE: named, '_metrics': metrics, **extra}

def named_by(field):
    """The measure that a field of a record holds."""
    key = field.rpartition('.')[2]
    return TTFT if key=='ttft_s' else next((name for name, keys in NAMES.items() if key in keys), None)

def keep_named(x):
    """Such a measure stays, without a value. Nothing before this may take it for one, so it comes last."""
    for p in x[PASSES]:
        for name,how in p.pop(UNUSABLE,{}).items(): p[VALUES].setdefault(name,value(None,how))


def no_first_step(p):
    """Withhold LiteRT-LM's two incomplete readings until we know the first step."""
    for name in (PREFILL, TTFT):
        if name in p[VALUES]: p[UNUSABLE][name] = p[VALUES].pop(name)[HOW]


def reply_length(p, flags):
    import run_flags
    length = [f for f in flags if run_flags.STOPPED.fullmatch(f) or run_flags.OVER.fullmatch(f)]
    if length: p['run_flags'] = ','.join(length)


def without_summary(row, d):
    """A profiling run has no summary row, but still names its runner."""
    from .way import runner
    import run_flags
    flags = mapping(d.get('conditions')).get('protocolFlags')
    flags = [f for f in flags if isinstance(f, str)] if isinstance(flags, list) else []
    early = run_flags.PROMPT_CLOCK_EARLY in flags or run_flags.prompt_clock_early(d)
    row['way'] = runner({row['_']['stamp']}, stopped=early)
    if early:
        for p in row[PASSES]: p[VALUES].pop(PREFILL, None)
    if len(row[PASSES]) == 1: reply_length(row[PASSES][0], flags)


def printed(r, page, clock, bounded_first=False):
    """Single pass inputs of arm_row. No averaging or display rounding here."""
    r = clock.one_clock(r)
    v = {}
    def put(name, x, ends=None):
        x = number(x)
        if x and x > 0:
            v[name] = value(x)
            if ends is not None:
                v[name].update(how=ESTIMATE, low=number(ends[0]), high=number(ends[1]))
    put(DECODE,r['decode_tps'])
    s = page.prompt_speed(r)
    if s:
        # A number has the value that a table prints: the speed up to the first token. In the text tasks on the Mac and the iPhones the first
        # text of every runtime was timed the same way, and there the prompt over that time is the speed of all of them. Where nobody timed the
        # first step of a reply, an average step is no measured time: there stands the end that is sure.
        shown, how = clock.up_to_first_token(r,page._first_steps)
        if bounded_first and not shown and s.value and clock.own_bound(r):
            shown, how = s.least, clock.AT_MOST  # the speed with this pass's full bound
        if how==clock.ONE_STEP and not clock._step(r): shown = s.engines
        if s.value: bounds = None if s.least==s.value==s.most else (s.least,s.most)
        else: bounds = (None,s.engines) if how and how not in (clock.ONE_CLOCK,clock.THIS_PASS) else None      # no order for short prompts
        put(PREFILL,shown or s.value or s.engines,bounds)
        if PREFILL in v: v[PREFILL]['engine'] = s.engines
        if how==clock.ONE_CLOCK and PREFILL in v: v[PREFILL][ONE_CLOCK] = True
        if shown and s.value and not bounds and s.value!=shown: v[PREFILL][ORDER] = s.value      # an order is read from the engine's own clock
    put(TTFT,r['ttft_ms'],clock.first_token(r,s))
    if TTFT in v and v[TTFT][HOW]==ESTIMATE and clock.first_token_kind(r,page._first_steps)==clock.ONE_STEP:
        v[TTFT]['_sure'] = clock.prompt_time(r)
    for kind,key in [('peak',MEMORY),('median',STEADY)]:
        if kind=='peak' or r.get('mem_way',page.MIDDLE)==page.MIDDLE:
            put(key,number(r.get('mem_footprint_'+kind+'_mb')) or number(r.get('mem_resident_'+kind+'_mb')))
    return v


CLOCK_DETAILS = ('decode_tps_wall','ttft_engine_ms','start_to_first_word_ms','decode_tps_before',
                 'ttft_before_ms','first_step_ms','first_step_warm_ms','first_step_max_ms',
                 'first_step_in_reply_ms','reply_tps','reply_least_tps','reply_most_tps',
                 'decode_tps_mean','prefill_tps_mean','ttft_clock')


BUILT_LOG = 'The launch built its cache: its own log says so.'
BUILT_MARK = 'The launch built its cache: the runner marked it, and no log says otherwise.'
NOT_BUILT = 'The runner marked this launch as one that built its cache, but its own log says that the cache was read back.'
NOT_MARKED = 'The runner did not mark this launch as one that built its cache, but its own log says that it did.'
TWO_FORMS = 'A comparison of two forms of one runtime'
NO_LOG = 'The log of this launch does not lie beside its records.'


def one_folder(a, b):
    """Are two paths one folder of records, or one with links to the files of the other? What a record says must not hang on the path that led to it."""
    if a == b: return True
    first = next(a.glob('*/*'), None)
    other = first and b/first.relative_to(a)
    return bool(first and other.exists() and first.samefile(other))


class Public:
    """Rebuild summary rows from raw data, using the checkout's own normalizers.

    Isolate records outside the old summary so they cannot change its first-step sample.
    """
    def __init__(self, root):
        self.batch, self.extra, self.screens, self.comparisons = [], [], {}, {}
        self.raw = defaultdict(dict)
        self.root = root
        scripts = root.parent.parent/'scripts'
        if not (scripts/'build_summary.py').is_file():
            scripts = Path(__file__).resolve().parents[2] / 'scripts'
        if not (scripts/'build_summary.py').is_file():
            scripts = Path(os.environ.get('BENCH_SOURCE', '')) / 'scripts'
        if str(scripts) not in sys.path:
            sys.path.append(str(scripts))
        try:
            import build_summary as b
            import prompt_clock
            import render_leaderboard
        except ModuleNotFoundError as err:
            if err.name!='build_summary': raise
            self.builder=None
            return
        self.builder,self.page,self.clock=b,render_leaderboard,prompt_clock
        self.ran = set()
        self.by_address = defaultdict(list)
        own = Path(b.ROOT)/'results/raw'
        self.public = one_folder(root, own)
        self.named = own if self.public else root           # The legacy scripts locate the run set relative to their checkout.
        self.paths = b.record_paths([root])

    @contextmanager
    def apart(self):
        """Collect what the summary says of one record by itself, for take()."""
        whole = self.batch, self.extra, self.raw
        self.batch, self.extra, self.raw = found = [], [], defaultdict(dict)
        try: yield found
        finally: self.batch, self.extra, self.raw = whole

    def take(self, found):
        batch, extra, raw = found
        self.batch.extend(batch)
        self.extra.extend(extra)
        for source, records in raw.items(): self.raw[source].update(records)

    def outside(self, path):
        """Return the reason to exclude a file before reading it, or None to continue.
        Records stored beside a set or marked as set aside can carry their own exclusion reasons."""
        source = path_below(path, self.root)
        folders = source.split('/')[:-1]
        if path.suffix=='.probe': return 'A probe before the set'
        if (not self.builder or str(path) in self.paths or path.suffix not in RECORD_FILES
                or {'beside','device-jsonl-flagged'} & set(folders)):
            return None
        if 'collected' in folders: return 'Collected by an earlier way'
        if 'controls' in folders or re.search(r'(?:^|-)smoke(?:-|$)', '/'.join(folders[:1])): return 'A control or smoke run'
        return None if put_away(source) else 'It lies where no set of runs keeps its records'

    def build_of(self, dev, path):
        # The old Apple lookup assumes the set is exactly two levels up. Only the reader knows its folder.
        if dev.get('systemName') in ('iOS', 'macOS', 'iPadOS'):
            return word(dev.get('systemBuild'))
        return self.builder.device_system.build_of(dev, str(path)) if self.builder else word(dev.get('systemBuild'))

    def made_again(self, path):
        """Did the runner make the row of this first attempt again that night? One that somebody set aside by hand does not count."""
        return bool(self.builder and self.builder.made_again(str(path)))

    def add(self,row,path,d):
        b, meta = self.builder, row['_']
        told = word(mapping(d.get('provenance')).get('rawLog'))
        d = logs.named(self.root, path, d)
        remember(row, d)
        # The reader has now checked for empty passes, so a bad decode rate alone cannot disqualify this one.
        if meta['warmup'] and (row[RUNTIME] == 'litert-lm' or meta['arm'].startswith('litert-lm')):
            no_first_step(row[PASSES][0])
        if not b: return
        if not d.get('schemaVersion') or not mapping(d.get('model')) or not mapping(d.get('device')) or not word(d.get(RUNTIME)) or not word(d.get(TASK)):
            return without_summary(row, d)
        f=str(path)
        try:
            known=self.named/path_below(path, self.root)
            x=b.device_row(str(known) if known.exists() else f,d,self.screens,raw_dirs=None if self.public else [str(self.root)])
            if not x: return without_summary(row, d)
            # The summary reads the notes again for way.system. Keep only a build accepted for this capture.
            if (x.get('os_build') and x['platform'] in ('ios', 'mac', 'ipados')
                    and x['os_build'] not in re.findall(r'\w+', word(row.get(SYSTEM)))):
                x['os_build'] = ''
            if x.get('beside'): row[BROKEN] = TWO_FORMS
            table, meta['opened'] = self.batch, f in self.paths
            # Keep records outside the legacy summary out of the main batch, even in external folders.
            if (not meta['opened'] or b.is_engine_trial(d) or
                    b.comparison_campaign_of(f,self.comparisons) is not None or b.first_file(f) and not b.made_again(f)):
                table=self.extra
            rows=b.launch_pass_rows(b.with_record(x,meta['entry'][RECORD]),f,d)
            for r in rows:      # Clear nonnumeric readings to avoid conversion errors in the legacy scripts.
                r.update({k:None for k,v in r.items() if amount_field(k) and v not in (None,'') and number(v) is None})
                if (number(r.get('decode_tps_wall')) or 0) < 0: r['decode_tps_wall'] = None      # Ignore negative wall clock speeds so the remaining clock can be used.
            if len(rows)>len(row[PASSES]): return without_summary(row, d)
            if told and not b.raw_log_of(f,d): row[NOTES].append(NO_LOG)
            self.keep_passes(row, d, f, x, rows, table)
        except (TypeError,KeyError,IndexError,ValueError,AttributeError,ArithmeticError,OSError) as err:
            row['details']['legacy adapter']=str(err)
            without_summary(row, d)

    def keep_passes(self, row, d, f, x, rows, table):
        meta = row['_']
        if (rows and number(rows[0].get('decode_tps_before')) and
                (len(row[PASSES]) == 1 or row[PASSES][0][N] == 2)):
            # llama-bench prints the first repetition separately from
            # the counted speed. It has no prompt clock of its own.
            first = number(rows[0]['decode_tps_before'])
            if first > 0:
                if len(row[PASSES]) == 1:
                    row[PASSES][0][N] = 2
                row[PASSES].insert(0, {N:1,ROLE:STARTUP,COUNTS:False,
                    PROMPT:None,REPLY:integer(rows[0].get('gen_tokens')),VALUES:{DECODE:value(first)}})
                meta['embedded'] = True
        if number(d['metrics'].get('firstTextLatencyMS')):
            row['details']['first_text_ms'] = d['metrics']['firstTextLatencyMS']
        # Keep the fields the table reads from disk, including those from renamed JSONL captures.
        c = mapping(d.get('conditions'))
        original = mapping(mapping(c.get('next')).get('launch'))
        if mapping(original.get('way')): meta['export'] = original['way']
        kept = {k:c[k] for k in ('restBeforeSeconds','restBeforePassSeconds','restBeforeSecondPassSeconds',
                                   'pauseBetweenRunsSeconds','runSeconds','instrument','launchID','batteryTemperatureInitialC') if k in c}
        self.raw[x['source']][meta['entry'][RECORD] or ''] = {
            'conditions':kept, 'metrics':outside_clock(d['metrics']),
            **{k:d.get(k) for k in ('runtime','modelRevision','outputSample','provenance')}}
        table.extend((row,p,r) for p,r in zip(row[PASSES][-len(rows):],rows))
        if meta['warmup'] and len(row[PASSES]) == 2 and len(rows) == 1: meta['first'] = self.first_iteration(d,f)
        if x['platform'] == 'windows' and self.clock.is_litert(x):
            meta['bounded_first'] = any(p['pass'] == 1 and p.get('firstStepAtMostMS') for p in c.get('launchPasses') or [])

    def first_iteration(self, d, f):
        """Read the first reply as a record of its own."""
        c, first = d['conditions'], d['conditions']['warmupIteration']
        if not d[RUNTIME].startswith('litert-lm'): return None
        alone = dict(d, metrics=dict(first,coldRun=True), conditions=dict(c,iterationIndex=1,nativeBenchmark=dict(mapping(c.get('nativeBenchmark')),measuredIteration=1)))
        return self.builder.device_row(f,alone,{},raw_dirs=None if self.public else [str(self.root)])

    def readings(self, p, r, bounded_first=False):
        text = self.clock.clock_of(r) == self.clock.FIRST_TEXT
        if text:
            # An old row can lack the clock's name. Its speed then spans the same time as the clock that the page names.
            r = dict(r, ttft_clock=self.clock.FIRST_TEXT)
        v = printed(r, self.page, self.clock, bounded_first)
        if text and TTFT in v:      # without that time the speed is the engine's own
            p['first_text'] = True
        return v

    def put_first(self, row, r):
        """Its values, where its first step is on record."""
        r = self.builder.as_csv_row(r)
        if (number(r.get('first_step_ms')) or 0) <= 0: return
        for columns in (self.clock.first_token_columns,self.clock.reply_columns):
            r.update(self.builder.as_csv_row(columns(r,self.page._first_steps)))
        p = row[PASSES][0]
        if all((number(r.get(k)) or 0) > 0 for k in ('prompt_tokens', 'prefill_tps')):
            p[VALUES].update({k:v for k,v in self.readings(p, r).items() if k in (PREFILL,TTFT)})
        row['details'].update({f'passes.{p[N]}.{k}':r[k] for k in CLOCK_DETAILS if r.get(k)})

    def prepare(self, table):
        b = self.builder
        if not table:
            return []
        raw = [r for _, _, r in table]
        b.mark_first_ever_launches(raw)
        b.cpu_library.fill(raw)
        b.mark_the_models_word(raw)
        table.sort(key=lambda t: (t[2]['campaign'], t[2]['timestamp'] or ''))
        verified = list(verified_rows(table))
        if any(r is not old for r, (_, _, old) in zip(verified, table)):
            for (_, p, _), r in zip(table, b.with_first_tokens(verified)):
                clock = p.get('_elapsed')
                if clock and clock.from_prompt and (p[REPLY] == 1 or PREFILL not in clock.raw or not p[PROMPT]):
                    clock.corrected = measurements(b.as_csv_row(r), {})[VALUES]
        return [(a, p, b.as_csv_row(r)) for (a, p, _), r in
                zip(table, b.with_first_tokens([t[2] for t in table]))]

    def finish(self, asides, way):
        from .summary import Rows, local_tables
        batch = self.prepare(self.batch)
        self.batch.clear()
        rows = Rows(r for _, _, r in batch)
        with local_tables(rows, self.raw, None if self.public else self.root):
            words, facts = {}, {}
            # Only records opened by the legacy reader can supply answer checks for other results.
            opened = [(a['_']['entry'], r) for a, _, r in batch if a['_']['opened']]
            self.answers = self.page.long_answers(r for _, r in opened)
            self.ran = {(e[SOURCE], e[RECORD]) for e, r in opened if r.get('made_again') != 'again' and self.page.in_cells([r])}       # Match the launches used by render_leaderboard._launches_of_sets.
            for table in (self.prepare(self.extra), batch):
                if not table:
                    continue
                self.omit_short(table)
                for a, p, r in table:
                    self.apply(a, p, r)
                    e = a['_']['entry']
                    self.by_address[e[SOURCE], e[RECORD]].append((p.get(N), r))
                # Side captures outside the CSV still get both annotations.
                # They cannot change a sitting or the prompts in the main pool.
                current = rows if table is batch else Rows(r for _, _, r in table)
                both = [partial(asides.of_records, self.root, current), partial(way.of_records, self.root, current)]
                told, known = together(both) if len(current) > 1000 else [ask() for ask in both]
                words.update(told)
                facts.update(known)
                # A rejected start has no counted record from which to attach these facts.
                for a, _, _ in table:
                    item = facts.get(a[ID], {})
                    original = a['_'].get('export')
                    if original and item.get('way', {}).get('runner') == 'next/run.py':
                        item['way'] = way.run_facts(original)
                    if item.get('way'): a['way'] = item['way']
                table.clear()
            self.extra.clear()
            self.rows = rows
        return words, facts

    def in_sequence(self, x):
        """Does any source record belong to the legacy leaderboard's launch sequence after excluding retries?"""
        return any((e[SOURCE], e[RECORD]) in self.ran for e in x['records'])

    def rows_of(self, x, counted=False):
        """Return legacy summary rows for one launch. Set counted to include only counted passes."""
        found = [self.by_address.get((e[SOURCE], e[RECORD]), ()) for e in x['records']]
        if not counted: return [r for rows in found for _, r in rows]
        wanted = {p[N] for p in x[PASSES] if p[COUNTS]}
        numbered = sum(map(len, found)) == len(x[PASSES])       # a record of one pass does not say which one it is
        rows = [t for rows in found for t in rows]
        return [r for i, (n, r) in enumerate(rows) if (n or (x[PASSES][i][N] if numbered else None)) in wanted]

    def check_numbers(self, launches):
        """What only a whole number can say, with all its starts: the answer to a text of its length, and the words of numbers.py."""
        finish_totals(launches)
        if not self.builder: return
        from .summary import local_tables
        def long(x):
            m = re.fullmatch(r'native-benchmark-(\d+)x\d+', x.get(TASK) or '')
            tokens = [int(m[1])] if m else [] if self.rows_of(x) else [p.get(PROMPT) or 0 for p in x[PASSES]]
            return max(tokens, default=0) >= 3072
        # latest_session can consult the cooling table indirectly.
        with local_tables(self.rows, self.raw, None if self.public else self.root):
            for part in numbers(x for x in launches if not x.get(BROKEN)):
                memory(self.page, part, self.rows_of)
                one_clock(part)
            for x in launches:
                if mapping(x.get('way')).get('runner') == 'next/run.py' and not self.rows_of(x):
                    from .way import run_facts
                    x['way'] = run_facts(x['way'])
                for p in x[PASSES]: p[VALUES].get(PREFILL, {}).pop(ONE_CLOCK, None)
            say(self.page, self.clock, launches, self.rows_of)
            for part in numbers(x for x in launches if not x.get(BROKEN) and long(x)):
                rows = [r for x in part for r in self.rows_of(x)]
                answer = self.page.long_answer(rows, self.answers) if rows else None
                for x in part:
                    if answer and not answer['shown']:
                        x['answer'] = {'ok': False}
                        x[BROKEN] = ('The answer to a text of this length failed its check: '
                                     + answer['answer'])
                    elif not answer or answer['open']:
                        x['asides'] = sorted(set(x['asides']) | {UNCHECKED})
                        x['for_order'] = [*x.get('for_order', []), {'says': UNCHECKED, 'measures': [m for _, m in SPEEDS]}]
                        x['details']['long_answer'] = (answer['answer'] if answer else
                                                       'no answer at this length')
                    else:
                        x['answer'] = {'ok': True}

    def omit_short(self,table):
        """Do not let a shorter Apple anchor contribute to a full sitting."""
        groups=defaultdict(list)
        for a,p,r in table:
            if r['platform'] not in ('mac','ios'): continue
            key=tuple(r[k] for k in ('campaign','device','runtime','engine_version','model_id',
                                      'model_file','task','context_tokens'))
            groups[key].append((p,r))
        for ps in groups.values():
            keep={id(r) for r in self.page.without_short_launches([r for p,r in ps])}
            for p,r in ps:
                if id(r) not in keep: p['_failure']='A shorter launch beside a full one.'

    def apply(self,row,p,r):
        page, meta = self.page, row['_']
        p[VALUES] = self.readings(p, r, bounded_first=meta.get('bounded_first') and r.get('launch_pass') == '1')
        if first := meta.pop('first',None):
            self.put_first(row,first)
            warm = row[PASSES][0].get('_elapsed')
            if warm and warm.rejected and not warm.step:
                warm.corrected = {}
        if r.get('run_flags'): reply_length(p, page.run_flags.row_flags(r))
        p[PROMPT],p[REPLY]=integer(r['prompt_tokens']),integer(r['gen_tokens'])
        row[CONTEXT]=integer(r['context_tokens']) or row[CONTEXT]
        if r['model_sha256']: row['details']['model_sha256']=r['model_sha256']
        library = (r.get('cpu_library') or '').split(' ')[0].removesuffix('-on')    # after the name: how many graphs it took
        if library in ('ynnpack','xnnpack','both'):
            asked = row[SETTINGS].get('cpuKernels')
            if asked and asked!=library: row['details']['asked.cpuKernels']=asked
            row[SETTINGS]['cpuKernels']=library
        switch = re.search(r'(?:^|;)\s*ynnpack\s*=\s*(on|off)\s*(?:;|$)', r.get('run_settings') or '', re.I)
        if switch: row[SETTINGS]['ynnpack']=switch[1].lower()      # somebody set it. Where nobody did there is no setting.
        if r['prompt_version']: row['prompt']=r['prompt_version']
        fields = ('decode_tps_wall','ttft_engine_ms','ttft_clock','start_to_first_word_ms',
                  'cpu_cap_drop_pct','cpu_cap_start_drop_pct','cpu_capped','run_flags')
        p['_observed'] = {k:r[k] for k in fields if r.get(k)}
        start = number(r.get('cpu_cap_start_drop_pct'))
        if start is not None and r.get('cpu_capped') == 'true':
            meta['hot'] = start > 5
        clocks={k:r[k] for k in CLOCK_DETAILS if r.get(k)}
        if clocks:
            if p.get(N): row['details'].update({f'passes.{p[N]}.{k}':v for k,v in clocks.items()})
            else: p['_clocks']=clocks
        self.check_pass(row, p, r)

    def check_pass(self, row, p, r):
        page, meta = self.page, row['_']
        # first_ever_of: the launch's own log decides. The runner's mark stands where there is no log or the log says nothing of it.
        said = r.get('engine_cache') or ''
        meta['cache'] = (BUILT_LOG if said=='built' else BUILT_MARK) if r['first_ever']=='True' else None
        if said=='built' and meta['marked'] is False: row[NOTES].append(NOT_MARKED)
        if said.startswith('read back') and meta['marked']: row[NOTES].append(NOT_BUILT)
        if page.pass_state(r)==page.START_UP_RUN: meta['state']=STARTUP
        if not page._counts(r,include_cpu_capped=True):
            if meta['cache']: why=meta['cache']
            elif page._prepared_cpu_weights(r): why='The launch prepared the weights.'
            elif page.is_backend_off(r): why='The requested backend did not run.'
            elif page.text_fail_flags(r):
                why = 'The reply was empty.' if 'reply-broken' in r.get('run_flags','') else 'The reply failed its check.'
            else:
                ended = page.run_flags.ended(r)
                # Record GPU assistance separately. Neither GPU assistance nor a hot start implies failure.
                if 'prompt-part-on-the-gpu' in ended:
                    row[CONDITIONS]['gpu_help'] = True
                ended = [f for f in ended if f not in ('prompt-part-on-the-gpu','began-hot')]
                # Such a program may answer without one guess of its draft model. That is what its user gets.
                if (row.get(DRAFT) or {}).get('mode') == 'adaptive': ended = [f for f in ended if f != 'drafter-did-not-run']
                if not ended:
                    return
                why = 'The run ended without a valid reply (' + ', '.join(ended) + ').'
            p['_failure']=why
            if meta.get('warmup'):
                meta['reason'] = why
