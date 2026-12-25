#!/usr/bin/env python3
"""bench doctor: what is missing on this computer, and the command that fixes it.

Says what is missing BEFORE a run dies on it, with the exact fix command.
Born from the 2026-08-26 fresh-clone rehearsal, where every finding below was
hit in order: build attempted without bootstrap (opaque xcodegen error), the
runner silently picking up an out-of-repo yardstick, a bootstrap default tag
three releases behind the published rows, and `bench matrix` "succeeding"
with zero cells run.

Where the released programs are enough, the fix is `./bench setup` or `./bench setup android`
(scripts/bench_setup.py). Xcode and the vendored engines are checked only for a checkout that runs a
program it built itself: they are for people who change the harness.

  ./bench doctor                       # this computer: a Mac, a Linux computer or a Windows PC; what a phone needs is a hint only
  ./bench doctor --platform iphone     # device absence is then a failure
  ./bench doctor --platform ddp        # DDP lab phones: gcloud, huggingface_hub, who pays, the pinned engine files

Exit 1 if any required check fails.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

from bench_common import typed
import bench_setup
import mac_build
import mac_program

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(ROOT, "ios", "BenchmarkApp")
VENDORED = os.path.join(APP_DIR, "Vendored")

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"
_RESULTS = []


def check(status, name, detail=""):
    _RESULTS.append((status, name, detail))


def run(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def which(tool):
    return shutil.which(tool)


# ---------- common ----------

def check_common():
    v = sys.version_info
    check(OK if v >= (3, 9) else FAIL, f"python {v.major}.{v.minor}",
          "" if v >= (3, 9) else "need >= 3.9; macOS brings one: /usr/bin/python3 ./bench ...")
    try:
        import matplotlib  # noqa: F401
        check(OK, "matplotlib (charts)")
    except ImportError:
        check(SKIP, "matplotlib (charts)", "pip install matplotlib — only generate_charts.py needs it")
    tok = os.environ.get("HF_TOKEN") or os.path.exists(
        os.path.expanduser("~/.cache/huggingface/token"))
    check(OK if tok else SKIP, "HF auth",
          "" if tok else "public models download anonymously; gated ones (Gemma) need `hf auth login`")
    free_gb = shutil.disk_usage(ROOT).free / 1e9
    check(OK if free_gb > 20 else WARN, f"disk free {free_gb:.0f} GB",
          "" if free_gb > 20 else "the model files take several GB per model")


# ---------- linux ----------

def check_linux():
    """What `./bench compare` needs to measure this Linux computer's own processor."""
    import linux_engines
    import run_linux_cpu
    try:
        bench_setup.check_linux()
    except bench_setup.Stop as exc:
        check(SKIP, "this computer", str(exc))
        return False
    try:
        device, conditions = run_linux_cpu.machine()
    except ValueError as exc:
        check(FAIL, "this computer", str(exc))
        return False
    check(OK, "this computer", f"Linux x86-64, {device['modelIdentifier']}: compare uses {conditions['cpuThreads']} threads")
    startable = True
    for name, require, command in (("python for LiteRT-LM", linux_engines.require_python, "./bench compare ..."),
                                   ("library for llama.cpp", linux_engines.require_libraries, "./bench doctor")):
        try:
            require(command)
        except ValueError as exc:
            check(FAIL, name, str(exc))
            startable = False
    if linux_engines.missing(linux_engines.releases().values()):
        check(WARN, "programs", "not here yet — run ./bench setup")
        return True
    if not startable:
        return True
    try:
        check(OK, "programs", ", ".join(linux_engines.fetch([linux_engines.LITERT, linux_engines.LLAMA], "./bench doctor")))
    except ValueError as exc:
        check(FAIL, "programs", str(exc))
    return True


# ---------- windows ----------

