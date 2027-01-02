"""Find releases and keep checked programs in BENCH_CACHE."""
import argparse, errno, hashlib, http.client, json, os, platform, re
import shutil, stat, subprocess, sys, tarfile, tempfile, zipfile, zlib
from collections import namedtuple
from contextvars import ContextVar
from contextlib import contextmanager, redirect_stdout, suppress
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from importlib.metadata import distributions
from multiprocessing.pool import ThreadPool
from threading import Thread, current_thread
from time import localtime, monotonic, strftime, time
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

if __package__:
    from . import engines, fetch as fetch_file, read_lists
    from .engines import android_driver
    from .places import file_hash, locked, publish, replace_note, single
    from .read_lists import release_text
else:
    import engines, fetch as fetch_file, read_lists
    from engines import android_driver
    from places import file_hash, locked, publish, replace_note, single
    from read_lists import release_text

Release = namedtuple("Release", "name order day early there display_day why notes packages pair state files",
                     defaults=(True, None, None, (), None, None, None, None))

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

old_answers = {}       # address -> why this start goes by an answer of an earlier day

def unlinked(path):
    if path.resolve() != path:
        raise ValueError(f"{path} contains a link. Move it away and retry.")
    return path

def keep(path, answer):
    with suppress(OSError, ValueError):
        unlinked(path.parent).mkdir(parents=True, exist_ok=True)
        replace_note(path, json.dumps(answer))

class Page(dict):
    """The time we asked and the time the publisher answered, when supplied."""
    date = None

class Releases(list):
    date = None

class Manifest(str):
    date = None

def still_wanted():
    """A thread outlives the one who waited for it. From then on it asks nothing and decides nothing."""
    late = getattr(current_thread(), "late", None)
    if late and late.is_set(): raise OSError("The answers came too late")

class BadAnswer(ValueError):
    """A saved release list that cannot stand in for the publisher."""
    def __init__(self, path):
        super().__init__(f"{path} is not a usable release list.")

class Unreachable(ValueError):
    """No reply from the package index."""

_night = ContextVar("evening of installation", default=None)

def request(url, target=None, part=None, fresh=False, text=False, head=False):
    """The answer of an address, or its digest with the file in target. part names the file when a download limit stops it."""
    if fresh: before = time()
    req = Request(url, method="HEAD" if head else None)
    kept = cache() / "answers" / (hashlib.sha256(url.encode()).hexdigest()[:16] + ".json")
    once = _night.get()
    why = f"Cannot read {url}" + ("" if once else " after three tries. Check the network or file")
    failure = ValueError
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        req.add_unredirected_header("Authorization", "Bearer " + token)
    for attempt in range(1 if once else 3):
        still_wanted()
        try:
            with urlopen(req, timeout=30) as response:
                if target is None:
                    if fresh:
                        headers = getattr(response, "headers", {})
                        if head:
                            answer = Manifest(headers.get("Last-Modified", ""))
                            answer.before, answer.date = before, headers.get("Date")
                            return answer
                        data = response.read()
                        if len(data) != int(headers.get("Content-Length", len(data))):
                            raise ValueError("incomplete reply")
                        answer = Manifest(data.decode()) if text else json.loads(data)
                        if isinstance(answer, dict): answer = Page(answer)
                        if isinstance(answer, list): answer = Releases(answer)
                        if isinstance(answer, (Page, Releases, Manifest)):
                            answer.before, answer.date = before, headers.get("Date")
                        return answer
                    answer = json.load(response)
                    if not once and url.startswith("https:"): keep(kept, answer)
                    return answer
                digest = hashlib.sha256()
                with target.with_name(target.name + "." + str(attempt)).open("xb") as out:
                    while chunk := fetch_file.read_block(response, part, out.tell()):
                        if once: fetch_file._room(target, len(chunk))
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
    if not once and not fresh and target is None:
        try:
            modified = unlinked(kept).stat().st_mtime
        except FileNotFoundError:
            raise failure(why) from None
        except (OSError, ValueError) as exc:
            raise BadAnswer(kept) from exc
        if time() - modified >= 7 * 86400: raise failure(why)
        try:
            if not kept.is_file(): raise ValueError
            data = json.loads(kept.read_text(encoding="utf-8"))
            if isinstance(data, dict): answer = Page(data)
            elif isinstance(data, list): answer = Releases(data)
            else: raise ValueError
        except (OSError, ValueError, RecursionError) as exc:
            raise BadAnswer(kept) from exc
        answer.path = kept
        old_answers[url] = f"{why}. Its answer of {strftime('%Y-%m-%d %H:%M', localtime(modified))} is used"
        print(old_answers[url], file=sys.stderr)
        return answer
    raise failure(why)

def github(rows, published=False):
    if not isinstance(rows, list): raise ValueError("Invalid GitHub release list")
    for r in rows:
        if not isinstance(r, dict): raise ValueError("Invalid GitHub release")
        if r.get("draft"): continue
        if not engines.string(r.get("tag_name")) or not isinstance(r.get("assets", []), list):
            raise ValueError("Invalid GitHub release or missing tag_name")
        day = r.get("published_at")
        if published:
            try: datetime.strptime(day, "%Y-%m-%dT%H:%M:%SZ")
            except (TypeError, ValueError): day = None
        else:
            day = day or r.get("created_at")
            if day is not None and not isinstance(day, str): raise ValueError("Invalid GitHub release date")
        for a in r.get("assets", []):
            if (not isinstance(a, dict) or not engines.string(a.get("name"))
                    or not isinstance(a.get("browser_download_url", ""), str)
                    or a.get("digest") is not None and not isinstance(a["digest"], str)
                    or a.get("size") is not None and (type(a["size"]) != int or a["size"] < 0)):
                raise ValueError(f"Invalid GitHub asset for {r['tag_name']}")
        assets = [(a["name"], a.get("browser_download_url", ""), a.get("digest"), a.get("size"))
                  for a in r.get("assets", []) if a.get("state", "uploaded") == "uploaded"]
        yield r["tag_name"], day, r.get("prerelease"), assets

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
    version = name.partition("+")[0]
    base = re.split(r"rc|beta|dev|nightly|preview|alpha|(?<=\d)[._-]?(?:pre|[abc])(?![a-z])", version, maxsplit=1, flags=re.I)[0]
    return Release(name, list(map(int, re.findall(r"\d+", base))) or None,
                   day and day[:10], bool(early or base != version))

def source(entry):
    value = entry["releases"]
    return {"from": value} if isinstance(value, str) else value

_pages = ContextVar("release pages", default=None)

@contextmanager
def one_run(evening=None):
    # Keep the publisher's answers from selection through installation, even for an older tag.
    token = _pages.set((lru_cache(None)(request), lru_cache(None)(package_page)))
    night = _night.set(evening)
    try:
        yield
    finally:
        _pages.reset(token)
        _night.reset(night)
        tool_versions.cache_clear()

def catalog(entry, name=None):
    page_of, packages = _pages.get() or (request, package_page)
    spec = source(entry)
    kind, _, address = spec["from"].partition(":")
    if kind not in SOURCES: raise ValueError("Use github:, pypi:, file: or https: for releases")
    template, parse = SOURCES[kind]
    url, names, found = template.format(address), re.compile(spec.get("names", ".*")), {}
    android = kind == "github" and android_driver(entry.get("programs", {}).get("android-arm64", {}))
    def take(rows, single=False, **options):
        try:
            return collect([rows] if single else rows, options)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            if hasattr(rows, "path"): raise BadAnswer(rows.path) from exc
            raise
    def collect(rows, options):
        if android: options["published"] = True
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
    options = {}
    if android:
        options = dict(fresh=True)
        found = Page()
    rows = page_of(url + "?per_page=100", **options)
    if options:
        found.before, found.date = getattr(rows, "before", time()), getattr(rows, "date", None)
    page, full = 1, take(rows) == 100
    if name and not spelled(name, found) and not names.groups:
        row = page_of(url + "/tags/" + quote(name, safe=""))
        if row or hasattr(row, "path"): take(row, single=True)
    # A release inside a longer tag cannot be asked for by its tag.
    while full and (name and names.groups and name not in found
                    or not name and entry.get("optional") and not final_archive(entry, found)):
        page += 1
        full = take(page_of(f"{url}?per_page=100&page={page}", **options)) == 100
    return found

def final_archive(entry, page):
    """The newest complete upload for the optional program, even when checking on another machine."""
    host = next(iter(entry["programs"]))
    return next((r.name for r in ordered(page) if not r.early and there(entry, page[r.name], host)), None)

def spelled(name, names):
    """The name as its publisher writes it: 0.21.0 and v0.21.0 are one release."""
    return next((n for n in names if release_text(n) == release_text(name)), None)

def named(entry, name):
    if android_driver(entry.get("programs", {}).get("android-arm64", {})) and len(entry["programs"]) == 1:
        return requested(available(entry, "android-arm64", names=[name]), name)
    host = package_platform(entry)
    if host and "built_from" in entry["programs"][host]:
        return requested(available(entry, host, names=[name]), name)
    page = catalog(entry, name)
    return page[key][0] if (key := spelled(name, page)) else None

