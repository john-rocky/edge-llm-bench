"""Find releases and keep checked programs in BENCH_CACHE."""
import argparse, hashlib, http.client, json, os, platform, re
import shutil, stat, subprocess, sys, tarfile, tempfile, zipfile
from collections import namedtuple
from contextvars import ContextVar
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from importlib.metadata import distributions
from threading import Thread
from time import localtime, monotonic, strftime, time
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

if __package__:
    from . import engines, fetch as fetch_file, read_lists
    from .places import locked, publish, replace_note, single
    from .read_lists import release_text
else:
    import engines, fetch as fetch_file, read_lists
    from places import locked, publish, replace_note, single
    from read_lists import release_text

Release = namedtuple("Release", "name order day early there display_day why notes packages",
                     defaults=(True, None, None, (), None))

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

class Page(dict):
    """The time we asked and the time PyPI answered, when supplied."""
    date = None

class Unreachable(ValueError):
    """No reply from the package index."""

def request(url, target=None, part=None, fresh=False):
    """The answer of an address, or its digest with the file in target. part names the file when a download limit stops it."""
    req = Request(url)
    kept = cache() / "answers" / (hashlib.sha256(url.encode()).hexdigest()[:16] + ".json")
    why = f"Cannot read {url} after three tries. Check the network or file"
    failure = ValueError
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        req.add_unredirected_header("Authorization", "Bearer " + token)
    for attempt in range(3):
        try:
            with urlopen(req, timeout=30) as response:
                if target is None:
                    if fresh:
                        headers = getattr(response, "headers", {})
                        data = response.read()
                        if len(data) != int(headers.get("Content-Length", len(data))):
                            raise ValueError("incomplete reply")
                        answer = json.loads(data)
                        if isinstance(answer, dict):
                            answer = Page(answer)
                            answer.date = headers.get("Date")
                        return answer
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
            if fresh:
                why = f"Cannot read {url} after three tries ({error}). Check the network and try again"
                failure = Unreachable if isinstance(error, (OSError, http.client.HTTPException)) else ValueError
            if full := used_up(error):
                why = full
                break
    # The last answer stands in for a week: what is here can then be measured without the network.
    if not fresh and target is None and unlinked(kept).is_file() and time() - kept.stat().st_mtime < 7 * 86400:
        print(f"{why}. Its answer of {strftime('%Y-%m-%d %H:%M', localtime(kept.stat().st_mtime))} is used", file=sys.stderr)
        return json.loads(kept.read_text(encoding="utf-8"))
    raise failure(why)

def github(rows):
    for r in rows:
        day = r.get("published_at") or r.get("created_at")
        assets = [(a["name"], a.get("browser_download_url", ""), a.get("digest"), a.get("size"))
                  for a in r.get("assets", []) if a.get("state", "uploaded") == "uploaded"]
        yield r["tag_name"], day, r.get("draft") or r.get("prerelease"), assets

def uploaded(files):
    """A later withdrawal cannot change the time of the first file."""
    def utc(f):
        text = f.get("upload_time_iso_8601") or f["upload_time"]
        if not re.match(r"\d{4}-\d\d-\d\d[T ]\d\d", text): raise ValueError
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
    return min(map(utc, files))

def package_page(name):
    before = time()
    answer = request(SOURCES["pypi"][0].format(name), fresh=True)
    field = "releases"
    try:
        if not isinstance(answer, dict) or not isinstance(answer.get(field), dict): raise ValueError
        page = Page(answer[field])
        page.before = before
        field = "Date"
        if (date := getattr(answer, "date", None)) is not None:
            page.date = parsedate_to_datetime(date).timestamp()
        for tag, files in page.items():
            field = f"releases[{tag}]"
            if not isinstance(files, list): raise ValueError
            field += ".upload_time"
            if files: uploaded(files)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise ValueError(f"PyPI reply for {name} has a missing or invalid {field}. Try again.") from None
    return page

