"""Build MLX Swift and its Metal shaders on the Mac that runs the benchmark."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TRY_LATER = 75      # the exit code for a failure that something on this computer explains, not the release


def lacking():
    versions = []
    xcode = "Install Xcode and select it with xcode-select."
    for command, advice in ((["xcodebuild", "-version"], xcode),
                            (["xcrun", "metal", "--version"], "Install the Metal tools with xcodebuild -downloadComponent MetalToolchain."),
                            (["xcrun", "--sdk", "macosx", "--show-sdk-build-version"], xcode)):
        try:
            result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
            if result: versions.append(result.stdout.strip())
        except (OSError, subprocess.SubprocessError) as error:
            why = getattr(error, "stdout", None) or str(error)
            if isinstance(why, bytes): why = why.decode(errors="replace")
            if re.search("licen[cs]e", why, re.I): advice = "Review the Xcode licence with xcodebuild -license."
            return f"{advice} {' '.join(why.split())}"
    print(json.dumps(dict(zip(("Xcode", "Metal", "SDK"), versions))))


def not_the_release(folder, code, fetched):
    """Why a build failed when the release is not to blame. It looks at this computer: the log names networks and disks whatever went wrong."""
    if code < 0: return f"Signal {-code} ended xcodebuild."
    if shutil.disk_usage(folder).free < 1e9: return "The disk is full."
    if not fetched:
        try: subprocess.run(["git", "ls-remote", "https://github.com/ml-explore/mlx-swift", "HEAD"], check=True, timeout=60,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        except (OSError, subprocess.SubprocessError) as error:
            said = (getattr(error, "stderr", None) or str(error).encode()).decode(errors="replace")
            return f"GitHub cannot be reached ({' '.join(said.split())}). Check the network."


def make(out, target, pair):
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        work = Path(temp).resolve()
        source = work / "source"
        shutil.copytree(HERE, source, ignore=shutil.ignore_patterns("make.py", "__pycache__", ".build"))
        manifest = source / "Package.swift"
        text = manifest.read_text(encoding="utf-8").replace("MACOS_VERSION", target)
        for package, revision in pair["commits"].items():
            text, found = re.subn(rf'(/{re.escape(package)}", revision: )"[^"]*"', rf'\g<1>"{revision}"', text)
            if found != 1:
                raise ValueError(f"Package.swift does not name {package} once")
        manifest.write_text(text, encoding="utf-8")
        version = pair["packages"]["mlx-swift"]
        (source / "Sources/Version.swift").write_text(f'let engineVersion = "{version}"\n', encoding="utf-8")
        made = work / "made/Build/Products/Release"
        command = ["xcodebuild", "-scheme", "replies", "-configuration", "Release", "-destination", "platform=macOS,arch=arm64",
                   "-derivedDataPath", work / "made", "-skipMacroValidation", "-skipPackagePluginValidation",
                   f"MACOSX_DEPLOYMENT_TARGET={target}"]
        pin = out / "Package.resolved"
        if pin.exists():
            shutil.copyfile(pin, source / pin.name)
            command.append("-onlyUsePackageVersionsFromResolvedFile")
        for step in "-resolvePackageDependencies", "build":
            code = subprocess.run([*command, step], cwd=source, stdin=subprocess.DEVNULL).returncode
            if code:
                why = not_the_release(work, code, fetched=step == "build")
                raise InterruptedError(why) if why else ValueError(f"xcodebuild {step} ended with {code}")
        for product in (made / "replies", source / pin.name):
            if not product.is_file(): raise ValueError(f"Missing build product {product.name}")
        for path in [made / "replies", *made.glob("*.bundle"), *made.glob("*.resources")]:
            (shutil.copytree if path.is_dir() else shutil.copy2)(path, out / path.name)
        if not list(out.glob("*.bundle/**/*.metallib")):
            raise ValueError("The build has no shaders of MLX")
        shutil.copyfile(source / pin.name, pin)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(lacking())
    try:
        make(Path(sys.argv[1]).resolve(), sys.argv[2], json.loads(sys.argv[3]))
    except (OSError, ValueError) as error:
        print(f"error: {error}", flush=True)
        sys.exit(TRY_LATER if isinstance(error, OSError) else 1)
