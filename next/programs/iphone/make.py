"""Build one of BenchmarkApp's single-engine targets, in a private copy."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import build_ios_apps as ios

APP = ROOT / ios.APP
TARGET = "BenchmarkAppDDP"


def signing():
    who = ios.signing(os.getenv("BENCH_IOS_SIGNING"))
    bundle = ios.bundle_id(who[2])
    if not bundle or not who[2]["Entitlements"].get("get-task-allow"):
        raise OSError("Use a development profile for one app.")
    ios.entitlements(who[2], plistlib.loads((APP / "BenchmarkApp.entitlements").read_bytes()))
    devices = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_bytes())["devices"]
    if any(d.get("app") == bundle for d in devices.values()):
        raise OSError("Use a separate profile for next. This one belongs to the weekly app.")
    return bundle, who


def check():
    bundle, (identity, profile, _) = signing()
    digest = hashlib.sha256(profile.read_bytes())
    for path in sorted([*APP.glob("project-ddp*.yml"), APP / "BenchmarkApp.entitlements",
                        *APP.glob("Sources*/**/*.swift"), *APP.glob("patches/*.patch"),
                        APP / "scripts/bootstrap.sh", APP / "scripts/stamp_engine_pins.sh", Path(ios.__file__)]):
        digest.update(path.read_bytes())
    for command in (["xcodegen", "--version"], ["xcodebuild", "-version"],
                    ["xcrun", "--sdk", "iphoneos", "--show-sdk-build-version"]):
        digest.update(ios.run(command))
    print(bundle, identity, digest.hexdigest())


def make(out, runtime, tag, commits):
    ios.spec_of(runtime + "=" + tag)
    bundle, who = signing()
    work = out.parent
    source = work / ios.APP
    suffix = {"llama.cpp": "-llamacpp", "mlx-swift": "-mlx", "litert-lm": ""}[runtime]
    spec = "project-ddp" + suffix + ".yml"
    for name in ("Sources", "SourcesDDP", "Tests", "scripts", "patches", "BenchmarkApp.entitlements", spec):
        path = APP / name
        (shutil.copytree if path.is_dir() else shutil.copy2)(path, source / name)
    shutil.copyfile(HERE / "App.swift", source / "SourcesDDP/DDPApp.swift")
    vendor = source / "Vendored"
    vendor.mkdir()
    project = source / ("BenchmarkApp-ddp" + suffix + ".xcodeproj")
    yml = source / spec
    text = yml.read_text()
    # Another folder can give the same day and count. The last part tells our app after an install without an answer.
    number = f'{ios.next_number(out.parents[4] / "iphone-numbers")}.{secrets.randbelow(900_000_000) + 100_000_000}'
    text = text.replace('CFBundleVersion: "1"', f'CFBundleVersion: "{number}"')
    if runtime == "llama.cpp":
        framework, = (work / "files0").rglob("llama.xcframework")
        framework.rename(vendor / framework.name)
        (vendor / "llama.xcframework.tag").write_text(tag)
    elif runtime == "litert-lm":
        os.environ["GIT_LFS_SKIP_SMUDGE"] = "1"
        ios.fetch_litert(tag, vendor)
        ios.patch_litert(work)
    else:
        text = re.sub(r"    revision: [a-f0-9]{40}", "    revision: " + commits["mlx-swift-lm"], text)
        text = re.sub(r"    exactVersion: [0-9.]+", "    revision: " + commits["mlx-swift"], text)
    yml.write_text(text)
    ios.run(["xcodegen", "generate", "--spec", spec], cwd=source)
    cmd = ["xcodebuild", "-project", project, "-scheme", TARGET, "-configuration", "Release",
           "-destination", "generic/platform=iOS", "-derivedDataPath", work / "dd",
           "-skipPackagePluginValidation", "-skipMacroValidation", "CODE_SIGNING_ALLOWED=NO",
           "CODE_SIGNING_REQUIRED=NO", "DDP_BUNDLE_ID=" + bundle]
    log = work / "xcode.log"
    try:
        ios.run(cmd + ["-resolvePackageDependencies"], log)
        ios.run(cmd + ["-disableAutomaticPackageResolution", "build"], log)
    finally:
        if log.exists(): print(log.read_text(errors="replace"))
    app = out / (TARGET + ".app")
    (work / "dd/Build/Products/Release-iphoneos" / app.name).rename(app)
    info = plistlib.loads((app / "Info.plist").read_bytes())
    if (info["CFBundleVersion"], info["CFBundleIdentifier"]) != (number, bundle):
        raise ValueError("Wrong app number or bundle id")
    pins = app / "engine-pins.json"
    entries = json.loads(pins.read_bytes())
    if runtime == "mlx-swift":
        lock = project / "project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        shutil.copyfile(lock, out / lock.name)
        if any(ios.mac_build.resolved(lock)[k]["revision"] != v for k,v in commits.items()):
            raise ValueError("Wrong MLX commits")
        entries[runtime] = dict(version=tag, artifact=json.dumps(commits))
        pins.write_text(json.dumps(entries))
    if entries[runtime]["version"] != tag:
        raise ValueError("Wrong engine release in the app")
    if runtime == "llama.cpp":
        binary = ios.FRAMEWORKS[runtime]
        uuids = ios.uuids(app / "Frameworks" / binary)
        if not uuids or uuids != ios.uuids(vendor / "llama.xcframework/ios-arm64" / binary):
            raise ValueError("The app has another llama.cpp library")
    ios.sign(app, work, work, who)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--check"]:
            check()
        else:
            make(Path(sys.argv[1]), *sys.argv[2:4], json.loads(sys.argv[4]))
    except (OSError, ValueError, KeyError, ios.Stop, plistlib.InvalidFileException) as error:
        print(f"error: {error}")
        sys.exit(ios.WAITS if isinstance(error, OSError) else getattr(error, "code", 1))