def end_of(day):
    """Midnight UTC after the two whole days following the engine upload."""
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(days=3)

def requirement(text, repo):
    """The literal requirement of a Swift package, with comments and other dependencies excluded."""
    if not isinstance(text, str) or not text.strip(): raise ValueError("missing manifest")
    text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', lambda m: m[0] if m[0].startswith('"') else " ", text, flags=re.S)
    path = re.escape(repo.split(":")[1])
    name = re.escape(repo.split("/")[-1])
    if not re.search(rf'(?<![\w-]){name}(?![\w-])', text, re.I):
        return None
    pattern = rf'\.package\s*\(\s*url\s*:\s*"https://github\.com/{path}(?:\.git)?"\s*,\s*((?:[^()]|\([^()]*\))*)\)'
    matches = re.findall(pattern, text, re.I)
    if re.search(r'#(?:if|elseif|else|endif)\b', text) or len(re.findall(rf'/{name}(?:\.git)?(?=["/])', text, re.I)) != 1:
        raise ValueError("unknown conditional or ambiguous package declaration")
    if len(matches) == 1:
        rule = matches[0].strip()
        literal = r'"(\d+\.\d+\.\d+)"'
        if m := re.fullmatch(literal + r'\s*(\.\.<|\.\.\.)\s*' + literal, rule):
            low, high = map(engines.release_number, (m[1], m[3]))
            return rule, low, high, m[2] == "..."
        if m := re.fullmatch(r'(from|exact)\s*:\s*' + literal, rule):
            kind, low = m[1], engines.release_number(m[2])
        elif m := re.fullmatch(r'\.exact\(\s*' + literal + r'\s*\)', rule):
            kind, low = "exact", engines.release_number(m[1])
        elif m := re.fullmatch(r'\.(upToNextMinor|upToNextMajor)\(\s*from\s*:\s*' + literal + r'\s*\)', rule):
            kind, low = m[1], engines.release_number(m[2])
        else:
            raise ValueError("unknown version requirement")
        a,b,_ = low
        high = low if kind == "exact" else (a,b+1,0) if kind == "upToNextMinor" else (a+1,0,0)
        return rule, low, high, kind == "exact"
    raise ValueError("unknown package declaration")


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

def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def instant(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()

def swift_sets(entry, platform, book=None, tell=None, errors=None, names=()):
    """Take the highest compatible version at the cutoff, then the first compatible arrival."""
    if book is None: book = read_lists.read()
    if errors is None: errors = []
    sources = entry["programs"][platform]["built_from"]["packages"]
    engine, other = sources
    now = time()
    saved = {v:line for (key,v),line in book.get("packages", {}).items() if key == entry["id"]}
    if entry["programs"][platform]["built_from"].get("pinned"):
        # A reviewed checkout and an independent dependency, with no companion
        # manifest to search for a requirement on the engine.
        return {v:describe(v.split("-g")[0], p["day"])._replace(name=v, pair=p, packages=p["packages"], state="pinned")
                for v,p in sorted(saved.items(), key=lambda item:item[1]["day"], reverse=True)}
    names = set(map(release_text, names))
    if names and all(saved.get(v, {}).get("state") == "settled" and instant(saved[v]["settled_at"]) <= now for v in names):
        return {v:describe(v, saved[v]["published_at"][engine])._replace(
                pair=saved[v], packages=saved[v]["packages"], state="settled") for v in names}
    line = (_pages.get() or (request,))[0]
    def ask(url, **kw):
        still_wanted()
        return line(url, **kw)
    def github(package, url, **kw):
        nonlocal now
        reply = ask(url, fresh=True, **kw)
        now = earlier(now, reply, package, tell or report, "GitHub")
        return reply
    def url(package):
        return SOURCES["github"][0].format(sources[package].split(":")[1])
    def published(package):
        found, page = {}, 1
        while True:
            items = github(package, url(package) + "?per_page=100" + (f"&page={page}" if page > 1 else ""))
            if not isinstance(items, list): raise ValueError(f"Invalid releases for {package}")
            for x in items:
                tag = x.get("tag_name") or ""
                if x.get("draft") or x.get("prerelease") or not x.get("published_at") or not re.fullmatch(r"\d+\.\d+\.\d+", tag):
                    continue
                found.setdefault(tag, instant(x["published_at"]))
            if len(items) < 100: return found
            page += 1
    def commit(package, tag, get=github):
        reply = get(package, url(package).rsplit("/", 1)[0] + "/commits/" + tag)
        if not isinstance(reply, dict) or not re.fullmatch("[a-f0-9]{40}", str(reply.get("sha"))):
            raise ValueError(f"No commit for {package} {tag}")
        return reply["sha"]

    versions, companions = published(engine), published(other)
    rules, commits, missing = {}, {}, {}
    repo = sources[other].split(":")[1]
    def both(tag):
        """The commit of a companion and its Package.swift, with every answer on the way."""
        said = []
        def get(package, url, **kw):
            said.append(ask(url, fresh=True, **kw))
            return said[-1]
        try:
            sha = commit(other, tag, get)
            return said, sha, get(other, f"https://raw.githubusercontent.com/{repo}/{sha}/Package.swift", text=True), None
        except (OSError, ValueError) as why: return said, None, None, why
    due = [tag for tag in companions if companions[tag] <= now]
    helper = lambda late: setattr(current_thread(), "late", late)
    with ThreadPool(5, helper, [getattr(current_thread(), "late", None)]) as pool: looked = pool.map(both, due)      # one after the other, a slow line takes longer than a start allows
    for tag, (said, sha, text, trouble) in zip(due, looked):
        try:
            for reply in said: now = earlier(now, reply, other, tell or report, "GitHub")
            if trouble: raise trouble
            commits[tag], rules[tag] = sha, requirement(text, sources[engine])
        except (OSError, ValueError) as why:
            missing[tag] = f"Cannot determine what {other} {tag} accepts from Package.swift ({why})"
            errors.append(missing[tag])
    live = set(versions)
    kept = {v:p for v,p in saved.items() if instant(p.get("settled_at", p["published_at"][engine])) <= now}
    versions.update({v:instant(p["published_at"][engine]) for v,p in kept.items()})
    latest = max(map(engines.release_number, kept), default=None)
    found, first, uncertain = {}, None, None
    for name in sorted(versions, key=engines.release_number, reverse=True):
        number, date = engines.release_number(name), versions[name]
        if date > now: continue
        day = stamp(date)[:10]
        hour = end_of(day).timestamp()
        pair, notes, why = kept.get(name), [], None
        def accepts(tag):
            rule = rules.get(tag)
            return rule and rule[1] <= number and (number < rule[2] or rule[3] and number == rule[2])
        if pair and pair["state"] != "waiting":
            state = pair["state"]
            if state == "settled":
                for package, page in ((engine, live), (other, companions)):
                    if pair["packages"][package] not in page:
                        notes.append(f'{package} {pair["packages"][package]} is gone from GitHub')
        elif hour > now:
            state, pair = "early", None
            why = f"{name} of {day} is out. Its packages are due at {stamp(hour)[:16].replace('T',' ')} UTC"
        else:
            state, pair = "unknown", None
            # A higher engine closes the wait, but never before this engine's own cutoff.
            stop = max(hour, first) if first else now
            candidates = sorted((tag for tag,t in companions.items() if t <= stop),
                                key=lambda v: (max(hour, companions[v]), tuple(-n for n in engines.release_number(v))))
            for tag in candidates:
                settled = max(hour, companions[tag])
                if uncertain and settled > max(hour, uncertain):
                    why = errors[0]
                    break
                if tag in missing:
                    uncertain = min(uncertain or settled, settled)
                    why = missing[tag]
                    break
                if accepts(tag):
                    try:
                        revision = commit(engine, name)
                        if settled > now: raise ValueError(f"Check the clock before settling {name}")
                    except (OSError, ValueError) as error:
                        why = f"Cannot get the commit for {engine} {name} ({error})"
                        errors.append(why)
                        uncertain = min(uncertain or settled, settled)
                        break
                    state = "settled"
                    pair = dict(runtime=entry["id"], release=name, state=state, packages={engine:name, other:tag},
                                published_at={engine:stamp(date), other:stamp(companions[tag])}, range=rules[tag][0],
                                settled_at=stamp(settled), commits={engine:revision, other:commits[tag]})
                    break
            else:
                state = "passed" if first else "waiting"
                pair = dict(runtime=entry["id"], release=name, state=state, published_at={engine:stamp(date)})
                if not first: why = f"{name} of {day} waits for {other}"
                elif tell and latest and (name in kept or number > latest): tell(f"{name} of {day} was passed over")
        if state == "settled":
            settled = instant(pair["settled_at"])
            first = min(first or settled, settled)
            for tag,t in companions.items():
                if settled < t <= now and accepts(tag):
                    notes.append(f"{other} {tag} of {stamp(t)[:10]} came after {name} was settled")
        found[name] = describe(name, day)._replace(there=state=="settled", pair=pair, state=state,
                                                   packages=pair and pair.get("packages"), notes=notes, why=why)
    return found

def report(message):
    print(message, file=sys.stderr)

def package_platform(entry):
    return next((p for p, spec in entry.get("programs", {}).items() if len(engines.packages(spec)) > 1), None)

def earlier(before, answer, package, tell, publisher):
    """Do not decide a release with answers from before its cutoff."""
    asked = getattr(answer, "before", before)
    if (date := getattr(answer, "date", None)) is None: return min(before, asked)
    if isinstance(date, str):
        try: date = parsedate_to_datetime(date).timestamp()
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"{publisher} sent an invalid Date for {package}. Try again.") from None
    if abs(date - asked) > 3600:
        tell(f"The local clock and {publisher}'s Date for {package} differ by more than an hour")
    return min(before, asked, date)