def pypi(page, several=False):
    for name, files in page["releases"].items():
        live = [f for f in files if not f.get("yanked")]
        if live:
            day = uploaded(files).date().isoformat() if several else min(f.get("upload_time_iso_8601") or f.get("upload_time", "") for f in live)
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
    token = _pages.set((lru_cache(None)(request), lru_cache(None)(package_page)))
    try:
        yield
    finally:
        _pages.reset(token)

def catalog(entry, name=None):
    page_of, packages = _pages.get() or (request, package_page)
    spec = source(entry)
    kind, _, address = spec["from"].partition(":")
    if kind not in SOURCES: raise ValueError("Use github:, pypi:, file: or https: for releases")
    template, parse = SOURCES[kind]
    url, names, found = template.format(address), re.compile(spec.get("names", ".*")), {}
    def take(rows, **options):
        for tag, day, early, files in parse(rows, **options):
            if match := names.fullmatch(tag):
                key = match[1] if names.groups else tag
                # One release can stand under several tags, one for each platform.
                release = describe(key, day, early)
                if options.get("several"):
                    live = uploaded(f for f in rows["releases"][tag] if not f.get("yanked"))
                    release = release._replace(display_day=live.date().isoformat())
                found[key] = release, found.get(key, (None, []))[1] + files
        return len(rows)
    if kind != "github":
        if kind == "pypi" and any(len(engines.packages(s)) > 1 for s in entry.get("programs", {}).values()):
            page = packages(address)
            found = Page()
            found.before, found.date = page.before, page.date
            try: take(dict(releases=page), several=True)
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError(f"PyPI reply for {address} has a missing or invalid file field {error}. Try again.") from None
        else:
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

def end_of(day):
    """Midnight UTC after the two whole days following the engine upload."""
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(days=3)

def companions(spec, name, day, notes=None, pages=None, settled=None):
    """Take the highest final version of each other package at the cutoff."""
    first, *others = engines.packages(spec)
    found = {}
    for package in others:
        page = pages[package] if pages is not None else package_page(package)
        dates = {v: uploaded(files) for v, files in page.items() if files and not describe(v).early}
        end = end_of(day)
        final = sorted(dates, key=lambda v: describe(v).order or [], reverse=True)
        had = settled[package] if settled else next((v for v in final if dates[v] <= end), None)
        if not had:
            late = f". {package} {final[0]} arrived on {dates[final[0]]:%Y-%m-%d}" if final else ""
            raise BadRelease(f"{package} had no final version in time for {first} {name} at {end:%Y-%m-%d %H:%M UTC}{late}")
        found[package] = had
        if notes is not None:
            top = next((v for v in final if dates[v] > end), None)
            if top and (describe(top).order or []) > (describe(had).order or []):
                notes.append(f"{package} {top} of {dates[top]:%Y-%m-%d} came after {name} was settled")
            if had in page and all(f.get("yanked") for f in page[had]): notes.append(f"{package} {had}, measured with {name}, was withdrawn")
    return found

def report(message):
    print(message, file=sys.stderr)

def package_platform(entry):
    return next((p for p, spec in entry.get("programs", {}).items() if len(engines.packages(spec)) > 1), None)

