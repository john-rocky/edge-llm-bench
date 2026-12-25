"""The engine builds of a list: the pinned releases, a newer release beside them, and a build the settings name.

A build is a folder of <bin dir>, checked against android/engine-pins.json. One that is not there is fetched: LiteRT-LM
and ExecuTorch from the public archives releases/index.json names, llama.cpp from its own release. A build that is not in the pins
gets an entry in a file of the run (BENCH_EXTRA_PINS), never in the repository's.
"""
import collections
import hashlib
import http.client
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import time
import urllib.request
import zlib

import settings
from settings import ROOT
import pin_bump
import pin_watch
from pins_add import TOOLS, Refused, build_entry
from release_manifest import by_key
import run_cell
import run_ddp
import side_build_fetch
from store import Bucket
from validate_cells import PAIR_MARKS, parse_line, validate_file
from version_trigger import phone_builds, twin_of, twin_options, version_key
import turns

INDEX = os.environ.get("BENCH_RELEASES_INDEX") or pin_bump.PUBLIC_INDEX
RAW, GIT = "https://raw.githubusercontent.com", "https://github.com"
Build = collections.namedtuple("Build", "engine label local")      # the fields side_build_fetch reads
ENTRY = "pins-entry.json"
OWN = "-own"         # ends the turns= label of a model's second job: each runtime's own file, whatever its bits
NAMES = {"litert-lm": "LiteRT-LM"}      # as a sentence names a runtime


RETRY_S = (5, 30)
LATER = "is for a newer version of this program", " Write the sha of a newer commit into your workflow, or update your clone."


def read_index():
    """The published index of this repository's releases. When nobody answers, or in a form that this version cannot read, it is the copy in
    the checkout, which knows no release that came later. Then "older" is what to tell the user, each time."""
    if "://" not in INDEX:
        return own_index()
    for wait in (*RETRY_S, None):
        try:
            with urllib.request.urlopen(INDEX, timeout=60) as answer:
                index, why = json.load(answer), None
            break
        except (OSError, http.client.HTTPException, ValueError) as exc:
            index, why = None, exc
            time.sleep(wait or 0)
    try:
        if index is not None:
            above_pinned(index, run_cell.load_pins())
            return index
    except NO_FORM as exc:
        why = exc
    words, cure = LATER if index is not None or getattr(why, "code", None) == 404 else ("could not be fetched", "")
    print(f"releases/index.json: the newest one {words} ({type(why).__name__}: {why}), the one of this checkout counts")
    return {**own_index(), "older": f"The newest index of releases {words}, so this run measures no release that came out after this program.{cure}"}


def own_index():
    """The index this checkout holds."""
    with open(INDEX if "://" not in INDEX else side_build_fetch.INDEX) as fh:
        return json.load(fh)


def index_for(s):
    """The index a run goes by. With "new_releases": false nobody asks what was published after this checkout."""
    if s.get("devices") == [settings.THIS_MAC] and "://" not in INDEX:
        # A local copy of the published index can disappear too. The pin always has its own index.
        if not s["new_releases"]:
            return json.loads(Path(side_build_fetch.INDEX).read_text())
        try:
            index = read_index()
            if isinstance(index["latest"], dict) and isinstance(index["releases"], list):
                return index
        except (OSError, *NO_FORM):
            pass
        return {**json.loads(Path(side_build_fetch.INDEX).read_text()),
                "older": "The newest index of releases could not be read, so this Mac runs the pinned program."}
    return read_index() if s["new_releases"] else own_index()


def ours(path):
    """A list of this repository, not one that somebody wrote beside the settings."""
    return os.path.realpath(path).startswith(os.path.join(os.path.realpath(ROOT), "matrices") + os.sep)


def not_yet(path):
    """{why: [models]} of the models that are followed and that no job of this list measures. scripts/model_list.py writes
    them at the end of its lists, one a line. Models that are only too large for the phone share one reason."""
    with open(path) as fh:
        end = fh.read().partition("\n# Not in this list yet:\n")[2]
    out = {}
    for name, _, why in (line.strip("# ").partition(": ") for line in end.splitlines()):
        size = re.fullmatch(r"its files (?:with the same bits )?are (\S+ GB); this run takes files of up to (\S+ GB)", why)
        out.setdefault(f"files over the {size[2]} of this run" if size else why, []).append(f"{name} ({size[1]})" if size else name)
    return out


AHEAD = "only a newer version of this program knows this model"