def check_windows():
    """What `compare` needs to measure this Windows PC."""
    import run_windows_pc
    import windows_engines
    import windows_pc
    try:
        bench_setup.check_windows(".\\bench.cmd doctor")
    except bench_setup.Stop as exc:
        check(FAIL, "this computer", str(exc))
        return False
    facts = windows_pc.powershell("facts")
    gpus = ", ".join(gpu["name"] for gpu in windows_pc.real_gpus(facts)) or "no GPU found"
    check(OK, "this computer", f"Windows PC, {facts.get('cpu') or 'processor unknown'}; {gpus}")
    for warning in windows_pc.warnings(facts):
        check(WARN, "power", warning)
    found = windows_engines.present()
    if any(name not in found for name in (windows_engines.LITERT, windows_engines.LLAMA_CPU, windows_engines.LLAMA_VULKAN)):
        check(WARN, "programs", "not here yet — run ./bench setup")
        return True
    try:
        check(OK, "programs", ", ".join(engine.title for engine in run_windows_pc.ready_engines().values()))
    except ValueError as exc:
        check(FAIL, "programs", str(exc))
    return True


# ---------- mac ----------

def newest_lock_litert_tag():
    try:
        lock = json.load(open(os.path.join(ROOT, "environment.lock.json")))
        tags = [c.get("tag") for c in lock["arms"]["litert-lm"]["captures"].values()
                if c.get("tag")]
        return max(tags, key=lambda t: [int(x) for x in re.findall(r"\d+", t)]) if tags else None
    except (OSError, KeyError, ValueError):
        return None


def check_mac(required):
    if sys.platform == "darwin":
        import forms
        if hint := forms.mac_hint():
            check(SKIP, "fastest forms", hint)
    lvl = FAIL if required else WARN
    try:
        bench_setup.check_mac("./bench doctor")
    except bench_setup.Stop as exc:
        check(lvl if required or sys.platform == "darwin" else SKIP, "this computer", str(exc))
        return
    try:
        program = mac_program.find(ROOT)
    except ValueError as exc:
        check(lvl, "mac yardstick", str(exc))
        return
    # the ONNX Runtime GenAI cells' own venv (docs/ortgenai-arm-v1.md), before the yardstick checks
    # (those cells need no Xcode and no yardstick). Advisory: without it those cells log SKIPPED
    # reason=ortgenai-venv-missing, the rest of the sitting runs.
    ort_py = os.path.expanduser(os.environ.get("ORTGENAI_PYTHON",
                                               os.path.join("~", ".venvs", "ortgenai-0.17.1", "bin", "python")))
    check(OK if os.access(ort_py, os.X_OK) else SKIP, "onnxruntime-genai venv",
          ort_py if os.access(ort_py, os.X_OK) else
          f"only for the onnxruntime-genai rows, which are left out without it: no python at {ort_py}; python3 -m venv that dir and "
          "pip install onnxruntime-genai==0.17.1 onnxruntime==1.30.0 onnxruntime-ep-webgpu==0.4.0 "
          "huggingface_hub onnx jsonschema (docs/ortgenai-arm-v1.md)")
    if program and program.source == "own build":
        check_build_tools(required)
    else:
        check(SKIP, "build tools", "Xcode is only for changing the program itself: docs/setup.md, "
                                   "\"Build the program yourself\"")
    if program is None:
        check(lvl, "mac yardstick", "no benchmark program here yet — run ./bench setup mac")
        return
    rc, out = run([str(program.path), "version"])
    flavor = re.search(r"flavor=(\S+)", out)
    flavor = flavor.group(1) if flavor else "unknown"
    if rc == 0 and flavor in ("full", "mac-release"):
        where = os.path.relpath(program.path, ROOT) if str(program.path).startswith(ROOT) else program.path
        check(OK, "mac yardstick", f"{where} ({program.source})")
    else:
        check(lvl, "mac yardstick",
              f"{program.path}: flavor={flavor}, exit code {rc} — llama-cpp etc. may be compiled out; run "
              "./bench setup mac" + ("" if program.source == "release" else f" and remove this one ({program.source})"))
    if program.source == "own build":
        try:
            why = mac_build.behind(program.path, ROOT)
        except (OSError, ValueError, KeyError) as exc:
            why = f"what it was built from cannot be read ({exc})"
        check(WARN if why else OK, "its code", f"{why} — build it again: scripts/build_yardstick_mac.sh" if why else "built from the code of this checkout")
    found = mac_program.versions(program.pins)
    other = mac_program.other_pins(found, ROOT)
    check(OK if found and not other else WARN, "engine versions",
          mac_program.engines_line(found, ROOT) if found else
          (f"{program.pins} cannot be read" if program.pins else f"no engine-pins.json belongs to {program.path}")
          + " — the records will name no engine version")
    if other and program.source == "release":
        newest = mac_program.folder_name(mac_program.released_archive(ROOT)[2])
        if program.path.parent.name != newest:
            check(WARN, "newer program", "releases/index.json names a newer one — run ./bench setup mac")
    check_coreai_bundles()