def available(entry, platform, book=None, dry=True, tell=report, into=None, again=False, page=None, names=()):
    """Settle the ten newest releases together. A named older release can also be requested."""
    runtime, spec = entry["id"], entry["programs"][platform]
    first, *others = engines.packages(spec)
    if book is None: book = read_lists.read()
    saved = book.get("packages", {})
    wanted = set(map(release_text, names))
    before = time()
    try:
        if page is None: page = catalog(entry)
        _, packages = _pages.get() or (request, package_page)
        pages = {p: packages(p) for p in others}
    except (Unreachable, OSError) as error:
        if into: raise
        here = []
        for (rid, tag), line in saved.items():
            if rid != runtime or wanted and "newest" not in wanted and tag not in wanted: continue
            name = line["release"]
            if page is not None and not spelled(name, page): continue
            folder = slot(entry, name, platform) / "program"
            if (folder / ".ready").is_file() and holds(entry, spec, folder, name):
                why = None if again else stopped(entry, dict(new=name, old=None), platform)
                here.append(describe(name)._replace(there=not why, why=why, packages=line["packages"]))
        if not here: raise
        tell(f"{error}. Using the settled packages on this computer.")
        return sorted(here, key=lambda r: r.order or [], reverse=True)
    for package, answer in [(first, page), *pages.items()]:
        before = min(before, getattr(answer, "before", before))
        if (date := getattr(answer, "date", None)) is not None:
            if abs(date - answer.before) > 3600:
                tell(f"The local clock and PyPI's Date for {package} differ by more than an hour")
            before = min(before, date)
    lines, choices = [], []
    limit = 0 if into and wanted else 10
    for i, r in enumerate(r for r in ordered(page) if r.order and not r.early):
        tag = release_text(r.name)
        if i >= limit and tag not in wanted: continue
        line = saved.get((runtime, tag))
        notes, why, versions = [], None, None
        end = end_of(r.day)
        if end.timestamp() > before:
            why = f"{first} {r.name} is from {r.day}. Its other packages are settled on {end:%Y-%m-%d %H:%M UTC}"
        else:
            try:
                companions_of = companions(spec, r.name, r.day, notes, pages, line and line["packages"])
            except BadRelease as error:
                why = str(error)
            else:
                versions = {first: version(r.name), **companions_of}
                if not dry and (not line or into):
                    lines.append(line or dict(runtime=runtime, release=r.name, packages=versions, pip=PIP.split("==")[1]))
                if not again:
                    why = stopped(entry, dict(new=r.name, old=None), platform)
        choices.append(r._replace(there=not why, why=why, notes=notes, packages=versions))
    if lines:
        path = into or read_lists.layers()[1] / "packages.jsonl"
        changed = read_lists.append_packages(path, reversed(lines), {**book.get("runtimes", {}), runtime: entry}, tell)
        for r in choices:
            if line := changed.get((runtime, release_text(r.name))):
                r.packages.update(line["packages"])
                r.notes.clear()
                companions(spec, r.name, r.day, r.notes, pages, line["packages"])
    return choices

def ordered(page):
    return sorted((r for r, _ in page.values()), key=lambda r: (r.order or [], r.day or ""), reverse=True)

def there(entry, found, platform, builds=(None,)):
    """Whether a release has its archives for a platform. Many publishers name a release first and add its files later."""
    release, files = found
    for build in builds:
        spec = engines.on(entry, platform, build)["programs"][platform]
        try:
            if "archive" in spec: archives(spec, release.name, files)
        except ValueError:
            return False
    return True

def known(entry, limit=10, platform=None, builds=(None,), **options):
    if "releases" in entry:
        if platform and len(engines.packages(entry["programs"][platform])) > 1:
            return available(entry, platform, **options)[:limit]
        page = catalog(entry)
        return [r._replace(there=platform is None or there(entry, page[r.name], platform, builds)) for r in ordered(page)[:limit]]
    spec = entry.get("programs", {}).get(platform_here())
    if spec is None or "version" not in entry: return []       # nobody here can ask it
    path = Path(spec["program"]).expanduser().absolute()
    return [describe(word(entry, path, path.parent, spec))][:limit]

def newest(page, entry=None, platform=None, builds=(None,)):
    """The newest final release that has its files for the platform. If none has, the newest: what it lacks is then said by its name."""
    if platform and len(engines.packages(entry["programs"][platform])) > 1:
        return first_usable(entry, available(entry, platform, page=page), platform, report, install=False)[0].name
    final = [r.name for r in ordered(page) if not r.early or entry and source(entry).get("early") is True]
    if not final: raise ValueError("No final release. Name a release explicitly")
    return next((name for name in final if platform is None or there(entry, page[name], platform, builds)), final[0])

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