def label_of(line):
    """The rows of one turns= label are one job and one model. The job LABEL-own, a model's second one, is LABEL's."""
    return options(line).get("turns", "").removesuffix(OWN) or model_of([line])


def is_second(line):
    """Is this row one of a model's second job? It stands behind all models and is the first to be left out when a week would pass its cost limit."""
    return options(line).get("turns", "").endswith(OWN)


def own_build(line):
    """The label of the build of one's own that this row runs, as the setting engines names it; "" for every other row."""
    named = re.fullmatch(r"own-(.+)-[0-9a-f]{8}", options(line).get("beside", ""))
    return named[1] if named else ""


NEITHER = "neither the release nor your build {}"
WITHOUT = "without the new release, because your build {} comes first"


OLDER = "without the older version beside the new one"


def again_in(rows, again):
    """{a row: the older version that runs beside it once more} of these rows; again = week.alone_again."""
    return {what: build for what, build in map(same_row, rows) if build and again.get(what) == build}


def own_builds(lines):
    """The builds of one's own in these rows, in words."""
    return " and ".join(dict.fromkeys(filter(None, map(own_build, lines))))


TAKEN_FIRST = "# Taken first, and left out last:"


def taken_first(path, lines):
    """The rows of a list with the models in front that its head names. They stand further down in the file, because older versions of this program
    take the first five models of the file as they stand."""
    with open(path) as fh:
        named = next((line.removeprefix(TAKEN_FIRST).split(",") for line in fh if line.startswith(TAKEN_FIRST)), [])
    place = {name.strip(): n for n, name in enumerate(named)}
    return sorted(lines, key=lambda line: len(place) if is_second(line) else place.get(label_of(line), len(place)))


def first_models(lines, count):
    """(the rows of the first models of a list, the names of the others)"""
    names = list(dict.fromkeys(map(label_of, lines)))
    return [line for line in lines if label_of(line) in names[:count]], names[count:]


def affordable(lines, dollars, limit, phones):
    """How many models of a list one phone can pay for, from its front and by estimate; dollars = {name: its job}. The files
    of the others are not even copied. A phone may take a quarter more than its even part, since phones differ; what the
    week really spends is held by the limit itself (cloud.py). It is one model at least, and all up to the first one with each build of one's
    own: whether the money reaches that far is for the whole week to say (week.without_a_job)."""
    names, left = list(dict.fromkeys(map(label_of, lines))), 1.25 * limit / phones
    first = {build: names.index(label_of(line)) + 1 for line in reversed(lines) if (build := own_build(line))}
    for n, name in enumerate(names):
        left -= dollars.get(name, 0)
        if left < 0:
            return max(1, n, *first.values())
    return len(names)


def as_pinned(lines, pins, log):
    """The rows of the bench's own list with the builds this checkout pins. The newest list may come from a day after them:
    a newer build then stands beside the pinned one (with_twins), and not in its place."""
    out, others = [], {}
    for line in lines:
        runtime, build = line.split()[1], options(line).get("engine-build", "")
        pin, named = pins["android_pins"].get(runtime), re.fullmatch(r"(v[0-9.]+|b\d+)(-pregpu|-snapdragon|)", build)
        if pin and named and named[1] != pin and "beside" not in options(line):
            line = line.replace(f"engine-build={build}", f"engine-build={pin}{named[2]}")
            others[build] = f"{pin}{named[2]}"
        out.append(line)
    for build, pinned in others.items():
        log(f"the list names {build}; this version of the bench runs its pinned {pinned}")
    return out


def on_this_phone(lines, device, pins, gpu=None):
    """The rows with llama.cpp's build for this phone, where a row on the CPU names none: with an Adreno GPU, so with a Qualcomm chip, it is
    the release's build for Snapdragon, made for these chips. Every other phone runs the general one for Android, the pinned."""
    label = f"{pins['android_pins']['llama.cpp']}-snapdragon"
    if gpu is None:
        gpu = run_ddp.device_entry(device).get("gpu")
    if gpu != "adreno" or label not in pins["llama.cpp"]:
        return lines
    return [twin_of(line, {"engine-build": label}) if line.split()[1] == "llama.cpp" and not {"backend", "engine-build", "ubatch"} & set(options(line))
            else line for line in lines]


def fetched(url, sure=False):
    """What stands behind this address, asked for twice. "Not found" is an answer the first time, unless the file must be there (sure)."""
    for wait in (*RETRY_S[:1], None):
        try:
            with urllib.request.urlopen(url, timeout=60) as answer:
                return answer.read()
        except (OSError, http.client.HTTPException) as exc:
            if wait is None or getattr(exc, "code", None) == 404 and not sure:
                raise
            time.sleep(wait)


