#!/usr/bin/env python3
"""Build the iPhone app once with the pinned engines and once per other engine version, for the beside= pairs of the iPhone.

  build_ios_apps.py prepare --work DIR SPEC [SPEC ...]   # everything that needs the network: sources, engines, packages
  build_ios_apps.py build   --work DIR SPEC [SPEC ...]   # compile, sign, check, put into the apps folder
  build_ios_apps.py due [--work DIR] [--dry-run]         # the newest versions on origin/main beside the weekly app
  build_ios_apps.py list                                 # the apps that are there

SPEC is `pinned`, or one engine at one version: litert-lm=v0.20.1, llama.cpp=b13642, mlx-swift=0.33.1. All apps of one work
folder come from one commit, one Xcode and one set of the other engines, so two of them differ in that one engine and in
nothing else; the build refuses an app for which that is not so.

Every app has a number, its CFBundleVersion: the day and a count, 20261224.1, larger for every later build. It is what the
phone says about the app on it (`devicectl device info apps`), so the number alone tells one app from another.

  <apps>/builds.tsv                  one line per app: number, engines, commit, program sha256
  <apps>/<number>/BenchmarkApp.app   the signed app
  <apps>/<number>/APP.json           what it is made of; FILES.sha256 beside it lists every file

<apps> is $BENCH_IOS_APPS, else .build/ios-apps of this checkout. Both steps can be cut at any point and called again: what
is finished stays, a compile goes on in its own build folder, and an app appears in <apps> whole or not at all.

The app is built unsigned and signed here, with a profile that is already on this Mac: --signing FILE (or
$BENCH_IOS_SIGNING), a JSON file {"identity": "<SHA-1 of the certificate>", "profile": "<path of the .mobileprovision>"}.
The bundle identifier is the profile's. Nothing is asked of the Apple account, and nothing there changes.

Exit 0: all of them are there; 1: one failed; 75: this step cannot run now (not prepared, or GitHub did not answer).
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

from bench_common import atomic_write
import build_mac_beside
import mac_build
import pin_bump
import release_watch

ROOT = Path(__file__).resolve().parents[1]
WAITS = 75
APP = mac_build.APP
VENDORED = f"{APP}/Vendored"
PRODUCT = "BenchmarkApp.app"
ENGINES = {"litert-lm": r"v\d+\.\d+\.\d+", "llama.cpp": r"b\d+", "mlx-swift": r"\d+\.\d+\.\d+"}
# what the project links or copies out of Vendored/ (project.yml, bootstrap.sh); older engines kept beside them stay behind
PIECES = ("Anemll", "cactus", "cactus-ios.xcframework", "coreai-models", "LiteRT-LM", "LiteRT-LM.source", "llama.xcframework",
          "llama.xcframework.tag", "llama.xcframework.source", "onnxruntime-genai-module", "onnxruntime-genai.xcframework",
          "onnxruntime-genai.xcframework.tag")
LINKED = ("Anemll", "cactus", "cactus-ios.xcframework", "coreai-models")   # read by the build, written by nobody
FRAMEWORKS = {"litert-lm": "CLiteRTLM.framework/CLiteRTLM", "llama.cpp": "llama.framework/llama"}   # MLX is compiled into the program
COLUMNS = ("number", "beside", "litert-lm", "llama.cpp", "mlx-swift", "mlx-swift-lm", "commit", "program_sha256")
NUMBER = re.compile(r"(\d{8})\.(\d+)")


class Stop(Exception):
    """What a person reads when there is no app; `code` is the exit code."""

    def __init__(self, text, code=1):
        super().__init__(text)
        self.code = code


def run(cmd, log=None, what=None, **more):
    """A command that has to end well. Its words go to `log`, or come back."""
    if log:
        with open(log, "a+", encoding="utf-8", errors="replace") as stream:
            start = stream.tell()
            ran = subprocess.run(list(map(str, cmd)), stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **more)
            stream.seek(start)
            said = stream.read().splitlines() if ran.returncode else []
    else:
        ran = subprocess.run(list(map(str, cmd)), stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, **more)
        said = ran.stderr.decode("utf-8", "replace").splitlines()
    if ran.returncode:
        said = [line for line in said if line.strip()]
        why = next((line for line in said if "error:" in line), said[-1] if said else "it said nothing")
        raise Stop(f"{what or Path(str(cmd[0])).name} ended with {ran.returncode}: {why.strip()[:300]}")
    return None if log else ran.stdout


# ---------------------------------------------------------------- numbers and the table

def apps_folder(root=ROOT):
    return Path(os.environ.get("BENCH_IOS_APPS") or Path(root) / ".build/ios-apps").expanduser()


def number_key(number):
    found = NUMBER.fullmatch(str(number))
    if not found:
        raise ValueError(f"{number!r} is no app number (20261224.1)")
    return int(found[1]), int(found[2])


def table(apps):
    """The lines of builds.tsv, oldest first."""
    try:
        head, *rows = (apps / "builds.tsv").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []
    return [dict(zip(head.split("\t"), row.split("\t"))) for row in rows if row.strip()]


@contextlib.contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def next_number(apps, day=None):
    """The next number of the day, taken for good: a build that never ends leaves a gap in the count, never a second app
    with the same number."""
    day = day or datetime.date.today().strftime("%Y%m%d")
    with locked(apps):
        taken = apps / ".numbers"
        known = taken.read_text(encoding="utf-8").split() if taken.exists() else []
        known += [row["number"] for row in table(apps)]
        newest = max(map(number_key, known), default=(0, 0))
        number = f"{day}.{max(n for d, n in [(day, 0), *map(number_key, known)] if str(d) == day) + 1}"
        if number_key(number) <= newest:
            raise Stop(f"the clock says {day} and the newest app has the number {newest[0]}.{newest[1]}")
        with taken.open("a", encoding="utf-8") as stream:
            stream.write(number + "\n")
    return number


def enter(apps, said):
    """The app's line in builds.tsv, once."""
    with locked(apps):
        rows = [row for row in table(apps) if row["number"] != said["number"]]
        rows.append({name: str(said.get(name) or said["engines"].get(name) or "-") for name in COLUMNS})
        rows.sort(key=lambda row: number_key(row["number"]))
        with atomic_write(apps / "builds.tsv", "w") as stream:
            stream.write("\n".join("\t".join(line) for line in [COLUMNS, *([row.get(c, "-") for c in COLUMNS] for row in rows)]) + "\n")


