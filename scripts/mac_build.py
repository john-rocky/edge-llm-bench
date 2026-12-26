#!/usr/bin/env python3
"""What a Mac program (yardstick) was built from: BUILD.json beside it, written by scripts/build_yardstick_mac.sh.

MLX is compiled into the program together with the benchmark's own code. Two programs show what an MLX release changed
only when that code, the build script, the other packages and the compiler are the same in both. The protocol stamp of
`yardstick version` does not say so: it stays the same when the code around it moves. So the build writes down a hash
of everything of this repository that goes into the program, without the two MLX versions:

  mac_build.py code                           # that hash for this checkout, before a build
  mac_build.py witness PROGRAM --code HASH    # after it: BUILD.json beside PROGRAM, when the checkout still has HASH
  mac_build.py fresh                          # exit 1 and why, when this checkout's own program was built from other code or another MLX than
                                              # is here now; exit 3, when a build alone does not mend that
  mac_build.py renew [--from CHECKOUT ...]    # and mend it: the program of another checkout of this computer that holds the code of this one
                     [--dry-run]              # takes its place, else it is built again; exit 0 only when the program holds what is here now

BUILD.json names the program by its SHA-256, so a file that an older build left there counts for nothing (`read`).
scripts/build_mac_beside.py builds the second program of a pair with it, scripts/mac_beside.py compares the two.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
NAME = "BUILD.json"
FILES = "FILES.sha256"     # beside a second program: every file of its folder
RECIPE = "scripts/build_yardstick_mac.sh"
APP = "ios/BenchmarkApp"
PROJECT = f"{APP}/project.yml"
RESOLVED = f"{APP}/BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
SOURCES = (f"{APP}/Sources", f"{APP}/patches", "apple/YardstickCLI/Sources")
GENERATED = (f"{APP}/BenchmarkApp.xcodeproj", f"{APP}/Sources/Info.plist")     # what a build writes anew into this repository (xcodegen, from PROJECT)
# how project.yml pins the two packages of an MLX release, and what their entry in Package.resolved says
MLX = {"mlx-swift": "exactVersion", "mlx-swift-lm": "revision"}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def requirement(project, package):
    """Where project.yml (its text) pins one of MLX's packages: (value, start, end)."""
    block = re.search(rf"^  {re.escape(package)}:\n(?:(?:    .*|)\n)*", project, re.M)
    found = block and list(re.finditer(rf"^    {MLX[package]}: (\S+)[ \t]*$", block[0], re.M))
    if not found or len(found) != 1:
        raise ValueError(f"{PROJECT} does not pin {package} by one {MLX[package]}")
    return found[0][1], block.start() + found[0].start(1), block.start() + found[0].end(1)


def resolved(path):
    """{package: its state} of a Package.resolved."""
    pins = json.loads(Path(path).read_text(encoding="utf-8"))["pins"]
    states = {pin["identity"]: pin["state"] for pin in pins}
    if len(states) != len(pins):
        raise ValueError(f"{path} names a package twice")
    return states


def agree(one, other):
    """Do two lists of packages name the same state for every package that both have, MLX aside? What a program uses stands in the list it was
    built from. Two programs of the same code use the same packages, so one that stands in a single list is in neither program."""
    one, other = resolved(one), resolved(other)
    return all(one[name] == other[name] for name in one.keys() & other.keys() if name not in MLX)


def code(root=ROOT, packages=None):
    """The hash of what this checkout puts into the program besides MLX: the sources, the build script, the project
    file without its two MLX versions, the other packages at their versions (packages: the Package.resolved that says them),
    and the build's extra conditions."""
    root = Path(root)
    parts = {}
    for folder in SOURCES:
        for path in sorted((root / folder).rglob("*")):
            name = path.relative_to(root)
            if path.is_file() and not any(part.startswith(".") for part in name.parts):
                parts[name.as_posix()] = sha256(path)
    if not parts:
        raise ValueError(f"no sources of the program in {root}")
    parts[RECIPE] = sha256(root / RECIPE)
    project = (root / PROJECT).read_text(encoding="utf-8")
    for package in MLX:
        _, start, end = requirement(project, package)
        project = project[:start] + project[end:]
    parts[PROJECT] = hashlib.sha256(project.encode()).hexdigest()
    parts["packages"] = json.dumps({k: v for k, v in resolved(packages or root / RESOLVED).items() if k not in MLX}, sort_keys=True)
    parts["conditions"] = os.environ.get("YS_SWIFT_CONDITIONS", "")
    return hashlib.sha256("".join(f"{name}\0{value}\n" for name, value in sorted(parts.items())).encode()).hexdigest()


