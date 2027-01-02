"""Names and file evidence used by older runners."""
import os
import re
from hashlib import sha256
from functools import lru_cache
from urllib.parse import quote
from . import tables
from .fields import *
from ..places import system_text

def mapping(x): return x if isinstance(x, dict) else {}

def word(x): return x.strip() if isinstance(x, str) else ''

def path_below(path, root):
    """path.relative_to(root).as_posix(). pathlib builds a path for every folder above to answer that; where the one text begins with the other, the texts say it."""
    text, head = str(path), str(root)
    if text.startswith(head) and text[len(head):len(head)+1] == os.sep: return text[len(head)+1:].replace(os.sep, '/')
    return path.relative_to(root).as_posix()

def digest(s): return sha256(s.encode('utf8', 'surrogatepass')).hexdigest()

def release_order(release):
    if re.fullmatch('[0-9a-f]{7,64}', release, re.I) and not re.fullmatch('b[0-9]{1,7}', release): return None
    version = re.fullmatch(r'(?:onnxruntime-genai |litertlm-android:)?v?(\d+(?:\.\d+)+)(?:[-+ ].*)?|[bv](\d+)(?:-.*)?|([0-9]{1,6})', release)
    if version and not re.search('nightly|snapshot|dev|main|patch|g[0-9a-f]{6}', release, re.I):
        return list(map(int, next(x for x in version.groups() if x).split('.')))

def platform(d, dev, machine):
    system = word(dev.get('systemName') or d.get('platform')).lower()
    for name in ('ios', 'mac', 'windows', 'android', 'linux'):
        if system.startswith(name): return name
    if machine.startswith(('iPhone', 'iPad')): return 'ios'
    return 'mac' if machine.startswith('Mac') else system

def hardware(d, dev, provenance):
    machine = word(dev.get('modelIdentifier') or d.get('machine') or dev.get('model'))
    machine, ddp = 'Mac16,9' if machine == 'm4max' else machine, mapping(dev.get('ddp'))
    if machine and ddp.get('deviceId'): machine += ' (DDP ' + word(ddp['deviceId']) + ')'
    identifier = next((x[k] for x in (ddp, dev, d, provenance, mapping(d.get('conditions'))) for k in UNIT_KEYS if x.get(k) and (x is not ddp or k != 'deviceId')), None)
    unit = str(identifier or '').removeprefix('sha256:')
    unit = (unit.lower() if re.fullmatch('[a-fA-F0-9]{64}', unit) else digest(unit))[:10] if unit else None
    plat = platform(d, dev, machine)
    return machine, unit, plat
UNIT_KEYS = ('serialSha256', 'serialSHA256', 'serial_number', 'serialNumber', 'serial', 'udid', 'uuid', 'unit', 'deviceId',
             'serialHash', 'unitIdentifier', 'deviceIdentifier', 'deviceID', 'device_id', 'unitId', 'identifier', 'androidId', 'machineId')

def system_name(dev, build):
    """The runner words a new system in the same way."""
    return system_text(word(dev.get('systemName')), word(dev.get('systemVersion') or dev.get('osVersion')), build)
def release_and_build(line, arm, written, known, notes):
    """The release and the build that one text holds, by the first line of `release_texts` of the engine that fits the whole text. A runtime's name can tell the build, too."""
    texts = mapping(line).get('release_texts') or []
    build = next((w for w in reversed(arm.split('-')) if w in {t.get('build') for t in texts} - {'cpu','gpu','igpu','npu'}), None)
    for text in texts:
        found = re.fullmatch(text['names'], written)
        if found:
            if build and build != text.get('build'): notes.append(f"The name of the runtime says the build {build}. The release {written} holds.")
            build = text.get('build')
            if found[1] != written: known[RELEASE] = 'name'
            written = found[1]
            break
    if build: known['settings.build'] = 'name'
    return written, build

FAMILY = dict.fromkeys(('mlx-swift','mlx-lm'),'mlx')
CONFIG = 'genai_config.json'

