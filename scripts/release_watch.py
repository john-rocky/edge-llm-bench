#!/usr/bin/env python3
"""Compare upstream engine releases against this repo's pins and print the drift
table plus the exact next command (`./bench release-watch`). WATCHED is the list: every runtime with a row in the lists, the
places where its next release appears, and how its pinned version is read. A place that methodology/fastest-forms.tsv names
besides (the model files on the Hub, a library without a pin of ours) is compared by its day with the day the row was checked.

  ./bench release-watch --json FILE    # the newest versions as a file, for `./bench version-trigger ... --upstream FILE`

Uses `gh` for the GitHub API, signed in (`gh auth login`), and `curl` for PyPI, Maven and the Hub. Read-only: bumping a
pin stays a human decision — the flow is documented in docs/OPERATIONS.md. A program that wants the table calls look().

Exit codes: 0 every engine was looked up (a drift is marked in the table); 2 at least one could not be asked, so
nothing says that the pins are current.

--json writes one object: the newest named release of llama.cpp, ExecuTorch, MLX Swift and MLX Swift LM under the runtime's
name (llama.cpp: the build b<number> of the same commit, which has the binaries); "releases": {"llama.cpp": {"release":
"v1.2.0", "published_at": ..., "archives": {asset name: {"bytes", "sha256"} as GitHub states them}}}; "not_read": {runtime:
why}. The other names of WATCHED stand beside them with the newest final version that one of their places has. The four are
what version-trigger acts on, so they stay with the named GitHub release; the table also asks Maven for ExecuTorch, which can have a
version there before it has a release. A runtime that could not be read stands there alone, never with an older version. With
--llama-builds the object also has "llama_builds": {"newest": llama.cpp's newest build that is a day old and has its files, "builds":
{build: as in "releases"}, "not_read": {what: why}}, for that build and for each TAG (b13642) named after the option. The file is
written whole or not at all. Exit codes with --json: 0 every runtime was read, 1 one was not (the file has the others), 2 nothing
was written.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Callable, NamedTuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


ASK_S = 60     # a server that has not answered by then counts as not answering
NO_GH = "gh is not installed or not on PATH; install it (https://cli.github.com), then run gh auth login"
LLAMA = "ggml-org/llama.cpp"
# the runtimes of --json: their names in scripts/version_trigger.py --upstream, and where their releases are
FOLLOWED = {"llama.cpp": LLAMA, "executorch": "pytorch/executorch", "mlx-swift": "ml-explore/mlx-swift",
            "mlx-swift-lm": "ml-explore/mlx-swift-lm"}


class NotRead(Exception):
    """Why a runtime's newest version is not known."""


def said_by(cmd, what):
    """What a read-only command prints; NotRead when it fails or does not end in ASK_S."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=ASK_S, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except FileNotFoundError:
        raise NotRead(NO_GH if cmd[0] == "gh" else f"{cmd[0]} is not installed here") from None
    except subprocess.TimeoutExpired:
        raise NotRead(f"{what}: no answer in {ASK_S} s") from None
    if p.returncode != 0:
        last = next((ln.strip() for ln in reversed(p.stderr.splitlines()) if ln.strip()), "nothing said")
        raise NotRead(f"{what}: {cmd[0]} exit {p.returncode}: {last[:200]}")
    return p.stdout


def ask(path):
    """The GitHub API's answer to repos/<path>."""
    try:
        return json.loads(said_by(["gh", "api", f"repos/{path}"], path))
    except json.JSONDecodeError:
        raise NotRead(f"{path}: the answer is not JSON") from None


def newest_release(repo):
    """The repository's newest release (GitHub's releases/latest: no draft, no prerelease) -> (tag, when it was published)."""
    d = ask(f"{repo}/releases/latest")
    tag = d.get("tag_name") if isinstance(d, dict) else None
    if not isinstance(tag, str) or not tag:
        raise NotRead(f"{repo}/releases/latest names no release")
    return tag, d.get("published_at")


