"""Build the Core AI replies program with the selected Xcode and the saved SwiftPM pins."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TRY_LATER = 75


def check():
    try:
        xcode = subprocess.check_output(["xcodebuild", "-version"], text=True, timeout=120)
        sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-build-version"], text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("Install Xcode 27 or later and select it with xcode-select.") from error
    print(json.dumps({"Xcode": xcode.strip(), "SDK": sdk.strip()}))


def make(out, target, pair):
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        work = Path(temp).resolve()
        source = work / "source"
        shutil.copytree(HERE / "Sources", source / "Sources")
        text = (HERE / "Package.swift").read_text(encoding="utf-8")
        text = text.replace("MACOS_VERSION", target).replace("ENGINE_COMMIT", pair["commits"]["coreai-models"])
        text = text.replace("TOKENIZER_VERSION", pair["packages"]["swift-transformers"])
        (source / "Package.swift").write_text(text, encoding="utf-8")
        version = pair["packages"]["coreai-models"]
        (source / "Sources/Version.swift").write_text(f'let engineVersion = "{version}"\n', encoding="utf-8")
        command = ["xcodebuild", "-scheme", "replies", "-configuration", "Release", "-destination", "platform=macOS,arch=arm64",
                   "-derivedDataPath", work / "made", f"MACOSX_DEPLOYMENT_TARGET={target}"]
        pin = out / "Package.resolved"
        if pin.exists():
            shutil.copyfile(pin, source / pin.name)
            command.append("-onlyUsePackageVersionsFromResolvedFile")
        for step in "-resolvePackageDependencies", "build":
            code = subprocess.run([*command, step], cwd=source, stdin=subprocess.DEVNULL).returncode
            if code:
                error = OSError if code < 0 or step != "build" or shutil.disk_usage(work).free < 1e9 else ValueError
                raise error(f"xcodebuild {step} ended with {code}")
        made = work / "made/Build/Products/Release"
        for path in [made / "replies", *made.glob("*.bundle"), *made.glob("*.resources")]:
            (shutil.copytree if path.is_dir() else shutil.copy2)(path, out / path.name)
        shutil.copyfile(source / pin.name, pin)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--check"]:
            check()
        else:
            make(Path(sys.argv[1]).resolve(), sys.argv[2], json.loads(sys.argv[3]))
    except (OSError, ValueError) as error:
        print(f"error: {error}", flush=True)
        sys.exit(TRY_LATER if isinstance(error, OSError) else 1)