def versions(folder):
    paths = [folder / "Lib/site-packages", *folder.glob("lib/python*/site-packages")]
    return "".join(sorted(f"{d.metadata['Name']}=={d.version}\n" for d in distributions(path=list(map(str, paths)))))

def pinned(lines):
    return engines.package_versions(line.split("==", 1) for line in lines.splitlines())

def installed(spec, folder):
    """Read only the listed packages from this environment."""
    found = pinned(versions(folder))
    return {p: found.get(engines.package_name(p)) for p in engines.packages(spec)}

PIP = "pip==26.3.1"      # Older versions do not know --uploaded-prior-to.
PIP_PYTHON = (3, 10)     # the oldest Python this one runs on

def selection(entry, spec, name):
    """Read the settled set back from the lists before using it."""
    first, *others = engines.packages(spec)
    if not others: return {first: version(name)}, PIP
    line = read_lists.read().get("packages", {}).get((entry["id"], release_text(name)))
    if not line: raise ValueError(f"No settled packages for {first} {name}. Try fetch again")
    return line["packages"], "pip==" + line["pip"]

def holds(entry, spec, folder, name):
    names = engines.packages(spec)
    if len(names) < 2: return True
    try:
        settled = json.loads(single(folder / ".packages").read_text(encoding="utf-8"))
        actual = pinned(versions(folder))
        if (settled != {p: actual.get(engines.package_name(p)) for p in names}
                or settled[names[0]] != version(name)
                or pinned(single(folder.parent / "requirements.txt").read_text(encoding="utf-8")) != actual):
            return False
        return settled == selection(entry, spec, name)[0]
    except (OSError, ValueError):
        return False

def network_failure(said):
    return re.search(r"retrying|could not fetch|(?:HTTP|status(?: code)?|error|warning)\W{0,3}[45]\d\d\b|HTTP error|(?<![\w.:])[45]\d\d: [a-z]|"
                     r"\b[45]\d\d\W{1,3}(?:error|server|client|service|bad|gateway|internal|not found|forbidden|too many|unauthorized)|"
                     r"connection|timed? out|timeout|SSL|proxy|network|unreachable|name resolution", said, re.I)

def packaged(wanted, folder, home, end, pip=PIP):
    """Install the packages with the first Python that takes them."""
    log, told, shown, reached, asked = home / "pip.log", [], "", False, False
    names = list(map("==".join, wanted.items()))
    package, setup = " ".join(names), []
    # Scripts remember the absolute path of their interpreter.
    command = [script(folder, "python"), "-m", "pip", "install", "--retries", "2", "--timeout", "30", *names]
    if end:
        pin = single(home / "requirements.txt")
        if pin.exists():
            try: saved = pinned(pin.read_text(encoding="utf-8"))
            except ValueError: saved = {}
            if any(saved.get(engines.package_name(p)) != v for p, v in wanted.items()):
                print(f"{set_aside(pin)} lists other packages.", file=sys.stderr)
        if pin.exists():
            command += ["-c", pin, *(p for p in ("pip", "setuptools") if p in saved)]
        else:
            setup.append([*command[:4], pip])
            command += ["--uploaded-prior-to", end.isoformat()]
    for python in pythons():
        reserve(folder)
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:
            try:
                for args in [[*python, "-m", "venv", folder], *setup, command]:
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
        if made or not reached: shown, reached, asked = said, made, args[-2] != "venv"      # the last one that came as far as the packages
        # Without a network another Python changes nothing.
        if end and network_failure(said):
            made, shown = False, said
            break
        if made and not re.search("Requires-Python|requires a different Python|No matching distribution", said) or "Retrying" in said: break
    replace_note(log, "".join(told))
    if end and made and re.search("ResolutionImpossible|conflicting dependencies", said):
        raise BadRelease(f"{' and '.join(names).replace('==', ' ')} cannot be installed together (see {log})")
    print(*shown.splitlines()[-10:], sep="\n", file=sys.stderr)      # pip says itself which Python a package asks for
    why = ""
    if network_failure(shown): why = ". Check the network"
    elif asked and not reached and sys.version_info[:2] < PIP_PYTHON:
        why = f". Its pip needs Python {'.'.join(map(str, PIP_PYTHON))}, this is {platform.python_version()}. Install a newer one, such as python3.13"
    raise ValueError(f"Cannot install {package}{why}. See {log}")