def newest_commit(repo):
    """The sha of main's newest commit, from the door that git itself asks. The host of the files answers for the name "main" with a file
    that can be 300 seconds old, so in the minutes after a push it gives the list before it; for a sha it gives that commit's file."""
    found = re.search(rb"([0-9a-f]{40}) refs/heads/main\n", fetched(f"{GIT}/{repo}/info/refs?service=git-upload-pack"))
    if not found:
        raise OSError("the answer names no main")
    return found[1].decode()


def beside_main(path, commit):
    """A sentence on how the list here stands to main's newest commit, from the history of this checkout; "" where there is none."""
    import session      # it imports this module
    if session.of_git(ROOT, "status", "--porcelain", "--", path):
        return "The one here has changes that are in no commit. "
    history = session.of_git(ROOT, "rev-list", "HEAD")
    return "" if history is None else "The one here builds on that commit. " if commit in history.split() else "This clone does not have that commit yet. "


def newest_list(path, folder, log):
    """(a list of this repository as its newest main has it, with its <list>.files.json, ""): a model added there is measured in the
    next run without a hand. The user's own list stays as it is here. So does every list when the newest one has a row that this
    version cannot read, or is not to be had; then the second is what to tell the user, each time."""
    if "://" not in INDEX or not ours(path):
        return path, ""

    def own(words, why, cure=""):
        log(f"{os.path.basename(path)}: the newest one {words} ({why}), the one of this checkout counts")
        return path, f"The newest list of models {words}, so this run measures the list of its own version.{cure}"
    texts, where, commit = {}, INDEX.rsplit("/releases/", 1)[0], ""
    main = re.fullmatch(re.escape(RAW) + "/([^/]+/[^/]+)/main", where)      # else an index of one's own, with the lists beside it
    if main:
        try:
            commit = newest_commit(main[1])
        except (OSError, http.client.HTTPException) as exc:
            return own("could not be fetched", f"the newest commit of main: {exc}")
        where = f"{RAW}/{main[1]}/{commit}"
    for name in (os.path.basename(path), os.path.basename(path).removesuffix(".cells") + ".files.json"):
        try:
            texts[name] = fetched(f"{where}/matrices/{name}", sure=bool(commit) and name.endswith(".cells"))      # the host may not know a new sha yet
        except (OSError, http.client.HTTPException) as exc:
            if getattr(exc, "code", None) != 404:
                return own("could not be fetched", f"{name}: {exc}")
            if name.endswith(".cells"):
                return own(LATER[0], f"{name} is not there any more", LATER[1])
    os.makedirs(folder, exist_ok=True)
    for name, text in texts.items():
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(text)
    newest = os.path.join(folder, os.path.basename(path))
    mac = os.path.basename(path) == "mac-weekly-v1.cells"
    extra = {}
    if mac:
        import this_mac
        try:
            extra = this_mac.newest_tables(Path(newest), where, fetched)
        except (OSError, http.client.HTTPException) as exc:
            return own("could not be fetched", exc)
        except (*NO_FORM, IndexError) as exc:
            return own(LATER[0], exc, LATER[1])
    if errors := validate_file(newest, **extra)[0]:
        return own(LATER[0], errors[0].replace(folder + os.sep, ""), LATER[1])
    yours, public = ([row for line in Path(p).read_text().splitlines() if (row := line.partition("#")[0].strip())] for p in (path, newest))
    if yours != public:
        label = (lambda row: row.split()[2]) if mac else label_of
        there = set(map(label, public))
        alone = dict.fromkeys(name for name in map(label, yours) if name not in there)
        log(f"{os.path.basename(path)}: the list {f'of main at its newest commit, {commit[:9]},' if commit else 'beside BENCH_RELEASES_INDEX'} counts, "
            f"not the one here{', which also has ' * bool(alone)}{', '.join(alone)}. {beside_main(path, commit) if commit else ''}"
            'To measure the one here, set "new_models": false')
    return newest, ""


NO_FORM = AttributeError, KeyError, TypeError, ValueError      # the index has another form than this version knows


def newer(index, pins):
    """{runtime: the newest release above the pinned one}"""
    try:
        return above_pinned(index, pins)
    except NO_FORM as exc:
        print(f"releases/index.json is not in the form this version knows ({type(exc).__name__}: {exc}): no new release")
        return {}