def settled(entry, book):
    """The releases whose packages the shared list names. Nobody has to be asked for these."""
    return [v for (key, v), line in book.get("packages", {}).items()
            if key == entry["id"] and line.get("state") == "settled" and instant(line["settled_at"]) <= time()]

def available(entry, platform, book=None, dry=True, tell=report, into=None, again=False, page=None, names=()):
    """Check release times, saved decisions, pins and refusals before making any offer."""
    runtime, spec = entry["id"], entry["programs"][platform]
    if book is None: book = read_lists.read()
    saved = book.setdefault("packages", {})
    entries = {**book.get("runtimes", {}), runtime:entry}
    errors, pages, missing = [], {}, None
    if driver := android_driver(spec):
        runtime = driver.SETS
        # A personal file can also contain the desktop set for the same tag.
        entries.update(book.get("runtimes", {}))
        choices = android_sets(entry, platform, saved, tell, page, names, into, again)
    elif "built_from" in spec:
        if into and into.exists():
            for key, line in read_lists.append_packages(into, (), entries).items():
                if key not in saved or read_lists.can_extend(saved[key], line): saved[key] = line
        if not into and mlx_swift(spec) and platform == platform_here():
            missing = cannot_build(spec)
            # Only a settled pair can have a program here. Named sets need no publisher.
            if missing and (not names or "newest" in names): names = settled(entry, book) or names
        choices = swift_sets(entry, platform, book, tell, errors, names).values()
    else:
        choices = python_sets(entry, platform, saved, tell, page, names, pages, into, again)
    for fault, name in getattr(book, "bad_packages", {}).items():
        if name == runtime: raise read_lists.BrokenList(f"{name}: {fault}")
    written = {}
    def save(lines):
        path = into or read_lists.layers()[1] / "packages.jsonl"
        winners = read_lists.append_packages(path, lines, entries, tell, still_wanted)
        for line in lines:
            key = runtime, release_text(line["release"])
            saved[key] = written[key] = winners[key]

    pending, results = [], []
    for r in choices:
        results.append(r)
        old = saved.get((runtime, release_text(r.name)))
        if not dry and r.pair and (into or old != r.pair) and (not old or read_lists.can_extend(old, r.pair)):
            # Android needs more publisher requests for the next release. Save before waiting.
            if driver: save([r.pair])
            else: pending.append(r.pair)
    if pending: save(pending[::-1])
    choices = results
    if errors and into: raise ValueError(". ".join(errors))
    for i, r in enumerate(choices):
        line = written.get((runtime, release_text(r.name)))
        if line and r.pair and line != r.pair and line.get("state") != "waiting":
            if "pip" in line:
                r.notes.clear()
                companions(spec, r.name, r.day, r.notes, pages, line["packages"])
            r = r._replace(pair=line, packages=line.get("packages"), state=line.get("state"), why=None, there="packages" in line)
        if r.state == "settled":
            record = dict(runtime=entry["runtime"], program=runtime, release=r.name, packages=r.packages)
            if match := read_lists.package_release(book, record): r = r._replace(order=match["order"])
        why = r.why
        if r.there and not again:
            own = engines.on(entry, platform, driver.build(r.packages)) if driver else entry
            why = stopped(own, dict(new=r.name, old=None), platform)
        if missing and r.there and not why and not holds(entry, spec, slot(entry, r.name, platform) / "program", r.name, saved):
            try: found, why = hosted(spec, r.name), missing
            except ValueError as error: found, why = None, f"{missing.partition('. ')[0].rstrip('.')}, and {error}"
            if found: why = None
            else:
                r = r._replace(state="unbuilt")
                why = transfer_hint(r.name, why)
        if (r.state in ("settled", "pinned") and not why and platform != "ios-arm64"
                and "Package.resolved" not in r.pair and os.getenv("BENCH_SWIFT_RESOLVE") != "1"):
            why = f"{r.name} of {r.day} waits for Package.resolved"
        choices[i] = r._replace(there=r.there and not why, why=why)
    if missing: choices.sort(key=lambda r: r.order or [], reverse=True)
    return choices

def android_installed(entry, platform, saved, wanted=()):
    """Look in the exact cache slots of the saved pairs, including the original pin."""
    spec = entry["programs"][platform]
    driver = android_driver(spec)
    here = []
    for tag in wanted or set(driver.pins()) | {v for key,v in saved if key == driver.SETS}:
        versions = driver.packages(tag, saved)
        build = driver.build(versions)
        if not build or spec.get("build", build) != build: continue
        own = engines.on(entry, platform, build)
        folder = slot(own, tag, platform) / "program"
        if (folder / ".ready").is_file() and holds(own, spec, folder, tag, saved):
            line = saved.get((driver.SETS, tag))
            here.append(describe(tag, line and line["day"])._replace(packages=versions, pair=line, state="android"))
    return sorted(here, key=lambda r: r.order, reverse=True)

def android_sets(entry, platform, saved, tell, page, names, into, again):
    """Settle from Maven file dates, starting with the highest numbered final version."""
    spec = entry["programs"][platform]
    driver = android_driver(spec)
    newest = "newest" in names
    wanted = set(map(release_text, names)) - {"newest"}
    if wanted and not newest and not into:
        here = android_installed(entry, platform, saved, wanted)
        if len(here) == len(wanted):
            for r in here:
                with suppress(Unreachable, OSError, ValueError):       # only GitHub knows the day of a pinned one
                    if not r.day: r = r._replace(day=next((g.day for g, _ in catalog(entry, r.name).values() if g.name == r.name), None))
                yield r
            return
    before = time()
    ask = (_pages.get() or (request,))[0]
    failures = {}
    def maven(url, head=False):
        if url in failures: raise ValueError(failures[url])
        try: return lookup(url, head)
        except (ValueError, OSError) as exc:
            failures[url] = str(exc)
            raise

    @lru_cache(None)
    def lookup(url, head):
        nonlocal before
        still_wanted()
        answer = ask(url, fresh=True, head=True) if head else ask(url, fresh=True, text=True)
        before = earlier(before, answer, driver.ORT, tell, "Maven")
        if not head: return driver.versions(answer)
        try:
            date = parsedate_to_datetime(answer)
            if date.tzinfo: return date
        except (TypeError, ValueError, OverflowError): pass
        raise ValueError(f"Missing or invalid Last-Modified for {url}")

    def missed(r, line):
        why = f"{driver.ORT} had no final version in time for {r.name} of {line['day']}"
        return r._replace(there=False, why=why, state="passed", pair=line)

    def choice(r, files):
        tag = r.name
        line = saved.get((driver.SETS, tag))
        try:
            if line and line["state"] == "passed": return missed(r, line)
            found = archives(spec, tag, files, line)
            if tag in driver.pins():
                return r._replace(packages=driver.packages(tag, saved), state="android", files=files)
            if not line:
                if not r.day: raise ValueError(f"GitHub gave no release date for {tag}")
                end = end_of(r.day)
                due = f"{driver.ENGINE} {tag} waits until {end:%Y-%m-%d %H:%M UTC} for {driver.ORT}"
                if before < end.timestamp(): raise ValueError(due)
                versions = maven(driver.MAVEN + "maven-metadata.xml")
                ort = next((v for v in versions if maven(driver.maven(v), True) <= end), None)
                if before < end.timestamp(): raise ValueError(due)
                if not ort:
                    line = dict(runtime=driver.SETS, release=tag, state="passed", day=r.day, sha256=found[0][2])
                    return missed(r, line)
                line = dict(runtime=driver.SETS, release=tag, state="android", day=r.day, sha256=found[0][2],
                            packages={driver.ENGINE:tag, driver.ORT:ort})
            return r._replace(day=line["day"], packages=line["packages"], pair=line, state="android", files=files)
        except (ValueError, OSError) as why:
            return r._replace(there=False, why=str(why))
    try:
        if page is None: page = catalog(entry, next(iter(wanted)) if len(wanted)==1 else None)
        before = earlier(before, page, driver.ENGINE, tell, "GitHub")
    except (Unreachable, OSError) as error:
        if into: raise
        here = android_installed(entry, platform, saved, wanted)
        if not here: raise
        old_answers[entry["id"]] = f"{error}. Using the settled packages on this computer"
        tell(old_answers[entry["id"]] + ".")
        yield from here
        return
    for release in ordered(page):
        tag = release.name
        if release.early or not re.fullmatch(driver.FINAL, tag): continue
        if names and not newest and tag not in wanted: continue
        r = choice(release, page[tag][1])
        if r.there:
            build = driver.build(r.packages)
            if spec.get("build", build) != build:
                r = r._replace(there=False, why=f"{driver.ENGINE} {tag} uses {build}, not {spec['build']}")
            elif newest:
                newest = not again and bool(stopped(engines.on(entry, platform, build), dict(new=tag, old=None), platform))
        yield r

