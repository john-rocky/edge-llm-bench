"""Fetch listed files and remember their content marks."""
import argparse, contextlib, decimal, errno, http.client, io, json, os, re, shutil, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import model_bits
if __package__:
    from .engines import join
    from .places import file_hash as _hash, hold_all, publish, replace_note, single
else:
    from engines import join
    from places import file_hash as _hash, hold_all, publish, replace_note, single

HUB, BLOCK, FETCHED, GONE = 'https://huggingface.co', 1 << 20, '.fetched', 'gone'

def _root(key='BENCH_CACHE'):
    default = 'huggingface' if key == 'HF_HOME' else 'edge-llm-bench'
    return Path(os.getenv(key) or f'~/.cache/{default}').expanduser()

@contextlib.contextmanager
def _lock(path, timeout=86400):
    # SQLite's file locks work across processes on Windows and Unix and expire on exit.
    locks = _root().resolve() / 'locks'
    if locks.resolve() != locks:
        raise ValueError(f'{locks} is a link. Move it away and retry.')
    locks.mkdir(parents=True, exist_ok=True)
    file = single(locks / sha256(str(path.resolve()).encode()).hexdigest())
    with contextlib.closing(sqlite3.connect(file, timeout=timeout)) as db:
        db.execute('BEGIN EXCLUSIVE')
        yield

@contextlib.contextmanager
def _marks():
    # The cache is optional. Only errors accessing it may be ignored.
    db = _root().resolve() / 'marks.json'
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_lock(single(db)))
            marks = json.loads(db.read_text(encoding='utf-8')) if db.exists() else {}
            if not isinstance(marks, dict) or not all(isinstance(m, list) and len(m) in (4, 6) for m in marks.values()):
                raise ValueError        # a file of that name that somebody else wrote
        except (OSError, sqlite3.Error, ValueError):
            yield None, {}
            return
        yield db, marks

def _stamp(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns, stat.st_ino, 0 if os.name == 'nt' else stat.st_ctime_ns]

def _sum(path, known=None, info=None, expected=None):
    with _marks() as (db, marks):
        stamp, key = _stamp(path), str(path.resolve())
        if expected and stamp != expected:
            raise ValueError(f'{path} changed. Move it away and retry.')
        saved = marks.get(key)
        if not known and isinstance(saved, list) and saved[:-2] == stamp:
            if info is not None:
                info['commit'] = saved[-1] or info.get('commit')
            return saved[-2]
        digest = known or _hash(path).hexdigest()
        if db is None:
            return digest
        marks[key] = stamp + [digest, (info or {}).get('commit')]
        with contextlib.suppress(OSError, ValueError):
            replace_note(db, json.dumps(marks))
        return digest

def _files(path):
    return [p for p in path.rglob('*') if p.is_file()] if path.is_dir() else [path]

GENAI = "genai_config.json"
GENAI_SIDE = (GENAI, *(n for n in model_bits.MLX_SIDE_FILES if n != model_bits.MLX_INDEX), "vocab.txt", "spiece.model")