def numbers(version):
    """A final version as numbers to compare; None for a release candidate, a nightly or a revision. `git describe` of a commit
    after a release (1.0.0-10-gbd3c539) comes after that release."""
    m = re.fullmatch(r"(?:v?(\d+(?:\.\d+)+)|b(\d+))(?:-(\d+)-g[0-9a-f]+)?", version)
    if not m:
        return None
    out = [int(n) for n in (m[1] or m[2]).split(".")] + [0] * 4
    return (*out[:4], int(m[3] or 0))


def behind(pin, newest):
    """Is the pinned version older? A pin that is no version (a revision) is, unless it is the same word."""
    a, b = numbers(pin), numbers(newest)
    return pin != newest if a is None or b is None else a < b


def day_here(stamp):
    """The day of a maker's time stamp on this computer's clock, "YYYY-MM-DD": `checked_on` is written by this clock too. None without one."""
    return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().date().isoformat() if stamp else None


def newest_at(place):
    """The newest final version that a place offers -> (version, the day it came out, "YYYY-MM-DD"). place:
    github:<owner>/<repository> (its newest release), pypi:<package> (files that were not withdrawn), maven:<group>:<library>."""
    kind, _, name = place.partition(":")
    if kind == "github":
        found = {tag: day_here(at) for tag, at in [newest_release(name)]}
    elif kind == "pypi":
        try:
            releases = json.loads(said_by(["curl", "-fsSL", f"https://pypi.org/pypi/{name}/json"], place))["releases"]
            found = {v: day_here(min(f["upload_time_iso_8601"] for f in files)) for v, files in releases.items()
                     if any(not f.get("yanked") for f in files)}
        except (AttributeError, KeyError, TypeError, ValueError):
            raise NotRead(f"{place}: an answer of another shape than expected") from None
    elif kind == "maven":
        group, _, library = name.partition(":")
        host = "dl.google.com/dl/android/maven2" if group.startswith(("com.google.", "androidx.")) else "repo1.maven.org/maven2"
        text = said_by(["curl", "-fsSL", f"https://{host}/{group.replace('.', '/')}/{library}/maven-metadata.xml"], place)
        day = re.search(r"<lastUpdated>(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)", text)       # of the version that came last
        found = dict.fromkeys(re.findall(r"<version>([^<]+)</version>", text), day_here("{}-{}-{}T{}:{}:00Z".format(*day.groups())) if day else None)
    else:
        raise NotRead(f"{place}: no such kind of place")
    final = [v for v in found if numbers(v)]
    if not final:
        raise NotRead(f"{place} names no final version" + (f" ({next(iter(found))!r})" if found else ""))
    tag = max(final, key=numbers)
    return tag, (found[tag] or "")[:10] or None


# the llama.cpp release assets the bench runs (iPhone + Mac, Android) and the Mac CLI tar
LLAMA_ASSETS = ("llama-{tag}-xcframework.zip", "llama-{tag}-bin-android-arm64.tar.gz",
                "llama-{tag}-bin-macos-arm64.tar.gz")
# its plain (CPU) archive for each platform, as releases/index.json lists a build (scripts/upstream_index.py)
LLAMA_ARCHIVES = {"android-arm64": "llama-{tag}-bin-android-arm64.tar.gz", "linux-x64": "llama-{tag}-bin-ubuntu-x64.tar.gz",
                  "macos-arm64": "llama-{tag}-bin-macos-arm64.tar.gz", "windows-x64": "llama-{tag}-bin-win-cpu-x64.zip"}
# and, when the build has it, the one that runs on the GPU and the NPU of a Snapdragon phone
LLAMA_SNAPDRAGON = "llama-{tag}-bin-android-arm64-snapdragon.tar.gz"