def install(entry, spec, name, home, files, stage, day=None):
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
            wanted, pip = selection(entry, spec, name)
            package = "==".join(next(iter(wanted.items())))
            packaged(wanted, folder, home, end_of(day) if len(wanted) > 1 else None, pip)
        else:
            reserve(folder)
            for item in fresh.iterdir():
                if item.name in (".ready", ".installing"): raise BadRelease(f"{package} holds {item.name}")
                item.rename(folder / item.name)
        several = "python" in spec and len(wanted) > 1
        if not program(spec, folder).is_file():
            raise (ValueError if several else BadRelease)(f"{package} lacks {spec['program']}")
        if several:
            if installed(spec, folder) != wanted: raise ValueError(f"{folder} has different packages than requested")
            replace_note(folder / ".packages", json.dumps(wanted))
            replace_note(home / "requirements.txt", versions(folder))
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
        if not again and len(count) >= 3: raise BadRelease(advice)
        try:
            yield
        except BadRelease as error:
            if marked(folder, ".ready"):
                (home / "sha256").unlink(missing_ok=True)
                print(f"{set_aside(folder)} does not work. Delete it by hand if nothing in it is yours", file=sys.stderr)
            tries.write(b".")
            if tries.tell() >= 3: raise BadRelease(f"{error}. {advice}") from None
            raise

def needed(entry, name, platform):
    spec = entry["programs"][platform]
    if "archive" not in spec and "python" not in spec:
        return {}
    several = len(engines.packages(spec)) > 1
    if several:
        choices = available(entry, platform, names=[name] if name else ())
        name = (requested(choices, name) if name else first_usable(entry, choices, platform, report, install=False)[0]).name
    else:
        name = name or newest(catalog(entry), entry, platform)
    home = slot(entry, name, platform)
    if (home / "program" / ".ready").is_file() and holds(entry, spec, home / "program", name):
        return {}
    if several: return {home / p: (None, None) for p in engines.packages(spec)}
    page = catalog(entry, name)
    key = spelled(name, page)
    if not key or not there(entry, page[key], platform):
        latest = next((r.name for r in ordered(page) if (not r.early or source(entry).get("early"))
                       and there(entry, page[r.name], platform)), None)
        tip = f"Try --release {latest}" if latest else "Try another --runtime"
        what = f"{build} build" if (build := spec.get("build")) else "files"
        raise ValueError(f"{name} has no {what} for {platform}. {tip}.")
    if "python" in spec:      # pip chooses the dependencies only during installation
        return {home / p: (None, None) for p in engines.packages(spec)}
    return {home / part: (url, size) for part, url, _, size in archives(spec, key, page[key][1])}

def stopped(entry, cause, platform):
    """The same count that prevents another installation also ends an unfinished order."""
    for tag in filter(None, (cause["new"], cause["old"])):
        count = slot(entry, tag, platform) / "tries"
        if count.is_file() and count.read_bytes() == b"...":
            return f"Stopped after three attempts at {tag}. Try python3 next/releases.py fetch {entry['id']} {tag} --again"

def requested(choices, name):
    for r in choices:
        if release_text(name) == release_text(r.name):
            if r.why: raise ValueError(r.why)
            return r
    raise ValueError(f"No release named {name} has live files")

