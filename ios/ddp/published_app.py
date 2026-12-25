#!/usr/bin/env python3
"""The published iPhone apps as one archive that Device Run takes, on any host with python3: no Mac, no key.

  python3 ios/ddp/published_app.py v0.21.0 --out app.zip \\
      --launch "litert-lm --model-id litert-community/Qwen3-1.7B --task short-chat --runs 3 --litert-backend gpu"

Without a version it takes the newest published bundle. --launch comes once per launch: a runtime, then the app's own words.

A release of this repository holds one app per engine (LiteRT-LM, llama.cpp, MLX), unsigned, all with one bundle id.
The lab copies the model files into the first app's folder. Each time the app changes, the lab installs it over the last one.
One bundle id keeps that folder, so all launches of a job run on one phone and read the same files, copied once.

Every launch has its own words in the test manifest (YARDSTICK_DDP_ARGS, SourcesDDP/DDPLaunch.swift). Consecutive launches
of the same app share one copy. When a job returns to that app it needs a fresh folder because the lab installs each folder
only once per job. The lab can also keep a file that looks like the one already on the phone. With a copy per launch, the
first copy could stay and repeat its work on the next launch. An app that takes no words from the manifest is refused.
"""
import argparse
import datetime
import hashlib
import itertools
import json
import os
import plistlib
import re
import shlex
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adhoc_sign  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
import engine_settings  # noqa: E402

INDEX = "https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/releases/index.json"
DOWNLOAD = os.environ.get("BENCH_RELEASES_DOWNLOAD", "https://github.com/john-rocky/edge-llm-bench/releases/download")
DOWNLOADS = os.environ.get("BENCH_IOS_APPS_DIR") or os.path.expanduser("~/.cache/edge-llm-bench/apps")
# a cells file's runtime -> its folder in the bundle
ENGINES = {"litert-lm": "litert", "llama.cpp": "llamacpp", "mlx-swift": "mlx"}
APP, TESTS = "BenchmarkAppDDP", "BenchmarkAppDDPTests"
TEST = "DDPBenchmarkTests/testHeadlessRun"
WORDS = "YARDSTICK_DDP_ARGS"
PRODUCTS = "Release-iphoneos"
# how long a launch may wait for a cool phone before its first run, in seconds: the wait is billed (seen: 0 to 150)
THERMAL_WAIT = 300


NO_TEXT = "Update the published iPhone BenchmarkApp for --native-prompt."


class AppError(Exception):
    """The published bundle cannot be used; the message says why."""


def version_key(version):
    return tuple(int(x) for x in version.lstrip("v").split("."))


def find(version=None, index=INDEX):
    """The newest iPhone bundle published for a LiteRT-LM version, or for the newest version there is. index = the release
    index itself, its URL or a file."""
    if isinstance(index, dict):
        doc = index
    elif index.startswith("https://"):
        with urllib.request.urlopen(index, timeout=60) as resp:
            doc = json.load(resp)
    else:
        with open(index) as fh:
            doc = json.load(fh)
    versions = doc["latest"].get("ios-arm64") or {}
    version = version or max(versions, key=version_key, default=None)
    entry = (versions.get(version) or {}).get("standard")
    if not entry:
        raise AppError(f"no iPhone bundle is published for LiteRT-LM {version} (there are: {', '.join(sorted(versions))})")
    release = next(r for r in doc["releases"] if r["tag"] == entry["tag"])
    name = entry["archives"][0]
    archive = next(a for a in release["archives"] if a["name"] == name)
    engines = release.get("engines") or {}
    return {"version": version, "tag": entry["tag"], "name": name, "bytes": archive["bytes"], "sha256": archive["sha256"],
            "url": f"{DOWNLOAD}/{entry['tag']}/{name}",
            "engines": {rt: (engines.get(rt) or {}).get("version") for rt in ENGINES}}


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            digest.update(piece)
    return digest.hexdigest()