def python_sets(entry, platform, saved, tell, page, names, pages, into, again):
    runtime, spec = entry["id"], entry["programs"][platform]
    first, *others = engines.packages(spec)
    wanted = set(map(release_text, names))
    before = time()
    try:
        if page is None: page = catalog(entry)
        _, packages = _pages.get() or (request, package_page)
        still_wanted()
        pages.update((p, packages(p)) for p in others)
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
        old_answers[entry["id"]] = f"{error}. Using the settled packages on this computer"
        tell(old_answers[entry["id"]] + ".")
        yield from sorted(here, key=lambda r: r.order or [], reverse=True)
        return
    for package, answer in [(first, page), *pages.items()]:
        before = earlier(before, answer, package, tell, "PyPI")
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
                line = line or dict(runtime=runtime, release=r.name, packages=versions, pip=PIP.split("==")[1])
        yield r._replace(there=not why, why=why, notes=notes, packages=versions, pair=line if versions else None)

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
        if not platform and (host := package_platform(entry)) and "built_from" in entry["programs"][host]:
            platform = host
        if platform and engines.has_sets(entry["programs"][platform]):
            if android_driver(entry["programs"][platform]) and len(builds) == 1:
                entry = engines.on(entry, platform, next(iter(builds)))
            return available(entry, platform, **options)[:limit]
        page = catalog(entry)
        return [r._replace(there=platform is None or there(entry, page[r.name], platform, builds)) for r in ordered(page)[:limit]]
    spec = entry.get("programs", {}).get(platform_here())
    if spec is None or "version" not in entry: return []       # nobody here can ask it
    path = Path(spec["program"]).expanduser().absolute()
    return [describe(word(entry, path, path.parent, spec))][:limit]

def newest(page, entry=None, platform=None, builds=(None,)):
    """The newest final release that has its files for the platform. If none has, the newest: what it lacks is then said by its name."""
    if platform and engines.has_sets(entry["programs"][platform]):
        choices = known(entry, None, platform, builds, page=page, names=["newest"])
        return first_usable(entry, choices, platform, report, install=False)[0].name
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

def archives(spec, name, files, pair=None):
    found = []
    for pattern in names_of(spec, name):
        regex = ".*".join(map(re.escape, pattern.split("*")))
        matches = [f for f in files if re.fullmatch(regex, f[0])]
        if len(matches) != 1:
            why = "not there yet" if not matches else "matches more than one archive"
            raise ValueError(f"{name} archive {pattern} {why}. Found {', '.join(f[0] for f in files) or 'none'}")
        found += matches
    if driver := android_driver(spec):
        return driver.archives(found[0], name, spec.get("build"), pair)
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
                if _night.get(): fetch_file._room(dest, m.file_size if zipped else m.size)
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

def program_problem(spec, folder, optional=False):
    path = program(spec, folder)
    if not path.is_file(): return f"lacks {spec['program']}"
    if (optional or spec.get("beside")) and (not path.stat().st_size or not os.access(path, os.X_OK)):
        return f"lacks a nonempty executable {spec['program']}"
    for name in spec.get("beside", ()):
        other = path.with_name(name)
        if not other.is_file() or not other.stat().st_size:
            return f"lacks a nonempty {name} beside {spec['program']}"

def slot(entry, name, platform, book=None):
    spec = entry["programs"][platform]
    build = spec.get("build")
    if name and not build and (driver := android_driver(spec)):
        if book is None: book = read_lists.read()
        build = driver.build(driver.packages(name, book.get("packages", {})))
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

def move_into(source, target):
    """Under the installation lock or in a private folder. A rename can replace even an empty directory."""
    if unlinked(target).exists():
        raise ValueError(f"{target} is occupied. Move it away and retry.")
    source.rename(target)

def reserve(folder):
    with tempfile.TemporaryDirectory(dir=unlinked(folder.parent)) as temp:
        fresh = Path(temp) / folder.name        # a folder of tempfile itself opens to nobody else
        fresh.mkdir()
        with (fresh / ".installing").open("xb") as out:
            out.write(str(fresh.stat().st_ino).encode())
        move_into(fresh, folder)

def finish(folder):
    move_into(folder / ".installing", folder / ".ready")

def versions(folder):
    paths = [folder / "Lib/site-packages", *folder.glob("lib/python*/site-packages")]
    return "".join(sorted(f"{d.metadata['Name']}=={d.version}\n" for d in distributions(path=list(map(str, paths)))))

def pinned(lines):
    return engines.package_versions(line.split("==", 1) for line in lines.splitlines())

def resolved(folder, pair):
    with suppress(FileNotFoundError, KeyError, TypeError, ValueError, AttributeError):
        if result := read_lists.resolved_set(pair, single(folder / "Package.resolved").read_bytes()):
            return result
    raise BadRelease("Package.resolved does not contain the requested versions and commits")


def macos_target(path):
    try:
        text = subprocess.check_output(["xcrun", "vtool", "-show-build", path], text=True, stderr=subprocess.STDOUT, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Check the Xcode tools to read the macOS target") from None
    if match := re.search(r"(?m)^\s*minos\s+(\d+\.\d+(?:\.\d+)?)\s*$", text):
        return match[1]
    raise BadRelease(f"No macOS deployment target in {path}")


def swift_installation(spec, folder):
    name = unquote(folder.parent.name[4:])
    # slot() uses the runtime id, which can differ from the Swift package identity.
    runtime = (unquote(folder.parents[2].name.removeprefix("id-")) if spec["built_from"].get("pinned")
               else engines.packages(spec)[0])
    pair = read_lists.read()["packages"][runtime, name]
    if is_app(spec):   # Xcode resolves the app's own dependency graph, with the same two commits
        pair = {k:v for k,v in pair.items() if k != "Package.resolved"}
    return resolved(folder, pair)

def installed(spec, folder):
    """Read only the listed packages from this environment."""
    if "built_from" in spec:
        return swift_installation(spec, folder)[0]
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

def has_python(folder):
    path = script(folder, "python")
    return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))

def whole(spec, folder, tonight=None, early=False):
    """A final release installed after measurements enters the following night."""
    with suppress(OSError, ValueError, RuntimeError):
        if not marked(unlinked(folder), ".ready") or program_problem(spec, folder, optional=True): return False
        when = single(folder.parent / "final").read_text(encoding="utf-8")
        if when == "early": return early
        return when == "hand" or datetime.fromisoformat(when).date().isoformat() == when and (not tonight or when < tonight)
    return False

def holds(entry, spec, folder, name, saved=None):
    if entry.get("optional"): return whole(spec, folder, early=not _night.get())
    if spec.get("beside") and program_problem(spec, folder): return False
    if driver := android_driver(spec):
        with suppress(OSError, ValueError, KeyError):
            if saved is None: saved = read_lists.read().get("packages", {})
            if not driver.packages(name, saved): return False
            expected = driver.digests(name, saved.get((driver.SETS, name)))
            receipt = single(folder.parent / ".files")      # an installation from before there were receipts has none
            return (marked(folder, ".ready")
                    and single(folder.parent / "sha256").read_text().splitlines() == expected
                    and all(single(folder / part).is_file() for part in (spec["program"], *driver.LIBRARIES))
                    and (not receipt.exists() or receipt.read_text() == contents(folder)))
        return False
    names = engines.packages(spec)
    if "built_from" in spec:
        with suppress(OSError, ValueError, KeyError, TypeError):
            if is_app(spec):
                return (marked(folder, ".ready") and program(spec, folder).is_dir()
                        and (folder / ".code").read_text() == source_mark(spec) + " " + name
                        and (folder / ".files").read_text() == contents(folder)
                        and (len(names) == 1 or swift_installation(spec, folder)[0][names[0]] == name))
            if not marked(folder, ".ready"): return False
            if saved is None: saved = read_lists.read()["packages"]
            check_build(spec, folder, name, saved[entry["id"], name])
            return True
        return False
    if "python" in spec and not has_python(folder): return False
    if len(names) < 2: return True
    try:
        settled = json.loads(single(folder / ".packages").read_text(encoding="utf-8"))
        extras = single(folder / ".extras")
        if (json.loads(extras.read_text()) if extras.exists() else {}) != spec.get("extras", {}): return False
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

def is_here(entry, name, platform):
    folder = slot(entry, name, platform) / "program"
    return (folder / ".ready").is_file() and holds(entry, entry["programs"][platform], folder, name)