def llama_files(page, name=None):
    """What --json says of a build of llama.cpp from the answer about its release PAGE: the named release it belongs to, when it
    came out, its archives with the sums GitHub gives. NotRead while the page lacks one of LLAMA_ASSETS: the binaries come some
    minutes after the tag."""
    build = page["tag_name"]
    there = {a.get("name"): a for a in page.get("assets") or [] if a.get("state", "uploaded") == "uploaded"}
    lacks = [n for n in (x.format(tag=build) for x in LLAMA_ASSETS) if n not in there]
    if lacks:
        raise NotRead(f"{f'{name} is {build}, whose' if name else f'the {build}'} release page lacks {', '.join(lacks)}")
    known = dict.fromkeys(x.format(tag=build) for x in (*LLAMA_ASSETS, *LLAMA_ARCHIVES.values(), LLAMA_SNAPDRAGON))
    return {"release": name, "published_at": page.get("published_at"), "archives": {
        n: {"bytes": there[n].get("size"), "sha256": there[n]["digest"][7:]} for n in known
        if n in there and re.fullmatch(r"sha256:[0-9a-f]{64}", str(there[n].get("digest")))}}


def llama_builds(asked=()):
    """llama.cpp's newest build that is a day old and has its files, and each build ASKED for ("b13642"), of any age -> {"newest":
    build, "builds": {build: what llama_files says}, "not_read": {what: why}}. Several builds come out a day; what is wrong with
    one is mostly known, and mended in the next, within a day."""
    day_old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out, whys = {"builds": {}, "not_read": {}}, []
    try:
        pages = [p for p in ask(f"{LLAMA}/releases?per_page=100") if re.fullmatch(r"b\d+", str(p.get("tag_name"))) and not p.get("draft")
                 and str(p.get("published_at")) <= day_old]
        for page in sorted(pages, key=lambda p: -int(p["tag_name"][1:])):
            try:
                out["builds"][page["tag_name"]] = llama_files(page)
                out["newest"] = page["tag_name"]
                break
            except NotRead as e:
                whys.append(str(e))
        else:
            raise NotRead(whys[0] if whys else f"{LLAMA}/releases lists no build that is a day old")
    except (NotRead, AttributeError, KeyError, TypeError, ValueError) as e:
        out["not_read"]["the newest build"] = str(e)
    for build in asked:
        try:
            out["builds"][build] = llama_files({**ask(f"{LLAMA}/releases/tags/{build}"), "tag_name": build})
        except (NotRead, AttributeError, KeyError, TypeError, ValueError) as e:
            out["not_read"][build] = str(e)
    return out


def llama_build():
    """(build, what "releases" says of it) for the newest named release of llama.cpp. It publishes two kinds: several
    b-builds a day, prereleases with the binaries, and named releases (v0.7.0, 2026-10-15) with notes and nothing to install. The named release is followed; its build is the b-tag on the same commit. It is not there yet while
    that build's page lacks one of LLAMA_ASSETS: the binaries come some minutes after the tags."""
    name, published = newest_release(LLAMA)
    commit = ask(f"{LLAMA}/commits/{name}")
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not re.fullmatch(r"[0-9a-f]{40}", str(sha)):
        raise NotRead(f"{name} names no commit")
    tags = said_by(["git", "ls-remote", "--tags", f"https://github.com/{LLAMA}", "b*"], f"the tags of {LLAMA}")
    builds = [int(m[1]) for m in re.finditer(rf"(?m)^{sha}\s+refs/tags/b(\d+)(?:\^\{{\}})?$", tags)]
    if not builds:
        raise NotRead(f"{name} has no build on its commit yet (no b-tag on {sha[:9]})")
    build = f"b{max(builds)}"
    return build, dict(llama_files({**ask(f"{LLAMA}/releases/tags/{build}"), "tag_name": build}, name), published_at=published)


# Repairs that a maker puts on main without a release: the files that decide how our model files come out (Core AI's export of
# Qwen 3 and Gemma 4 for the Neural Engine). A whole folder would name every new model there.
ON_MAIN = {"apple/coreai-models": (
    *(f"python/src/coreai_models/{name}.py" for name in ("export/ios", "export/mlir_ops", "primitives/ios/cache", "primitives/ios/mlp",
                                                         "primitives/ios/sdpa", "models/ios/qwen3", "models/ios/gemma4_text")),
    "models/gemma4/export.py")}