def engine(d, c, dev, plat, lookup):
    arm = word(d.get('runtime')).removesuffix('-prompt-text')
    arm = re.sub('-drafter-(on|off|adaptive)$', '', arm)
    if 'gpu_accelerator=metal' in str(d.get('engineArtifact')) and arm.startswith('litert-lm'): arm += '-metal'
    family = re.sub(r'(-(cpu|gpu|npu|ane|igpu|cuda|vulkan|webgpu|metal|qnn|xnnpack|ynnpack|threads\d+))+$', '', arm)
    family = FAMILY.get(family,family)
    if family == 'executorch-mlx': family = 'executorch'
    processor = word(d.get(PROCESSOR) or c.get(PROCESSOR) or dev.get(PROCESSOR) or d.get('accelerator') or d.get('asked_processor'))
    backend = word(c.get('backend') or d.get('backend') or mapping(c.get('engineSettings')).get('backend'))
    if arm in lookup:
        family, suggested = lookup[arm]
        if isinstance(suggested,dict): suggested=suggested.get(plat)
        processor=processor or suggested
    if not processor and backend.lower() in ('cpu','gpu','npu'): processor=backend
    if processor:
        return family, arm, processor.lower() if processor.lower() in ('cpu','gpu','igpu','npu') else processor
    words = set(arm.lower().split('-'))
    for place, names in [('npu', {'npu','ane','qnn'}), ('igpu', {'igpu'}),
                         ('gpu', {'gpu','cuda','vulkan','metal','webgpu','mlx'}),
                         ('cpu', {'cpu','ynnpack','xnnpack'})]:
        if words & names: return family, arm, place
    # The historical Apple runners use the bare arm for GPU (board.place).
    if arm and not backend and plat in ('mac','ios') and d.get('schemaVersion'):
        return family, arm, 'gpu'
    if family in ('litert-lm','litert','llama.cpp','executorch','core-ai','onnxruntime-genai','cactus'):
        if plat in ('mac', 'ios'): return family, arm, 'gpu'
        if plat in ('android', 'windows', 'linux'): return family, arm, 'cpu'
    return family, arm, backend or None
SAID_WIDTH = re.compile(r"(?:UD-|QAT )?(?:INT|Q|w)?([48])(?:[-_ ]?bit|_|\b)", re.I)      # Match the legacy leaderboard's bit-width prefixes. Only 4 and 8 are supported.

@lru_cache(maxsize=1024)
def words_now(label):
    """Apply the current label corrections from bench_common without modifying the record."""
    try: from bench_common import current_label
    except ModuleNotFoundError: return label        # Keep the recorded label if the legacy scripts are unavailable.
    return current_label(label)

def quantization(label):
    """Read the bit width only from the start of the corrected label."""
    found = SAID_WIDTH.match(words_now(label))
    return found[1] if found else None

def label_facts(row, label):
    """Store the corrected label and indicate whether it supplied the bit width.
    When the corrected label supplies the width, preserve a differing original label in the notes."""
    now, told = words_now(label), bool(row[CONDITIONS].get(BITS)) and row['known'].get(BITS) != 'list'
    row.update({k: v for k, v in (('bits_label', now), ('bits_told', told)) if v})
    if told and now != label: row['notes'].append(f'The record itself labels the file "{label}".')

def content_key(files):
    return next(iter(files.values())) if len(files) == 1 else digest('\n'.join(f'{k} {v}' for k,v in sorted(files.items())))

def annotate(file,line=None,width=None):
    """A cache basename can differ from the path at the public revision."""
    line = line or {}
    repo, rev, path = (word(file.get(k)) for k in ('repository','revision','path'))
    source = word(line.get('from'))
    folder = not path
    if source.startswith('hf:'):
        parts=source[3:].split('/',2)
        repo='/'.join(parts[:2])
        path=parts[2].rstrip('/') if len(parts)>2 else ''
        folder=source.endswith('/') or not path
        rev=word(line.get('revision')) or rev
    elif repo and path.startswith(repo.replace('/','_')+'_'):
        path=path[len(repo)+1:]
    if file.get('public') is not False:
        if line.get('link'): file['link']=line['link']
        if re.fullmatch(r'[\w.-]+/[\w.-]+',repo) and not repo.startswith(('core-ai/','local/','litert-local/')):
            url = 'https://huggingface.co/' + repo
            if path or rev:
                url += ('/tree/' if folder else '/blob/') + quote(rev or 'main',safe='')
                if path: url += '/' + quote(path)
            file.setdefault('link',url)
    shares = re.findall(r'(\d+) bit (\d+(?:\.\d+)?)', word(file.get('bits')).split(';')[0])
    width = str(width or mapping(line.get('facts')).get('bits') or '4')
    if len(shares)>1 or width.isdigit() and any(int(bits)<int(width) for bits,_ in shares):
        file['mix'] = ', '.join(f'{bits} bit {share}' for bits,share in shares)


