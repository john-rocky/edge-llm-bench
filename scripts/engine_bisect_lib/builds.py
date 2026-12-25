"""The builds a version search measures: the published Android archives (releases/index.json, android/engine-pins.json)
and the ones made for the search (android/scripts/build_litert_lm_step.sh). For each: the commit it was really built
from, the compiler, and the kind of GPU accelerator. The commit comes from the build's record and not from the tag: a
release's tag can move after its build (v0.19.0's did, by one commit).
"""
import csv
import hashlib
import json
import os
import re
import shlex
import struct
import subprocess
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PINS = os.path.join(ROOT, "android", "engine-pins.json")
INDEX = os.path.join(ROOT, "releases", "index.json")
FACTS = os.path.join(ROOT, "releases", "android-build-facts.tsv")
FACT_FIELDS = ("label", "tool_sha256", "commit", "ndk", "clang", "bazel", "host", "gpu")
DOWNLOAD = "https://github.com/john-rocky/edge-llm-bench/releases/download"
STEP_SCRIPT = os.path.join(ROOT, "android", "scripts", "build_litert_lm_step.sh")
TOOL = "litert_lm_advanced_main"
OWN_BIN = "~/.cache/edge-llm-bench/android-bin"  # named to a person whose android/bin holds another build
LABEL = re.compile(r"^(v\d+\.\d+\.\d+)(-pregpu)?(-\d{4})?$")  # -1209 = a second build of that version, by its date
BUILD_MINUTES = 30  # planning figure for one build on a 24-core Linux host that also does other work