def check_build_tools(required):
    if not which("xcodebuild"):
        check(FAIL if required else WARN, "xcodebuild", "install Xcode (27 beta era; see docs/OPERATIONS.md)")
        return
    _, out = run(["xcodebuild", "-version"])
    check(OK, "xcodebuild", out.split("\n")[0].strip())
    check(OK if which("xcodegen") else FAIL if required else WARN, "xcodegen",
          "" if which("xcodegen") else "brew install xcodegen — build_yardstick_mac.sh needs it")

    missing = [d for d in ("llama.xcframework", "Anemll", "LiteRT-LM",
                           "CoreML-LLM", "coreai-models")
               if not os.path.exists(os.path.join(VENDORED, d))]
    if missing:
        check(FAIL if required else WARN, "Vendored engines",
              f"missing {', '.join(missing)} — run ios/BenchmarkApp/scripts/bootstrap.sh")
    else:
        check(OK, "Vendored engines")
        want = newest_lock_litert_tag()
        rc, out = run(["git", "-C", os.path.join(VENDORED, "LiteRT-LM"),
                       "describe", "--tags", "--always"])
        have = out.strip().split("\n")[0] if rc == 0 else None
        if want and have and not have.startswith(want):
            check(WARN, "LiteRT-LM vendored tag",
                  f"vendored {have}, newest lock capture {want} — rows will stamp what is "
                  f"vendored; LITERTLM_TAG={want} bootstrap.sh to match the published rows")
        elif have:
            check(OK, "LiteRT-LM vendored tag", have)


def check_coreai_bundles():
    # Core AI bundles are side-loaded (docs/dashboard-cells-v1.md "Core AI arm (v2)");
    # the dashboard's three Qwen3 folders. Advisory only: a missing folder is a
    # SKIPPED cell in the Mac runner, never a refused sitting.
    # default = the runner's (scripts/bench_matrix_mac.sh): a local, non-iCloud dir —
    # ~/Documents is iCloud-synced and evicted files fail to open (EDEADLK, 2026-09-21)
    cdir = os.path.expanduser(os.environ.get("BENCH_COREAI_MODELS_DIR",
                                             os.path.join("~", ".cache", "edge-llm-bench", "CoreAIModels")))
    want = ["qwen3_0_6b_4bit_gpu", "qwen3_1_7b_gpu", "qwen3_4b_gpu"]
    have = [d for d in want if os.path.exists(os.path.join(cdir, d, "metadata.json"))]
    if len(have) == len(want):
        check(OK, "core-ai bundles", f"{len(have)}/{len(want)} staged under {cdir}")
    else:
        check(WARN if have else SKIP, "core-ai bundles",
              f"{len(have)}/{len(want)} staged under {cdir} — missing "
              f"{', '.join(d for d in want if d not in have)} (their rows are left out; "
              "docs/dashboard-cells-v1.md says how to get them)")
    # The Core AI stock arm's five folders (Apple's exports, matrices/dashboard-coreai-v1-mac.cells;
    # CoreAIRuntime.bundleSpec / bench_matrix_mac.sh coreai_folder). Advisory the same way: a
    # missing folder is a SKIPPED cell.
    want = ["stock_qwen3_0_6b_ctx2048", "stock_qwen3_1_7b_ctx2048", "stock_gemma4_e2b_ctx2048",
            "stock_qwen3_4b_ctx2048", "stock_gemma4_e4b_ctx2048"]
    have = [d for d in want if os.path.exists(os.path.join(cdir, d, "metadata.json"))]
    if len(have) == len(want):
        check(OK, "core-ai stock bundles", f"{len(have)}/{len(want)} staged under {cdir}")
    else:
        check(WARN if have else SKIP, "core-ai stock bundles",
              f"{len(have)}/{len(want)} staged under {cdir} — missing "
              f"{', '.join(d for d in want if d not in have)} (their rows are left out; "
              "docs/coreai-arm-v1.md says how to get them)")


# ---------- iphone ----------