def installed_finals(entry, platform, tonight=None):
    if platform not in entry.get("programs", {}): return []
    with suppress(OSError, ValueError, RuntimeError):
        homes = slot(entry, "", platform).parent.glob("tag-*")
        found = (describe(unquote(p.name[4:])) for p in homes if whole(entry["programs"][platform], p / "program", tonight))
        return sorted(found, key=lambda r: r.order or [], reverse=True)
    return []

def packaged(wanted, folder, home, end, pip=PIP, extras={}):
    """Install the packages with the first Python that takes them."""
    log, told, shown, reached, asked = home / "pip.log", [], "", False, False
    names = [p + (f"[{','.join(extras[p])}]" if p in extras else "") + "==" + v for p, v in wanted.items()]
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
            command += ["-c", pin]
            if not extras: command.extend(p for p in ("pip", "setuptools") if p in saved)
        # Existing constraints may predate the optional dependencies.
        if extras or not pin.exists():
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

def code_of(spec):
    folder = engines.source_folder(spec["built_from"].get("folder"))
    if not folder: raise ValueError("Give built_from a folder of next/programs with make.py")
    return folder


def is_app(spec):
    return spec.get("built_from", {}).get("folder") == "iphone"


def needs_macos(spec):
    target = spec["built_from"]["macos"]
    system = platform.mac_ver()[0]
    if not system or engines.release_number(system) < engines.release_number(target):
        return f"This program needs macOS {target} or later"

def cannot_build(spec):
    if not is_app(spec) and (why := needs_macos(spec)): return why
    try: tools(spec)
    except (OSError, ValueError) as why: return str(why)

def tools(spec):
    probe = tool_versions if _pages.get() else tool_versions.__wrapped__
    return probe(code_of(spec))


@lru_cache(None)
def tool_versions(folder):
    code, output = run_builder([sys.executable, "-I", "-B", folder / "make.py", "--check"], subprocess.PIPE)
    message = output.decode(errors="replace").strip()
    if code: raise ValueError(message or "Cannot run the build tools")
    return message


def contents(folder):
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name not in (".ready", ".installing", ".said", ".files", "Package.resolved") and "__pycache__" not in path.parts:
            digest.update(path.relative_to(folder).as_posix().encode() + b"\0")
            file = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024): file.update(chunk)
            digest.update(file.digest())
    return digest.hexdigest()


def source_prefix(spec):
    return contents(code_of(spec)) + " " + spec["built_from"].get("macos", "ios") + " "

def source_mark(spec):
    return source_prefix(spec) + tools(spec)

def mlx_swift(spec):
    return spec.get("built_from", {}).get("folder") == "mlx_swift"

def cannot_run(spec):
    # A missing compiler rules out building MLX Swift, but each release can already be here.
    return needs_macos(spec) if mlx_swift(spec) else cannot_build(spec)

def hosted_name(spec, name, platform="mac-arm64"):
    """The file of a release that one Mac built for others: the release, the system and the sources it was built from."""
    return f"mlx-swift-{name}-{platform}-macos{spec['built_from']['macos']}-{contents(code_of(spec))[:16]}.tar.gz"

def hosted(spec, name):
    """The address and the SHA-256 of a program that GitHub's own Mac built from the sources of this copy, or None."""
    if not (place := spec["built_from"].get("hosted")): return
    repo, tag = place.removeprefix("github:").split(":")
    ask = (_pages.get() or (request,))[0]
    page = ask(SOURCES["github"][0].format(repo) + "/tags/" + tag)
    wanted = hosted_name(spec, name)
    for asset in (page or {}).get("assets") or []:
        if asset.get("name") == wanted and asset.get("state", "uploaded") == "uploaded":
            digest = str(asset.get("digest") or "").lower()
            if not re.fullmatch("sha256:[0-9a-f]{64}", digest): raise ValueError(f"GitHub gives no SHA-256 for {wanted}")
            return asset["browser_download_url"], digest.removeprefix("sha256:")

def take_hosted(entry, platform, name, found, book):
    url, digest = found
    print(f"{name} was built on a Mac of GitHub. Downloading it from {url}", file=sys.stderr)
    cache().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache()) as temp:
        archive = Path(temp) / "swift.tar.gz"
        if (got := request(url, archive)) != digest:
            raise ValueError(f"The SHA-256 of {url} is {got}. GitHub names {digest}. It was not used.")
        with redirect_stdout(sys.stderr): take(entry, platform, archive, digest, book, name)

def transfer_hint(name, why):
    return (f"Run python3 next/releases.py pack mlx-swift {name} --into FILE.tar.gz on a Mac with Xcode "
            f"and python3 next/releases.py take FILE.tar.gz --sha256 DIGEST here ({why.partition('. ')[0].rstrip('.')})")

def check_build(spec, folder, name, pair):
    path = program(spec, folder)
    if not path.is_file() or not os.access(path, os.X_OK): raise ValueError(f"No executable {path.name}.")
    if mlx_swift(spec) and (why := needs_macos(spec)): raise ValueError(why)
    code = single(folder / ".code").read_text()
    prefix = source_prefix(spec)
    if not code.startswith(prefix): raise ValueError("The sources or macOS target differ from this copy.")
    if single(folder / ".files").read_text() != contents(folder):
        raise ValueError("The program files differ from .files.")
    if "Package.resolved" not in pair or resolved(folder, pair)[0][engines.packages(spec)[0]] != name:
        raise ValueError(f"No matching Package.resolved for {name}.")
    # The builder checked the executable's target before writing .code. Reading it again takes Xcode.
    try: local = tools(spec)
    except (OSError, ValueError):
        if not mlx_swift(spec): raise
    else:
        if code != prefix + local: raise ValueError("The build tools differ from those of this Mac.")
        if macos_target(path) != spec["built_from"]["macos"]: raise ValueError("The program has a different macOS target.")

def pack(entry, name, platform, into):
    spec = entry["programs"][platform]
    folder = unlinked(slot(entry, name, platform) / "program")
    why = f"No finished MLX Swift {name} build here to pack."
    if not folder.is_dir() or cannot_build(spec): raise ValueError(why)
    if into.resolve().is_relative_to(folder): raise ValueError("Write the archive outside the program folder.")
    with locked(folder.parent / "tries"):
        if (not holds(entry, spec, folder, name) or (folder / ".installing").exists()
                or not single(folder / ".said").is_file() or (folder / ".said").read_text() != name):
            raise ValueError(why)
        def member(item):
            if item.issym() and (not safe(item.linkname) or not (folder / item.name).resolve().is_relative_to(folder)):
                raise ValueError(f"{item.name} links outside the program folder.")
            item.uid = item.gid = 0
            item.uname = item.gname = ""
            return item
        with tempfile.TemporaryDirectory(dir=into.parent) as temp:
            path = Path(temp) / "program.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                for part in folder.iterdir():
                    if part.name != ".ready": archive.add(part, part.name, filter=member)
            digest = file_hash(path).hexdigest()
            publish(path, into)
            return digest

def take(entry, platform, path, digest, book, wanted=None):
    spec = entry["programs"][platform]
    cache().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache()) as temp:
        # Unpack the very bytes that were checked, even if the original is replaced.
        archive, fresh = Path(temp) / "archive", Path(temp) / "program"
        shutil.copyfile(path, archive)
        if file_hash(archive).hexdigest() != digest.lower(): raise ValueError(f"Wrong SHA-256 for {path}.")
        reserve(fresh)
        unpack(archive, fresh)
        if single(fresh / ".ready").exists() or not marked(fresh, ".installing"):
            raise ValueError("The archive contains an installation mark.")
        name = single(fresh / ".said").read_text()
        if wanted and name != wanted: raise ValueError(f"The archive holds {name}, not {wanted}.")
        pair = book.get("packages", {}).get((entry["id"], name), {})
        check_build(spec, fresh, name, pair)
        home = slot(entry, name, platform)
        unlinked(home).mkdir(parents=True, exist_ok=True)
        with locked(home / "tries") as tries:
            folder = unlinked(home / "program")
            retry_count(tries)
            if is_here(entry, name, platform):
                result = f"MLX Swift {name} is already here."
            else:
                if folder.exists() and not (marked(folder, ".ready") or marked(folder, ".installing")):
                    raise ValueError(f"{folder} is occupied and was left in place.")
                replace_note(fresh / ".said", checked_version(entry, spec, fresh, name))
                finish(fresh)
                if folder.exists(): report(f"Kept the previous folder at {set_aside(folder)}.")
                move_into(fresh, folder)
                result = program(spec, folder)
            reset_tries(home, tries)
            NOT_BUILT.pop(home, None)
            print(result)

BUILD_TIME = 45 * 60
NOT_BUILT = {}      # why, by folder: one start tries each release once, however many rows ask for it

TRY_LATER = 75      # make.py: something on this computer explains the failure