def first_usable(entry, candidates, platform, tell, again=False, install=True):
    """Try eligible releases in order before committing to one in a plan."""
    reasons = [r.why for r in candidates if r.why]
    if reasons and not any(r.there for r in candidates): raise BadRelease(". ".join(reasons))
    if reasons: tell(". ".join(reasons))
    for r in candidates:
        if not r.there: continue
        try:
            folder = fetch(entry, r, platform, again) if install else None
        except BadRelease as why:
            tell(str(why))
            continue
        if r != candidates[0]: tell(f"Using {r.name} instead of {candidates[0].name}")
        return r, folder
    raise BadRelease("none of its releases can be installed here")

def fetch(entry, release, platform, again=False):
    if platform not in entry["programs"]:
        raise ValueError(f"No program for {platform}. Choose from {', '.join(entry['programs'])}")
    spec = entry["programs"][platform]
    if "python" in spec and platform != platform_here():
        raise ValueError(f"A Python package is installed on the machine that runs it. Run this command on {platform}")
    path = Path(spec["program"])
    if path.is_absolute(): return path.parent
    if ".." in path.parts: raise ValueError("Use a program path inside the archive")
    several = len(engines.packages(spec)) > 1
    if several and not isinstance(release, Release):
        choices = available(entry, platform, dry=False, again=again, names=[release] if release else ())
        if release is None: return first_usable(entry, choices, platform, report, again)[1]
        release = requested(choices, release)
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
        if (folder / ".ready").is_file():
            if holds(entry, spec, folder, name): return folder
            print(f"{set_aside(folder)} holds other packages than those of {name}. It is made anew.", file=sys.stderr)
        page = {name: (release, [])} if several else page or catalog(entry, name)
        if not (key := spelled(name, page)): raise ValueError(f"No release named {name}")
        with tempfile.TemporaryDirectory(dir=home) as temp:
            install(entry, spec, key, home, page[key][1], Path(temp), page[key][0].day)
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
                spec, assets = entry.get("programs", {}).get(platform, {}), []
                host = platform if spec else package_platform(entry)
                if host and len(engines.packages(entry["programs"][host])) > 1:
                    notes = [] if spec else [f"no program for {platform} in this release"]
                    choices = available(entry, host, tell=notes.append, page=page)
                    chosen, _ = first_usable(entry, choices, host, notes.append, install=False)
                    assets = " + ".join(f"{p} {v}" for p, v in chosen.packages.items())
                    results[key] = (chosen.name, platform, assets, *notes)
                    continue
                name = newest(page, entry)
                for build in dict.fromkeys([spec.get("build"), *spec.get("builds", {})]):
                    own = engines.on(entry, platform, build)["programs"].get(platform, {})
                    assets += [found[0] for found in archives(own, name, page[name][1])] if "archive" in own else [" + ".join(engines.packages(own)) or f"no program for {platform} in this release"]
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
    write = commands.add_parser("packages")
    write.add_argument("runtime")
    write.add_argument("--release", help="settle just this release instead of the ten newest final releases")
    write.add_argument("--into", required=True, type=Path)
    show.add_argument("runtime")
    get.add_argument("runtime")
    get.add_argument("release", nargs="?")
    get.add_argument("--again", action="store_true")
    get.add_argument("--build", help="the program of this build of the release (default: the platform's own)")
    for one in (ask, show, get, write): one.add_argument("--platform", default=platform_here())
    args = parser.parse_args()
    try:
        if args.command == "packages":
            shared = read_lists.layers()[0]
            data = args.into.read_bytes() if args.into.exists() else b""
            book = read_lists.read(shared, _changes={shared / "packages.jsonl": data})
        else:
            book = read_lists.read()
    except (OSError, ValueError) as error:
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
            if args.command == "packages":
                platform = package_platform(listed[key])
                if not platform: raise ValueError("This runtime has no packages to settle")
                entry = engines.on(listed[key], platform)
                if not failed:
                    names = [args.release] if args.release else ()
                    choices = available(entry, platform, book, dry=False, into=args.into, names=names, again=True)
                    if args.release: requested(choices, args.release)
            elif args.command == "fetch":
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
                    print(key, r.name, r.display_day or r.day or "", "early" if r.early else "", "fetched " + " ".join(here) if here else "")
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