def check_iphone(required):
    lvl = FAIL if required else WARN
    if sys.platform != "darwin":
        check(FAIL if required else SKIP, "iPhone", "it is measured from a Mac")
        return
    check(OK if which("gtimeout") else lvl, "gtimeout (coreutils)",
          "" if which("gtimeout") else "brew install coreutils — litert teardown hangs need it")
    rc, out = run(["xcrun", "devicectl", "list", "devices"], timeout=30)
    if rc != 0:
        check(lvl, "devicectl", "xcrun devicectl failed — Xcode command line tools?")
        return
    devices = [ln for ln in out.strip().split("\n")[2:] if ln.strip()]
    if not devices:
        check(lvl, "iPhone device", "no device visible to devicectl — connect + trust it")
        return
    udid = os.environ.get("BENCH_UDID")
    if udid:
        check(OK, "iPhone device", f"BENCH_UDID={udid}")
    elif len(devices) == 1:
        check(OK, "iPhone device", devices[0].split()[0])
    else:
        check(lvl, "iPhone device", f"{len(devices)} devices visible — set BENCH_UDID")
    check(WARN, "BenchmarkApp install",
          "not probed — needs the increased-memory entitlements app; see docs/OPERATIONS.md 'add a device'")


# ---------- android ----------

def check_android(required):
    lvl = FAIL if required else WARN
    if not which("adb"):
        check(lvl, "adb", "install platform-tools: https://developer.android.com/tools/releases/platform-tools")
        return
    rc, out = run(["adb", "devices"])
    devs = [ln.split()[0] for ln in out.strip().split("\n")[1:]
            if ln.strip() and ln.split()[-1] == "device"]
    if not devs:
        check(lvl, "Android device", "no authorized device — plug in + accept the RSA prompt")
        return
    serial = os.environ.get("BENCH_ANDROID_SERIAL")
    if not serial and len(devs) > 1:
        check(lvl, "Android device", f"{len(devs)} devices — set BENCH_ANDROID_SERIAL")
        return
    serial = serial or devs[0]
    check(OK, "Android device", serial)
    try:
        import huggingface_hub  # noqa: F401
        check(OK, "huggingface_hub", "installed")
    except ImportError:
        check(lvl, "huggingface_hub", "python3 -m venv ~/elb-venv && . ~/elb-venv/bin/activate && "
                                      "pip install huggingface_hub (the driver downloads models on the host)")
    base = ["adb"] + (["-s", serial] if serial else [])
    try:
        pins = json.load(open(os.path.join(ROOT, "android", "engine-pins.json")))
        gpu_build = pins["android_pins"]["litert-lm"] + "-pregpu"
    except (OSError, ValueError, KeyError) as exc:
        check(lvl, "android/engine-pins.json", f"cannot be read: {exc!r}")
        return
    setup = "run ./bench setup android"
    for binname, missing, fix in (
            ("litert_lm_main", lvl, setup),
            ("llama-cli", lvl, setup),
            ("llama-server", lvl, setup),       # the text tasks
            (f"engines/{gpu_build}/litert_lm_main", lvl, setup),
            # the ONNX Runtime GenAI runtime dir (onnxruntime-genai rows): ortgenai_run + the AARs' libraries
            ("ortgenai-0.17.0-p2-ort1.32.0/ortgenai_run", SKIP, "only the onnxruntime-genai rows need it: android/ortgenai/build_android.sh, "
                                            "then push android/bin/ortgenai-0.17.0-p2-ort1.32.0/ to /data/local/tmp/llmbench/")):
        rc, out = run(base + ["shell", "sha256sum", f"/data/local/tmp/llmbench/{binname}"])
        if rc != 0 or "No such file" in out:
            check(missing, f"{binname} on device", f"not on the phone — {fix}")
            continue
        sha = out.split()[0]
        known = json.dumps(pins).find(sha) >= 0
        check(OK if known else WARN, f"{binname} on device",
              sha[:12] + ("" if known else " — sha not in android/engine-pins.json; rows will stamp 'unknown'"))


# ---------- ddp ----------

