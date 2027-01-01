"""Supply the two parts missing from the GenAI release AAR for arm64.

Use the same Maven library and compile the same text driver as
android/ortgenai/build_android.sh. Both downloads go through releases.py.
"""
import json
import os
from pathlib import Path
import re
import subprocess

ANDROID = Path(__file__).resolve().parents[2] / "android"
LIBRARIES = "libonnxruntime-genai.so", "libmat.so", "libonnxruntime.so"


def report_start(out, question=""):
    """The first byte after the echo, or None for competing report starts."""
    echo = re.search(rb"(?m)^\[PROMPT BEGIN(?: bytes=(\d+))?\]", out)
    if not echo:
        return 0
    end = rb"\[PROMPT END\]\r?\n"
    if echo[1]:
        close = re.compile(end).match(out, echo.end() + int(echo[1]))
    else:
        # A copy of the question inside a reply says nothing about where the prompt ended.
        prompt = question.encode()
        at = out.find(prompt, echo.end()) if prompt else -1
        header = rb"(?:ORTGENAI_PASS pass=1 .*\n)?ORTGENAI prompt_tokens=.*\nORTGENAI_LIBS .*\n\[OUTPUT BEGIN\]"
        closes = list(re.compile(end + rb"(?=" + header + rb")").finditer(out, echo.end()))
        if at >= 0 and (not closes or at <= closes[0].start()):
            close = re.compile(end).search(out, at + len(prompt))
        elif len(closes) > 1:
            return None
        else:
            close = closes[0] if closes else re.compile(end).search(out, echo.end())
    return close.end() if close else len(out)


def mismatch(parts, build):
    expected = build.removeprefix("ort")
    for _, out, _ in parts:
        header = out.partition(b"[OUTPUT BEGIN]")[0].decode("utf-8", "replace")
        if version := re.search(r"(?m)^ORTGENAI .*\bort_version=(\S+)", header):
            if version[1] not in ("-", expected):
                return f"Loaded ONNX Runtime {version[1]}, expected {expected}."


def archives(found, build):
    pins = json.loads((ANDROID / "engine-pins.json").read_bytes())["onnxruntime-genai"]
    name, url, digest, size = found
    pin = next((p for key, p in pins.items() if key.endswith("-" + build)
                and p["source_aar"]["url"].endswith("/" + name)), None)
    if not pin:
        raise ValueError(f"No matching ONNX Runtime Android pin for {name} with {build}")
    aar = pin["source_aar"]
    if digest and digest.removeprefix("sha256:").lower() != aar["sha256"]:
        raise ValueError(f"GitHub and android/engine-pins.json disagree on {name}")
    maven = pin["onnxruntime_android_aar"]
    return [(name, url, aar["sha256"], size),
            (maven["url"].split("/")[-1], maven["url"], maven["sha256"], None)]


def compiler():
    home = os.environ.get("ANDROID_NDK_HOME")
    exe = "clang++.exe" if os.name == "nt" else "clang++"
    path = home and next(Path(home).glob("toolchains/llvm/prebuilt/*/bin/" + exe), None)
    if not path:
        raise ValueError("The Android GenAI AAR has no executable. Set ANDROID_NDK_HOME to build ortgenai_run.")
    return path


def compile_driver(compiler, genai, ort, target):
    target.mkdir()
    for root, name in zip((genai, genai, ort), LIBRARIES):
        (root / "jni/arm64-v8a" / name).rename(target / name)
    args = [compiler, "--target=aarch64-linux-android28", "-std=c++20", "-O2", "-fPIE", "-pie", "-static-libstdc++",
            "-I", genai / "headers", "-o", target / "ortgenai_run", ANDROID / "ortgenai/ortgenai_run.cpp",
            "-L", target, "-lonnxruntime-genai", "-ldl"]
    if subprocess.run(args).returncode:
        raise ValueError("Cannot build ortgenai_run. Check ANDROID_NDK_HOME and the compiler output.")