def app_of(number, root=ROOT):
    """(folder, APP.json) of an app that is there whole, or a Stop."""
    number_key(number)
    folder = apps_folder(root) / number
    try:
        said = json.loads((folder / "APP.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(f"no app {number} in {folder.parent}") from exc
    if said.get("number") != number:
        raise Stop(f"{folder}/APP.json is about {said.get('number')}")
    return folder, said


def damaged(folder):
    """The first file of the app that is missing or not as it was built, or None."""
    try:
        lines = (folder / mac_build.FILES).read_text(encoding="utf-8").splitlines()
        for line in lines:
            digest, name = line.split(maxsplit=1)
            if not (folder / name).is_file() or mac_build.sha256(folder / name) != digest:
                return name
    except (OSError, ValueError):
        return mac_build.FILES
    return None if lines else mac_build.FILES


# ---------------------------------------------------------------- prepare: everything that needs the network

def spec_of(text):
    """`pinned` or (engine, version)."""
    if text == "pinned":
        return None
    engine, _, version = text.partition("=")
    if engine not in ENGINES or not re.fullmatch(ENGINES[engine], version):
        raise Stop(f"{text} is no engine at a version (litert-lm=v0.20.1, llama.cpp=b13642, mlx-swift=0.33.1)")
    return engine, version


def slug(spec):
    return "pinned" if spec is None else "-".join(spec)


def copy(source, target):
    """A folder or file, whole or not at all; on a Mac the copy shares its blocks with the source until one of them changes."""
    part = target.with_name(target.name + ".part")
    if part.is_dir():
        shutil.rmtree(part)
    source = source.resolve()
    if sys.platform == "darwin":
        run(["cp", "-Rc", source, part], what=f"the copy of {source.name}")
    elif source.is_dir():
        shutil.copytree(source, part, symlinks=True)
    else:
        shutil.copy2(source, part)
    part.rename(target)


def checkout_of(root, commit, folder):
    """The commit in a clone of its own. One that is there is taken back to the commit: a build changes the project file."""
    git = lambda *args, at=folder: run(["git", "-C", at, *args])
    if not (folder / ".git").exists():
        part = folder.with_name(folder.name + ".part")
        if part.is_dir():
            shutil.rmtree(part)
        git("clone", "-q", "--shared", "--no-checkout", root, part, at=root)
        git("sparse-checkout", "set", "ios", "apple", "scripts", at=part)
        part.rename(folder)
    git("checkout", "-q", "--force", "--detach", commit)


FETCH_S = 1500


def fetched(cmd, what):
    """A download, which may take longer than the minute release_watch.said_by gives a question."""
    try:
        ran = subprocess.run(list(map(str, cmd)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                             errors="replace", timeout=FETCH_S, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except subprocess.TimeoutExpired:
        raise Stop(f"{what}: not here after {FETCH_S} s, the next call goes on", WAITS) from None
    if ran.returncode:
        raise Stop(f"{what}: {cmd[0]} ended with {ran.returncode}: {' '.join(ran.stdout.split())[-200:] or 'it said nothing'}", WAITS)


def fetch_llama(version, target, work):
    """The release's xcframework, checked against the digest GitHub has for it."""
    name = f"llama-{version}-xcframework.zip"
    release = json.loads(release_watch.said_by(
        ["curl", "-fsSL", "--max-time", "60", f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{version}"],
        f"the release {version} of llama.cpp"))
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    if asset is None:
        raise Stop(f"llama.cpp {version} has no {name}", WAITS)
    digest = asset.get("digest") or ""
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise Stop(f"GitHub gives no digest for {name}")
    archive = work / name
    if not archive.is_file() or f"sha256:{mac_build.sha256(archive)}" != digest:
        if archive.is_file() and archive.stat().st_size >= asset["size"]:
            archive.unlink()          # as long as it has to be, and another file: nothing to go on with
        fetched(["curl", "-fsSL", "-C", "-", "--retry", "3", "-o", archive,
                 f"https://github.com/ggml-org/llama.cpp/releases/download/{version}/{name}"], name)
        if f"sha256:{mac_build.sha256(archive)}" != digest:
            raise Stop(f"{name} is not the file GitHub names: {mac_build.sha256(archive)} and {digest}")
    unpacked = work / f"llama-{version}"
    if unpacked.is_dir():
        shutil.rmtree(unpacked)
    run(["unzip", "-q", archive, "-d", unpacked])
    found = [p for p in (unpacked / "build-apple/llama.xcframework", unpacked / "llama.xcframework") if p.is_dir()]
    if not found:
        raise Stop(f"{name} holds no llama.xcframework")
    for old in (target / "llama.xcframework", target / "llama.xcframework.tag", target / "llama.xcframework.source"):
        shutil.rmtree(old) if old.is_dir() and not old.is_symlink() else old.unlink(missing_ok=True)
    found[0].rename(target / "llama.xcframework")
    (target / "llama.xcframework.tag").write_text(version + "\n", encoding="utf-8")


def litert_tag(folder):
    """The release a LiteRT-LM checkout stands at, or None: a source build has no .git of its own."""
    if not (folder / ".git").exists():
        return None
    return subprocess.run(["git", "-C", str(folder), "describe", "--tags", "--exact-match"], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True).stdout.strip() or None


def fetch_litert(version, target):
    """The tag's Swift package."""
    folder = target / "LiteRT-LM"
    if litert_tag(folder) != version:
        part = target / "LiteRT-LM.part"
        if part.is_dir():
            shutil.rmtree(part)
        fetched(["git", "clone", "-q", "--depth", "1", "--branch", version, "https://github.com/google-ai-edge/LiteRT-LM.git", part],
                f"LiteRT-LM {version}")
        if folder.is_dir():
            shutil.rmtree(folder)
        part.rename(folder)
    (target / "LiteRT-LM.source").unlink(missing_ok=True)


def patch_litert(checkout):
    """The patches the app needs, as bootstrap.sh applies them: a package that has them stays as it is."""
    version = litert_tag(checkout / VENDORED / "LiteRT-LM")
    if version:
        run(["bash", checkout / APP / "scripts/bootstrap.sh", checkout / APP], what="the patches of LiteRT-LM",
            env={**os.environ, "BOOTSTRAP_YARDSTICK_RELEASE": "1", "LITERTLM_TAG": version})


def pinned_mlx(checkout):
    text = (checkout / mac_build.PROJECT).read_text(encoding="utf-8")
    return {package: mac_build.requirement(text, package)[0] for package in mac_build.MLX}


def move_mlx(version, checkout):
    """The two files that pin MLX, moved to the release: the packages and their commits, for the app's own words."""
    moves = build_mac_beside.moves_for(version, pinned_mlx(checkout))
    build_mac_beside.move(checkout, moves)
    return {package: commit for package, (_, commit) in moves.items()}


def xcode(checkout, folder, *more):
    return ["xcodebuild", *more, "-project", checkout / APP / "BenchmarkApp.xcodeproj", "-scheme", "BenchmarkApp",
            "-configuration", "Release", "-destination", "generic/platform=iOS", "-derivedDataPath", folder / "dd",
            "-skipPackagePluginValidation", "-skipMacroValidation"]


def prepare(spec, args):
    """Sources, engines and packages of one app. A second call finds what is there; READY.json is written last."""
    folder = args.work / slug(spec)
    checkout, ready = folder / "checkout", folder / "READY.json"
    commit = run(["git", "-C", args.root, "rev-parse", f"{args.commit}^{{commit}}"]).decode().strip()
    if ready.is_file():
        said = json.loads(ready.read_text(encoding="utf-8"))
        if said["commit"] == commit:
            return said
        raise Stop(f"{folder} is prepared from {said['commit'][:9]}, not from {commit[:9]}: name another --work folder")
    folder.mkdir(parents=True, exist_ok=True)
    checkout_of(args.root, commit, checkout)
    source, target = args.vendored, checkout / VENDORED
    target.mkdir(parents=True, exist_ok=True)
    for name in PIECES:
        if not (source / name).exists() or (target / name).exists():
            continue
        if name in LINKED:
            (target / name).symlink_to((source / name).resolve())
        else:
            copy(source / name, target / name)
    commits = {}
    if spec and spec[0] == "llama.cpp":
        fetch_llama(spec[1], target, folder)
    elif spec and spec[0] == "litert-lm":
        fetch_litert(spec[1], target)
    elif spec:
        commits = move_mlx(spec[1], checkout)
    patch_litert(checkout)
    if args.seed and not (folder / "dd/SourcePackages").exists():
        (folder / "dd").mkdir(exist_ok=True)
        copy(args.seed / "SourcePackages", folder / "dd/SourcePackages")
    log = folder / "prepare.log"
    run(["xcodegen", "generate"], log, cwd=checkout / APP)
    run(xcode(checkout, folder, "-resolvePackageDependencies"), log, what="the packages")
    said = {"commit": commit, "spec": slug(spec), "mlx_commits": commits}
    with atomic_write(ready, "w") as stream:
        json.dump(said, stream, indent=1)
        stream.write("\n")
    return said


# ---------------------------------------------------------------- build: no network

def number_of(folder, apps):
    """The app's number, taken when its first compile begins; one that was cut off goes on under it."""
    path = folder / "NUMBER"
    if not path.exists():
        number = next_number(apps)
        with atomic_write(path, "w") as stream:
            stream.write(number + "\n")
    return path.read_text(encoding="utf-8").strip()


def signing(path):
    """Who signs, with which profile: (identity, profile file, its content)."""
    if not path:
        raise Stop("no --signing file and no $BENCH_IOS_SIGNING (see --help)", WAITS)
    try:
        said = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        identity, profile = said["identity"], Path(said["profile"]).expanduser()
    except (OSError, ValueError, KeyError) as exc:
        raise Stop(f"the --signing file cannot be read: {type(exc).__name__}", WAITS) from exc
    content = plistlib.loads(run(["security", "cms", "-D", "-i", profile], what="the profile"))
    if content["ExpirationDate"] < datetime.datetime.now() + datetime.timedelta(days=1):
        raise Stop(f"the profile {content['Name']} ends on {content['ExpirationDate']:%Y-%m-%d}")
    return identity, profile, content


def bundle_id(content):
    """The one app the profile is for."""
    team, _, name = content["Entitlements"]["application-identifier"].partition(".")
    if "*" in name:
        raise Stop(f"the profile {content['Name']} is for every app of its team: name the one of the bench app")
    return name


def entitlements(content, own):
    """What the app may do: the project's own list, each of them allowed by the profile, and who it is."""
    allowed = content["Entitlements"]
    missing = [key for key in own if allowed.get(key) != own[key]]
    if missing:
        raise Stop(f"the profile {content['Name']} does not allow {', '.join(missing)}")
    who = {key: allowed[key] for key in ("application-identifier", "com.apple.developer.team-identifier", "get-task-allow")}
    return {**own, **who}


def sign(app, folder, checkout, who):
    identity, profile, content = who
    own = plistlib.loads((checkout / APP / "BenchmarkApp.entitlements").read_bytes())
    rights = folder / "entitlements.plist"
    rights.write_bytes(plistlib.dumps(entitlements(content, own)))
    shutil.copyfile(profile, app / "embedded.mobileprovision")
    inside = sorted([*app.rglob("*.framework"), *app.rglob("*.dylib")], key=lambda p: -len(p.parts))
    for path in inside:
        run(["codesign", "--force", "--timestamp=none", "--sign", identity, path], what=f"codesign of {path.name}")
    run(["codesign", "--force", "--timestamp=none", "--sign", identity, "--entitlements", rights, app], what="codesign of the app")
    run(["codesign", "--verify", "--deep", "--strict", app], what="the check of the signature")


def uuids(path):
    """The LC_UUIDs of a binary: they stay the same when it is copied into the app and signed."""
    return sorted(line.split()[1] for line in run(["xcrun", "dwarfdump", "--uuid", path]).decode().splitlines() if line.startswith("UUID"))


def engines(app, checkout):
    """The version of each engine in the built app, from the files it carries and the packages it was compiled with."""
    pins = json.loads((app / "engine-pins.json").read_text(encoding="utf-8"))
    states = mac_build.resolved(checkout / mac_build.RESOLVED)
    return {"litert-lm": pins["litert-lm"]["version"], "llama.cpp": pins["llama.cpp"]["version"],
            "mlx-swift": states["mlx-swift"].get("version") or states["mlx-swift"]["revision"],
            "mlx-swift-lm": states["mlx-swift-lm"]["revision"],
            **{name: (pin.get("version") or "-") for name, pin in pins.items()
               if name not in ("litert-lm", "llama.cpp", "mlx-swift")}}, pins


def lock_engines(checkout):
    """The engines environment.lock.json pins on the iPhone, under the names APP.json has for them."""
    arms = json.loads((checkout / "environment.lock.json").read_text(encoding="utf-8"))["arms"]
    mlx = arms["mlx-swift-lm"]["ios"]
    return {"litert-lm": arms["litert-lm"]["ios"]["tag"], "llama.cpp": arms["llama.cpp"]["ios"]["tag"],
            "mlx-swift": mlx["mlx_swift"], "mlx-swift-lm": mlx["revision"]}


def check(spec, app, checkout, said, pinned):
    """The app is what was asked for. `pinned` = APP.json of the same work folder's pinned app, which every other app is
    held against: the same commit, compiler and engines, but for the one that moved."""
    info = plistlib.loads((app / "Info.plist").read_bytes())
    if info["CFBundleVersion"] != said["number"]:
        raise Stop(f"the app says number {info['CFBundleVersion']}, not {said['number']}")
    if said["binaries"]["llama.cpp"] != uuids(checkout / VENDORED / "llama.xcframework/ios-arm64" / FRAMEWORKS["llama.cpp"]):
        raise Stop("the llama.cpp in the app is not the one that was put there")
    if spec and said["engines"][spec[0]] != spec[1]:
        raise Stop(f"the app has {spec[0]} {said['engines'][spec[0]]}, not {spec[1]}")
    if spec is None:
        other = [f"{name} {said['engines'][name]} and not {version}" for name, version in lock_engines(checkout).items()
                 if said["engines"][name] != version]
        if other:
            raise Stop(f"the pinned app does not have the engines environment.lock.json pins on the iPhone: {', '.join(other)}")
        return
    moved = {"mlx-swift": {"mlx-swift", "mlx-swift-lm"}}.get(spec[0], {spec[0]})
    differs = [name for name in ("commit", "code", "xcode", "sdk") if said[name] != pinned[name]]
    differs += sorted(name for name in {**said["engines"], **pinned["engines"]}
                      if name not in moved and said["engines"].get(name) != pinned["engines"].get(name))
    differs += [f"the library of {name}" for name in FRAMEWORKS if name != spec[0] and said["binaries"][name] != pinned["binaries"][name]]
    if differs:
        raise Stop(f"the app differs from the pinned one in more than {spec[0]}: {', '.join(differs)}")
    if said["engines"][spec[0]] == pinned["engines"][spec[0]]:
        raise Stop(f"the pinned app already has {spec[0]} {spec[1]}")
    if spec[0] in FRAMEWORKS and said["binaries"][spec[0]] == pinned["binaries"][spec[0]]:
        raise Stop(f"the app names {spec[0]} {spec[1]} and carries the library of the pinned app")


def name_mlx(app, version, said):
    """The records of the app with another MLX name its release and both packages: the stamp the build writes names
    mlx-swift-lm alone, which can stay the same when MLX moves."""
    path = app / "engine-pins.json"
    pins = json.loads(path.read_text(encoding="utf-8"))
    pins["mlx-swift"] = {"version": version, "artifact": f"mlx-swift {version} with mlx-swift-lm {said['engines']['mlx-swift-lm']}, "
                                                         f"app {said['number']} of {said['commit'][:12]}"}
    path.write_text(json.dumps(pins, indent=4) + "\n", encoding="utf-8")


def build(spec, args, who):
    """One app, compiled, signed and checked, in the apps folder. One that is there whole is not built again."""
    folder, apps = args.work / slug(spec), apps_folder(args.root)
    try:
        said = json.loads((folder / "READY.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(f"{slug(spec)} is not prepared in {args.work}", WAITS) from exc
    said["number"] = number_of(folder, apps)
    home = apps / said["number"]
    if (home / "APP.json").is_file() and not damaged(home):
        done = app_of(said["number"], args.root)[1]
        enter(apps, done)
        return done
    pinned = None
    if getattr(args, "weekly", None):
        pinned = app_of(args.weekly, args.root)[1]
    elif spec:
        first = args.work / "pinned/NUMBER"
        first = first.read_text(encoding="utf-8").strip() if first.is_file() else None
        if not first or not (apps / first / "APP.json").is_file():
            raise Stop("the pinned app of this work folder comes first", WAITS)
        pinned = app_of(first, args.root)[1]
    checkout = folder / "checkout"
    code = mac_build.code(checkout)
    run(xcode(checkout, folder, "build") + ["-disableAutomaticPackageResolution", *(["-jobs", args.jobs] if args.jobs else []),
        "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", f"PRODUCT_BUNDLE_IDENTIFIER={bundle_id(who[2])}",
        f"BENCH_APP_BUILD={said['number']}"], folder / "build.log", what="the build")
    if mac_build.code(checkout) != code:
        raise Stop("the checkout's code changed while the app was built: nothing says what is in it")
    stage = apps / f".{said['number']}.part"
    if stage.is_dir():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    app = stage / PRODUCT
    copy(folder / "dd/Build/Products/Release-iphoneos" / PRODUCT, app)
    info = plistlib.loads((app / "Info.plist").read_bytes())
    its, pins = engines(app, checkout)
    done = {"schema": 1, "number": said["number"], "beside": "=".join(spec) if spec else None, "commit": said["commit"],
            "code": code, "xcode": info.get("DTXcodeBuild"), "sdk": info.get("DTSDKBuild"), "engines": its,
            "binaries": {name: uuids(app / "Frameworks" / path) for name, path in FRAMEWORKS.items()},
            "mlx_commits": {name: state["revision"] for name, state in mac_build.resolved(checkout / mac_build.RESOLVED).items()
                            if name in mac_build.MLX}}
    if spec and spec[0] == "mlx-swift":
        name_mlx(app, spec[1], done)
        pins["mlx-swift"] = {"version": spec[1]}
    # what the records of this app name (EnginePins.swift), and the folder of its LiteRT-LM caches
    done["stamps"] = {name: pin.get("version") for name, pin in pins.items()}
    done["litert_caches"] = "litert-" + "".join(c if c.isalnum() or c in ".-_" else "_" for c in its["litert-lm"]) + f"-{said['number']}"
    check(spec, app, checkout, done, pinned)
    if getattr(args, "weekly", None):
        done["built_beside"] = args.weekly
    sign(app, folder, checkout, who)
    done.update(bundle_id=info["CFBundleIdentifier"], program_sha256=mac_build.sha256(app / "BenchmarkApp"),
                built=datetime.datetime.now().isoformat(timespec="seconds"))
    (stage / "APP.json").write_text(json.dumps(done, indent=1) + "\n", encoding="utf-8")
    files = sorted(p for p in stage.rglob("*") if p.is_file() and not p.is_symlink())
    (stage / mac_build.FILES).write_text("".join(f"{pin_bump.sha256_file(p)}  {p.relative_to(stage).as_posix()}\n" for p in files),
                                         encoding="utf-8")
    if home.is_dir():
        home.rename(apps / f".{said['number']}.damaged-{datetime.datetime.now():%H%M%S}")
    stage.rename(home)
    enter(apps, done)
    return done


# ---------------------------------------------------------------- one start a day

SCHEDULE = "ops/dashboard-v1/schedule.json"


def releases(root):
    """The newest beside version of each iPhone engine in the weekly lists at the last fetch."""
    import version_trigger
    tip = run(["git", "-C", root, "rev-parse", "origin/main"]).decode().strip()
    schedule = json.loads(run(["git", "-C", root, "show", f"{tip}:{SCHEDULE}"]))
    files = version_trigger.weekly_lists(root, schedule)
    found = {}
    if files:
        grep = subprocess.run(["git", "-C", root, "grep", "-h", "-F", "beside=", tip, "--", *files],
                              stdout=subprocess.PIPE, text=True)
        if grep.returncode not in (0, 1):
            raise Stop("cannot read the weekly lists on origin/main", WAITS)
        for line in grep.stdout.splitlines():
            words = line.partition("#")[0].split()
            if len(words) < 5 or words[1] not in ENGINES:
                continue
            opts = dict(w.split("=", 1) for w in words[4:] if "=" in w)
            engine, tag = words[1], opts.get("beside", "")
            if {"manual", "exclude"} & opts.keys() or not re.fullmatch(ENGINES[engine], tag):
                continue
            if engine not in found or version_trigger.version_key(engine, tag) > version_trigger.version_key(engine, found[engine]):
                found[engine] = tag
    return found


def weekly_app(shelf):
    """The app we can build beside, before any work begins."""
    number = (shelf.weekly() or {}).get("number")
    step = "build a pinned app and name it with iphone_app.py weekly --number"
    try:
        folder, old = app_of(number, shelf.root)
        compiler = run(["xcodebuild", "-version"]).decode().split()[-1]
        sdk = run(["xcrun", "--sdk", "iphoneos", "--show-sdk-build-version"]).decode().strip()
        if not old.get("beside") and (old["xcode"], old["sdk"]) == (compiler, sdk) and not damaged(folder):
            return old
    except (Stop, ValueError, OSError, KeyError, IndexError):
        pass
    raise Stop(f"this Xcode needs a numbered week's app it can match, {step}", WAITS)


def prune(root, cells, wanted):
    """Keep the last automatic build of each engine, unfinished sittings and every way back."""
    import iphone_app
    import iphone_beside
    apps = apps_folder(root)
    if any(apps.glob("*.open")):
        return
    keep = {(iphone_app.Shelf.read(p) or {}).get("number") for p in apps.glob("*.json")}
    newest = set()
    for line in reversed(table(apps)):
        try:
            folder, app = app_of(line["number"], root)
        except Stop:
            continue
        if not app.get("built_beside"):
            continue
        engine = app["beside"].split("=")[0]
        if engine not in newest:
            newest.add(engine)
            continue
        if app["number"] in keep:
            continue
        have, begun = iphone_beside.pairs_of(root, app["built_beside"], app["number"])
        if begun and any(have.get(row.slug, 0) < wanted for row in iphone_beside.rows_of(cells, engine)):
            continue
        shutil.rmtree(folder)


def one_due(args, shelf, old, spec, ready):
    """One message and exit code. Keep a cut build, and remember two failures of the same kind."""
    name = "=".join(spec)
    path = shelf.path.with_suffix(".due")
    notes = shelf.read(path) or {}
    engine = spec[0]
    was = notes.get(engine, {})
    if (was.get("commit"), was.get("release")) != (old["commit"], name):
        was = {}
    work = args.work / slug(spec)
    if name in ready:
        word = f"there already, {ready[name]}"
    elif was.get("failed"):
        return 1, ""
    elif args.dry_run:
        return 0, f"{name}: would build from {old['commit'][:9]}"
    else:
        try:
            prepare(spec, args)
            done = build(spec, args, signing(args.signing))
            word = f"built {done['number']}"
        except (Stop, build_mac_beside.Stop, release_watch.NotRead, OSError, ValueError, KeyError, plistlib.InvalidFileException) as exc:
            why = " ".join(str(exc).split())
            if isinstance(exc, release_watch.NotRead) or getattr(exc, "code", None) == WAITS:
                return WAITS, f"{name}: {why}"
            failed = was.get("why") == why
            notes[engine] = dict(commit=old["commit"], release=name, why=why, failed=failed)
            shelf.write(path, notes)
            return (1 if failed else WAITS), f"{name}: {why}" + (" twice, no further build" if failed else ", will try again")
    if not args.dry_run:
        if work.is_dir():
            shutil.rmtree(work)
        if notes.pop(engine, None):
            shelf.write(path, notes)
    return 0, f"{name}: {word}"


def due(args):
    """Prepare and build against the phone's registered pin, never against today's checkout."""
    import iphone_app
    import iphone_beside
    schedule = args.root / SCHEDULE
    devices = json.loads(schedule.read_text(encoding="utf-8"))["devices"] if schedule.is_file() else {}
    phones = [(iphone_app.Shelf(k, args.root), d["beside"]) for k, d in devices.items() if d["platform"] == "iphone" and d.get("beside")]
    if not phones:
        return 0
    plans = [(shelf, plan, weekly_app(shelf)) for shelf, plan in phones]
    base = args.work or args.root / ".build/ios-due"
    args.vendored = (args.vendored or args.root / VENDORED).expanduser().resolve()
    codes, newest = [], releases(args.root)
    with contextlib.nullcontext() if args.dry_run else locked(apps_folder(args.root) / ".due"):
        for shelf, plan, old in plans:
            args.commit, args.weekly = old["commit"], old["number"]
            args.work = base.expanduser().resolve() / args.weekly
            cells = args.root / plan["cells"]
            ready = {app["beside"]: app["number"] for app in iphone_beside.alternatives(args.root, old)
                     if not damaged(apps_folder(args.root) / app["number"])}
            for engine in ENGINES:
                if not iphone_beside.rows_of(cells, engine):
                    continue
                tag = newest.get(engine)
                if not tag or tag == old["engines"][engine]:
                    print(f"{engine}: nothing due")
                    continue
                code, words = one_due(args, shelf, old, (engine, tag), ready)
                codes.append(code)
                if words:
                    print(words, file=sys.stderr if code else sys.stdout, flush=True)
            if not args.dry_run:
                prune(args.root, cells, plan["sittings"])
    return 1 if 1 in codes else WAITS if WAITS in codes else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "build", "list", "due"):
        sub = commands.add_parser(name)
        sub.add_argument("--root", type=Path, default=ROOT, help="the checkout the apps are built from")
        if name == "list":
            continue
        sub.add_argument("--work", type=Path, required=name != "due", help="the folder of this set of apps (about 5 GB each)")
        if name == "due":
            sub.add_argument("--dry-run", action="store_true")
            sub.set_defaults(vendored=None, seed=None, signing=os.environ.get("BENCH_IOS_SIGNING"), jobs=0)
            continue
        sub.add_argument("specs", nargs="+", metavar="SPEC")
        if name == "prepare":
            sub.add_argument("--commit", default="HEAD")
            sub.add_argument("--vendored", type=Path, help="where the engines lie (default: the checkout's own Vendored)")
            sub.add_argument("--seed", type=Path, help="a build folder whose SourcePackages are taken, to fetch less")
        else:
            sub.add_argument("--signing", default=os.environ.get("BENCH_IOS_SIGNING"))
            sub.add_argument("--jobs", type=int, default=0)
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    if args.command == "list":
        for row in table(apps_folder(args.root)):
            print("  ".join(f"{name} {row[name][:12]}" for name in COLUMNS if row.get(name, "-") != "-"))
        return 0
    try:
        if args.command == "due":
            return due(args)
        specs, args.work = [spec_of(text) for text in args.specs], args.work.expanduser().resolve()
        args.work.mkdir(parents=True, exist_ok=True)
        if args.command == "prepare":
            args.vendored = (args.vendored or args.root / VENDORED).expanduser().resolve()
            for spec in specs:
                print(f"{slug(spec)}: ready, from {prepare(spec, args)['commit'][:9]}", flush=True)
        else:
            who = signing(args.signing)
            for spec in specs:
                done = build(spec, args, who)
                print(f"{slug(spec)}: {done['number']}  {apps_folder(args.root) / done['number']}", flush=True)
    except (Stop, build_mac_beside.Stop) as exc:
        print(f"build_ios_apps: {exc}", file=sys.stderr)
        return exc.code
    except (release_watch.NotRead, OSError, ValueError, KeyError, plistlib.InvalidFileException) as exc:
        print(f"build_ios_apps: {type(exc).__name__}: {' '.join(str(exc).split())}", file=sys.stderr)
        return WAITS if isinstance(exc, release_watch.NotRead) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