def since_ours(repo, ours):
    """github:<repo>@main: the commits on main after our revision that touch a file of ON_MAIN, the newest first, each
    "<nine digits> <day> <title>"."""
    start, found = ask(f"{repo}/commits/{ours}")["commit"]["committer"]["date"], {}
    for path in ON_MAIN[repo]:
        commits = ask(f"{repo}/commits?sha=main&path={path}&per_page=100")
        if not commits:
            raise NotRead(f"{repo}: no commit on main touches {path}; does ON_MAIN name a file that is there?")
        found.update(((c["commit"]["committer"]["date"], c["sha"]), f"{c['sha'][:9]} {day_here(c['commit']['committer']['date'])} "
                      f"{c['commit']['message'].splitlines()[0]}") for c in commits if c["commit"]["committer"]["date"] > start)
    return [found[at] for at in sorted(found, reverse=True)]


class Watched(NamedTuple):
    name: str               # as the table and --json call it
    runtime: str            # the runtime of the lists that it belongs to
    places: tuple           # where its next release appears (newest_at; @main: since_ours); the newest one counts
    pins: Callable          # environment.lock.json's arms -> the versions that our rows run
    action: str             # what to do about a newer one; {pin} = the newest version we run


def _litert(arms):
    captures = arms["litert-lm"].get("captures", {}).values()
    return [max((c["tag"] for c in captures if c.get("tag")), key=numbers, default=arms["litert-lm"].get("default_tag"))]


def _swift(arms):
    # the Mac's pin is a release (arms.mlx-swift-lm.mac.tag); an older checkout has a revision only
    return [(arms["mlx-swift-lm"].get("mac") or {}).get("tag") or (arms["mlx-swift-lm"].get("revision") or "")[:8]]


def _ortgenai(arms):
    arm = arms["onnxruntime-genai"]
    return [arm["mac"]["packages"]["onnxruntime-genai"],
            *(re.search(r"/v([\d.]+)/", arm[p][f]["url"])[1] for p, f in (("android", "release_aar"), ("ios", "release_zip")) if p in arm)]


SWIFT = ("pinned BY REVISION in project.yml (floating-branch incident), with mlx-swift at the newest release in its range; the lock's "
         "mac block (tag, revision, since) — bump deliberately, never track main")
ORT = ("docs/ortgenai-arm-v1.md 'Pins and sources': GenAI and ONNX Runtime are pinned together, on the Mac (Python packages) and on "
       "the phones (our runner built against the release)")
MLX = ("docs/dashboard-cells-v1.md 'MLX in two versions in one session': an environment (tools/python-envs) and an entry in "
       "ops/beside-pins.json put it beside the pinned one")