def android_builds(index):
    """{LiteRT-LM release: its published builds for Android}. A run needs both, the standard one and the one for the GPU."""
    return pin_watch.indexed_bundles(index, "android-arm64", ("standard", "pregpu"), by_key(index["releases"], "tag"))


def half_there(index, above):
    """The newest LiteRT-LM release above this one that has one of its two Android builds only, or ""."""
    order = lambda tag: version_key("litert-lm", tag)  # noqa: E731
    return max((tag for tag, builds in android_builds(index).items() if len(builds) == 1 and order(tag) > order(above)), key=order, default="")


def above_pinned(index, pins):
    """LiteRT-LM needs both Android archives; llama.cpp's newest checked release is a word of the index ("upstream")."""
    pinned, out = pins["android_pins"], {}
    found = {"litert-lm": [tag for tag, builds in android_builds(index).items() if len(builds) == 2],
             "llama.cpp": [tag for tag in [(index.get("upstream") or {}).get("llama.cpp")] if tag]}
    for runtime, tags in found.items():
        above = [t for t in tags if version_key(runtime, t) > version_key(runtime, pinned[runtime])]
        if above:
            out[runtime] = max(above, key=lambda t: version_key(runtime, t))
    return out


def options(line):
    return parse_line(line)[4]


def same_row(row):
    """(a row without its builds, their launch settings and context history, the release it runs beside the pin or "")."""
    words = row.split()
    skip = PAIR_MARKS | {"engine-build", "ubatch", "runs"}
    return (" ".join([*words[:4], *(w for w in words[4:] if w.partition("=")[0] not in skip)]),
            next((w[len("beside="):] for w in words if w.startswith("beside=")), ""))


def model_of(rows):
    """The model a job is about: the repository name of its first row (ORG/REPO, on an iPhone ORG/REPO/FILE) without the
    words for a file format."""
    return re.sub(r"-(it|litert|lm|gguf|mlx|[0-9]bit)(?=-|$)", "", rows[0].split()[2].split("/")[1].lower())


def build_of(line, pins, phone=None):
    """(runtime, label) of the build a row runs on this phone (android/phone-settings.json); None for a runtime whose builds have no
    public archive."""
    _, runtime, _, _, opts = parse_line(line)
    opts = {**opts, **run_cell.phone_settings.row_options(runtime, opts, phone, pins["android_pins"].get("llama.cpp"))}
    if runtime not in ("litert-lm", "llama.cpp") and (runtime, opts.get("backend")) != ("executorch", "xnnpack"):
        return None
    return runtime, opts.get("engine-build") or pins["android_pins"][runtime]


def folder_of(bin_dir, runtime, label):
    return os.path.join(bin_dir, {"litert-lm": "", "llama.cpp": "llama-", "executorch": "executorch-"}[runtime] + label)


def fetch(bin_dir, runtime, label, index, log):
    """The build's folder on this computer, fetched when it is not there -> its pins entry, which lies in the folder. None
    for a folder somebody else put there."""
    local = folder_of(bin_dir, runtime, label)
    if os.path.isdir(local):
        entry = os.path.join(local, ENTRY)
        return json.load(open(entry)) if os.path.isfile(entry) else None
    source = side_build_fetch.source(Build(runtime, label, local), index)
    if source is None:
        raise SystemExit(f"{runtime} {label}: no published archive of this build")
    log(f"{runtime} {label}: fetching {source.name}")
    os.makedirs(bin_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".fetch-", dir=bin_dir) as scratch:
        staged = source.get(Path(scratch), lambda: None)
        if runtime == "litert-lm":
            tag = label.removesuffix("-pregpu")
            entry = build_entry(label, str(staged), requested=tag, observed=tag, note=f"archive {source.name}",
                                engine_version=tag if tag != label else None)
        elif runtime == "executorch":
            with open(os.path.join(staged, "BUILD_INFO.json")) as fh:
                built = json.load(fh)["runners"]
            entry = {"requested_tag": label, "observed": label, "commit": next(iter(built.values()))["commit"],
                     **{f"{name}_sha256": side_build_fetch.pin_bump.sha256_file(Path(staged, name)) for name in sorted(built)},
                     "note": f"archive {source.name}"}
        else:
            with open(os.path.join(scratch, "pins.json")) as fh:
                entry = json.load(fh)["llama.cpp"][label]
        with open(os.path.join(staged, ENTRY), "w") as fh:
            json.dump(entry, fh, indent=1)
        try:
            os.rename(staged, local)
        except OSError:
            if not os.path.isdir(local):        # else another start on this computer was faster
                raise
    return entry