def build_error(log, wanted, code):
    if code == TRY_LATER or code < 0:
        said = log.read_text(encoding="utf-8", errors="replace").split("\n")
        why = f"Signal {-code} ended the build." if code < 0 else next((s.strip() for s in reversed(said) if s.strip()), "").removeprefix("error: ")
        raise ValueError(f"{why} The next run tries again. See {log}")
    raise BadRelease(f"Cannot build {wanted}. See {log}")

def run_builder(args, output):
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        log, _ = process.communicate(timeout=BUILD_TIME)
        if process.returncode < 0:      # what it had started may still run
            with suppress(ProcessLookupError): os.killpg(process.pid, 9)
        return process.returncode, log
    except BaseException as error:
        with suppress(ProcessLookupError): os.killpg(process.pid, 9)
        process.wait()
        if isinstance(error, subprocess.TimeoutExpired):
            raise BadRelease("The build exceeded 45 minutes.") from None
        raise

def built(entry, spec, pair, home, folder):
    if is_app(spec):
        name = pair["release"]
        stamp, log = source_mark(spec), single(home / "build.log")
        wanted = f"{entry['id']} {name} for iPhone"
        report(f"Building {wanted}. See {log}")
        with log.open("wb") as stream:
            code, _ = run_builder([sys.executable, "-I", "-B", code_of(spec) / "make.py", folder,
                                   entry["id"], name, json.dumps(pair.get("commits", {}))], stream)
        if code: build_error(log, wanted, code)
        if not (program(spec, folder) / "BenchmarkAppDDP").is_file(): raise BadRelease("The build lacks the app")
        if "commits" in pair:
            resolved(folder, {k:v for k,v in pair.items() if k != "Package.resolved"})
        if stamp != source_mark(spec): raise ValueError("The sources changed during the build. Try again.")
        replace_note(folder / ".code", stamp + " " + name)
        replace_note(folder / ".files", contents(folder))
        return
    pin, log = folder / "Package.resolved", single(home / "build.log")
    wanted = " and ".join(f"{p} {v}" for p,v in pair["packages"].items())
    stamp = source_mark(spec)
    if "Package.resolved" in pair:
        pin.write_bytes(pair["Package.resolved"].encode())
    target = spec["built_from"]["macos"]
    report(f"Building a program with {wanted}. See {log}")
    with log.open("wb") as stream:
        code, _ = run_builder([sys.executable, "-I", "-B", code_of(spec) / "make.py", folder, target, json.dumps(pair)], stream)
    if code: build_error(log, wanted, code)
    path = program(spec, folder)
    if not path.is_file() or not os.access(path, os.X_OK): raise BadRelease(f"The build lacks an executable {path.name}")
    if macos_target(path) != target: raise BadRelease(f"The program must be built for macOS {target}")
    resolved(folder, pair)
    said = checked_version(entry, spec, folder, pair["release"])
    if stamp != source_mark(spec): raise ValueError("The sources or tools changed during the build. Try again.")
    if "Package.resolved" not in pair:
        read_lists.lock_packages(pair, report, **{"Package.resolved":pin.read_text(encoding="utf-8")})
    replace_note(folder / ".said", said)
    replace_note(folder / ".code", stamp)
    replace_note(folder / ".files", contents(folder))


def install(entry, spec, name, home, files, stage, day=None, pair=None, early=False):
    folder = home / "program"
    (home / "worked.json").unlink(missing_ok=True)      # it tells of the files that were here before
    if "archive" in spec:
        wanted, pin, sums = archives(spec, name, files, pair), home / "sha256", []
        if driver := android_driver(spec):
            if len(wanted) != 2: raise ValueError(f"No settled Android packages for {name}")
            compiler = driver.compiler(name)
        package = wanted[0][0]
        if is_app(spec) and not wanted[0][2]: raise BadRelease(f"No SHA-256 for {package}")
        for n, (part, url, digest, size) in enumerate(wanted):
            if not (url.startswith("https://") or url.startswith("file:") and source(entry)["from"].startswith("file:")):
                raise ValueError("Use an HTTPS archive URL")
            packed, own = stage / f"archive{n}", stage / f"files{n}"
            if _night.get(): fetch_file._room(packed, size or 0)
            sums.append(request(url, packed, Path(part)))
            if driver and pin.exists() and pin.read_text(encoding="utf-8").splitlines()[:n+1] != sums:
                raise BadRelease(f"{part} changed since the first fetch")
            if digest and sums[n] != digest.lower().removeprefix("sha256:"):
                raise BadRelease(f"Wrong SHA-256 for {part}")
            if driver and not digest:
                driver.check_sha1(packed, request(url + ".sha1", fresh=True, text=True), part)
            elif not digest: print(f"{part}:1: no SHA-256. Keeping {sums[n]}", file=sys.stderr)
            if driver and n == 1:
                if not digest:
                    read_lists.lock_packages(pair, report, ort_sha256=sums[1])
                if not pin.exists(): replace_note(pin, "\n".join(sums))
            try: unpack(packed, own)
            except (ValueError, tarfile.TarError, zipfile.BadZipFile, zlib.error, EOFError) as error:
                raise BadRelease(f"{part} cannot be unpacked. {error}") from None
            roots = list(own.iterdir()) if own.is_dir() else []
            if len(roots) == 1 and roots[0].is_dir() and (n or not program(spec, own).is_file()):
                own = roots[0]
            if n == 0:
                fresh = own
                continue
            if driver:
                try: driver.compile_driver(compiler, fresh, own, stage / "driver")
                except driver.Refused as why:
                    NOT_BUILT[home] = BadRelease(str(why).rstrip("."))
                    raise NOT_BUILT[home] from None
                fresh = stage / "driver"
                replace_note(home / ".files", contents(fresh))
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
    if "built_from" in spec:
        fresh = stage / "program"
        reserve(fresh)
        built(entry, spec, pair, home, fresh)
        if "archive" in spec and not pin.exists(): replace_note(pin, actual)
        finish(fresh)
        move_into(fresh, folder)
        return
    try:
        if "python" in spec:
            wanted, pip = selection(entry, spec, name)
            package = "==".join(next(iter(wanted.items())))
            packaged(wanted, folder, home, end_of(day) if len(wanted) > 1 else None, pip, spec.get("extras", {}))
        else:
            for note in (".ready", ".installing", ".said"):
                if os.path.lexists(fresh / note): raise BadRelease(f"{package} holds {note}")
            reserve(folder)
            for item in fresh.iterdir():
                item.rename(folder / item.name)
        several = "python" in spec and len(wanted) > 1
        if "python" in spec and not has_python(folder):
            raise (ValueError if several else BadRelease)(f"{package} lacks python with execute permission")
        # A Qwen CPU archive must have llama_main even when the plan expects several passes.
        required = dict(spec, program="llama_main") if engines.llama_passes(entry) else spec
        if why := program_problem(required, folder, entry.get("optional")):
            raise (ValueError if several else BadRelease)(f"{package} {why}")
        if several:
            if installed(spec, folder) != wanted: raise ValueError(f"{folder} has different packages than requested")
            replace_note(folder / ".packages", json.dumps(wanted))
            if spec.get("extras"): replace_note(folder / ".extras", json.dumps(spec["extras"]))
            replace_note(home / "requirements.txt", versions(folder))
        if entry.get("optional"):
            replace_note(home / "final", "early" if early else _night.get() or "hand")
        if "python" not in spec and not pin.exists():
            replace_note(pin, actual)
        finish(folder)
    finally:
        drop(folder)

def advice(entry, home):
    name = unquote(home.name[4:])
    there, _, build = home.parent.name.partition("+")
    return (f"Stopped after three attempts at {name}. It will retry automatically seven days after the last failure. "
            f"To retry now, run python3 next/releases.py fetch {entry['id']} {name} --again"
            + (f" --platform {there}" if there != platform_here() else "") + (f" --build {unquote(build)}" if build else ""))

def retry_count(tries):
    count = tries.read(4)
    if count not in (b"", b".", b"..", b"..."):
        raise ValueError(f"{tries.name} is not a retry count. Move it away and retry.")
    return len(count)

def reset_tries(home, tries):
    told = single(home / "told")
    if told.exists() and told.stat().st_size:
        raise ValueError(f"{told} is not an empty notice. Move it away and retry.")
    told.unlink(missing_ok=True)
    tries.truncate(0)
    tries.seek(0)

def stop_reason(entry, home, count=None):
    path = home / "tries"
    if count is None:
        if not path.is_file(): return
        with single(path).open("rb") as tries:
            count = retry_count(tries)
    if count == 3 and time() - path.stat().st_mtime < 7 * 86400:
        return advice(entry, home)