class BuildError(Exception):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def public(x):
    """A record can become public: the home folder of the person who searches is written as ~, in a text or in every text of
    a record (before it becomes JSON, where a line break before a path would hide the path's beginning)."""
    if isinstance(x, dict):
        return {k: public(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [public(v) for v in x]
    if not isinstance(x, str):
        return x
    home = os.path.expanduser("~")
    for h in sorted({home.rstrip("/"), os.path.realpath(home).rstrip("/")} - {""}, key=len, reverse=True):
        x = re.sub(r"(?<![\w.~-])" + re.escape(h) + r"(?![\w-]|\.\w)", "~", x)
    return x


def nobody(text):
    """What another machine said, without the names of the home folders there. Before any cut: half a path hides the name."""
    return re.sub(r"(?:/var)?/(?:home|Users)/[^/\s'\":;,)]+", "~", text)


def version_key(version):
    return tuple(int(x) for x in version[1:].split("."))


def clang_of(path):
    """The compiler of an ELF file from its .comment section ("Android (…) clang version 21.0.0 …"), or None. The NDK's own
    start files bring an older version along (17.0.2 in every NDK so far): the newest one built the code."""
    with open(path, "rb") as fh:
        head = fh.read(64)
        if head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:
            return None
        shoff = struct.unpack_from("<Q", head, 40)[0]
        size, count, names = struct.unpack_from("<HHH", head, 58)
        fh.seek(shoff)
        table = fh.read(size * count)
        rows = [struct.unpack_from("<IIQQQQ", table, i * size) for i in range(count)]
        fh.seek(rows[names][4])
        strings = fh.read(rows[names][5])
        for name, _, _, _, offset, length in rows:
            if strings[name:strings.index(b"\0", name)] == b".comment":
                fh.seek(offset)
                words = fh.read(min(length, 1 << 16)).decode("utf-8", "replace")
                hits = sorted(set(re.findall(r"clang version (\d+\.\d+\.\d+)", words)))
                return max(hits, key=lambda v: version_key("v" + v)) if hits else None
    return None


def read_info(folder):
    """BUILD_INFO as a dict ({} without one)."""
    path = os.path.join(folder, "BUILD_INFO")
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return dict(line.rstrip("\n").split("=", 1) for line in fh if "=" in line)


def checked_files(folder):
    """{file: sha256} of a build folder: the program and every library its SHA256SUMS names are there, with those bytes."""
    try:
        with open(os.path.join(folder, "SHA256SUMS"), encoding="utf-8") as fh:
            want = {os.path.basename(line.split()[1].lstrip("*")): line.split()[0] for line in fh if line.strip()}
    except FileNotFoundError:
        raise BuildError(f"{folder}: not whole, without SHA256SUMS") from None
    files = {}
    for name in sorted(os.listdir(folder)):
        if name == TOOL or name.endswith(".so"):
            files[name] = sha256_file(os.path.join(folder, name))
            if want.get(name) != files[name]:
                raise BuildError(f"{folder}/{name}: not the bytes its SHA256SUMS names")
    gone = sorted({TOOL, *(n for n in want if n.endswith(".so"))} - set(files))
    if gone:
        raise BuildError(f"{folder}: not whole, without {', '.join(gone)}")
    return files


class Registry:
    def __init__(self, folders=(), pins=PINS, index=INDEX, facts=FACTS):
        self.folders = [f for f in folders if f]
        with open(pins, encoding="utf-8") as fh:
            self.pins = json.load(fh)["litert-lm"]
        self.index = {}
        if os.path.isfile(index):
            with open(index, encoding="utf-8") as fh:
                self.index = json.load(fh)
        self.known = {}
        if os.path.isfile(facts):
            with open(facts, encoding="utf-8", newline="") as fh:
                self.known = {(r["label"], r["tool_sha256"]): r for r in csv.DictReader(fh, delimiter="\t")}

    def folder(self, label):
        for base in self.folders:
            for path in (os.path.join(base, label), os.path.join(base, f"litert-lm-{label}-android-arm64")):
                if os.path.isfile(os.path.join(path, TOOL)):
                    return path
        return None

    def archive(self, label):
        """{"url", "sha256", "bytes"} of the published archive of a label, or None."""
        m = LABEL.match(label)
        m = m if m and not m.group(3) else None
        kind = "pregpu" if m and m.group(2) else "standard"
        choice = (self.index.get("latest", {}).get("android-arm64", {}).get(m.group(1), {}) if m else {}).get(kind)
        release = next((r for r in self.index.get("releases", ()) if choice and r["tag"] == choice["tag"]), None)
        row = next((a for a in (release or {}).get("archives", ()) if a["name"] in choice["archives"]), None)
        return row and {"url": f"{DOWNLOAD}/{release['tag']}/{row['name']}", "sha256": row["sha256"], "bytes": row["bytes"]}

    def labels(self, good, bad):
        """The published labels from good to bad, in version order, of the same kind of build as the two."""
        ga, ba = LABEL.match(good), LABEL.match(bad)
        if not ga or not ba:
            return [good, bad]
        lo, hi = version_key(ga.group(1)), version_key(ba.group(1))
        kinds = {ga.group(2), ba.group(2)}
        inner = sorted((version_key(m.group(1)), label) for label, m in ((x, LABEL.match(x)) for x in self.pins)
                       if m and not m.group(3) and lo < version_key(m.group(1)) < hi and m.group(2) in kinds)
        if len(kinds) == 2:  # the kind changed on the way: for each version the kind the newer end has, where there is one
            best = {}
            for key, label in inner:
                if key not in best or LABEL.match(label).group(2) == ba.group(2):
                    best[key] = label
            inner = sorted((k, v) for k, v in best.items())
        return [good] + [label for _, label in inner] + [bad]

    def not_pinned(self, folder, label, have, want):
        """What a person needs when the folder of a published build holds another one. Others may measure from that folder, so
        the way out leaves it alone: the pinned builds go into a folder of their own."""
        other = next((x for x, e in self.pins.items() if e.get(f"{TOOL}_sha256") == have), None)
        words = (f"{folder} does not hold the build that android/engine-pins.json names for {label}: its {TOOL} is {have[:12]} (sha256"
                 f"{f', the build {other}' if other else ''}), expected {str(want)[:12]}. Leave the folder as it is, others may measure from it. ")
        if not self.archive(label):
            return words + f"There is no published archive of {label}: name a folder that holds it with BENCH_ANDROID_BIN_DIR"
        own = next(x for x in (OWN_BIN + n for n in ("", "-2", "-3", "-4")) if os.path.expanduser(x) != os.path.dirname(folder))
        return words + f"Start the same command again with BENCH_ANDROID_BIN_DIR={own} in front: the pinned build is fetched into it and checked"

    def facts(self, label):
        """What is on record about a build. ndk / clang None = not on record here (never guessed)."""
        entry = self.pins.get(label)
        if entry is None:
            raise BuildError(f"{label}: no litert-lm entry in android/engine-pins.json "
                             f"(there are {', '.join(sorted(x for x in self.pins if LABEL.match(x)))}); `git pull` gets the newer ones")
        tool = entry.get(f"{TOOL}_sha256")
        out = {"label": label, "own": False, "tool": tool, "folder": self.folder(label), "archive": self.archive(label),
               "ndk": None, "clang": None, "host": None, "commit": None, "gpu": gpu_kind(label, entry), "from": []}
        m = re.search(r"commit ([0-9a-f]{40})", entry.get("built") or "")
        if m:
            out["commit"] = m.group(1)
            out["from"].append("android/engine-pins.json")
        row = self.known.get((label, tool))
        if row:
            out.update({k: row[k] or out.get(k) for k in ("commit", "ndk", "clang", "host")})
            out["from"].append("releases/android-build-facts.tsv")
        if out["folder"]:
            info = read_info(out["folder"])
            path = os.path.join(out["folder"], TOOL)
            have = sha256_file(path)
            if have != tool:
                raise BuildError(self.not_pinned(out["folder"], label, have, tool))
            out["ndk"], out["host"] = info.get("ndk") or out["ndk"], info.get("host") or info.get("host_arch") or out["host"]
            out["commit"] = info.get("commit") or out["commit"]
            out["clang"] = clang_of(path) or out["clang"]
            out["from"].append("the build itself")
        return out


def gpu_kind(label, entry):
    """Where a build's GPU accelerator comes from: a file of Google's loaded at run time, or compiled into the tool."""
    files = entry.get("so_files") or {}
    m = LABEL.match(label)
    if m and m.group(2):
        return "prebuilt, loaded at run time"
    if entry.get("gpu_accelerator"):
        return entry["gpu_accelerator"]
    if m and version_key(m.group(1)) >= (0, 19, 0):
        return "compiled into the tool"
    return "prebuilt, loaded at run time" if any("Accelerator" in f for f in files) else None


def recipe_differences(a, b, backend):
    """How two builds were made differently, in words; [] = alike, None = not on record for one of them."""
    out = []
    for key, word in (("ndk", "Android NDK"), ("clang", "compiler")):
        if a[key] and b[key]:
            if a[key] != b[key]:
                out.append(f"{word} {a[key]} for {a['label']}, {b[key]} for {b['label']}")
        elif key == "ndk" and not (a["clang"] and b["clang"]):
            return None
    if backend == "gpu" and a["gpu"] != b["gpu"]:
        out.append(f"GPU accelerator: {a['label']} {a['gpu'] or 'unknown'}, {b['label']} {b['gpu'] or 'unknown'}")
    return out


def same_recipe(a, b, backend):
    """Made the same way as far as it is on record: one compiler, no two NDK versions named, one kind of GPU accelerator."""
    return bool(a["clang"]) and a["clang"] == b["clang"] and (not a["ndk"] or not b["ndk"] or a["ndk"] == b["ndk"]) \
        and (backend != "gpu" or a["gpu"] == b["gpu"])


def same_source_pairs(registry, backend, first=None):
    """Pairs of published builds made from one commit with two recipes: they show what our own building does to the
    speed, with the version held still. For CPU rows a -pregpu build and the plain one of a version are such a pair when
    their compilers differ. first = labels to prefer."""
    seen, out = {}, []
    for label in registry.pins:
        if LABEL.match(label) or label in (first or ()):
            try:
                f = registry.facts(label)
            except BuildError:      # its folder here holds another build: no pair, and no reason to stop the walk
                if label in (first or ()):
                    raise
                continue
            if f["commit"]:
                seen.setdefault(f["commit"], []).append(f)
    for group in seen.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                diff = recipe_differences(a, b, backend)
                if diff:
                    out.append((a, b, diff))
    return sorted(out, key=lambda p: (not ({p[0]["label"], p[1]["label"]} & set(first or ())), p[0]["label"]))


def fetch(facts, into):
    """The published archive unpacked into <into>/<label>/, checked against the index and against engine-pins."""
    dest = os.path.join(into, facts["label"])
    if os.path.isfile(os.path.join(dest, TOOL)):
        return dest
    if not facts["archive"]:
        raise BuildError(f"{facts['label']}: no published archive in releases/index.json")
    os.makedirs(into, exist_ok=True)
    tar = dest + ".tar.gz.part"
    with urllib.request.urlopen(facts["archive"]["url"], timeout=120) as resp, open(tar, "wb") as fh:
        for block in iter(lambda: resp.read(1 << 20), b""):
            fh.write(block)
    if sha256_file(tar) != facts["archive"]["sha256"]:
        raise BuildError(f"{facts['archive']['url']}: not the bytes releases/index.json names")
    part = dest + ".part"
    os.makedirs(part, exist_ok=True)
    with tarfile.open(tar) as t:
        for m in t.getmembers():
            name = os.path.basename(m.name)
            if m.isfile() and name and not name.startswith("."):
                with t.extractfile(m) as src, open(os.path.join(part, name), "wb") as fh:
                    fh.write(src.read())
    checked_files(part)
    os.rename(part, dest)
    os.remove(tar)
    return dest


# ---------------------------------------------------------------- builds made for the search

def spec(ref, use=None, drop=None, gpu="none"):
    """One build of a search: a LiteRT-LM commit, {library: commit} put in place of its own, {library: commit} taken out."""
    return {"ref": ref, "use": dict(use or {}), "drop": dict(drop or {}), "gpu": gpu}


def label_of(s):
    """A name that says what is in the build, and differs whenever the build does."""
    words = [f"lm-{s['ref'][:9]}"] + [f"{k.lower()}-{v[:9]}" for k, v in sorted(s["use"].items(), reverse=True)]
    words += [f"without-{k.lower().replace('_', '')}-{v[:9]}" for k, v in sorted(s["drop"].items())]
    return "own-" + "-".join(words) + ("-gpu" if s["gpu"] == "static" else "")


def build_command(s, work, ndk, jobs=None):
    argv = ["bash", "build_litert_lm_step.sh", "--work", work, "--ndk", ndk, "--label", label_of(s), "--ref", s["ref"],
            "--gpu", s["gpu"]]
    for flag, table in (("--use", s["use"]), ("--drop", s["drop"])):
        for name, sha in sorted(table.items()):
            argv += [flag, f"{name}={sha}"]
    return argv + (["--jobs", str(jobs)] if jobs else [])


class LinuxBuilder:
    """Runs the build script on a Linux machine: this one (host None) or one reached by ssh. A build that was started
    goes on when the connection or this process ends; asking for it again picks it up."""

    def __init__(self, host, work, ndk, jobs=None, runner=subprocess.run):
        self.host, self.work, self.ndk, self.jobs, self.runner = host, work, ndk, jobs, runner

    def shell(self, command, **kw):
        argv = ["ssh", "-o", "ConnectTimeout=20", self.host, command] if self.host else ["bash", "-c", command]
        return self.runner(argv, capture_output=True, text=True, stdin=kw.pop("stdin", subprocess.DEVNULL), **kw)

    def error(self, what, said):
        """An error of ssh or scp goes into the record: no person, no machine name, no address in it."""
        said = nobody(said)
        # an alias of ~/.ssh/config: ssh then names the user and the machine that stand behind it
        said = re.sub(r"[\w.+-]+@[\w.:\[\]-]*[\w\]]", "<build host>", said)
        said = re.sub(r"\b(to host|resolve hostname|closed by|reset by) (?!remote\b|peer\b)[\w.:\[\]-]*[\w\]]", r"\1 <build host>", said)
        for name in sorted({self.host, self.host.rpartition("@")[2]}, key=len, reverse=True) if self.host else ():
            said = re.sub(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-]|\.\w)", "<build host>", said)
        return BuildError(f"{what}: " + re.sub(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w]|\.\d)", "<address>", said).strip()[-300:])

    def start(self, s):
        label = label_of(s)
        q = shlex.quote
        script = q(f"{self.work}/run/build_litert_lm_step.sh")
        with open(STEP_SCRIPT, "rb") as fh:  # moved into place: a build that runs reads its script to the end from the old file
            put = self.runner((["ssh", self.host] if self.host else ["bash", "-c"]) +
                              [f"mkdir -p {q(self.work)}/run && cat > {script}.new && mv {script}.new {script}"], stdin=fh,
                              capture_output=True, text=True)
        if put.returncode:
            raise self.error("build host", put.stderr)
        argv = build_command(s, self.work, self.ndk, self.jobs)
        argv[1] = f"{self.work}/run/build_litert_lm_step.sh"
        run = f"{self.work}/run/{label}"
        # flock: one build at a time in one output base, and a build that is running is not started twice
        r = self.shell(f"cd {q(self.work)}/run && [ -e {q(run)}.exit ] || (nohup flock {q(self.work)}/run/lock sh -c "
                       f"{q('[ -e ' + q(run) + '.exit ] || { ' + shlex.join(argv) + '; echo $? > ' + q(run) + '.exit; }')} "
                       f"> {q(run)}.out 2>&1 < /dev/null &)")
        if r.returncode:
            raise self.error("build host", r.stderr)

    def state(self, s):
        """None while it runs, else (exit code, the end of its output)."""
        run = f"{self.work}/run/{label_of(s)}"
        r = self.shell(f"cat {shlex.quote(run)}.exit 2>/dev/null && tail -n 40 {shlex.quote(run)}.out")
        if r.returncode or not r.stdout.strip():
            return None
        code, _, tail = r.stdout.partition("\n")
        return int(code), tail

    def forget(self, s):
        """A build that was refused for its folder is asked for again at the next start."""
        self.shell(f"rm -f {shlex.quote(self.work + '/run/' + label_of(s))}.exit")

    def bring(self, s, into):
        """The finished build, copied into <into>/<label>/ and checked."""
        label = label_of(s)
        dest = os.path.join(into, label)
        if not os.path.isdir(dest):
            part = dest + ".part"       # it gets its name when it is whole: a copy that broke off is made again
            os.makedirs(part, exist_ok=True)
            src = f"{self.work}/builds/{label}/."
            r = self.runner((["scp", "-q", "-r", f"{self.host}:{src}", part] if self.host else ["cp", "-r", src, part]),
                            capture_output=True, text=True)
            if r.returncode:
                raise self.error(f"copying {label}", r.stderr)
            checked_files(part)
            os.rename(part, dest)
        try:
            checked_files(dest)
        except BuildError as exc:
            raise BuildError(f"{exc}: move the folder away, the same command brings it again") from None
        return dest


def own_facts(s, folder):
    info = read_info(folder)
    return {"label": label_of(s), "own": True, "spec": s, "folder": folder, "archive": None, "commit": s["ref"],
            "tool": sha256_file(os.path.join(folder, TOOL)), "ndk": info.get("ndk"), "host": info.get("host"),
            "clang": clang_of(os.path.join(folder, TOOL)), "gpu": info.get("gpu_accelerator"),
            "libs": {k[4:]: v.split()[0] if v else None for k, v in info.items() if k.startswith("lib_")}, "from": ["the build itself"]}


def pin_conflicts(facts, pins):
    """Libraries for which bazel's answer in a build made here is another commit than the one read from the sources."""
    want = {**{k: v["commit"] for k, v in pins.items()}, **facts["spec"]["use"]}
    return [f"{name}: the sources say {want[name][:9]}, the build took {got[:9]}" for name, got in facts["libs"].items()
            if got and want.get(name) and got != want[name]]