class Files(tables.History):
    def identify(self, d, m, c, mid, campaign, session, known, notes):
        path = word(m.get('file') or m.get('primaryFile') or m.get('path') or d.get('modelFile') or d.get('file'))
        path = path.replace('\\','/').rstrip('/')
        if path.startswith('/') or re.match('^[A-Za-z]:', path): path = path.split('/')[-1]
        name = path.split('/')[-1]
        repo = word(m.get('hfRepoId') or m.get('repository')) or '/'.join(mid.split('/')[:2])
        rev = word(d.get('modelRevision') or m.get('hfRevision') or m.get('revision'))
        size = m.get('onDiskSizeBytes') or m.get('sizeBytes') or m.get('bytes')
        if not isinstance(size,int) or size<=0: size=None
        sha = word(m.get('sha256') or d.get('file_sha256') or d.get('modelSha256') or mapping(c.get('ddp')).get('modelSha256'))
        if not re.fullmatch('(?:sha256:)?[0-9a-fA-F]{64}',sha): sha=''
        opened = c.get('openedFiles')
        if not sha and isinstance(opened, list) and opened:
            parts = {word(x.get('path') or x.get('name') or x.get('file')):word(x.get('sha256')) for x in map(mapping, opened)}
            if len(parts) == len(opened) and all(re.fullmatch('[0-9a-f]{64}', x) for x in parts.values()):
                sha = content_key(parts)
        direct = bool(sha)
        sha = sha or session.get('hashes',{}).get(mid) or self.lookup(repo,path,rev,campaign,word(d.get('timestamp')),size)
        sha = word(sha).lower().removeprefix('sha256:')
        if not re.fullmatch('[0-9a-f]{64}', sha): sha = ''
        folder = m.get('hfFilePatterns') == ['*'] or mid.startswith(('mlx-community/', 'core-ai/')) or m.get('folder')
        if name == CONFIG or folder and name.endswith(('.safetensors','.json')): path = path.rpartition('/')[0]
        if not (sha or path or folder or repo and rev): return None, None, None
        name = (path or repo or mid).split('/')[-1]
        if path.startswith(repo+'/'): path=path[len(repo)+1:]
        if rev and path.split('/')[-1] == rev: path = ''     # a downloaded folder carries the name of its revision
        tail = '/' + path if repo and path else path
        fallback = 'rev:' + repo + '@' + rev + tail if rev else 'name:' + repo + tail
        mark = 'sha256:' + sha if sha else fallback
        find = self.tables['find']
        row = find(mark) or {}
        more = self.tables['extra_files']
        overlay = more.get(mark) or more.get(row.get(MARK)) or {}
        if overlay: row = dict(row, facts={**row.get('facts',{}),**overlay['facts']})
        if row.get(MARK,'').startswith('sha256:') and not sha: mark = row[MARK]
        if mark.startswith('sha256:') and not direct: known['file.mark'] = 'list'
        label = str(c.get(BITS) or m.get('quantization') or d.get('quantization') or '')
        own = quantization(label)
        body = mapping(row.get('facts')).get(BITS) or mapping(row.get(BITS)).get('body')
        if body:
            known[BITS] = 'list'
            if own and own != str(body):
                notes.append(f'The record says {own} bit. The measured file has class {body}.')
        public = row.get(PUBLIC,self.public.get(mark))
        if public is not None: known['file.public'] = 'list'
        file = {NAME:name or None, MARK:mark, 'repository':repo or None, 'revision':rev or None, 'path':path or None,
                BYTES:size or row.get(BYTES) or self.sizes.get(sha), PUBLIC:public,
                BITS:row.get('make_up') or label or None}
        if not rev and row.get('revision'):
            file['revision'],known['file.revision'] = row['revision'],'list'
        if row.get('from','').startswith('hf:') and public is None:
            file[PUBLIC],known['file.public'] = True,'list'
        if row.get('link') and public is not False: file['link']=row['link']
        annotate(file,row,body)
        if file.get("mix"): known["file.mix"]="list"
        return file, str(body) if body else own, label if label.strip() else None

@lru_cache(maxsize=1024)
def build_day(text):
    days = re.findall(r'(20\d\d)-?([01]\d)-?([0-3]\d)', text)
    return '-'.join(days[-1]) if days and not re.fullmatch('[a-f0-9]{32,64}',text) and '01' <= days[-1][1] <= '12' and '01' <= days[-1][2] <= '31' else None

@lru_cache(maxsize=512)
def program_digest(artifact):
    """Pick the program over its bundle, optional accelerators or a paired build."""
    here=artifact.split('; beside ',1)[0]
    token=r'(?<![0-9a-f])([0-9a-f]{64})(?![0-9a-f])'
    binary=re.search(r'(?:\bprogram|\bbinary|\.apk|\.exe|\.dll)\s+sha256:'+token,here,re.I)
    found=binary or re.search(token,here,re.I)
    return found[1] if found else ''
