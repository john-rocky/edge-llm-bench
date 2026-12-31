"""Find releases and keep checked programs in BENCH_CACHE."""
import argparse, hashlib, http.client, json, os, platform, re
import shutil, stat, subprocess, sys, tarfile, tempfile, zipfile
from collections import namedtuple
from contextvars import ContextVar
from contextlib import contextmanager, suppress
from functools import lru_cache
from threading import Thread
from time import localtime, monotonic, strftime, time
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

if __package__:
    from . import engines, fetch as fetch_file
    from .places import locked, publish, replace_note, single
    from .read_lists import release_text
else:
    import engines, fetch as fetch_file
    from places import locked, publish, replace_note, single
    from read_lists import release_text

Release = namedtuple("Release", "name order day early there", defaults=(True,))      # there: its files for the platform that was asked for

def platform_here():
    system = {"Darwin": "mac", "Windows": "windows", "Linux": "linux"}.get(platform.system(), sys.platform)
    cpu = platform.machine().lower()
    return system + "-" + {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(cpu, cpu)

def cache():
    return Path(os.getenv("BENCH_CACHE", "~/.cache/edge-llm-bench")).expanduser().resolve()

def used_up(error):
    """GitHub gives an address without a key 60 answers an hour; a whole office can share one address."""
    told = getattr(error, "headers", None) or {}
    if getattr(error, "code", None) in (403, 429) and told.get("X-RateLimit-Remaining") == "0":
        at = strftime("%H:%M", localtime(int(told.get("X-RateLimit-Reset") or 0)))
        return f"GitHub gives this address no more answers until {at}. With a key in GITHUB_TOKEN it gives more"

def unlinked(path):
    if path.resolve() != path:
        raise ValueError(f"{path} contains a link. Move it away and retry.")
    return path

def keep(path, answer):
    with suppress(OSError, ValueError):
        unlinked(path.parent).mkdir(parents=True, exist_ok=True)
        replace_note(path, json.dumps(answer))

def request(url, target=None, part=None):
    """The answer of an address, or its digest with the file in target. part names the file when a download limit stops it."""
    req = Request(url)
    kept = cache() / "answers" / (hashlib.sha256(url.encode()).hexdigest()[:16] + ".json")
    why = f"Cannot read {url} after three tries. Check the network or file"
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        req.add_unredirected_header("Authorization", "Bearer " + token)
    for attempt in range(3):
        try:
            with urlopen(req, timeout=30) as response:
                if target is None:
                    answer = json.load(response)
                    if url.startswith("https:"): keep(kept, answer)
                    return answer
                digest = hashlib.sha256()
                with target.with_name(target.name + "." + str(attempt)).open("xb") as out:
                    while chunk := fetch_file.read_block(response, part, out.tell()):
                        digest.update(chunk)
                        out.write(chunk)
                    if out.tell() != int(response.headers.get("Content-Length", out.tell())):
                        continue
                publish(Path(out.name), target)
                return digest.hexdigest()
        except fetch_file.Exhausted:
            raise
        except (OSError, http.client.HTTPException, ValueError) as error:
            if getattr(error, "code", None) == 404 and target is None and "/tags/" in url:
                return None
            if full := used_up(error):
                why = full
                break
    # The last answer stands in for a week: what is here can then be measured without the network.
    if target is None and unlinked(kept).is_file() and time() - kept.stat().st_mtime < 7 * 86400:
        print(f"{why}. Its answer of {strftime('%Y-%m-%d %H:%M', localtime(kept.stat().st_mtime))} is used", file=sys.stderr)
        return json.loads(kept.read_text(encoding="utf-8"))
    raise ValueError(why)

def github(rows):
    for r in rows:
        day = r.get("published_at") or r.get("created_at")
        assets = [(a["name"], a.get("browser_download_url", ""), a.get("digest"), a.get("size"))
                  for a in r.get("assets", []) if a.get("state", "uploaded") == "uploaded"]
        yield r["tag_name"], day, r.get("draft") or r.get("prerelease"), assets

def pypi(page):
    for name, files in page["releases"].items():
        live = [f for f in files if not f.get("yanked")]
        if live:
            day = min(f.get("upload_time_iso_8601") or f.get("upload_time", "") for f in live)
            yield name, day, False, [(f["filename"], f["url"], f.get("digests", {}).get("sha256"), f.get("size")) for f in live]

SOURCES = {"github": ("https://api.github.com/repos/{}/releases", github),
           "pypi": ("https://pypi.org/pypi/{}/json", pypi),
           "file": ("file:{}", github), "https": ("https:{}", github)}

def describe(name, day=None, early=False):
    base = re.split(r"rc|beta|dev|nightly|preview|alpha|(?<=\d)[ab](?=\d)", name, maxsplit=1, flags=re.I)[0]
    return Release(name, list(map(int, re.findall(r"\d+", base))) or None,
                   day and day[:10], bool(early or base != name))

def source(entry):
    value = entry["releases"]
    return {"from": value} if isinstance(value, str) else value

_pages = ContextVar("release pages", default=None)

@contextmanager
def one_run():
    # Keep the publisher's answers from selection through installation, even for an older tag.
    token = _pages.set(lru_cache(None)(request))
    try:
        yield
    finally:
        _pages.reset(token)

def catalog(entry, name=None):
    page_of = _pages.get() or request
    spec = source(entry)
    kind, _, address = spec["from"].partition(":")
    if kind not in SOURCES: raise ValueError("Use github:, pypi:, file: or https: for releases")
    template, parse = SOURCES[kind]
    url, names, found = template.format(address), re.compile(spec.get("names", ".*")), {}
    def take(rows):
        for tag, day, early, files in parse(rows):
            if match := names.fullmatch(tag):
                key = match[1] if names.groups else tag
                # One release can stand under several tags, one for each platform.
                found[key] = describe(key, day, early), found.get(key, (None, []))[1] + files
        return len(rows)
    if kind != "github":
        take(page_of(url))
        return found
    page, full = 1, take(page_of(url + "?per_page=100")) == 100
    if name and not spelled(name, found) and not names.groups:
        if row := page_of(url + "/tags/" + quote(name, safe="")):
            take([row])
    # A release inside a longer tag cannot be asked for by its tag.
    while name and name not in found and names.groups and full:
        page += 1
        full = take(page_of(f"{url}?per_page=100&page={page}")) == 100
    return found

def spelled(name, names):
    """The name as its publisher writes it: 0.21.0 and v0.21.0 are one release."""
    return next((n for n in names if release_text(n) == release_text(name)), None)

def named(entry, name):
    page = catalog(entry, name)
    return page[key][0] if (key := spelled(name, page)) else None

def ordered(page):
    return sorted((r for r, _ in page.values()), key=lambda r: (r.order or [], r.day or ""), reverse=True)

def there(entry, name, files, platform, builds=(None,)):
    """Whether a release has its archives for a platform. Many publishers name a release first and add its files later."""
    for build in builds:
        spec = engines.on(entry, platform, build)["programs"][platform]
        try:
            if "archive" in spec: archives(spec, name, files)
        except ValueError:
            return False
    return True

def known(entry, limit=10, platform=None, builds=(None,)):
    if "releases" in entry:
        page = catalog(entry)
        return [r._replace(there=platform is None or there(entry, r.name, page[r.name][1], platform, builds)) for r in ordered(page)[:limit]]
    spec = entry.get("programs", {}).get(platform_here())
    if spec is None or "version" not in entry: return []       # nobody here can ask it
    path = Path(spec["program"]).expanduser().absolute()
    return [describe(word(entry, path, path.parent, spec))][:limit]

def newest(page, entry=None, platform=None, builds=(None,)):
    """The newest final release that has its files for the platform. If none has, the newest: what it lacks is then said by its name."""
    final = [r.name for r in ordered(page) if not r.early or entry and source(entry).get("early") is True]
    if not final: raise ValueError("No final release. Name a release explicitly")
    return next((name for name in final if platform is None or there(entry, name, page[name][1], platform, builds)), final[0])

def same(name, said):
    """Whether a program that says this is the release of that name. A program can leave out the letter before a build number: 13368."""
    return release_text(name) == release_text(said) or re.sub(r"^[a-zA-Z](?=\d+$)", "", str(name)) == said

def version(name):
    return re.sub(r"^[a-zA-Z](?=\d)", "", name)

def names_of(spec, name):
    """The archives of a release: the program's first, then those with libraries that it loads."""
    wanted = spec["archive"] if isinstance(spec["archive"], list) else [spec["archive"]]
    return [one.format(release=name, version=version(name)) for one in wanted]

def archives_of(entry, name, platform, build=None):
    return names_of(engines.on(entry, platform, build)["programs"][platform], name)

def archives(spec, name, files):
    found = []
    for pattern in names_of(spec, name):
        regex = ".*".join(map(re.escape, pattern.split("*")))
        matches = [f for f in files if re.fullmatch(regex, f[0])]
        if len(matches) != 1:
            why = "not there yet" if not matches else "matches more than one archive"
            raise ValueError(f"{name} archive {pattern} {why}. Found {', '.join(f[0] for f in files) or 'none'}")
        found += matches
    return found

def reserved(part):
    """A name that Windows keeps for itself, such as NUL. Python 3.13 has a new way to ask, and 3.15 only that one."""
    ask = getattr(os.path, "isreserved", None)
    return ask(part) if ask else Path(part).is_reserved()

def safe(name):
    return (name and not name.startswith("/") and ":" not in name and "\\" not in name
            and not (os.name == "nt" and any(p.endswith((" ", ".")) or reserved(p)
                     for p in name.split("/") if p not in (".", ".."))))

def unpack(path, folder):
    zipped, folder, links = zipfile.is_zipfile(path), folder.resolve(), []
    with zipfile.ZipFile(path) if zipped else tarfile.open(path, "r:gz") as packed:
        for m in packed.infolist() if zipped else packed:
            if zipped:
                name, mode = m.filename, m.external_attr >> 16
                link = packed.read(m).decode("utf-8") if stat.S_ISLNK(mode) else None
                directory, plain = m.is_dir(), stat.S_IFMT(mode) in (0, stat.S_IFREG)
            else:
                name, mode = m.name, m.mode
                link = m.linkname if m.issym() or m.islnk() else None
                directory, plain = m.isdir(), m.isfile()
            if not safe(name) or ".." in name.split("/") or not (safe(link) if link is not None else plain or directory):
                raise ValueError(f"Unsafe archive member {name!r}. Choose another archive")
            dest = folder / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if link is not None:
                links.append((dest, link, not zipped and m.islnk()))
            elif directory:
                dest.mkdir(exist_ok=True)
            else:
                with (packed.open if zipped else packed.extractfile)(m) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
                dest.chmod(0o644 | mode & 0o111)
    # Never write through a link. Each pass adds only links to existing members.
    while links:
        pending = []
        for dest, link, hard in links:
            target = folder if hard else dest.parent
            for part in Path(link).parts:
                if part == ".." and target.resolve() == folder:
                    raise ValueError(f"Unsafe archive link {link!r}. Choose another archive")
                target /= part
            if not target.exists():
                pending.append((dest, link, hard))
                continue
            real = target.resolve()
            if dest.exists() or real in dest.parents or not real.is_relative_to(folder) or hard and real.is_dir():
                raise ValueError(f"Unsafe archive link {dest} -> {link}. Choose another archive")
            try:
                relative = os.path.relpath(target.parent.resolve() / target.name, dest.parent)
                if hard: os.link(real, dest)
                else: dest.symlink_to(relative, real.is_dir())
            except OSError:
                (shutil.copytree if real.is_dir() else shutil.copy2)(real, dest)
        if len(pending) == len(links):
            raise ValueError(f"Unsafe archive link to {pending[0][1]!r}. Check for missing targets or cycles")
        links = pending

def script(folder, name):
    if os.name != "nt": return folder / "bin" / name
    return folder / "Scripts" / (name if name.endswith(".exe") else name + ".exe")

def program(spec, folder):
    return script(folder, spec["program"]) if "python" in spec else folder / spec["program"]

def slot(entry, name, platform):
    build = entry["programs"][platform].get("build")
    return (cache() / "releases" / ("id-" + quote(entry["id"], safe="")) / (platform + ("+" + quote(build, safe="") if build else ""))
            / ("tag-" + quote(name, safe="")))

class BadRelease(ValueError):
    """Only count failures after download."""

def pythons():
    """The Python that runs this, then the others of this computer: a package can ask for a newer one."""
    yield [sys.executable]
    launcher = shutil.which("py") if os.name == "nt" else None
    for minor in range(10, 20):
        if minor == sys.version_info.minor: continue
        if path := shutil.which(f"python3.{minor}"): yield [path]
        elif launcher: yield [launcher, f"-3.{minor}"]

def marked(folder, mark):
    return folder.is_dir() and single(folder / mark).is_file() and (folder / mark).read_bytes() == str(folder.stat().st_ino).encode()

def set_aside(folder):
    """Out of the way in one step and whole. What a person put into it stays, and a cut leaves no half of it that nobody can tell."""
    other = Path(tempfile.mkdtemp(prefix="old-", dir=folder.parent)) / folder.name
    return folder.rename(other)

def drop(folder):
    """An installation that this very call began."""
    if marked(folder, ".installing"):
        shutil.rmtree(set_aside(folder).parent)

def reserve(folder):
    unlinked(folder).mkdir()
    with (folder / ".installing").open("xb") as out:
        out.write(str(folder.stat().st_ino).encode())

def packaged(package, folder, home):
    """Install a Python package into an environment of its own, with the first Python that it takes."""
    log, told = home / "pip.log", []
    # Scripts remember the absolute path of their interpreter.
    command = [script(folder, "python"), "-m", "pip", "install", "--retries", "2", "--timeout", "30", package]
    for python in pythons():
        reserve(folder)
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:
            try:
                for args in [*python, "-m", "venv", folder], command:
                    made = args is command
                    subprocess.run(args, check=True, stdout=out, stderr=subprocess.STDOUT)
                out.seek(0)
                replace_note(log, out.read())
                print(f"{package} installed with {python[0]}. See {log}", file=sys.stderr)
                return
            except (OSError, subprocess.CalledProcessError): pass
            out.seek(0)
            said = out.read()
        drop(folder)
        told.append(f"\n{' '.join(map(str, python))}:\n{said}" if told else said)
        # Without a network another Python changes nothing.
        if made and not re.search("Requires-Python|requires a different Python|No matching distribution", said) or "Retrying" in said: break
    replace_note(log, "".join(told))
    first = told[0]
    print(*first.splitlines()[-10:], sep="\n", file=sys.stderr)
    asks = re.search(re.escape(package.partition("==")[2]) + r" Requires-Python ([^;\s]+)|requires a different Python: \S+ not in '([^']+)'", first)
    why = f". It asks for Python {asks[1] or asks[2]}, this is {platform.python_version()}, and no other Python here takes it" if asks else ""
    raise ValueError(f"Cannot install {package}{why}. See {log}")

def install(entry, spec, name, home, files, stage):
    folder = home / "program"
    if "python" not in spec:
        wanted, pin, sums = archives(spec, name, files), home / "sha256", []
        package = wanted[0][0]
        for n, (part, url, digest, _) in enumerate(wanted):
            if not (url.startswith("https://") or url.startswith("file:") and source(entry)["from"].startswith("file:")):
                raise ValueError("Use an HTTPS archive URL")
            packed, own = stage / f"archive{n}", stage / f"files{n}"
            sums.append(request(url, packed, Path(part)))
            if digest and sums[n] != digest.lower().removeprefix("sha256:"):
                raise BadRelease(f"Wrong SHA-256 for {part}")
            if not digest: print(f"{part}:1: no SHA-256. Keeping {sums[n]}", file=sys.stderr)
            try: unpack(packed, own)
            except (ValueError, tarfile.TarError, zipfile.BadZipFile, EOFError) as error:
                raise BadRelease(f"{part} cannot be unpacked. {error}") from None
            roots = list(own.iterdir()) if own.is_dir() else []
            if len(roots) == 1 and roots[0].is_dir() and (n or not program(spec, own).is_file()):
                own = roots[0]
            if n == 0:
                fresh = own
                continue
            for path in own.iterdir():      # libraries stand beside the program
                target = program(spec, fresh).parent / path.name
                if target.exists(): raise BadRelease(f"{part} and {package} both hold {path.name}")
                path.rename(target)
        actual = "\n".join(sums)
        if pin.exists() and pin.read_text(encoding="utf-8") != actual:
            raise BadRelease(f"{package} changed since the first fetch")
    # Before the try: from there on, whatever is marked as unfinished was begun by this call and may be deleted.
    if marked(unlinked(folder), ".installing"):
        print(f"{set_aside(folder)} was cut off. Delete it by hand if nothing in it is yours", file=sys.stderr)
    try:
        if "python" in spec:
            package = spec["python"] + "==" + version(name)
            packaged(package, folder, home)
        else:
            reserve(folder)
            for item in fresh.iterdir():
                if item.name in (".ready", ".installing"): raise BadRelease(f"{package} holds {item.name}")
                item.rename(folder / item.name)
        if not program(spec, folder).is_file(): raise BadRelease(f"{package} lacks {spec['program']}")
        if "python" not in spec and not pin.exists():
            replace_note(pin, actual)
        publish(folder / ".installing", folder / ".ready")
    finally:
        drop(folder)

@contextmanager
def attempt(entry, home, name, again=False):
    folder = unlinked(home / "program")
    with locked(home / "tries") as tries:
        for note in (home / "pip.log", home / "sha256", folder / ".ready", folder / ".installing"):
            single(note)
        if folder.exists() and not (folder / ".ready").is_file() and not marked(folder, ".installing"):
            raise ValueError(f"{folder} is occupied. Move it away and retry.")
        count = tries.read(4)
        if count.strip(b"."):
            raise ValueError(f"{home / 'tries'} is not a retry count. Move it away and retry.")
        if again: tries.truncate(0)
        advice = f"Stopped after three attempts at {name}. Try python3 next/releases.py fetch {entry['id']} {name} --again"
        there, _, build = home.parent.name.partition("+")
        if there != platform_here(): advice += f" --platform {there}"
        if build: advice += f" --build {unquote(build)}"
        if not again and len(count) >= 3: raise ValueError(advice)
        try:
            yield
        except BadRelease as error:
            if marked(folder, ".ready"):
                (home / "sha256").unlink(missing_ok=True)
                print(f"{set_aside(folder)} does not work. Delete it by hand if nothing in it is yours", file=sys.stderr)
            tries.write(b".")
            if tries.tell() >= 3: raise ValueError(f"{error}. {advice}") from None
            raise

def needed(entry, name, platform):
    spec = entry["programs"][platform]
    if "archive" not in spec and "python" not in spec:
        return {}
    name = name or newest(catalog(entry), entry, platform)
    home = slot(entry, name, platform)
    if (home / "program" / ".ready").is_file():
        return {}
    page = catalog(entry, name)
    key = spelled(name, page)
    if not key or not there(entry, key, page[key][1], platform):
        latest = next((r.name for r in ordered(page) if (not r.early or source(entry).get("early"))
                       and there(entry, r.name, page[r.name][1], platform)), None)
        tip = f"Try --release {latest}" if latest else "Try another --runtime"
        what = f"{build} build" if (build := spec.get("build")) else "files"
        raise ValueError(f"{name} has no {what} for {platform}. {tip}.")
    if "python" in spec:      # pip chooses the dependencies only during installation
        return {home / spec["python"]: (None, None)}
    return {home / part: (url, size) for part, url, _, size in archives(spec, key, page[key][1])}

def fetch(entry, release, platform, again=False):
    if platform not in entry["programs"]:
        raise ValueError(f"No program for {platform}. Choose from {', '.join(entry['programs'])}")
    spec = entry["programs"][platform]
    if "python" in spec and platform != platform_here():
        raise ValueError(f"A Python package is installed on the machine that runs it. Run this command on {platform}")
    path = Path(spec["program"])
    if path.is_absolute(): return path.parent
    if ".." in path.parts: raise ValueError("Use a program path inside the archive")
    page = catalog(entry) if release is None else None
    name = newest(page, entry, platform) if release is None else getattr(release, "name", release)
    names = re.compile(source(entry).get("names", ".*"))
    if not names.groups and not names.fullmatch(name):
        other = next((n for n in (release_text(name), "v" + name) if names.fullmatch(n)), None)
        if other is None: raise ValueError(f"No release named {name}")
        name = other
    home = slot(entry, name, platform)
    unlinked(home).mkdir(parents=True, exist_ok=True)
    folder = home / "program"
    with attempt(entry, home, name, again):
        if again: (folder / ".said").unlink(missing_ok=True)       # it may have broken since its first start
        if (folder / ".ready").is_file(): return folder
        page = page or catalog(entry, name)
        if not (key := spelled(name, page)): raise ValueError(f"No release named {name}")
        with tempfile.TemporaryDirectory(dir=home) as temp:
            install(entry, spec, key, home, page[key][1], Path(temp))
        return folder

def word(entry, path, folder, spec):
    values = dict(program=str(path), folder=str(folder))
    args = [s.format(**values) for s in entry["version"]["run"]]
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    env.update({k: v.format(**values) for k, v in spec.get("environment", {}).items()})
    try:
        out = subprocess.check_output(args, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                      timeout=30, env=env, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        advice = ("If trusted, use Open Anyway in System Settings > Privacy & Security"
                  if platform_here().startswith("mac-") else "Check permissions and libraries")
        raise BadRelease(f"Cannot start {path}. {advice}") from None
    found = re.findall(entry["version"]["read"], out, re.M)
    if not found: raise BadRelease(f"No version from {path}. Check version.read")
    return found[-1]

def program_of(entry, folder, platform):
    spec = entry["programs"][platform]
    path = program(spec, folder)
    if platform != platform_here():
        print(f"{path}:1: Check the version on {platform} itself", file=sys.stderr)
        return path
    if "version" not in entry: return path
    if Path(spec["program"]).is_absolute():
        word(entry, path, folder, spec)
        return path
    name = unquote(folder.parent.name.removeprefix("tag-"))
    if folder != slot(entry, name, platform) / "program": raise ValueError("Use the folder returned by fetch")
    # Asked once for each copy: started before every launch, a program would find its files in memory, and one without a version would not.
    asked = folder / ".said"
    if asked.is_file() and path.is_file(): return path
    with attempt(entry, folder.parent, name):
        said = word(entry, path, folder, spec)
        if not same(name, said): raise BadRelease(f"{path} says {said}, expected {name}")
    asked.write_text(said, encoding="utf-8")
    return path

def mark(path, folder, own=False):
    """One digest for what runs: the program and its libraries, or what a package installed. Those of a package are read as well, so that
    the first launch benefits from caching. Check local file metadata before each launch in case a build changed."""
    stats = sorted((p, p.stat()) for p in {path, *libraries(path.parent.iterdir())}) if own else ()
    return digest(path, folder, own, tuple((p, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino) for p, s in stats))

def libraries(paths):
    return {p for p in paths if re.search(r"\.(so[.\d]*|dylib|dll|metallib)$", p.name) and p.is_file()}

@lru_cache(maxsize=None)
def digest(path, folder, own, _):
    files = libraries(path.parent.iterdir() if own else folder.rglob("*"))
    digests = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in {path, *files}}
    lists = [] if own else sorted(folder.rglob("*.dist-info/RECORD"))
    if lists:       # scripts hold the path of this folder, so their digests differ from place to place
        lines = [line for p in lists for line in p.read_text(encoding="utf-8").splitlines() if not line.startswith(("..", "/"))]
    else:
        lines = [f"{p.relative_to(path.parent if own else folder).as_posix()},{digest}" for p, digest in digests.items()]
    return "sha256:" + hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()

def check(entries, platform):
    # A stalled resolver can outlive the socket timeout.
    deadline, jobs, results = monotonic() + 55, iter(entries.items()), {}
    def worker():
        for key, entry in jobs:
            if monotonic() >= deadline: return
            try:
                if "releases" not in entry:
                    results[key] = (known(entry)[0].name, "local")
                    continue
                page = catalog(entry)
                name = newest(page, entry)
                spec, assets = entry.get("programs", {}).get(platform, {}), []
                for build in dict.fromkeys([spec.get("build"), *spec.get("builds", {})]):
                    own = engines.on(entry, platform, build)["programs"].get(platform, {})
                    assets += [found[0] for found in archives(own, name, page[name][1])] if "archive" in own else [own.get("python", f"no program for {platform} in this release")]
                results[key] = (name, platform, ", ".join(assets))
            except Exception as error:
                results[key] = error
    threads = [Thread(target=worker, daemon=True) for _ in range(min(4, len(entries)))]
    for t in threads: t.start()
    for t in threads: t.join(max(0, deadline - monotonic()))
    return results

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    ask, show, get = (commands.add_parser(name) for name in ("check", "list", "fetch"))
    show.add_argument("runtime")
    get.add_argument("runtime")
    get.add_argument("release", nargs="?")
    get.add_argument("--again", action="store_true")
    get.add_argument("--build", help="the program of this build of the release (default: the platform's own)")
    for one in (ask, show, get): one.add_argument("--platform", default=platform_here())
    args = parser.parse_args()
    import read_lists
    try:
        book = read_lists.read()
    except ValueError as error:
        parser.error(str(error))
    listed = book.get("runtimes", {})
    # Each platform can have a source, a version rule and an archive of its own.
    entries = {key: engines.on(entry, args.platform) for key, entry in listed.items()}
    for fault in book.faults: print(fault, file=sys.stderr)
    failed = bool(book.faults)
    if args.command != "check" and args.runtime not in entries:
        print(f"runtimes.jsonl:1: Unknown runtime {args.runtime}. Try python3 next/releases.py check", file=sys.stderr)
        return 1
    if args.command == "check":
        if sys.stdout.isatty():
            print("Engine  Release  Platform  Program")
        results = check({k: e for k, e in entries.items() if e.get("runner") != "matrix"}, args.platform)
    for key in entries if args.command == "check" else [args.runtime]:
        try:
            entry = entries[key]
            if args.command == "fetch":
                entry = engines.on(listed[key], args.platform, args.build)
                folder = fetch(entry, args.release, args.platform, args.again)
                print(program_of(entry, folder, args.platform))
            elif entry.get("runner") == "matrix":
                print(key, "is measured by ./bench matrix. It cannot be measured here.")
            elif args.command == "list":
                for r in known(entry, None):
                    every = [(p, engines.on(listed[key], p, build)) for p, spec in listed[key].get("programs", {}).items()
                             for build in dict.fromkeys([spec.get("build"), *spec.get("builds", {})])]
                    here = [slot(e, r.name, p).parent.name for p, e in every if (slot(e, r.name, p) / "program/.ready").is_file()]
                    print(key, r.name, r.day or "", "early" if r.early else "", "fetched " + " ".join(here) if here else "")
            else:
                result = results.get(key, TimeoutError("Source timed out"))
                if isinstance(result, Exception): raise result
                print(key, *result)
        except Exception as error:
            where = book.where("runtimes", key)
            hint = "" if "--again" in str(error) else f". Try python3 next/releases.py list {key}"
            print(f"{where}: {key} {error}{hint}", file=sys.stderr)
            failed = True
    return int(failed)

if __name__ == "__main__":
    sys.exit(main())