def own_folder(store, bin_dir, engine, log):
    """The programs and .so files of an archive with a build of one's own, unpacked -> (label with the archive's hash, folder)."""
    label = f"own-{engine['label']}-{engine['sha256'][:8]}"
    local = folder_of(bin_dir, "litert-lm", label)
    if not os.path.isdir(local):
        log(f"litert-lm {label}: fetching {engine['archive'].rsplit('/', 1)[-1]}")
        os.makedirs(bin_dir, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".fetch-", dir=bin_dir) as scratch:
            data = store.read_url(engine["archive"])
            if hashlib.sha256(data).hexdigest() != engine["sha256"]:
                raise SystemExit(f"engines: {engine['label']}: the archive is not the one with the listed sha256")
            packed, out = os.path.join(scratch, "build.tar.gz"), os.path.join(scratch, "build")
            with open(packed, "wb") as fh:
                fh.write(data)
            os.mkdir(out)
            with tarfile.open(packed) as tar:
                for member in tar:
                    name = os.path.basename(member.name)
                    if member.isfile() and (name in TOOLS or name.endswith(".so")):
                        with tar.extractfile(member) as source, open(os.path.join(out, name), "xb") as fh:
                            shutil.copyfileobj(source, fh)
            os.rename(out, local)
    return label, local


def named_build(store, bin_dir, engine, log):
    """A build of the settings: an archive with litert_lm_main, litert_lm_advanced_main and their .so files, in a
    bucket this account can read -> (label with the archive's hash, pins entry)."""
    label, local = own_folder(store, bin_dir, engine, log)
    return label, build_entry(label, local, requested=label, observed=label, note="named in the settings of cloud-week",
                              engine_version=label)


def signed_in():
    try:
        run_ddp.access_token()
    except SystemExit:
        return False
    return True


def unread_build(bin_dir, engine, tag, index, log):
    """A build of the settings that a dry run without a sign-in cannot read, for its price alone: its rows, with the files of the
    release `tag` in the place of its own -> (label with the hash of the settings, pins entry that names that folder)."""
    label = f"own-{engine['label']}-{engine['sha256'][:8]}"
    fetch(bin_dir, "litert-lm", tag, index, log)        # published: no sign-in needed
    folder = folder_of(bin_dir, "litert-lm", tag)
    entry = build_entry(label, folder, requested=label, observed=label, note="a dry run without a sign-in", engine_version=label)
    return label, {**entry, "dir": folder}


def runs_more(line, more):
    """A row on the phone's CPU with so many starts more; a row on the GPU stays as it is."""
    opts = options(line)
    return line if opts.get("backend", "cpu") != "cpu" else twin_of(line, {"runs": int(opts.get("runs", 3)) + more})


def alone(lines):
    """The list without the rows of a new release, and the pinned ones as they are written there. A build of one's own stays, and so do the
    starts of the row it stands beside: who names a build wants its number, so a new release is left out before it."""
    out = []
    for n, line in enumerate(lines):
        twins = list(itertools.takewhile(lambda row: "beside" in options(row), lines[n + 1:]))
        if "beside" not in options(line):
            out.append(runs_more(line, -1) if twins and not any(map(own_build, twins)) else line)
        elif own_build(line):
            out.append(line)
    return out


def older_beside(line, older):
    """Match the kind of build on the main row, including LiteRT-LM's GPU library."""
    return {"engine-build": older + "-pregpu" * options(line).get("engine-build", "").endswith("-pregpu"), "beside": older}


