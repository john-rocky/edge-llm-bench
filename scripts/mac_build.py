#!/usr/bin/env python3
"""What a Mac program (yardstick) was built from: BUILD.json beside it, written by scripts/build_yardstick_mac.sh.

MLX is compiled into the program together with the benchmark's own code. Two programs show what an MLX release changed
only when that code, the build script, the other packages and the compiler are the same in both. The protocol stamp of
`yardstick version` does not say so: it stays the same when the code around it moves. So the build writes down a hash
of everything of this repository that goes into the program, without the two MLX versions:

  mac_build.py code                           # that hash for this checkout, before a build
  mac_build.py witness PROGRAM --code HASH    # after it: BUILD.json beside PROGRAM, when the checkout still has HASH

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
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NAME = "BUILD.json"
FILES = "FILES.sha256"     # beside a second program: every file of its folder
RECIPE = "scripts/build_yardstick_mac.sh"
APP = "ios/BenchmarkApp"
PROJECT = f"{APP}/project.yml"
RESOLVED = f"{APP}/BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
SOURCES = (f"{APP}/Sources", f"{APP}/patches", "apple/YardstickCLI/Sources")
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


def code(root=ROOT):
    """The hash of what this checkout puts into the program besides MLX: the sources, the build script, the project
    file without its two MLX versions, the other packages at their versions, and the build's extra conditions."""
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
    parts["packages"] = json.dumps({k: v for k, v in resolved(root / RESOLVED).items() if k not in MLX}, sort_keys=True)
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


def differs(one, other):
    """What of two programs' BUILD.json has to be the same for a pair, and is not or is not said."""
    return [text for name, text in (("recipe", "the build script"), ("code", "the benchmark's own code"),
                                    ("xcode", "Xcode"), ("sdk", "the macOS SDK"))
            if not one.get(name) or one.get(name) != other.get(name)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("code")
    after = commands.add_parser("witness")
    after.add_argument("program", type=Path)
    after.add_argument("--code", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "code":
            print(code())
        else:
            witness(args.program, args.code)
    except (OSError, ValueError, KeyError) as exc:
        print(f"mac_build: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