WATCHED = (
    Watched("litert-lm", "litert-lm", ("github:google-ai-edge/LiteRT-LM", "pypi:litert-lm-api"), _litert,
            "./bench regress matrices/release-regression-litert.cells --engine litert-lm --baseline engine:{pin}  (bump LITERTLM_TAG "
            "in bootstrap.sh first)"),
    Watched("llama.cpp", "llama.cpp", (f"github:{LLAMA}",), lambda arms: [arms["llama.cpp"]["tag"]],
            "docs/OPERATIONS.md 'An engine shipped a release', llama.cpp: the lock, android/engine-pins.json, the Vendored "
            "xcframework + .tag, android/scripts/fetch_llama_android.sh"),
    Watched("executorch", "executorch", ("github:pytorch/executorch", "maven:org.pytorch:executorch-android"),
            lambda arms: [arms["executorch"]["tag"]],
            "docs/executorch-arm-v1.md 'Pins and artifact provenance': build its runners, then compare the answers on our model files "
            "with the pinned version's before any speed"),
    Watched("onnxruntime-genai", "onnxruntime-genai", ("github:microsoft/onnxruntime-genai", "pypi:onnxruntime-genai"), _ortgenai, ORT),
    Watched("onnxruntime", "onnxruntime-genai", ("github:microsoft/onnxruntime", "pypi:onnxruntime"),
            lambda arms: [arms["onnxruntime-genai"]["mac"]["packages"]["onnxruntime"],
                          arms["onnxruntime-genai"]["android"]["onnxruntime_android"]["maven"].rpartition(":")[2]], ORT),
    Watched("onnxruntime-ep-webgpu", "onnxruntime-genai", ("pypi:onnxruntime-ep-webgpu",),
            lambda arms: [arms["onnxruntime-genai"]["mac"]["packages"]["onnxruntime-ep-webgpu"]], ORT),
    Watched("mlx-swift", "mlx-swift", ("github:ml-explore/mlx-swift",), lambda arms: [arms["mlx-swift-lm"]["mac"]["mlx_swift"]], SWIFT),
    Watched("mlx-swift-lm", "mlx-swift", ("github:ml-explore/mlx-swift-lm",), _swift, SWIFT),
    Watched("mlx", "mlx-lm", ("pypi:mlx", "github:ml-explore/mlx"), lambda arms: [arms["mlx-lm"]["mac"]["packages"]["mlx"]], MLX),
    Watched("mlx-lm", "mlx-lm", ("pypi:mlx-lm", "github:ml-explore/mlx-lm"),
            lambda arms: [arms["mlx-lm"]["mac"]["packages"]["mlx-lm"]], MLX),
    Watched("core-ai", "core-ai", ("github:apple/coreai-models",), lambda arms: [arms["coreai-models"]["tag"]],
            "best-effort arm: PLE models still need an engine patch that is not in this repository (COREAI_STATIC_INPUTS)"),
    Watched("core-ai main", "core-ai", ("github:apple/coreai-models@main",), lambda arms: [arms["coreai-models"]["stock-v1"]["commit"][:9]],
            "our files are exports of the pinned revision (docs/coreai-arm-v1.md), so a repair of the export reaches our rows with new "
            "files only. Commits since then that touch it:"),
    Watched("uzu", "uzu", ("pypi:uzu", "github:trymirai/uzu"), lambda arms: [arms["uzu"]["tag"]],
            "docs/uzu-arm-v1.md 'Pins and artifact provenance': the converter has to write a layout that this version of the engine "
            "reads, so the two pins move together"),
)


class Found(NamedTuple):
    name: str               # these two as in WATCHED
    runtime: str
    pins: list              # the versions that our rows run, the oldest first
    newest: str             # None: not known, `why` says the reason
    day: str                # "YYYY-MM-DD", the day the newest came out; None: not known
    behind: bool            # is one of the pins older than the newest?
    why: str
    action: str
    news: list              # for a line that follows main: the commits that we do not have; else empty


SHAPE = (AttributeError, IndexError, KeyError, TypeError, ValueError)      # an answer or a lock that is built in another way


def newest_version(line):
    """The newest version of a line of WATCHED that has versions -> (version, its day or None). Every place has to answer; where two
    have the same version, the day of the first one counts."""
    try:
        if line.name == "llama.cpp":
            build, more = llama_build()
            return build, day_here(more["published_at"])
        return max((newest_at(p) for p in line.places), key=lambda found: numbers(found[0]))
    except SHAPE as e:      # one runtime's answer never costs the others
        raise NotRead(f"an answer of another shape than expected ({type(e).__name__}: {e})") from None