def with_twins(lines, versions, labels, pins, log, measured=(), own_list=False, phone=None, absent=(), alone_versions=None, again=None):
    """(the list with the row of each newer release, and of each build the settings name, right after the pinned row, the rows for which
    their job has no place, [(row, why)] of those that the newer release cannot stand beside, unless the same row has it elsewhere). On the
    CPU these rows start once more. The phone sets the clock of its CPU as it likes, so two starts side by side count only when both began at
    the same clock, and three such pairs have to remain. measured = {(same_row, release)} of the rows that have numbers from both, from two
    nights: the newer release runs alone there, and is not paid twice any more, with the same kind of file that it ran
    beside the pinned one on this phone. In the bench's own list a second file of a row is the older one, about to be replaced: it runs on
    the build of the newer one's row, alone. absent = the builds of a newer release that could not be had: a row that would run one of them
    on this phone is among those without a place, and the pinned row runs alone.
    alone_versions maps each runtime to a release that has finished its comparison. It runs alone even on rows left out of those weeks."""
    groups, left, has, dropped, first = [], [], set(), [], {}
    for line in lines:
        _, runtime, model, task, opts = parse_line(line)
        group = [line]
        groups.append(group)
        if "pair" in opts:      # two files of one model: two rows, no third
            continue
        if own_list and "beside" not in opts:
            newer_file = first.setdefault((runtime, model, task, *map(opts.get, ("backend", "regime", "turns"))), group)
            if newer_file is not group and options(newer_file[0])["file"] != opts["file"]:
                build = options(newer_file[0]).get("engine-build")
                if build != opts.get("engine-build"):
                    group[0] = twin_of(line, {"engine-build": build})
                continue
        if runtime in versions:
            # llama.cpp's build for Snapdragon is a release of its own name: its records say b13368-snapdragon
            kind = "-snapdragon" if opts.get("engine-build", "").endswith("-snapdragon") else ""
            pinned = {**pins, "android_pins": {name: tag + kind for name, tag in pins["android_pins"].items()}}
            version = versions[runtime] + kind
            more, why = twin_options("android", runtime, model, task, opts, version, pinned, {}, {}, (phone,))
            if more and ((same_row(line)[0], more["beside"]) in measured or (alone_versions or {}).get(runtime) == versions[runtime]):
                group[0] = twin_of(line, run_cell.phone_settings.row_options(runtime, {**opts, **more}, phone))
            elif more:
                group.append(twin_of(line, more))
            elif any(why.startswith(f"no side build {label} ") for label in absent):
                label = phone_builds(runtime, opts, None, version, pinned["android_pins"][runtime])[1]
                dropped.append(twin_of(line, {"engine-build": label, "beside": version}))
            else:
                left.append((line, why))
            has.update([same_row(line)[0]] if more else [])
        if len(group) == 1 and (older := (again or {}).get(same_row(line)[0])):
            build = older_beside(group[0], older)
            if build["engine-build"] != (options(group[0]).get("engine-build") or pins["android_pins"].get(runtime)):
                group.append(twin_of(group[0], build))
        if runtime == "litert-lm" and not {"anchor", "manual", "exclude", "beside"} & set(opts):
            group += [twin_of(line, {"engine-build": label, "beside": label}) for label in labels]
    for why, count in collections.Counter(why for _, why in left).items():
        log(f"{count} rows have no row of the new release beside them: {why}")
    jobs = {}
    for group in groups:
        jobs.setdefault(options(group[0]).get("turns"), []).append(group)
    for job in (job for label, job in jobs.items() if label):       # the end of a list is what is wanted least
        for group in reversed(job):
            while len(group) > 1 and sum(map(len, job)) > len(turns.LETTERS):
                dropped.append(group.pop())
    return ([runs_more(row, 1) if len(group) > 1 else row for group in groups for row in group], dropped,
            [(row, why) for row, why in left if same_row(row)[0] not in has])


def not_beside(left, versions, own_list):
    """What to tell of the rows that a newer release does not stand beside (with_twins). A row that is a fixed point, or names its pair itself, is
    meant so. In a list of one's own a person can help it."""
    why = {}
    for row, reason in left:
        if not {"manual", "exclude", "anchor", "beside"} & set(options(row)):
            why.setdefault((row.split()[1], "engine-build= names another build there" if "engine-build" in options(row) else reason), []).append(row)
    return [[not own_list, f"{NAMES.get(runtime, runtime)} {versions[runtime]} is not measured beside {len(rows)} "
             f"row{'s' * (len(rows) > 1)} of the list, because {reason}."
             + (' Take engine-build= out, or set "new_releases": false.' if reason.startswith("engine-build=") else "")]
            for (runtime, reason), rows in why.items()]