def _relative(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or name.startswith("/") or ".." in name.split("/"):
        raise ValueError(f"Invalid ONNX path {name!r}")
    return Path(name).as_posix()

def genai_decoder(config, files, prefix=""):
    """The named decoder if the graph is in the folder."""
    try:
        decoder = config["model"]["decoder"]
        if isinstance(decoder, list) or "pipeline" in decoder:
            raise ValueError("Unsupported ONNX decoder pipeline")
        name = _relative(decoder["filename"])
        if prefix + name in files:
            return dict(decoder, filename=name)
    except (KeyError, TypeError):
        pass

def genai_members(files, graph, src, size, config=None):
    """Resolve external data relative to the graph, and tokenizer and config files relative to the folder."""
    weights = {graph: src.size}
    def external(location):
        name = (Path(graph).parent / _relative(location)).as_posix()
        if name not in files:
            raise ValueError(f"Missing ONNX external data {name}")
        if name not in weights:
            weights[name] = size(name)
        return weights[name]
    reading = model_bits.read_onnx(src, config, external)
    return list(weights), [n for n in GENAI_SIDE if n in files and n not in weights], reading

def folder_members(names, kind=None):
    """Relative names for the weight byte count and the additional files in the digest."""
    weights = sorted(n for n in names if '/' not in n and n.endswith('.safetensors'))
    core = 'metadata.json' in names and any(n.endswith('main.mlirb') for n in names)
    onnx = 'genai_config.json' in names and any(n.endswith('.onnx') for n in names)
    if weights and (kind == 'mlx' or not (core or onnx)):
        return weights, [n for n in model_bits.MLX_SIDE_FILES if n in names]
    words = ('.json', '.jinja', '.txt', '.md', '.model')
    return [n for n in names if not n.endswith(words)], [n for n in names if n.endswith(words)]

def _members(path, kind=None):
    """The folder, the files with the weights, and the small files that the mark covers besides."""
    # The files are those of scripts/answer_check.py content_key, whose keys stand in the lists and records.
    if not path.is_dir():
        return path.parent, [path.parent / n for n in model_bits.shard_names(path.name, os.listdir(path.parent))], []
    files = {p.relative_to(path).as_posix(): p for p in _files(path)}
    decoder = genai_decoder(json.loads(files[GENAI].read_bytes()), files) if GENAI in files and kind not in ("coreai", "mlx") else None
    if decoder:
        graph = decoder["filename"]
        with model_bits.local_files([files[graph]]) as (src,):
            weights, beside, _ = genai_members(files, graph, src, lambda n: files[n].stat().st_size)
    else:
        weights, beside = folder_members(files, kind)
    return path, [files[n] for n in weights], [files[n] for n in beside]

def mark_of(path, wanted=None, *, kind=None):
    home, weights, beside = _members(Path(path), kind)
    def mark(files):
        return 'sha256:' + model_bits.content_key({p.relative_to(home).as_posix(): _sum(p) for p in files})
    actual = mark(weights + beside)
    # Older pins covered every file in some MLX folders, including metadata.json.
    if wanted and actual != wanted and Path(path).is_dir() and mark(_files(home)) == wanted:
        return wanted
    return actual

def size_of(path, kind=None):
    """The bytes of the weights, which the lists give as "bytes"."""
    return sum(p.stat().st_size for p in _members(Path(path), kind)[1])

def weight_size(entry, required=True):
    size, source = entry.get('bytes'), entry.get('from')
    if type(size) is not int or size <= 0: size = None
    if source and not source.startswith(('hf:', 'https:')):
        path = Path(source).expanduser()
        if (required and size is None) or len(_parts(path.name)) > 1:
            return size_of(path, entry.get('kind'))
    return size

def stamps(paths, kind=None):
    """Stamp of every file of an entry, for same()."""
    return {p: _stamp(p) for key, path in paths.items() for some in _members(Path(path), kind if key == "file" else None)[1:] for p in some}

def same(stamps):
    """Whether these files are the ones they were. A program may write others beside them. One that made a link to a file
    moved only its change time: then the content is read again, and the new stamp is kept."""
    try:
        for path, stamp in list(stamps.items()):
            now = _stamp(path)
            if now == stamp: continue
            if now[:3] != stamp[:3]: return False
            with _marks() as (_, marks): saved = marks.get(str(path.resolve()), [])
            if saved[:-2] != stamp or _hash(path).hexdigest() != saved[-2] or _stamp(path) != now: return False
            _sum(path, known=saved[-2], info={'commit': saved[-1]})
            stamps[path] = now
        return True
    except FileNotFoundError:
        return False

class _Redirect(HTTPRedirectHandler):
    commit = None
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith('https://'):
            raise ValueError('Unsafe redirect. Use an HTTPS address.')
        self.commit = headers.get('X-Repo-Commit', self.commit)
        other = super().redirect_request(req, fp, code, msg, headers, newurl)
        other.method = req.get_method()
        return other

sitting = ContextVar('temporary folder of this sitting', default=None)

class NoRoom(ValueError):
    def __init__(self, message, missing=None):
        self.missing = missing
        super().__init__(message)

def shortage(error):
    if isinstance(error, NoRoom):
        if error.missing is None: return 'The disk is full'
        gb = f'{error.missing / 1e9:.9f}'.rstrip('0').rstrip('.')
        return f'Need {gb} GB more disk space'
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', -1)):
        return 'The disk is full'

def _room(path, size, *, kept=0):
    free, keep = shutil.disk_usage(path.parent).free, float(os.getenv('BENCH_KEEP_FREE') or 5)
    small = min(5, keep)
    if path.parent == sitting.get():
        keep = small
    elif kept and (not size or kept + small * 1e9 > keep * 1e9):
        # On one disk we need the larger of the two totals, before and during the sitting.
        size, keep = size + kept, small
    if free < size + keep * 1e9:
        raise NoRoom(f'{path} needs {size} bytes plus {keep:g} GB, {free} bytes free. Run python3 next/fetch.py clean',
                     size + keep * 1e9 - free)

allowance = ContextVar('download allowance', default=None)

class Exhausted(ValueError): pass

class Allowance:
    def __init__(self, gb, sizes):
        self.left = int(decimal.Decimal(str(gb)) * 10**9)
        self.out, self.free, self.sizes = 0, threading.Condition(), sizes

def read_block(response, path, received, expected=None):
    if path is None or not (budget := allowance.get()):
        return response.read(BLOCK)
    length = response.headers.get('Content-Length')
    share = BLOCK if length is None else min(BLOCK, int(length) - received)
    # Each worker of a folder sets its share aside before it reads: a slow server holds up nobody else, and the limit holds.
    with budget.free:
        while share and budget.left <= 0:
            if not budget.out:
                want = length or expected or budget.sizes.get(path, 'unknown')
                raise Exhausted(f'{path.name} expected {want} bytes, received {received} bytes before --download ran out')
            budget.free.wait()
        share = min(share, max(0, budget.left))
        budget.left -= share
        budget.out += share
    got = 0
    try:
        block = response.read(share)
        got = len(block)
        return block
    except http.client.IncompleteRead as error:
        got = len(error.partial)
        raise
    finally:
        with budget.free:
            budget.left += share - got
            budget.out -= share
            budget.free.notify_all()

def _receive(response, start, last, part, size):
    h = response.headers
    if response.status == 206:
        span = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', h.get('Content-Range', ''))
        end = last + 1 if last is not None else int(span[3]) if span else None
        if not span or int(span[1]) != start or int(span[2])+1 != end or size not in (None, int(span[3])):
            raise ValueError('Wrong byte range. Check the address and try again.')
        size = end
    elif part:
        start = 0
    elif start or last is not None:
        raise ValueError('Server ignored the byte range. Use a server supporting ranges.')
    length = int(h['Content-Length']) if 'Content-Length' in h else None
    if part and None not in (size, length) and start + length != size:
        raise ValueError(f'The file there has {start + length} bytes, the list says {size}. '
                         'It was replaced, so list the new one with next/add.py.')
    if part:
        _room(part, max((size or 0) - start, length or 0))
    digest = _hash(part) if part and start else sha256()
    with (part.open('r+b') if part else io.BytesIO()) as out:
        if part:
            if not _ours(part) or not os.path.samestat(os.fstat(out.fileno()), part.stat()):
                raise ValueError(f'{part} changed. Move it away and retry.')
            _remember(part, ['part', os.fstat(out.fileno()).st_ino])
            out.seek(start)
            out.truncate()
        try:
            while block := read_block(response, part and part.with_suffix(''), out.tell() - start, size):
                if part and size is None and length is None:
                    _room(part, len(block))
                out.write(block)
                digest.update(block)
                if part and sys.stderr.isatty():
                    print(f'\r{part.stem} {out.tell()} bytes', end='', file=sys.stderr, flush=True)
        except http.client.IncompleteRead as e:
            out.write(e.partial)
            raise
        done = out.tell() if part else start + out.tell()
        for want in (size, start + length if length is not None else None):
            if want is not None and done != want:
                raise ValueError(f'Received {done} bytes, expected {want}. Retry the download.')
        return digest.hexdigest() if part else out.getvalue()

def look(address, first=None, last=None, *, part=None, size=None, info=None, head=False, attempts=3):
    url, redirects, req = urlsplit(address), _Redirect(), Request(address, method='HEAD' if head else None)
    if url.scheme != 'https' or not url.hostname:
        raise ValueError('Use an HTTPS address.')
    if url.hostname == 'huggingface.co':
        token = _root('HF_HOME') / 'token'
        auth = os.getenv('HF_TOKEN') or (token.read_text(encoding='utf-8').strip() if token.exists() else '')
        if auth and auth.isascii() and auth.isprintable():
            req.add_unredirected_header('Authorization', 'Bearer ' + auth)
    if first is not None or last is not None:
        req.add_header('Range', f"bytes={first or 0}-{last if last is not None else ''}")
    for attempt in range(attempts):
        try:
            with build_opener(redirects).open(req, timeout=60) as response:
                if info is not None:
                    info['link'] = response.headers.get('Link', '')
                    info['commit'] = response.headers.get('X-Repo-Commit', redirects.commit) or info.get('commit')
                if head:
                    return int(response.headers['Content-Length']) if 'Content-Length' in response.headers else None
                return _receive(response, first or 0, last, part, size)
        except HTTPError as e:
            repo = re.sub('^/api/models/', '/', url.path).split('/')[1:3]
            if e.code == 416 and part and (e.headers.get('Content-Range') == f'bytes */{first}' or look(address, head=True) == first):
                return _hash(part).hexdigest()      # all of it was there, and only the name was missing
            if e.code in (401, 403) and url.hostname == 'huggingface.co':
                raise ValueError(f'Ask for access at {HUB}/{"/".join(repo)} and set HF_TOKEN.') from None
            if attempt + 1 == attempts or e.code < 500 and e.code != 429:
                raise ValueError(f'{url.path} returned HTTP {e.code}. Check the address and retry.') from None
        except KeyboardInterrupt:
            raise ValueError(f'{url.path} interrupted. Run the same command to resume.') from None
        except (http.client.HTTPException, OSError) as e:
            problem = NoRoom if shortage(e) else ValueError
            if problem is NoRoom or part and part.exists() or attempt + 1 == attempts:
                raise problem(f'{url.path} stopped ({type(e).__name__}). Check disk and network and retry.') from None
        time.sleep(attempt + 1)

def page(address):
    return json.loads(look(address))

def _check(path, actual, wanted):
    """Keep a file with a mismatched digest in the cache so later runs can report the mismatch without downloading it again."""
    if wanted and wanted != actual:
        n = len(_parts(path.name))
        tip = (f'Check the revision and mark in files.jsonl, or move {f"all {n} parts" if n > 1 else "it"} away to fetch it again.'
               if _root().resolve() / 'files' in path.parents else f'If this content is meant, give it a line with python3 next/add.py file {join([str(path)])}')
        raise ValueError(f'{path} has {actual}, expected {wanted}. {tip}')
    return actual[7:]

def _aside(path):
    """Move the superseded file outside the model folder so it cannot be loaded as part of the model."""
    slot, name = _place(path)
    names = (slot / f'{name.replace("/", "-")}{f".{n}" if n > 1 else ""}.other' for n in range(1, 1000))
    _move(path, next(other for other in names if not os.path.lexists(other)))

def _move(path, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    before = _stamp(path)
    publish(path, target)
    stamp = _stamp(target)
    if before[:3] != stamp[:3] or target.is_symlink():
        raise ValueError(f'{target} changed. Move it away and retry.')
    _remember(target, stamp)
    _remember(path, GONE)
    return stamp

def download(address, target, sha=None, size=None, *, info=None):
    with _lock(_place(Path(target))[0]):
        return _download(address, Path(target), sha, size, info=info)

def offset_of(target, size):
    part = target.with_name(target.name + '.part')
    n = part.stat().st_size if _ours(part) else 0
    return n if size is None or n <= size else 0

def _download(address, target, sha=None, size=None, *, info=None):
    if target.resolve() != target.absolute() or target.name == FETCHED:
        raise ValueError(f'Unsafe cache path {target}. Move it away and retry.')
    target.parent.mkdir(parents=True, exist_ok=True)
    wanted = 'sha256:' + sha if sha and ':' not in sha else sha
    if target.is_file() and (size is None or target.stat().st_size == size):
        return _check(target, 'sha256:' + _sum(target, info=info), wanted)
    part = target.with_name(target.name + '.part')
    for path in (part, target):
        if os.path.lexists(path) and not _ours(path):
            raise ValueError(f'{path} is there already, and this program did not write it. Move it away and try again.')
    offset = offset_of(target, size)
    if size is not None:
        _room(part, size - offset)
    if not part.exists():
        single(_place(part)[0] / FETCHED)
        with part.open('xb') as out:
            _remember(part, ['part', os.fstat(out.fileno()).st_ino])
    try:
        # Hash locally when the .part file already has the known nonzero size.
        digest = _hash(part).hexdigest() if size and offset == size else look(address, offset or None, part=part, size=size, info=info)
    finally:
        if _ours(part):
            _remember(part, _stamp(part))
    if not _ours(part):
        raise ValueError(f'{part} changed. Move it away and retry.')
    if os.path.lexists(target):         # the old file stays in its place until the new one is whole
        if not _ours(target):
            raise ValueError(f'{target} changed. Move it away and retry.')
        _aside(target)
    stamp = _move(part, target)
    print(('\r' if sys.stderr.isatty() else '') + target.name, target.stat().st_size, 'bytes', file=sys.stderr)
    return _check(target, 'sha256:' + _sum(target, digest, info, stamp), wanted)

def _place(path):
    files = _root().resolve() / 'files'
    slot = files / path.relative_to(files).parts[0] if files in path.parents else path.parent
    return slot, path.relative_to(slot).as_posix()

def _told(slot):
    note, told = single(slot / FETCHED), {}
    for line in note.read_bytes().splitlines() if note.exists() else ():
        try:
            name, _, stamp = line.decode('utf-8').partition('\t')
            if stamp == GONE:
                told.pop(name, None)
            elif name and not Path(name).anchor and '..' not in Path(name).parts and '\0' not in name and name != FETCHED:
                told[name] = [n if n == 'part' else int(n) for n in stamp.split()] or None
        except ValueError:
            pass  # A torn line does not invalidate the earlier ones.
    return told

_notes = threading.Lock()

def _remember(path, stamp=None):
    slot, name = _place(path)
    if name == FETCHED or any(c in name for c in '\r\n\t'):
        raise ValueError(f'{path} cannot be recorded. Choose another name.')
    # Several files of one tree can arrive together. Start a new line even after a torn write.
    with _notes, single(slot / FETCHED).open('a', encoding='utf-8') as out:
        text = GONE if stamp == GONE else ' '.join(map(str, stamp or ()))
        out.write(f'\n{name}\t{text}\n')

def _ours(path, told=None):
    slot, name = _place(path)
    if path.is_symlink() or path.resolve() != path.absolute() or not path.is_file():
        return False
    saved = (_told(slot) if told is None else told).get(name)
    return saved == _stamp(path) or name.endswith('.part') and saved == ['part', path.stat().st_ino]

def _slot(source, rev, mark=None):
    label = re.sub('[^a-zA-Z0-9._-]', '-', source.split('?')[0] + '-' + rev)
    # An address can hold one content today and another tomorrow. Each keeps a folder of its own.
    mark = '\0' + mark if mark and mark.startswith('sha256:') else ''
    return _root().resolve() / 'files' / (label[:100] + '-' + sha256((source+'\0'+rev+mark).encode()).hexdigest()[:16])

def planned(entry, mark):
    """Keep the original asset pin when a plan adds the digest of the entire folder."""
    return dict(entry, folder_mark=mark) if entry.get('mark_of') else dict(entry, mark=mark)

def whole_pin(entry):
    """The digest to check against the entire download, distinct from a single asset pin."""
    if entry.get('mark_of'):
        whole = entry.get('folder_mark') or ''
        return whole if whole.startswith('sha256:') else None
    return pin(entry)

def pin(entry):
    """The digest that the content must have. None: the mark says only where the file is, so what lies there is right."""
    source, rev, mark = entry['from'], entry.get('revision') or 'main', (entry.get('mark') or '').rstrip('/')
    if source.startswith('hf:'):
        place = source[3:].rstrip('/')
        repo = '/'.join(place.split('/')[:2])
        if mark in ('name:' + place, f'rev:{repo}@{rev}', f'rev:{repo}@{rev}{place[len(repo):]}'):
            return None
    return mark or None

def _arrived(path):
    """Map each cached model file or shard to its original size in bytes."""
    told = _told(path.parent) if _root().resolve() / 'files' in path.parents else {}
    return {path.parent / n: stamp[0] for n, stamp in told.items()
            if stamp and stamp[0] != 'part' and (n in _parts(path.name) or n.startswith(path.name + '/'))}

def _whole(path):
    """Check that the expected files exist and that any recorded sizes still match."""
    came = _arrived(path)
    if not all(p.is_file() and p.stat().st_size == n for p, n in came.items()):
        return False
    if path.is_dir() and _root().resolve() / 'files' in path.parents:
        return path.name in _told(path.parent) and bool(came or _files(path))
    return all(path.with_name(n).exists() for n in _parts(path.name))

def content_of(entry):
    """The digest of the content when a copy lies here, else the mark as it stands. Nothing is fetched."""
    mark = whole_pin(entry)
    fallback = 'name:' + entry['from'].removeprefix('hf:') if entry.get('mark_of') else entry.get('mark')
    try:
        path = None if mark else available(entry['from'], entry.get('revision') or 'main')
        return mark_of(path, kind=entry.get("kind")) if path else mark or fallback
    except (OSError, ValueError):
        return fallback

def available(source, rev="main", mark=None, kind=None):
    path, _ = _locate({"from": source, "revision": rev, "mark": mark, "kind": kind}, {})
    return path if _whole(path) else None

def smallest(files, book):
    found = []
    for key, f in {f["id"]: f for f in files}.items():
        try:
            paths = {k: available(v["from"], v.get("revision") or "main", whole_pin(v), v.get("kind")) for k, v in _entries(f).items()}
            if not all(paths.values()): continue
            length = size_of(paths["file"], f.get("kind"))
        except (ValueError, OSError) as error:
            print(f"{book.where('files', key)}: {key}: {error}", file=sys.stderr)
            continue
        if f.get("bytes") in (None, length):
            local = {**f, "from": str(paths.pop("file")), "with": {k: str(v) for k, v in paths.items()}}
            if not f.get("mark", "").startswith("sha256:"):
                local.pop("mark", None)
            found.append((length, local))
    if found:
        return [min(found, key=lambda item: item[0])[1]]
    file = min(files, key=lambda f: f.get("bytes", float('inf')))
    key = file["id"]
    raise ValueError(f"{book.where('files', key)}: none of these files is here. The smallest has {file.get('bytes', 'an unknown number of')} bytes. "
                     f"Run python3 next/fetch.py {join([key])}")

def describe(source, path, entry):
    parts = source[3:].split("/", 2) if source.startswith("hf:") else []
    kind = entry.get("kind")
    return dict(id=entry.get("id"), name=path.name, mark=mark_of(path, entry and whole_pin(entry), kind=kind), bytes=size_of(path, kind),
                repository="/".join(parts[:2]) if parts else None, revision=entry.get("revision"),
                path=parts[2] if parts else source, bits=entry.get("make_up"),
                public=entry.get("public", source.startswith(("hf:", "https:"))))

def _parts(name):
    m = re.fullmatch(r'(.*-)\d{5}(-of-(\d{5})\.gguf)', name)
    return [f'{m[1]}{i:05d}{m[2]}' for i in range(1, int(m[3]) + 1)] if m else [name]

def _address(repo, rev, name, tree=False):
    if tree:
        return f'{HUB}/api/models/{repo}/tree/{rev}/{quote(name.rstrip("/"))}?recursive=true'
    return f'{HUB}/{repo}/resolve/{rev}/{quote(name)}'

def _leaf(src):
    name = src[3:].split('/', 2)[2] if src.startswith('hf:') else unquote(urlsplit(src).path)
    return Path(name).name or 'model'

def _locate(entry, info):
    src, rev, mark = entry['from'], entry.get('revision') or 'main', whole_pin(entry)
    if not src.startswith(('https:', 'hf:')):
        return Path(src).expanduser(), None
    if src.startswith('hf:'):
        org, model, name = src[3:].split('/', 2)
        base, folder = _root('HF_HOME'), f'models--{org}--{model}'
        home = base / folder if (base / folder).exists() else base / 'hub' / folder
        ref = home / 'refs' / rev
        info['commit'] = ref.read_text(encoding='utf-8').strip() if ref.exists() else rev
        path = home / 'snapshots' / info['commit'] / name
        # A snapshot can be incomplete or hold another revision of "main".
        with contextlib.suppress(ValueError):
            if path.exists() and _whole(path) and (not mark or mark_of(path, mark, kind=entry.get("kind")) == mark):
                return path, None
        url = _address(f'{org}/{model}', quote(rev, safe=""), name)
    else:
        url, name = src, unquote(urlsplit(src).path)
    for key in dict.fromkeys((None, mark)):
        path = _slot(src, rev, key) / _leaf(src)
        if path.resolve() != path:
            raise ValueError('Unsafe cache path. Check BENCH_CACHE and the file name.')
        if key != mark and path.exists() and _whole(path) and mark_of(path, mark, kind=entry.get("kind")) == mark:
            return path, None
    return path, None if path.is_dir() and _whole(path) else url

def _untouched(path):
    """Report files whose size changed after download and leave local edits intact."""
    for file, size in _arrived(path).items():
        if file.is_file() and file.stat().st_size != size:
            raise ValueError(f'{file} has {file.stat().st_size} bytes, {size} arrived. It was changed since. Move it away and try again.')

def renew(entry, named=()):
    """For a night, which has nobody to ask. A download that changed on this computer goes aside when it is not the listed content any more, and the
    next fetch brings it again. What changed stays as NAME.changed, which no cleaning takes. While such a file lies there, the next change is only reported.
    A path that somebody's own list names stays as it is."""
    said, named = [], [Path(n).expanduser().resolve() for n in named]
    for item in _entries(entry).values():
        src, wanted = item['from'], whole_pin(item)
        if not src.startswith(('https:', 'hf:')):
            continue
        slot = _slot(src, item.get('revision') or 'main', wanted)       # a copy under the name alone serves others too, and fetch passes it by when it is another content
        path = slot / _leaf(src)
        if not slot.is_dir() or path.resolve() != path or any(slot == p or slot in p.parents for p in named):
            continue
        with _lock(slot):
            told, came = _told(slot), _arrived(path)
            changed = [p for p in came if p.is_file() and not p.is_symlink() and not _ours(p, told)]
            if not changed or all(p.stat().st_size == came[p] for p in changed) and (not wanted or _holds(path, wanted, item.get('kind'))):
                continue
            aside = {p: slot / f"{p.relative_to(slot).as_posix().replace('/', '-')}.changed" for p in changed}
            if any(map(os.path.lexists, aside.values())):
                continue
            if path.is_dir():
                _remember(path, GONE)       # without all its files the folder is not the model
            for p, other in aside.items():
                publish(p, other)
                _remember(p, GONE)
                said.append(f'{p.name} changed after its download and is fetched again. The changed file stays as {slot.name}/{other.name}.')
    return said

def _holds(path, wanted, kind):
    try:
        return mark_of(path, wanted, kind=kind) == wanted
    except ValueError:      # a file that describes the others cannot be read any more
        return False

def _downloads(entry, root, url, info):
    src = entry['from']
    if not (src.startswith('hf:') and src.endswith('/')):
        parts = _parts(root.name)
        return {root.with_name(p): (url.replace(quote(root.name), quote(p)), entry.get('bytes') if len(parts) == 1 else None) for p in parts}
    org, model, sub = src[3:].split('/', 2)
    repo, rev = f'{org}/{model}', quote(entry.get('revision') or 'main', safe='')
    url = _address(repo, rev, sub, tree=True)
    files = {}
    while url:
        for item in json.loads(look(url, info=info)):
            name = item['path']
            if item['type'] == 'file' and (entry.get("kind") == "onnx" or not re.search(r'\.(md|png|jpe?g|gif|webp|svg|bmp|ico|tiff?|avif|heic)$', name, re.I)):
                path = root / name.removeprefix(sub)
                if not name.startswith(sub) or root not in path.parents or path.resolve() != path:
                    raise ValueError('Unsafe tree path. Check the repository.')
                files[path] = f'{HUB}/{repo}/resolve/{rev}/{quote(name)}', item.get('size')
        more = re.search(r'<([^>]+)>;\s*rel="next"', info['link'])
        url = urljoin(url, more[1]) if more else None
    names = {path.relative_to(root).as_posix() for path in files}
    if entry.get("kind") == "mlx" and GENAI in names:
        return {root / n: files[root / n] for n in names if "/" not in n and (n.endswith(".safetensors") or n in model_bits.MLX_SIDE_FILES)}
    if entry.get("kind") == "onnx":
        # Discovery already recorded each member of this revision. A handwritten line may have no aliases.
        prefix = f"rev:{repo}@{entry.get('revision')}/{sub}"
        wanted = {a[len(prefix):] for a in entry.get("also", []) if a.startswith(prefix) and a != prefix}
        if GENAI not in wanted:
            if GENAI not in names or not (decoder := genai_decoder(page(files[root / GENAI][0]), names)):
                raise ValueError(f"{src} needs genai_config.json and its decoder")
            graph = decoder["filename"]
            def size(n):
                return files[root / n][1]
            source = model_bits.HubFile(repo, sub + graph, rev, size(graph))
            body, beside, _ = genai_members(names, graph, source, size)
            wanted = set(body + beside)
        if missing := wanted - names:
            raise ValueError(f"{src} lacks {', '.join(sorted(missing))}")
        return {root / n: files[root / n] for n in wanted}
    return files

def needed(entry, details):
    missing = {}
    for item in _entries(entry).values():
        info = {}
        path, url = _locate(item, info)
        if not url:
            if not path.exists():       # nothing that is fetched would bring it back
                raise ValueError(f'{path} is not there. Put the file back, or name another one in this line.')
            continue
        _untouched(path)
        if path not in details:
            details[path] = _downloads(item, path, url, info), info
        files = details[path][0]
        left = {p: pair for p, pair in files.items() if not p.is_file() or pair[1] not in (None, p.stat().st_size)}
        if left and item.get('bytes') and len(_parts(path.name)) > 1:
            # One aggregate, but keep every destination so a companion cannot count it again.
            have = sum(offset_of(p, None) if p in left else p.stat().st_size for p in files)
            left = dict.fromkeys(left, (None, 0))
            left[next(iter(left))] = None, max(0, item['bytes'] - have)
        missing.update(left)
    return missing

def check_main(path, expected):
    """Today's lists pin one asset inside a bundle. Also hash the whole bundle for the new record."""
    meta = json.loads((path / 'metadata.json').read_bytes())
    assets = meta.get('assets') if isinstance(meta, dict) else None
    main = assets.get('main') if isinstance(assets, dict) else None
    if not isinstance(main, str) or not main or Path(main).is_absolute() or '..' in Path(main).parts:
        raise ValueError(f'{path}/metadata.json needs a relative assets.main')
    # See scripts/model_bits.py:1812-1828 for the PLE sidecar and the binary digest.
    extra = meta.get('auxiliary_assets')
    table = extra.get('per_layer_embeddings') if isinstance(extra, dict) else None
    if table and (not isinstance(table, str) or Path(table).name != table or not (path / table).is_file()):
        raise ValueError(f'{path} needs its per-layer embeddings')
    asset = path / main
    graph, digest = asset / 'main.mlirb', asset / 'main.hash'
    if graph.is_file():
        actual = _sum(graph)
        if actual != expected:
            raise ValueError(f'{asset} has main hash {actual}, expected {expected}')
    elif asset.suffix != '.aimodelc':
        raise ValueError(f'Missing {graph}')
    # A staged AOT compile retains only the original source digest.
    if digest.exists() or not graph.is_file():
        with digest.open('rb') as stream:
            if stream.read(33).hex() != expected:
                raise ValueError(f'{digest} does not match {expected}')


def _one(entry, told, details):
    src, mark, size, info = entry['from'], whole_pin(entry), entry.get('bytes'), {}
    path, remote = _locate(entry, info)
    if remote:
        _untouched(path)
        files, info = details[path] if path in details else (_downloads(entry, path, remote, info), info)
        def one(target):
            address, length = files[target]
            _download(address, target, mark if len(files) == 1 and target == path else None, length, info=info)
        if src.startswith('hf:') and src.endswith('/'):
            path.mkdir(parents=True, exist_ok=True)
            with ThreadPoolExecutor(4) as pool:
                try:
                    for job in [pool.submit(copy_context().run, one, p) for p in files]:
                        job.result()
                except BaseException:       # Cancel queued downloads on failure or interruption.
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
            _remember(path)
        else:
            for target in files:
                one(target)
    if (_root().resolve() / 'files') in path.parents:
        os.utime(path.parent)
    # The size of several files counts the weights alone, so there the mark decides.
    if size is not None and not path.is_dir() and len(_parts(path.name)) == 1 and path.stat().st_size != size:
        raise ValueError(f'{path} has the wrong size. Check bytes in files.jsonl.')
    if entry.get('mark_of') == 'main.mlirb':
        check_main(path, pin(entry)[7:])
    actual = mark_of(path, mark, kind=entry.get("kind"))
    _check(path, actual, mark)
    if not mark:
        told(f'{src.split("?")[0]} {actual}')
    if src.startswith('hf:') and not entry.get('revision'):
        told(f'{src} revision {info.get("commit") or "main"}')
    return path

def _entries(entry):
    return {'file': entry, **{k: {'from': v} for k, v in entry.get('with', {}).items() if k != 'file'}}

def _slots(item):
    # A pinned request may reuse the copy fetched under the name alone.
    src, rev = item['from'], item.get('revision') or 'main'
    if src.startswith(('https:', 'hf:')):
        return dict.fromkeys((_slot(src, rev), _slot(src, rev, whole_pin(item))))
    return ()

def fetch(entry, told=print, *, details=None):
    result = {}
    for k, item in _entries(entry).items():
        with contextlib.ExitStack() as locks:
            for slot in _slots(item):
                locks.enter_context(_lock(slot))
            result[k] = _one(item, told, details or {})
    return result

def _inventory(slot):
    return [p for p in slot.rglob('*') if p != slot / FETCHED and (p.is_symlink() or not p.is_dir())]

def _own(slot):
    """{path: bytes} of what this program can prove to be its own. The number alone, all that is known of a part whose writer was killed,
    proves nothing: a file made after it was deleted can have the same one."""
    told = _told(slot)
    return {slot / name: (slot / name).stat().st_size for name, stamp in told.items() if stamp and stamp[0] != 'part' and _ours(slot / name, told)}

def _clear(slot, announce=True):
    """Take away what is its own, and give the bytes."""
    told, own, freed, stuck, late = _told(slot), _own(slot), 0, set(), []
    for name in [n for n, stamp in told.items() if own and stamp is None and (slot / n).is_dir()]:
        del told[name]
        try:
            _remember(slot / name, GONE)        # a folder is not whole any more once a part of it goes
        except OSError:
            late.append(name)       # the disk is full: there is room once the files are gone
    for path, size in own.items():
        if not _ours(path, told):
            continue        # somebody replaced it while the others went
        try:
            path.unlink()
        except OSError as error:
            stuck.add(path)
            print(f'{path} stays. {error}')
            continue
        freed += size
        for folder in path.parents:
            if folder == slot:
                break
            with contextlib.suppress(OSError):
                folder.rmdir()
    for name in late:
        _remember(slot / name, GONE)
    if any(told.values()) and not any(os.path.lexists(slot / name) for name in told):
        single(slot / FETCHED).unlink()
        with contextlib.suppress(OSError):
            slot.rmdir()
    if rest := [p for p in _inventory(slot) if p not in stuck]:
        parts = ''.join(f' {p.name!r}' for p in rest if p.suffix == '.part')
        print(f'{slot} keeps {len(rest)} files that this program cannot prove to be its own.{parts} '
              'Check files with old, missing or changed stamps and delete unwanted copies by hand.')
    elif announce and not slot.exists():
        print(f'{slot.name} removed')
    return freed

def units(n):
    return f'{n / 1e9:.1f} GB' if n >= 1e8 else f'{n / 1e6:f}'.rstrip('0').rstrip('.') + ' MB'

def _complete(slot):
    """Reject the entire slot on a link, an unreadable directory or an unfinished or unmarked file. What renew() put aside stays where it is and is no reason."""
    if slot.resolve() != slot or not slot.is_dir(): return
    own = _own(slot)
    if not any(own.values()): return
    def contents(folder):
        for path in folder.iterdir():
            if path.is_symlink() or path.resolve() != path: raise ValueError
            if path.is_dir(): yield from contents(path)
            elif path != slot / FETCHED: yield single(path)
    if {p for p in contents(slot) if p.parent != slot or p.suffix != '.changed'} != own.keys() or any(p.name.endswith('.part') for p in own): return
    return own

def _offered(item, slot, own):
    """One request. If one page cannot account for the whole download, keep it."""
    src = item['from']
    if src.startswith('hf:'):
        org, model, name = src[3:].split('/', 2)
        url = _address(f'{org}/{model}', quote(item.get('revision') or 'main', safe=''), name, tree=src.endswith('/'))
        if src.endswith('/'):
            folder = slot / (Path(name).name or 'model')
            if not folder.is_dir() or not _whole(folder) or any(folder not in p.parents for p in own): return False
            tree = json.loads(look(url, attempts=1))
            sizes = {f['path']: f['size'] for f in tree if f['type'] == 'file'}
            return all(sizes.get(name + p.relative_to(folder).as_posix()) == n for p,n in own.items())
    else:
        url, name = src, unquote(urlsplit(src).path)
    path = slot / (Path(name).name or 'model')
    return own.keys() == {path} and _whole(path) and look(url, head=True, attempts=1) == own[path]

def make_room(missing, entries, needed, named, answers):
    """Keep the locks from selection through removal. Nothing goes unless enough can go."""
    root = _root().absolute() / 'files'
    if root.resolve() != root or not root.is_dir(): return
    protected = {slot for f in needed for item in _entries(f).values() for slot in _slots(item)}
    for name in named:
        path = Path(name).expanduser()
        for p in (path.absolute(), path.resolve()):
            if p == root or p in root.parents: return
            if root in p.parents: protected.add(root / p.relative_to(root).parts[0])
    known = {slot:item for f in entries for item in _entries(f).values() for slot in _slots(item)}
    slots = [p for p in root.iterdir() if p in known and p not in protected and not p.is_symlink() and p.resolve() == p]
    chosen, total = {}, 0
    with hold_all(), contextlib.ExitStack() as locks:
        for slot in sorted(slots, key=os.path.getmtime):
            try:
                with contextlib.ExitStack() as lock:
                    lock.enter_context(_lock(slot, 0))
                    own = _complete(slot)
                    if not own or slot.stat().st_dev != root.parent.stat().st_dev: continue
                    if slot not in answers:
                        answers[slot] = None
                        if _offered(known[slot], slot, own): answers[slot] = own
                    if answers[slot] != own: continue
                    locks.enter_context(lock.pop_all())
                    chosen[slot] = own
                    total += sum(own.values())
                    if total >= missing: break
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, http.client.HTTPException):
                continue
        if total < missing or any(_complete(p) != own for p,own in chosen.items()): return
        removed = {p.name:_clear(p, announce=False) for p in chosen}
        return f"Removed {', '.join(k for k,n in removed.items() if n)} ({units(sum(removed.values()))})"

def main():
    from read_lists import read
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ids', nargs='+', help='fetch by list ID (python3 next/fetch.py ID), show the cache '
                        '(python3 next/fetch.py list) or remove old files (python3 next/fetch.py clean)')
    parser.add_argument('--dry-run', action='store_true', help='show what clean would remove without changing the cache')
    parser.add_argument('--keep-gb', type=float, default=50, help='keep up to this many GB (default: 50)')
    args = parser.parse_args()
    if args.dry_run and args.ids[0] != 'clean': parser.error('Use --dry-run with clean.')
    try:
        lists = read()
    except ValueError as error:
        parser.error(str(error))
    if args.ids[0] in ('list', 'clean'):
        users = [(key, _slot(e['from'], e.get('revision') or 'main', e.get('mark')))
                 for key, entry in lists['files'].items() for e in _entries(entry).values()]
        root = _root().resolve() / 'files'
        slots = (p for p in root.glob('*') if p.is_dir() and p.resolve() == p and re.search('-[0-9a-f]{16}$', p.name))
        rows = []
        for p in sorted(slots, key=os.path.getmtime):
            with contextlib.suppress(FileNotFoundError):
                try:
                    n = sum(_own(p).values())
                except ValueError:      # its note is a link, and the cleaning says so
                    n = 0
                rows.append((p, n, sum(f.lstat().st_size for f in _inventory(p)) - n))
        total = left = sum(n for p, n, rest in rows)
        for p, n, rest in rows:
            remove = args.dry_run and n and left > args.keep_gb * 1e9
            left -= n if remove else 0
            ids = ' '.join(key for key, slot in users if p == slot)
            print(ids or '-', units(n), 'would remove' if remove else 'in', p.name, n, 'bytes',
                  *([f'and {rest} bytes the cache cannot verify as its own'] if rest else []), flush=True)
        programs, size = root.with_name('releases'), 0
        for top in programs.glob('id-*'):
            for place, _, names in os.walk(top):
                for name in names:
                    with contextlib.suppress(OSError):      # an installation is under way
                        size += os.lstat(os.path.join(place, name)).st_size
        if size:
            print(units(size), f'{programs} {size} bytes of programs. Delete old ones by hand.')
        print(f'Total {units(total + size)}' if rows or size else f'The cache at {root.parent} is empty. Total 0 MB')
        if args.ids[0] == 'list' or args.dry_run:
            return
        try:
            with hold_all():
                for p, n, rest in rows:
                    if not args.keep_gb or total > args.keep_gb * 1e9:
                        try:
                            with _lock(p, 0):
                                total -= _clear(p)
                        except sqlite3.Error:
                            print(f'{p} is in use. Retry after the download.')
                        except (ValueError, OSError) as error:
                            print(f'{p} stays. {error}')
        except (ValueError, OSError) as error:      # also a lock that belongs to another account
            sys.exit(str(error))
        if total > args.keep_gb * 1e9:
            print(f'{total - round(args.keep_gb * 1e9)} bytes more than asked are still there.')
        return
    try:
        with hold_all():        # a file that is measured now is not replaced; a run that starts later waits for this one's files
            pass
    except (ValueError, OSError) as error:
        sys.exit(str(error))
    for key in args.ids:
        try:
            print(*fetch(lists['files'][key]).values(), sep='\n')
        except KeyError:
            parser.error(f'Unknown ID or missing field for {key}. Check files.jsonl.')
        except (ValueError, OSError, sqlite3.Error, KeyboardInterrupt) as e:
            sys.exit(f'{lists.where("files", key)} {e}' + ('' if 'python3 next/' in str(e) else f' Retry python3 next/fetch.py {join([key])}'))

if __name__ == '__main__': main()