@contextmanager
def attempt(entry, home, name, again=False):
    folder = unlinked(home / "program")
    with locked(home / "tries", wait=not _night.get(), busy="Another installation is in progress") as tries:
        for note in (home / "pip.log", home / "sha256", folder / ".ready", folder / ".installing"):
            single(note)
        if folder.exists() and not (folder / ".ready").is_file() and not marked(folder, ".installing"):
            raise ValueError(f"{folder} is occupied. Move it away and retry.")
        count = retry_count(tries)
        if again:
            reset_tries(home, tries)
            count = 0
        elif why := stop_reason(entry, home, count):
            raise BadRelease(why)
        try:
            yield
        except BaseException as error:
            if count == 3:
                # Whatever ended it, the next try is a week from now, and the night says once more that it stopped.
                failed, told = time(), home / "told"
                os.utime(single(home / "tries"), (failed, failed))
                if told.is_file() and not told.is_symlink() and not told.stat().st_size: told.unlink()
            if not isinstance(error, BadRelease): raise
            if marked(folder, ".ready"):
                (home / "sha256").unlink(missing_ok=True)
                print(f"{set_aside(folder)} does not work. Delete it by hand if nothing in it is yours", file=sys.stderr)
            if count < 3: tries.write(b".")
            if count >= 2: raise BadRelease(f"{error}. {advice(entry, home)}") from None
            raise
        # A local download can still fail its first start in program_of.
        if count:
            host = home.parent.name.partition("+")[0]
            if folder.is_dir() and "version" in entry and host == platform_here() and not is_app(entry["programs"][host]):
                if not (folder / ".said").is_file(): return
            reset_tries(home, tries)

def needed(entry, name, platform):
    spec = entry["programs"][platform]
    if not engines.COMES.intersection(spec): return {}
    if "built_from" in spec and (why := cannot_run(spec)): raise ValueError(why)
    several = engines.has_sets(spec)
    driver = android_driver(spec)
    if several:
        if name and (driver or "python" in spec) and is_here(entry, name, platform):
            if why := stopped(entry, dict(new=name, old=None), platform): raise BadRelease(why)
            return {}
        choices = available(entry, platform, names=[name or "newest"])
        r = requested(choices, name) if name else first_usable(entry, choices, platform, report, install=False)[0]
        name = r.name
        if driver:
            entry = engines.on(entry, platform, driver.build(r.packages))
            if not engines.COMES.intersection(entry["programs"][platform]): return {}
    else:
        name = name or newest(catalog(entry), entry, platform)
    home = slot(entry, name, platform)
    if (home / "program" / ".ready").is_file() and holds(entry, spec, home / "program", name):
        return {}
    if driver:
        driver.compiler(name)
        return {home / part: (url, size) for part, url, _, size in archives(spec, name, r.files, r.pair)}
    if several: return {home / p: (None, None) for p in engines.packages(spec)}
    page = catalog(entry, name)
    key = spelled(name, page)
    if not key or not there(entry, page[key], platform):
        latest = next((r.name for r in ordered(page) if (not r.early or source(entry).get("early"))
                       and there(entry, page[r.name], platform)), None)
        tip = f"Try --release {latest}" if latest else "Try another --runtime"
        what = f"{build} build" if (build := spec.get("build")) else "files"
        raise ValueError(f"{name} has no {what} for {platform}. {tip}.")
    if "python" in spec or is_app(spec) and "archive" not in spec:      # package manager chooses the dependencies only during installation
        return {home / p: (None, None) for p in engines.packages(spec)}
    return {home / part: (url, size) for part, url, _, size in archives(spec, key, page[key][1])}

def stopped(entry, cause, platform):
    """The same count that prevents another installation also ends an unfinished order."""
    for tag in filter(None, (cause["new"], cause["old"])):
        if why := stop_reason(entry, slot(entry, tag, platform)): return why

def spent(entry, platform):
    """Report each stopped release once until it works or someone asks for --again."""
    base = slot(entry, "", platform).parent
    files = base.parent.glob(platform + "+ort*/tag-*/tries") if android_driver(entry["programs"][platform]) else base.glob("tag-*/tries")
    found = {f.parent: unquote(f.parent.name[4:]) for f in files}
    return {home: (tag, why) for home, tag in found.items()
            if not (home / "told").exists() and (why := stop_reason(entry, home))}

def requested(choices, name):
    for r in choices:
        if release_text(name) == release_text(r.name):
            if r.why: raise ValueError(r.why)
            if not r.there: raise ValueError(f"{r.name} was passed over")
            return r
    raise ValueError(f"No release named {name} has live files")

def first_usable(entry, candidates, platform, tell, again=False, install=True, before=None):
    """Try eligible releases in order before committing to one in a plan."""
    reasons = {}
    for r in candidates:
        if r.state and r.there: break
        if r.why: reasons[r.why] = None
        if r.state == "unbuilt": break
        if r.state == "settled" and "Package.resolved" not in r.pair and not r.there: break
    if reasons and not any(r.there for r in candidates): raise BadRelease(". ".join(reasons))
    if reasons: tell(". ".join(reasons))
    for r in candidates:
        if not r.there: continue
        try:
            if install and before: before(r.name)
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
    if "built_from" in spec:
        if not is_app(spec) and platform != platform_here(): raise ValueError(f"Build on {platform}")
        if why := cannot_run(spec): raise ValueError(why)
    if "python" in spec and platform != platform_here():
        raise ValueError(f"A Python package is installed on the machine that runs it. Run this command on {platform}")
    path = Path(spec["program"])
    if path.is_absolute(): return path.parent
    if ".." in path.parts: raise ValueError("Use a program path inside the archive")
    several = engines.has_sets(spec)
    driver = android_driver(spec)
    if driver and isinstance(release, Release):
        # A caller may have chosen the release in a dry run. Only the saved pair can be installed.
        if release.name not in driver.pins():
            saved = read_lists.read().get("packages", {}).get((driver.SETS, release.name))
            if not saved or saved != release.pair: release = release.name
    cached = several and ("python" in spec or driver) and isinstance(release, str) and is_here(entry, release, platform)
    if several and not isinstance(release, Release) and not cached:
        choices = available(entry, platform, dry=False, again=again, names=[release or "newest"])
        if release is None: return first_usable(entry, choices, platform, report, again)[1]
        release = requested(choices, release)
    if driver and not cached:
        build = driver.build(release.packages)
        if spec.get("build", build) != build:
            raise ValueError(f"{driver.ENGINE} {release.name} uses {build}, not {spec['build']}")
        entry = engines.on(entry, platform, build)
        spec = entry["programs"][platform]
        if Path(spec["program"]).is_absolute(): return Path(spec["program"]).parent
    page = catalog(entry) if release is None else None
    name = newest(page, entry, platform) if release is None else getattr(release, "name", release)
    names = re.compile(source(entry).get("names", ".*"))
    if not names.groups and not names.fullmatch(name):
        other = next((n for n in (release_text(name), "v" + name) if names.fullmatch(n)), None)
        if other is None: raise ValueError(f"No release named {name}")
        name = other
    home = slot(entry, name, platform)
    if again: NOT_BUILT.pop(home, None)
    if home in NOT_BUILT: raise NOT_BUILT[home]
    unlinked(home).mkdir(parents=True, exist_ok=True)
    folder = home / "program"
    if mlx_swift(spec) and platform == platform_here() and (why := cannot_build(spec)) and not is_here(entry, name, platform):
        try:
            if not (found := hosted(spec, name)): raise ValueError(transfer_hint(name, why))
            take_hosted(entry, platform, name, found, read_lists.read())
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, EOFError) as error:
            NOT_BUILT[home] = ValueError(str(error) or "The archive is incomplete.")
            raise NOT_BUILT[home] from None
        return folder
    with attempt(entry, home, name, again):
        if driver and not cached and (home / "sha256").exists():
            checks = (home / "sha256").read_text().splitlines()
            expected = driver.digests(name, release.pair)
            if len(checks) != 2 or any(e and e != c for e,c in zip(expected, checks)):
                raise ValueError(f"{name} has different archive digests in {home}")
        if is_here(entry, name, platform):
            if again: (folder / ".said").unlink(missing_ok=True)       # it may have broken since its first start
            return folder
        if cached: raise ValueError(f"{folder} changed before it could be used. Try again.")
        if (folder / ".ready").is_file():
            if not marked(folder, ".ready"):
                raise ValueError(f"{folder} has no installation mark. Its files were left in place. Move it away and retry.")
            why = "is incomplete" if android_driver(spec) else f"holds other packages than those of {name}"
            print(f"{set_aside(folder)} {why}. It is made anew.", file=sys.stderr)
        page = {name: (release, release.files or [])} if several else page or catalog(entry, name)
        if not (key := spelled(name, page)): raise ValueError(f"No release named {name}")
        with tempfile.TemporaryDirectory(dir=home) as temp:
            if "built_from" in spec:
                pair = read_lists.read()["packages"][entry["id"], key] if several else dict(release=key)
                try: install(entry, spec, key, home, page[key][1], Path(temp), pair=pair)
                except (ValueError, OSError) as why:
                    NOT_BUILT[home] = why
                    raise
            else:
                chosen, files = page[key]
                install(entry, spec, key, home, files, Path(temp), chosen.day, pair=release.pair if driver else None, early=chosen.early)
        return folder