def fetch(entry, folder=DOWNLOADS):
    """The bundle of find(), downloaded once into folder and checked against the index. -> its path"""
    for word in (entry["tag"], entry["name"]):      # both become a part of an address and of a path on this computer
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", word):
            raise AppError(f"the index: {word!r} is no name of a file: not used")
    path = os.path.join(folder, entry["name"])
    if not (os.path.isfile(path) and sha256_of(path) == entry["sha256"]):
        os.makedirs(folder, exist_ok=True)
        with urllib.request.urlopen(entry["url"], timeout=120) as resp, open(path + ".part", "wb") as fh:
            shutil.copyfileobj(resp, fh)
        got = sha256_of(path + ".part")
        if got != entry["sha256"]:
            os.remove(path + ".part")
            raise AppError(f"{entry['name']}: sha256 {got}, the index says {entry['sha256']}: not used")
        os.replace(path + ".part", path)
    return path


def _unzip(path, folder):
    """zipfile.extractall with the files' modes: the executables must stay executable."""
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            out = z.extract(info, folder)
            mode = info.external_attr >> 16 & 0o777
            if mode and not info.is_dir():
                os.chmod(out, mode | 0o600)


def _unpack(bundle, folder):
    """{runtime: its app with the test bundle inside, unsigned} from the published tar.gz."""
    with tarfile.open(bundle) as tar:
        tar.extractall(folder, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    tops = [d for d in os.listdir(folder) if os.path.isdir(os.path.join(folder, d))]
    if len(tops) != 1:
        raise AppError(f"{os.path.basename(bundle)}: one folder expected, found {len(tops)}")
    apps = {}
    for runtime, engine in ENGINES.items():
        source = os.path.join(folder, tops[0], engine)
        if not os.path.isdir(source):
            continue
        _unzip(os.path.join(source, f"{APP}.ipa"), os.path.join(folder, "apps", engine))
        app = os.path.join(folder, "apps", engine, "Payload", f"{APP}.app")
        _unzip(os.path.join(source, f"{TESTS}.zip"), os.path.join(app, "PlugIns"))
        apps[runtime] = app
    return apps


def knows(bundle, runtime, option):
    """Does the app of a runtime in a published bundle know an option? An app that is not there is make()'s to name."""
    with tempfile.TemporaryDirectory(prefix="published-app-") as work:
        app = _unpack(bundle, work).get(runtime)
        return not app or option.encode() in open_bytes(os.path.join(app, APP))


def open_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def _manifest(targets, bundle_id):
    """The .xctestrun: one test target per launch, [(app folder, environment)], run in this order."""
    out = []
    for n, (app, environment) in enumerate(targets, 1):
        host = f"__TESTROOT__/{PRODUCTS}/{app}"
        out.append({
            "BlueprintName": f"{TESTS}-{n:02d}",
            "DependentProductPaths": [host, f"{host}/PlugIns/{TESTS}.xctest"],
            "IsAppHostedTestBundle": True, "IsUITestBundle": False, "ParallelizationEnabled": False,
            "OnlyTestIdentifiers": [TEST], "ProductModuleName": TESTS,
            "TestBundlePath": f"__TESTHOST__/PlugIns/{TESTS}.xctest",
            "TestHostBundleIdentifier": bundle_id, "TestHostPath": host,
            "TestingEnvironmentVariables": {
                "DYLD_FRAMEWORK_PATH": "__TESTHOST__/Frameworks", "DYLD_LIBRARY_PATH": "__TESTHOST__/Frameworks",
                "DYLD_INSERT_LIBRARIES":
                    "__PLATFORMS__/iPhoneOS.platform/Developer/usr/lib/libXCTestBundleInject.dylib",
                **environment}})
    return plistlib.dumps({
        "TestConfigurations": [{"IsEnabled": True, "Name": "Release", "TestTargets": out}],
        "TestPlan": {"IsDefault": True, "Name": APP}, "__xctestrun_metadata__": {"FormatVersion": 2}})


def make(launches, out):
    """Writes the archive of one job. launches = [{"bundle", "runtime", "name", "args"}], in the order they run; bundle is a
    file of fetch(), so one job can run two versions of an app.

    -> {path, bytes, sha256, bundle_id}"""
    targets, bundle_ids, unpacked = [], set(), {}
    with tempfile.TemporaryDirectory(prefix="published-app-") as work:
        products = os.path.join(work, "zip", PRODUCTS)
        copies = {}
        for (bundle, runtime), group in itertools.groupby(launches, key=lambda row: (row["bundle"], row["runtime"])):
            if bundle not in unpacked:
                unpacked[bundle] = _unpack(bundle, os.path.join(work, f"bundle-{len(unpacked) + 1}"))
            source = unpacked[bundle].get(runtime)
            if not source:
                raise AppError(f"{os.path.basename(bundle)} has no app for {runtime}")
            with open(os.path.join(source, APP), "rb") as fh:
                program = fh.read()
                if WORDS.encode() not in program:
                    raise AppError(f"{os.path.basename(bundle)}: its {runtime} app takes no words from the test manifest, so two launches "
                                   "could be mixed up: not used. A newer release has one that does")
            with open(os.path.join(source, "Info.plist"), "rb") as fh:
                bundle_ids.add(plistlib.load(fh)["CFBundleIdentifier"])
            stem = f"{ENGINES[runtime]}-{list(unpacked).index(bundle) + 1}"
            copies[stem] = copies.get(stem, 0) + 1
            app = f"{stem}.app" if copies[stem] == 1 else f"{stem}-again-{copies[stem]}.app"
            path = os.path.join(products, app)
            shutil.copytree(source, path)
            adhoc_sign.sign_bundle(path)
            for launch in group:
                args = engine_settings.settings("mlx-native", runtime, launch["args"]).args
                if "--native-prompt" in args and b"--native-prompt" not in program:
                    raise AppError(NO_TEXT)
                targets.append((app, {WORDS: json.dumps(args), "YARDSTICK_DDP_LAUNCH": launch["name"],
                                      "YARDSTICK_DDP_WAIT": str(THERMAL_WAIT), "BENCH_FULL_OUTPUT_SAMPLE": "1"}))
        if len(bundle_ids) != 1:
            raise AppError(f"the apps have {len(bundle_ids)} bundle ids; they share the phone's folder only with one")
        bundle_id = bundle_ids.pop()
        with open(os.path.join(work, "zip", f"{APP}_iphoneos-arm64.xctestrun"), "wb") as fh:
            fh.write(_manifest(targets, bundle_id))
        _zip(os.path.join(work, "zip"), out)
    return {"path": out, "bytes": os.path.getsize(out), "sha256": sha256_of(out), "bundle_id": bundle_id}


def _zip(folder, out):
    """The folder as a zip whose bytes do not depend on the time, so the same job made again finds it in the bucket. The files
    of each app have a date of their own: engine-pins.json of two LiteRT-LM releases has one size, and with one date the lab
    could keep the first, with the wrong version in it."""
    names = [os.path.join(base, f) for base, _, files in os.walk(folder) for f in files]
    apps = sorted(os.listdir(os.path.join(folder, PRODUCTS)))
    start = datetime.datetime(2026, 1, 1)
    dates = {app: start + datetime.timedelta(days=n) for n, app in enumerate(apps)}
    with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(names):
            name = os.path.relpath(path, folder).split(os.sep)
            date = dates[name[1]] if name[0] == PRODUCTS else start
            info = zipfile.ZipInfo("/".join(name), date.timetuple()[:6])
            info.create_system, info.compress_type = 3, zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if os.stat(path).st_mode & 0o100 else 0o100644) << 16
            with open(path, "rb") as fh:
                z.writestr(info, fh.read())
    os.replace(out + ".part", out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog="\n".join(__doc__.splitlines()[2:]),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("version", nargs="?", help="a LiteRT-LM version, e.g. v0.21.0 (default: the newest published one)")
    ap.add_argument("--launch", action="append", required=True, metavar='"RUNTIME WORDS"', help="one launch; repeat it")
    ap.add_argument("--out", required=True, help="the archive to write")
    ap.add_argument("--index", default=INDEX, help="the release index: a URL or a file (default: the public one)")
    ap.add_argument("--downloads", default=DOWNLOADS, help="the bundle is kept here (default: %(default)s)")
    args = ap.parse_args(argv)
    launches = []
    for n, text in enumerate(args.launch, 1):
        runtime, *words = shlex.split(text)
        launches.append({"runtime": runtime, "name": f"launch-{n}",
                         "args": ["--yardstick-autorun", "--runtime", runtime, *words]})
    try:
        entry = find(args.version, args.index)
        bundle = fetch(entry, args.downloads)
        made = make([{**launch, "bundle": bundle} for launch in launches], args.out)
    except (AppError, adhoc_sign.SignError, OSError) as exc:
        print(f"published_app.py: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"from": entry, **made}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