def newest_of(line, arms):
    """One line of WATCHED -> Found."""
    pins, newest, day, why, news = [], None, None, None, []
    try:
        pins = sorted(set(line.pins(arms)), key=lambda p: (numbers(p) or (), p))
        if line.places[0].endswith("@main"):
            news = since_ours(line.places[0][len("github:"):-len("@main")], pins[0])
            newest, day = news[0].split(" ")[:2] if news else (pins[0], None)
        else:
            newest, day = newest_version(line)
    except NotRead as e:
        why = str(e)
    except SHAPE as e:
        why = (f"an answer of another shape than expected ({type(e).__name__}: {e})" if pins else
               f"environment.lock.json does not say which version we run ({type(e).__name__}: {e})")
    is_behind = newest is not None and any(behind(p, newest) for p in pins)
    return Found(line.name, line.runtime, pins, newest, day, is_behind, why, line.action.replace("{pin}", pins[-1] if pins else "?"), news)


MODEL_FILES = (".litertlm", ".task", ".tflite", ".gguf", ".pte", ".onnx", ".onnx_data", ".safetensors", ".mlirb")


def hub_files(name):
    """hub:<owner>/<repository>[@<branch>]: its model files -> [(the day of the last commit that changed it, path)]."""
    repo, _, branch = name.partition("@")
    url, files = f"https://huggingface.co/api/models/{repo}/tree/{branch or 'main'}?recursive=true&expand=true", []
    while url:      # fifty files an answer; the head of each names the next one
        head, _, body = said_by(["curl", "-fsSL", "-D", "-", url], f"hub:{name}").rpartition("\n\n")
        files += [(day_here(f["lastCommit"]["date"]), f["path"]) for f in json.loads(body) if f["path"].endswith(MODEL_FILES)]
        more = re.search(r'(?im)^link: *<([^>]+)>; *rel="next"', head)
        url = more[1] if more else None
    if not files:
        raise NotRead(f"hub:{name} has no model file")
    return files


def since_checked(place, runtime, checked):
    """A place of the table without a line in WATCHED -> Found: did anything come out on the day (a date) its rows were checked,
    or since? That day counts, since nobody knows which of the two was first."""
    newest, day, why, news = None, None, None, []
    try:
        if place.startswith("hub:"):
            files = hub_files(place[len("hub:"):])
            newest = day = max(files)[0]
            news = [f"{path} {at}" for at, path in sorted(files, reverse=True) if at >= checked.isoformat()]
        else:
            newest, day = newest_at(place)
            if not day:
                raise NotRead(f"{place} does not say when {newest} came out")
    except NotRead as e:
        newest, why = None, str(e)
    except SHAPE as e:
        why = f"an answer of another shape than expected ({type(e).__name__}: {e})"
    return Found(place, runtime, [f"checked {checked}"], newest, day, newest is not None and day >= checked.isoformat(), why,
                 "is it a faster form? Then write the day into checked_on of every row of methodology/fastest-forms.tsv that names it", news)


def places_of_table():
    """{place: (runtime, the oldest day on which a row that names it was checked)} for what WATCHED does not have."""
    import fastest_forms      # here, since --json has no need of the table
    rows, out = fastest_forms.table(), {}
    if not rows:
        raise NotRead(f"{fastest_forms.TABLE} has no rows")
    for x in rows:
        for place in x["watch"]:
            if not any(place in line.places for line in WATCHED):
                runtime, day = out.get(place, (x["runtime"], x["checked_on"]))
                out[place] = runtime, min(day, x["checked_on"])
    return out


def look():
    """Our pins beside the newest versions: one Found for each line of WATCHED, then one for each other place of the table. What is not
    known costs its own line only."""
    with open(os.path.join(ROOT, "environment.lock.json"), encoding="utf-8") as fh:
        arms = json.load(fh)["arms"]
    try:
        places, broken = places_of_table(), []
    except (ImportError, NotRead, OSError, ValueError) as e:
        places, broken = {}, [Found("fastest-forms.tsv", "", [], None, None, False, f"the table could not be read: {e}", "", [])]
    with ThreadPoolExecutor(8) as pool:
        lines = pool.map(lambda line: newest_of(line, arms), WATCHED)
        besides = pool.map(lambda place: since_checked(place, *places[place]), sorted(places))
        return [*lines, *besides, *broken]