def word(entry, path, folder, spec):
    values = dict(program=str(path), folder=str(folder))
    args = [s.format(**values) for s in entry["version"]["run"]]
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    env.update({k: v.format(**values) for k, v in spec.get("environment", {}).items()})
    try:
        out = subprocess.check_output(args, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                      timeout=30, env=env, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as error:
        if "built_from" in spec:
            if isinstance(error, OSError) and error.errno != errno.ENOEXEC:
                raise ValueError(f"Cannot check {path} ({error}). Try again") from None
            if getattr(error, "returncode", 0) in (-1, -2, -9, -15):
                raise ValueError(f"Something ended {path}. Try again") from None
        advice = ("If trusted, use Open Anyway in System Settings > Privacy & Security"
                  if platform_here().startswith("mac-") else "Check permissions and libraries")
        raise BadRelease(f"Cannot start {path}. {advice}") from None
    found = re.findall(entry["version"]["read"], out, re.M)
    if not found: raise BadRelease(f"No version from {path}. Check version.read")
    return found[-1]

def checked_version(entry, spec, folder, name):
    path = program(spec, folder)
    said = word(entry, path, folder, spec)
    if not same(name, said): raise BadRelease(f"{path} says {said}, expected {name}")
    return said

def program_of(entry, folder, platform):
    spec = entry["programs"][platform]
    path = program(spec, folder)
    if is_app(spec): return path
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
        replace_note(asked, checked_version(entry, spec, folder, name))
    return path

def mark(path, folder, own=False):
    """One digest for what runs: the program and its libraries, or what a package installed. Those of a package are read as well, so that
    the first launch benefits from caching. Check local file metadata before each launch in case a build changed."""
    if not own and (folder / ".code").is_file():
        return "sha256:" + contents(folder)
    stats = sorted((p, p.stat()) for p in {path, *libraries(path.parent.iterdir())}) if own else ()
    return digest(path, folder, own, tuple((p, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino) for p, s in stats))

def sizes(folder):
    """The files that no launch writes to: programs, their libraries and the code of packages. mark() would not do: of a package it reads
    only the list of its files, which stays the same when one of them is cut."""
    files = [p for p in folder.rglob("*") if not p.is_symlink() and p.is_file()]
    kept = libraries(files) | {p for p in files if p.suffix in (".py", ".exe") or os.name != "nt" and p.stat().st_mode & 0o100}
    return {p.relative_to(folder).as_posix(): p.stat().st_size for p in kept}

def worked(folder):
    """After a good launch: how large the files of this program are when it is whole."""
    note = single(folder.parent / "worked.json")
    if not note.exists() and not (folder / ".code").is_file() and marked(folder, ".ready"):
        replace_note(note, json.dumps(sizes(folder)))

def damaged(folder):
    """A program that once worked and has lost a file or a part of one. It is put out of the way, and the next fetch() brings it anew.
    Without a note nothing is known. A program built here has checks of its own."""
    note = single(folder.parent / "worked.json")
    if not note.exists() or (folder / ".code").is_file() or not marked(folder, ".ready"): return False
    now = sizes(folder)
    try: lost = [name for name, size in json.loads(note.read_text(encoding="utf-8")).items() if now.get(name) != size]
    except (ValueError, AttributeError): lost = []
    if not lost: return False
    print(f"{set_aside(folder)} worked before, and {lost[0]} has changed since. The program is fetched again. "
          "Delete the old one by hand if nothing in it is yours", file=sys.stderr)
    note.unlink()
    digest.cache_clear()
    return True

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
                spec, assets = entry.get("programs", {}).get(platform, {}), []
                host = platform if spec else package_platform(entry)
                if host and engines.has_sets(entry["programs"][host]):
                    notes = [] if spec else [f"no program for {platform} in this release"]
                    choices = available(entry, host, tell=notes.append, names=["newest"])
                    chosen, _ = first_usable(entry, choices, host, notes.append, install=False)
                    assets = " + ".join(f"{p} {v}" for p, v in chosen.packages.items())
                    results[key] = (chosen.name, platform, assets, *notes)
                    continue
                page = catalog(entry)
                name = final_archive(entry, page) if entry.get("optional") else newest(page, entry)
                if not name:
                    results[key] = ("no release yet",)
                    continue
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

def update(entry, platform, evening):
    """One look after the page, shared by starts on the same evening."""
    if not entry.get("optional"): raise ValueError("This program is not optional")
    home = unlinked(slot(entry, "", platform).parent)
    home.mkdir(parents=True, exist_ok=True)
    with locked(home / "night", wait=False, busy="Another installation is in progress") as note, one_run(evening):
        last = note.read(11)
        if last == evening.encode(): return
        if last and not re.fullmatch(rb"\d{4}-\d\d-\d\d", last): raise ValueError(f"{note.name} holds something else")
        note.truncate(0)
        note.write(evening.encode())
        page = catalog(entry)
        if name := final_archive(entry, page):
            # Again each evening: a package that was broken may have been replaced under its name.
            if not is_here(entry, name, platform): fetch(entry, name, platform, again=True)
        elif any(not r.early for r in ordered(page)):
            raise ValueError(f"No final release has all its files for {platform} yet")

def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    ask, show, get = (commands.add_parser(name) for name in ("check", "list", "fetch"))
    send = commands.add_parser("pack")
    send.add_argument("runtime")
    send.add_argument("release")
    send.add_argument("--into", required=True, type=Path)
    receive = commands.add_parser("take")
    receive.add_argument("archive", type=Path)
    receive.add_argument("--sha256")
    receive.set_defaults(runtime="mlx-swift")
    write = commands.add_parser("packages")
    write.add_argument("runtime")
    write.add_argument("--release", help="settle just this release instead of the ten newest final releases")
    write.add_argument("--into", required=True, type=Path)
    show.add_argument("runtime")
    get.add_argument("runtime")
    get.add_argument("release", nargs="?")
    get.add_argument("--again", action="store_true")
    get.add_argument("--night", help=argparse.SUPPRESS)
    get.add_argument("--build", help="the program of this build of the release (default: the platform's own)")
    for one in (ask, show, get, write): one.add_argument("--platform", default=platform_here())
    args = parser.parse_args()
    if args.command in ("pack", "take"):
        try:
            if args.command == "take" and args.sha256 is None:
                print(file_hash(args.archive).hexdigest())
                return 1
            host = platform_here()
            book = read_lists.read()
            entry = engines.on(book.get("runtimes", {}).get(args.runtime, {}), host)
            if host != "mac-arm64" or args.runtime != "mlx-swift" or not mlx_swift(entry.get("programs", {}).get(host, {})):
                raise ValueError("Only MLX Swift for an Apple silicon Mac can be transferred.")
            if args.command == "pack": print(pack(entry, args.release, host, args.into))
            else: take(entry, host, args.archive, args.sha256, book)
            return 0
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, EOFError) as error:
            report(str(error) or "The archive is incomplete.")
            return 1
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
                platform = args.platform if android_driver(entry.get("programs", {}).get(args.platform, {})) else package_platform(listed[key])
                if not platform: raise ValueError("This runtime has no packages to settle")
                entry = engines.on(listed[key], platform)
                if not failed:
                    names = [args.release] if args.release else ()
                    choices = available(entry, platform, book, dry=False, into=args.into, names=names, again=True)
                    if args.release: requested(choices, args.release)
                    elif android_driver(entry["programs"][platform]):
                        for r in choices:
                            if r.why: report(r.why)
            elif args.command == "fetch":
                entry = engines.on(listed[key], args.platform, args.build)
                if args.night:
                    update(entry, args.platform, args.night)
                    return 0
                folder = fetch(entry, args.release, args.platform, args.again)
                print(program_of(entry, folder, args.platform))
            elif entry.get("runner") == "matrix":
                print(key, "is measured by ./bench matrix. It cannot be measured here.")
            elif args.command == "list":
                every = [(p, engines.on(listed[key], p, build)) for p, spec in listed[key].get("programs", {}).items()
                         for build in dict.fromkeys([spec.get("build"), *spec.get("builds", {})])]
                android = android_driver(entry.get("programs", {}).get(args.platform, {}))
                choices = known(entry, None, args.platform, book=book) if android else known(entry, None)
                for r in choices:
                    here = [home.parent.name for p, e in every if ((home := slot(e, r.name, p, book)) / "program/.ready").is_file()]
                    print(key, r.name, r.display_day or r.day or "", "early" if r.early else "", "fetched " + " ".join(here) if here else "")
                    if android and r.why: report(r.why)
            else:
                result = results.get(key, TimeoutError("Source timed out"))
                if isinstance(result, Exception): raise result
                print(key, *result)
        except Exception as error:
            if args.command == "fetch" and args.night:
                print(" ".join(str(error).split()) or "Installation failed", file=sys.stderr)
                return 1
            where = book.where("runtimes", key)
            said = str(error)
            if "--again" not in said: said = f"{said.rstrip('.')}. Try python3 next/releases.py list {key} --platform {args.platform}"
            print(f"{where}: {key} {said}", file=sys.stderr)
            if args.command != "check" or not entry.get("optional"): failed = True
    return int(failed)

if __name__ == "__main__":
    sys.exit(main())