def compiler(folder):
    """(Xcode, macOS SDK) that compiled MLX into the program of this folder, as its Metal library's own files say."""
    try:
        built = plistlib.loads((Path(folder) / "mlx-swift_Cmlx.bundle/Contents/Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        built = {}
    return built.get("DTXcodeBuild"), built.get("DTSDKBuild")


def head(root):
    ran = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    return ran.stdout.strip() if ran.returncode == 0 else None


def witness(program, before, root=ROOT):
    """BUILD.json beside a program that was just built from this checkout, whose code was `before` when it began."""
    program, root = Path(program), Path(root)
    if code(root) != before:
        raise ValueError("the checkout's code changed while the program was built: nothing says what is in it")
    states = resolved(program.parent / "Package.resolved")
    xcode, sdk = compiler(program.parent)
    said = {"schema": 1, "recipe": RECIPE, "commit": head(root), "code": before, "program_sha256": sha256(program),
            "mlx-swift": states["mlx-swift"].get("version"), "mlx-swift-lm": states["mlx-swift-lm"]["revision"],
            "xcode": xcode, "sdk": sdk, "built": datetime.date.today().isoformat()}
    path = program.parent / NAME
    fresh = path.with_name(f".{NAME}.new")
    fresh.write_text(json.dumps(said, indent=1) + "\n", encoding="utf-8")
    fresh.replace(path)
    return said


def read(program):
    """What BUILD.json says of exactly this program; {} when there is none or it is about another one."""
    try:
        said = json.loads((Path(program).parent / NAME).read_text(encoding="utf-8"))
        return said if said["schema"] == 1 and said["program_sha256"] == sha256(program) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def behind(program, root=ROOT):
    """Why a program that this checkout built does not hold the code and the MLX that are in it now, or "". Its other packages are the ones it
    was built with: git may have put the project's own list back since."""
    program, root = Path(program), Path(root)
    said, packages = read(program), program.parent / "Package.resolved"
    if not said:
        return f"no {NAME} says what it was built from"
    if not packages.is_file():
        return "no Package.resolved says which packages are in it"
    if said.get("code") != code(root, packages):
        return f"it was built from other code, on {said.get('built')} at commit {str(said.get('commit'))[:9]}"
    project = (root / PROJECT).read_text(encoding="utf-8")
    for package in MLX:
        pin = requirement(project, package)[0].strip("\"'")
        if said.get(package) != pin:
            return f"it holds {package} {said.get(package)}, and this checkout pins {pin}"
    return ""


def patches_moved(program, root=ROOT):
    """True when the patches of LiteRT-LM's package changed since the program was built. The build does not apply them: bootstrap.sh does."""
    commit = read(program).get("commit")
    return bool(commit) and subprocess.run(["git", "-C", str(root), "diff", "--quiet", commit, "--", f"{APP}/patches"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 1


def state(root=ROOT):
    """(0, "") when this checkout's own program holds the code and the MLX that are here now; (1, why not) when a build mends that; (3, why not)
    when a build alone does not. A released program, or one that $YS_BIN names, is another's to choose."""
    import mac_program
    found = mac_program.find(root)
    why = behind(found.path, root) if found and found.source == "own build" else ""
    if why and patches_moved(found.path, root):
        return 3, f"{why}; {APP}/patches changed since: run {APP}/scripts/bootstrap.sh, then {RECIPE}"
    return (1, why) if why else (0, "")


def fits(folder, root):
    """Is the program in this folder one that ROOT would build now: its code, its MLX, and the other engines at the versions of ROOT's own program?"""
    import mac_program
    folder, own = Path(folder), mac_program.find(root).path.parent
    try:
        same = (folder / "engine-pins.json").read_bytes() == (own / "engine-pins.json").read_bytes()
        return same and not behind(folder / "yardstick", root)
    except (OSError, ValueError, KeyError):
        return False


def take(folder, root):
    """The program of this folder, with all that lies beside it, in the place of ROOT's own. False when what came over does not fit."""
    import mac_program
    place = mac_program.find(root).path.parent
    new, old = place.with_name(f".{place.name}.new"), place.with_name(f".{place.name}.old")
    for left in (new, old):
        shutil.rmtree(left, ignore_errors=True)
    shutil.copytree(folder, new, symlinks=True)
    if not fits(new, root):         # it was being built again meanwhile
        shutil.rmtree(new)
        return False
    place.rename(old)
    new.rename(place)
    shutil.rmtree(old)
    return True


def put_back(root):
    """What a build wrote into the repository, as the commit has it: a checkout with changed files does not move on."""
    for _ in range(20):
        ran = subprocess.run(["git", "-C", str(root), "checkout", "-q", "HEAD", "--", *GENERATED], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if ran.returncode == 0:
            return
        if "index.lock" not in ran.stdout:
            break
        time.sleep(3)               # another git command works in this checkout
    raise ValueError(f"the project's files could not be put back after the build: {ran.stdout.strip()}")


def renew(root=ROOT, others=(), dry=False):
    """state(), after the program was brought up to the code of this checkout where that can be done here. others: more checkouts of this computer.
    dry: nothing changes, and the words say what would be done."""
    import mac_program
    root = Path(root)
    rc, why = state(root)
    if rc == 0:
        return rc, why
    for other in map(Path, others):
        found = mac_program.find(other, {})
        if found and found.source == "own build" and found.path.parent != mac_program.find(root).path.parent and fits(found.path.parent, root):
            if dry:
                return 0, f"{why}: the program of {other} would take its place"
            if take(found.path.parent, root):
                print(f"{why}: the program of {other} took its place", flush=True)
                return state(root)
    if rc != 1:
        return rc, why
    if dry:
        return 0, f"{why}: it would be built again"
    print(f"{why}: it is built again", flush=True)
    log = root / ".build/renew-mac.log"
    try:
        with log.open("w", encoding="utf-8") as out:
            for _ in range(2):      # a first build can move the list of its packages; the second one then says what it was built from
                if subprocess.run(["bash", str(root / RECIPE)], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT).returncode:
                    return 2, f"the build failed, see {log}"
                rc, why = state(root)
                if rc != 1:
                    break
    finally:
        put_back(root)
    return rc, why


def differs(one, other):
    """What of two programs' BUILD.json has to be the same for a pair, and is not or is not said."""
    return [text for name, text in (("recipe", "the build script"), ("code", "the benchmark's own code"),
                                    ("xcode", "Xcode"), ("sdk", "the macOS SDK"))
            if not one.get(name) or one.get(name) != other.get(name)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("code")
    commands.add_parser("fresh")
    mend = commands.add_parser("renew")
    mend.add_argument("--from", dest="others", action="append", default=[], metavar="CHECKOUT", help="another checkout of this computer")
    mend.add_argument("--dry-run", action="store_true", help="only say what would be done")
    after = commands.add_parser("witness")
    after.add_argument("program", type=Path)
    after.add_argument("--code", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "code":
            print(code())
        elif args.command in ("fresh", "renew"):
            rc, why = state(ROOT) if args.command == "fresh" else renew(ROOT, args.others, args.dry_run)
            if why:
                print(why)
            return rc
        else:
            witness(args.program, args.code)
    except (OSError, ValueError, KeyError) as exc:
        print(f"mac_build: {exc}", file=sys.stderr)
        return 2 if args.command in ("fresh", "renew") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
