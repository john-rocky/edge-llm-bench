"""Supply the two parts missing from the GenAI release AAR for arm64.

Choose the Maven library at the release cutoff. Both downloads go through
releases.py, which compiles the driver against this release's headers.
"""
import hashlib
import json
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
import re
import subprocess
import tempfile
from xml.etree import ElementTree

ANDROID = Path(__file__).resolve().parents[2] / "android"
LIBRARIES = "libonnxruntime-genai.so", "libmat.so", "libonnxruntime.so"
ENGINE = "onnxruntime-genai"
ORT = "onnxruntime-android"
SETS = ENGINE + "-android"       # The same tag can have a different companion on PyPI.
MAVEN = "https://repo1.maven.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/"
FINAL = r"[0-9]+\.[0-9]+\.[0-9]+"


@lru_cache(None)
def pins():
    # The unqualified key describes records made before the named build.
    rows = json.loads((ANDROID / "engine-pins.json").read_bytes())[ENGINE]
    named = {}
    for key, row in rows.items():
        tag, _, version = key.partition("-ort")
        if version: named[tag] = version, row
    return named


def packages(tag, saved):
    if old := pins().get(tag): return {ENGINE:tag, ORT:old[0]}
    if line := saved.get((SETS, tag)): return line.get("packages")


def digests(tag, pair):
    if old := pins().get(tag):
        return [old[1][key]["sha256"] for key in ("source_aar", "onnxruntime_android_aar")]
    return [pair["sha256"], pair.get("ort_sha256")]


def build(versions):
    if versions: return "ort" + versions[ORT]


def valid(line):
    try:
        date.fromisoformat(line["day"])
        if line["state"] == "passed":
            return (line["runtime"] == SETS and re.fullmatch(FINAL, line["release"])
                    and "packages" not in line and bool(re.fullmatch("[0-9a-f]{64}", line["sha256"])))
        versions = line["packages"]
        return (line["state"] == "android" and line["runtime"] == SETS and versions.keys() == {ENGINE, ORT}
                and ("ort_sha256" not in line or re.fullmatch("[0-9a-f]{64}", line["ort_sha256"]))
                and versions[ENGINE] == line["release"] and all(re.fullmatch(FINAL, v) for v in versions.values())
                and bool(re.fullmatch("[0-9a-f]{64}", line["sha256"])))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def maven(version):
    return f"{MAVEN}{version}/{ORT}-{version}.aar"


def versions(text):
    try:
        root = ElementTree.fromstring(text)
        if (root.tag != "metadata" or root.findtext("groupId") != "com.microsoft.onnxruntime"
                or root.findtext("artifactId") != ORT):
            raise ValueError
        rows = root.findall("./versioning/versions/version")
        if not rows: raise ValueError
    except (ElementTree.ParseError, ValueError):
        raise ValueError(f"Invalid Maven metadata for {ORT}") from None
    final = {v.text.strip() for v in rows if re.fullmatch(FINAL, (v.text or "").strip())}
    if not final: raise ValueError(f"No final versions in Maven metadata for {ORT}")
    return sorted(final, key=lambda v: tuple(map(int, v.split("."))), reverse=True)


def check_sha1(path, text, part):
    expected = text.strip().lower()
    if not re.fullmatch("[0-9a-f]{40}", expected):
        raise ValueError(f"Invalid Maven SHA-1 for {part}")
    digest = hashlib.sha1()
    with path.open("rb") as data:
        while chunk := data.read(1024 * 1024): digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"Wrong SHA-1 for {part}")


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
    # A console read on its own has no plan and uses the original named build.
    expected = build.removeprefix("ort") if build else next(iter(pins().values()))[0]
    for _, out, _ in parts:
        header = out.partition(b"[OUTPUT BEGIN]")[0].decode("utf-8", "replace")
        version = re.search(r"(?m)^ORTGENAI .*\bort_version=(\S+)", header)
        if not version or version[1] == "-":
            return f"The program did not report its ONNX Runtime version (expected {expected})."
        if version[1] != expected:
            return f"Loaded ONNX Runtime {version[1]}, expected {expected}."


def archives(found, tag, build=None, pair=None):
    name, url, digest, size = found
    if old := pins().get(tag):
        version, pin = old
        aar, other = pin["source_aar"], pin["onnxruntime_android_aar"]
        if not aar["url"].endswith("/" + name) or digest and digest.removeprefix("sha256:").lower() != aar["sha256"]:
            raise ValueError(f"GitHub and android/engine-pins.json disagree on {name}")
        digest, library, check = aar["sha256"], other["url"], other["sha256"]
    else:
        if not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-fA-F]{64}", digest):
            raise ValueError(f"No matching SHA-256 digest from GitHub for {name}")
        digest = digest[7:].lower()
        if not pair: return [(name, url, digest, size)]
        if digest != pair["sha256"]:
            raise ValueError(f"{name} changed since its packages were settled")
        version = pair["packages"][ORT]
        library, check = maven(version), pair.get("ort_sha256")
    wanted = "ort" + version
    if build and build != wanted:
        raise ValueError(f"{ENGINE} {tag} uses {wanted}, not {build}")
    return [(name, url, digest, size), (library.split("/")[-1], library, check, None)]


def compiler(tag):
    home = os.environ.get("ANDROID_NDK_HOME")
    exe = "clang++.exe" if os.name == "nt" else "clang++"
    path = home and next(Path(home).glob("toolchains/llvm/prebuilt/*/bin/" + exe), None)
    if not path:
        raise ValueError(f"The Android GenAI {tag} AAR has no executable, so set ANDROID_NDK_HOME to build ortgenai_run.")
    return path


class Refused(ValueError):
    """This release does not build, although the compiler works."""


def compile_driver(compiler, genai, ort, target):
    target.mkdir()
    for root, name in zip((genai, genai, ort), LIBRARIES):
        library = root / "jni/arm64-v8a" / name
        if not library.is_file(): raise Refused(f"The archives have no {name} for arm64.")
        library.rename(target / name)
    always = [compiler, "--target=aarch64-linux-android28", "-std=c++20", "-O2", "-fPIE", "-pie", "-static-libstdc++"]
    args = [*always, "-I", genai / "headers", "-o", target / "ortgenai_run", ANDROID / "ortgenai/ortgenai_run.cpp",
            "-L", target, "-lonnxruntime-genai", "-ldl"]
    if code := subprocess.run(args).returncode:
        if code < 0: raise ValueError(f"Signal {-code} ended the build of ortgenai_run. The next run tries again.")
        # A compiler that cannot build an empty program either says nothing about this release.
        with tempfile.TemporaryDirectory() as folder:
            empty = Path(folder) / "empty.cpp"
            empty.write_text("int main() {}\n")
            works = not subprocess.run([*always, "-o", Path(folder) / "empty", empty]).returncode
        raise (Refused if works else ValueError)("Cannot build ortgenai_run. Check ANDROID_NDK_HOME and the compiler output.")