def week_list(s, kind, releases):
    """The list to keep in the claim. Only the default week sets jobs aside, never in response to a price change."""
    if kind != "week" or not s.get("default_week"):
        return {"models": s["models"]}
    litert, llama = "litert-lm" in releases, "llama.cpp" in releases
    models = dict(s["models"])
    skipped = {"iphone16pro-18-3": ["qwen3-1.7b"], "tokay-35": ["qwen3-1.7b", "qwen3-0.6b"]}
    aside = settings.ASIDE["normal"]
    if litert and not llama:
        aside = settings.ASIDE["litert-lm"]
    elif llama and not litert and "iphone" not in releases:
        aside = settings.ASIDE["llama.cpp"]
    omitted = ["Qwen3 1.7B on the iPhone 16 Pro and Pixel 9", "Qwen3 0.6B on the Pixel 9"]
    if litert:
        # With four Pixel models even the first LFM3 job can exceed what remains.
        models["tokay-35"] = 3
        skipped["tokay-35"].append("lfm3-1.7b")
        omitted.append("LFM3 1.7B on the Pixel 9")
    if litert and llama:
        models.update(android=4, iphone=3)
        skipped["m1q-36"] = ["qwen3-0.6b", "qwen3-1.7b"]
        skipped["iphone16pro-18-3"].append("qwen3-0.6b")
        omitted += ["Qwen3 0.6B on the Galaxy S26 and iPhone 16 Pro", "Qwen3 1.7B on the Galaxy S26"]
    if aside:
        names = {"qwen3.5-0.8b-own": "Qwen3.5 0.8B", "lfm3-1.7b-own": "LFM3 1.7B"}
        omitted.append("the second Galaxy S26 job for " + " and ".join(names[job] for job in aside))
    note = ("Outside the default week: " + ", ".join(omitted) +
            '. To include them, raise dollars_per_week and set "models": {"android": 6, "iphone": 5}.')
    return {"models": models, "aside": aside, "omitted": note, "skipped_models": skipped}


def legacy_rows(rows, ctx):
    """A claim from before weeks kept their model counts may still need a plan for a phone.
    Keep the old choice for it too. Both drivers read a saved plan before ever getting here."""
    if not ctx.own_list or not ctx.settings.get("legacy_week"):
        return rows
    first = [row for row in rows if not is_second(row)]
    second = [row for row in rows if is_second(row) and options(row)["turns"] != "lfm3-1.7b-own"]
    dear = [row for row in rows if options(row).get("turns") == "lfm3-1.7b-own"]

    def beside(lines):
        return any(row.split()[1] == "litert-lm" and "beside" in options(row) for row in lines)

    if ctx.cloud.limit == settings.LIMITS["release"] and beside(first) and beside(second + dear):
        return first + alone(second)
    if ctx.cloud.limit == settings.LIMITS["normal"] and beside(second) and beside(dear):
        return first + second + alone(dear)
    return rows