def others():
    """The lines of WATCHED that --json gives beside FOLLOWED: everything that has versions; a commit on main is none."""
    return [line for line in WATCHED if line.name not in FOLLOWED and not line.places[0].endswith("@main")]


def newest():
    """What --json writes: only what was read now."""
    out, not_read = {"releases": {}}, {}
    for runtime, repo in FOLLOWED.items():
        try:
            if runtime == "llama.cpp":
                out[runtime], out["releases"][runtime] = llama_build()
                continue
            tag, _ = newest_release(repo)
            if not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
                raise NotRead(f"its newest release is called {tag!r}, not a version")
            out[runtime] = tag
        except NotRead as e:
            not_read[runtime] = str(e)
        except (AttributeError, KeyError, TypeError, ValueError) as e:      # one runtime's answer never costs the others
            not_read[runtime] = f"an answer of another shape than expected ({type(e).__name__}: {e})"
    with ThreadPoolExecutor(8) as pool:
        for line, answer in [(line, pool.submit(newest_version, line)) for line in others()]:
            try:
                out[line.name] = answer.result()[0]
            except NotRead as e:
                not_read[line.name] = str(e)
    return {**out, "not_read": not_read}


def write_newest(path, builds=None):
    """--json: PATH whole, or as it was -> the exit code. BUILDS: also "llama_builds", with these builds besides the newest."""
    found = newest()
    if builds is not None:
        found["llama_builds"] = llama_builds(builds)
        for what, why in found["llama_builds"]["not_read"].items():
            print(f"llama.cpp, {what}: not read: {why}")
    for runtime in (*FOLLOWED, *(line.name for line in others())):
        name = found["releases"].get(runtime, {}).get("release")
        print(f"{runtime}: {found[runtime]}{f' ({name})' if name else ''}" if runtime in found
              else f"{runtime}: not read: {found['not_read'][runtime]}")
    path = os.path.abspath(path)
    try:
        fd, new = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(found, indent=1) + "\n")
            os.chmod(new, 0o644)
            os.replace(new, path)
        except BaseException:
            os.unlink(new)
            raise
    except OSError as e:
        print(f"{path}: not written: {e}", file=sys.stderr)
        return 2
    return 1 if found["not_read"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", metavar="FILE", help="write the newest versions into FILE instead of printing the table")
    ap.add_argument("--llama-builds", nargs="*", metavar="TAG", help="with --json: also llama.cpp's newest build, and these")
    args = ap.parse_args(argv)
    if args.llama_builds is not None and not (args.json and all(re.fullmatch(r"b\d+", tag) for tag in args.llama_builds)):
        ap.error("--llama-builds goes with --json and takes build tags (b13642)")
    if args.json:
        return write_newest(args.json, args.llama_builds)
    rows = look()
    print(f"{'arm':22} {'pinned':18} {'latest':12}  action")
    print("-" * 100)
    own = {line.name for line in WATCHED}
    for r in rows:
        if r.name not in own and r.newest and not r.behind:
            continue        # counted below
        # a place that did not answer is not drift
        mark = "  <-- DRIFT" + (f", the newest is from {r.day}" if r.day else "") if r.behind else ""
        print(f"{r.name:22} {', '.join(r.pins):18} {r.newest or '(unknown)':12}" + mark)
        if r.behind:
            print(f"{'':22} next: {r.action}")
            for commit in r.news:
                print(f"{'':24} {commit}")
    if quiet := sum(r.name not in own and r.newest is not None and not r.behind for r in rows):
        print(f"\nNothing new since their rows were checked: {quiet} more places that methodology/fastest-forms.tsv names.")
    unknown = [r for r in rows if not r.newest]
    if unknown:
        print(f"\nCould not look up {', '.join(r.name for r in unknown)}: {unknown[0].why}. Nothing says these pins are current.")
        return 2
    if not any(r.behind for r in rows):
        print("\nall pins current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