def check_ddp(required):
    # `bench matrix --ddp` (README "Quickstart for Android on the Developer Device Platform"): no adb, no
    # phone; the host needs gcloud signed in, huggingface_hub and the pinned LiteRT-LM Android files.
    lvl = FAIL if required else WARN
    gcloud = which("gcloud")
    if not gcloud:
        check(lvl, "gcloud", "install the Google Cloud CLI: https://cloud.google.com/sdk/docs/install")
    else:
        check(OK, "gcloud", gcloud)
        try:  # the exit code only: the token is never read
            rc = subprocess.run(["gcloud", "auth", "print-access-token"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=20).returncode
        except (OSError, subprocess.TimeoutExpired):
            rc = 1
        check(OK if rc == 0 else lvl, "gcloud sign-in",
              "" if rc == 0 else "gcloud auth login (gcloud auth print-access-token failed)")
    try:
        import huggingface_hub
        check(OK, "huggingface_hub", huggingface_hub.__version__)
    except ImportError:
        check(lvl, "huggingface_hub", "python3 -m venv ~/elb-venv && . ~/elb-venv/bin/activate && "
                                      "pip install huggingface_hub (the driver downloads the models on the host)")
    sys.path.insert(0, os.path.join(ROOT, "android", "ddp"))
    import billing
    try:
        check(OK, "who pays", billing.pair()[2])
    except billing.NotNamed as why:     # nobody named here is a warning only: a command can name the two as well
        check(WARN if isinstance(why, billing.Missing) else lvl, "who pays", str(why))
    try:  # the driver's own check, the one it runs before any upload
        import run_ddp
        pins = run_ddp.run_cell.load_pins()
        tag = pins.get("android_pins", {}).get("litert-lm")
        files = run_ddp.engine_files(run_ddp.run_cell.ANDROID_BIN_DIR, tag, pins)
        check(OK, "ddp engine files", f"{tag}: {len(files)} files = android/engine-pins.json, in "
                                      f"{os.path.join(run_ddp.run_cell.ANDROID_BIN_DIR, tag)}")
    except SystemExit as e:
        check(lvl, "ddp engine files", f"{e}; fix: the TAG= and curl lines of README "
                                       "\"Quickstart for Android on the Developer Device Platform\"")
    except Exception as e:  # noqa: BLE001 — a driver that does not load is reported, not raised
        check(lvl, "ddp engine files", f"android/ddp/run_ddp.py did not load: {e!r}")


def check_perf():
    """`./bench profile` records with perf here, and many systems let no user do that."""
    sys.path.insert(0, os.path.join(ROOT, "scripts", "why_slow"))
    import host
    refused = host.perf_allowed()
    check(WARN if refused else OK, "perf (./bench profile)", refused or "")


def main():
    ap = argparse.ArgumentParser(prog=typed("./bench doctor"), description="Say what is missing on this computer, and the command that "
                                                                    "fixes it.")
    ap.add_argument("--platform", action="append",
                    choices=["mac", "iphone", "android", "ddp"],
                    help="what you want to measure: whatever it needs and is not here is then a failure (ddp: phones of Google's "
                         "Developer Device Platform)")
    args = ap.parse_args()
    req = set(args.platform or [])

    check_common()
    if sys.platform.startswith("linux"):
        check_perf()
    measured = sys.platform == "darwin"  # is this computer one that compare measures?
    if sys.platform.startswith("linux") and "mac" not in req:
        measured = check_linux()
    elif sys.platform == "win32" and "mac" not in req:
        measured = check_windows()
    else:
        check_mac("mac" in req or not req and sys.platform == "darwin")
    check_iphone("iphone" in req)
    check_android("android" in req)
    if "ddp" in req:
        check_ddp(True)
    else:
        check(SKIP, "Developer Device Platform", "only for phones in Google's lab: ./bench doctor --platform ddp")

    width = max(len(n) for _, n, _ in _RESULTS)
    icon = {OK: "  ok ", WARN: "warn ", FAIL: "FAIL ", SKIP: "skip "}
    for status, name, detail in _RESULTS:
        print(typed(f"{icon[status]} {name:<{width}}  {detail}".rstrip()))
    fails = sum(1 for s, _, _ in _RESULTS if s == FAIL)
    print(f"\n{fails} failure(s)" if fails else "\nready")
    if measured and not req and not fails:
        setup = any(status == WARN and name == "programs" for status, name, _ in _RESULTS)
        command = "./bench setup" if setup else f"./bench compare {bench_setup.FIRST_MODEL} --set w4 --fetch"
        print(typed(f"Next, a first comparison on this computer: {command} ").rstrip())
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