def prepare(lines, ctx, bin_dir, *, attached=None):
    """The rows this run measures, with every build they need on this computer -> (rows, extra pins, versions beside,
    what could not be had, the rows that are left out with the reason)."""
    pins, extra, labels, lost, absent, named = run_cell.load_pins(), {}, [], [], {}, lines
    phone = attached["model"] if attached else run_ddp.device_entry(ctx.device)["identifier"]
    if ctx.own_list:
        lines = as_pinned(lines, pins, ctx.log)
    named = {(line.split()[1], options(line)["engine-build"]) for line, now in zip(named, lines) if line != now}
    lines = on_this_phone(lines, ctx.device, pins, attached and attached["gpu"])
    index, look = ctx.index, ctx.settings.get("look")
    versions = dict(look) if look else newer(index, pins) if ctx.settings["new_releases"] else {}
    if ctx.settings["new_releases"] and not look:      # a look names its release, and nothing else is asked of it
        if half := half_there(index, versions.get("litert-lm") or pins["android_pins"]["litert-lm"]):
            ctx.less.append([True, f"LiteRT-LM {half} is published with one of its two Android builds only, so this run does not measure it. "
                                   "A run measures it once both are there."])
        for runtime, build in sorted(named) if not index.get("older") else ():
            if runtime not in versions and version_key(runtime, build.partition("-")[0]) > version_key(runtime, pins["android_pins"][runtime]):
                ctx.less.append([False, f"The list names {NAMES.get(runtime, runtime)} {build}, which is not in the index of releases, so this run measures "
                                        f"{pins['android_pins'][runtime]}."])

    def add(runtime, label, entry):
        if entry and label not in pins.setdefault(runtime, {}):
            pins[runtime][label] = extra.setdefault(runtime, {})[label] = entry
    for runtime, tag in list(versions.items()):
        builds, failed = (tag, f"{tag}-pregpu" if runtime == "litert-lm" else f"{tag}-snapdragon"), {}
        for label in builds:
            try:
                entry = fetch(bin_dir, runtime, label, index, ctx.log)
                if entry is None and label not in pins[runtime] and runtime == "litert-lm":
                    entry = build_entry(label, folder_of(bin_dir, runtime, label), requested=tag, observed=tag,
                                        engine_version=tag if tag != label else None)
                add(runtime, label, entry)
            except (OSError, ValueError, RuntimeError, SystemExit) as exc:
                failed[label] = str(exc)[:160]
                if runtime == "litert-lm":      # its release is published with both or not at all
                    break
        if failed and (runtime == "litert-lm" or len(failed) == len(builds)):
            lost.append(f"{runtime} {tag} is new, but its build could not be fetched ({next(iter(failed.values()))})")
            ctx.log(f"{lost[-1]}: this run goes without it")
            del versions[runtime]
            continue
        # llama.cpp's two files are two archives, and one can come later: it holds up only the rows that run it
        absent.update({label: f"{runtime} {tag} is new, but its build {label} could not be fetched ({why})" for label, why in failed.items()})
    for engine in () if attached else ctx.settings["engines"]:
        try:
            label, entry = named_build(Bucket(ctx.settings["bucket"]), bin_dir, engine, ctx.log)
        except (OSError, EOFError, ValueError, RuntimeError, SystemExit, Refused, tarfile.TarError, zlib.error) as exc:
            why = ctx.log.clean(" ".join(str(exc).split()).replace(bin_dir + os.sep, ""))
            if not ctx.dry_run or signed_in():
                lost.append(f"the build {engine['label']} of the settings could not be used ({why[:160]})")
                ctx.log(f"{lost[-1]}: this run goes without it")
                continue
            tag = pins["android_pins"]["litert-lm"]
            tag = f"{tag}-pregpu" if f"{tag}-pregpu" in pins["litert-lm"] else tag
            label, entry = unread_build(bin_dir, engine, tag, index, ctx.log)
            ctx.less.append([False, f"The build {engine['label']} of the settings was not read, because there is no sign-in here: the price "
                                    f"counts it like LiteRT-LM {tag}, and its archive is not checked."])
        add("litert-lm", label, entry)
        labels.append(label)
    again = dict(ctx.again)
    while True:
        rows, dropped, left = with_twins(lines, versions, labels, pins, ctx.log, ctx.measured, ctx.own_list, phone,
                                         absent=absent, alone_versions=ctx.alone_versions, again=again)
        extras = again_in(rows, again)
        missing = False
        for row in rows:
            key, older = same_row(row)
            if not older or extras.get(key) != older:
                continue
            runtime, label = build_of(row, pins, phone)
            try:
                add(runtime, label, fetch(bin_dir, runtime, label, index, ctx.log))
            except (OSError, ValueError, RuntimeError, SystemExit) as exc:
                # Restore the normal row and launch count. A missing extra must never cancel a week.
                ctx.less.append([False, f"{NAMES.get(runtime, runtime)} {older} was to run once more beside the newer release, but its build could not be "
                                        f"fetched ({str(exc)[:160]})."])
                again.pop(key, None)
                missing = True
        if not missing:
            break
    for older, count in collections.Counter(extras.values()).items():
        ctx.log(f"{older} runs once more beside the newer release in {count} row{'s' * (count > 1)}, so that one run has both")
    skips = [{"row": row, "reason": absent.get(build_of(row, pins, phone)[1], f"a job has at most {len(turns.LETTERS)} rows")} for row in dropped]
    for why, count in collections.Counter(skip["reason"] for skip in skips if skip["reason"] in absent.values()).items():
        lost.append(why)
        ctx.log(f"{why}: {count} rows have no row of the new release beside them")
    ctx.less += not_beside(left, versions, ctx.own_list)
    beside = {(row.split()[1], options(row)["beside"]) for row in rows if "beside" in options(row)}
    versions = {runtime: tag for runtime, tag in versions.items() if any(rt == runtime and build.startswith(tag) for rt, build in beside)}
    for runtime, tag in versions.items():
        ctx.log(f"{runtime} {tag} is newer than {pins['android_pins'][runtime]}: measured beside it until two runs can compare them, in four runs at most, then alone")
    required = [row for row in rows if not options(row).get("beside") or same_row(row)[0] not in extras]
    for runtime, label in sorted({b for b in (build_of(row, pins, phone) for row in required) if b}):
        if attached:     # the weekly driver fetches only the programs of rows that fit, after the plan
            continue
        if "dir" in pins.get(runtime, {}).get(label, {}):      # priced without its own files (unread_build)
            continue
        try:
            add(runtime, label, fetch(bin_dir, runtime, label, index, ctx.log))
        except (OSError, ValueError, RuntimeError, SystemExit) as exc:
            if runtime != "executorch":     # the two others are what the week is about
                raise
            lost.append(f"the rows of ExecuTorch {label}: its build could not be fetched ({str(exc)[:160]})")
            ctx.log(f"{lost[-1]}: this run goes without them")
    return rows, extra, versions, lost, skips
