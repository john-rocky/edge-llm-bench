#!/usr/bin/env python3
"""Three programs that start paid runs on lab phones: the weekly slot of the dashboard job, which a timer starts, the autopilot and
the bisect. Each is started with its own command line in a checkout of its own, with a stand-in gcloud and a stand-in lab. Wherever
the Cloud project and the bucket are named, the run is billed to that project, and neither name is in a line, a file or a commit.

    python3 android/ddp/test_unattended_names.py [-k name]
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import selftest  # noqa: E402  (the stand-in lab and gcloud of the driver's own test)

PROJECT, BUCKET, OTHER, ACCOUNT = "made-up-payer", "made-up-files", "project-gcloud-is-set-to", "some.one@example.com"
SOURCES = ("the options", "BENCH_CLOUD_PROJECT", "BENCH_DDP_PROJECT", "this computer's file")
# what the stand-ins need inside the programs: no network but the made-up lab, and no long waits
CUSTOM = '''import os, time, urllib.request as r
ask, sleep, lab = r.urlopen, time.sleep, "https://devicerun.googleapis.com/v1alpha"
def urlopen(req, *a, **k):
    url = req if isinstance(req, str) else req.full_url
    if not url.startswith(lab + "/"):
        raise OSError("no network here: " + url)
    req.full_url = os.environ["MADE_UP_LAB"] + url[len(lab):]
    return ask(req, *a, **k)
r.urlopen, time.sleep = urlopen, lambda s: sleep(min(s, 0.05))
'''
HUB = '''from types import SimpleNamespace as N
__version__ = "made up"
class HfApi:
    def model_info(self, *a, **k):
        return N(siblings=[N(rfilename=%r, lfs=N(sha256=%r))])
'''
REFUSES = f'''if a[:2] == ["storage", "cp"] and os.environ.get("NO_RIGHT"):
    sys.exit("ERROR: (gcloud.storage.cp) {ACCOUNT} has no right to " + a[3] + " in " + os.environ.get("CLOUDSDK_CORE_PROJECT", "?"))
if a[:2] == ["auth", "print-access-token"]:'''


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(path):
        os.remove(path)     # it leads to a file of this checkout, which stays as it is
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)
    return path


def git(top, *words):
    return subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@example.com", *words], check=True, capture_output=True,
                          text=True).stdout.strip()


class Checkout:
    """A checkout whose code is this one's, with its own settings, builds, results and logs."""

    def __init__(self, tmp, source, phone):
        self.tmp, self.top, self.source = tmp, os.path.join(tmp, "checkout"), source
        own = {"": ("ops", "android", "results", "logs", ".git", "DASHBOARD.md", ".dashboard"), "android": ("engine-pins.json", "bin"),
               "ops": ("dashboard-v1", "autopilot", "local-paths.json"), "ops/dashboard-v1": (), "ops/autopilot": ("switch.local.json",)}
        for folder, names in own.items():
            os.makedirs(os.path.join(self.top, folder), exist_ok=True)
            for name in sorted(set(os.listdir(os.path.join(ROOT, folder))) - set(names)):
                os.symlink(os.path.join(ROOT, folder, name), os.path.join(self.top, folder, name))
        self.write("ops/autopilot/switch.local.json", json.dumps({"ddp_weekly": True, "ddp_max_sessions": 2}))
        # an engine of two commits, and the builds that are there: the pinned release and one of each commit
        self.engine = os.path.join(tmp, "engine")
        os.makedirs(self.engine)
        git(self.engine, "init", "-q", "-b", "main")
        with open(os.path.join(ROOT, "android", "engine-pins.json")) as fh:
            pins = json.load(fh)
        self.labels = labels = [pins["android_pins"]["litert-lm"]]
        for tag in ("v0.0.1", "v0.0.2"):
            write(os.path.join(self.engine, "a.txt"), tag)
            git(self.engine, "add", "-A")
            git(self.engine, "commit", "-q", "-m", tag)
            git(self.engine, "tag", tag)
            labels.append("main-" + git(self.engine, "rev-parse", "HEAD")[:9])
        like = pins["litert-lm"][labels[0]]
        for label in labels:
            made = {}
            for name in ("litert_lm_main", "litert_lm_advanced_main", *like["so_files"]):
                self.write(f"android/bin/{label}/{name}", f"{label} {name}")
                made[name] = hashlib.sha256(f"{label} {name}".encode()).hexdigest()
            self.write(f"android/bin/{label}/SHA256SUMS", "".join(f"{sha}  {name}\n" for name, sha in made.items()))
            pins["litert-lm"][label] = {**like, "litert_lm_main_sha256": made.pop("litert_lm_main"),
                                        "litert_lm_advanced_main_sha256": made.pop("litert_lm_advanced_main"), "so_files": made}
        self.write("android/engine-pins.json", json.dumps(pins, indent=1))
        model = write(os.path.join(tmp, "made-up.litertlm"), "weights\n")
        self.cells = self.write("lab.cells", f"android litert-lm litert-community/Qwen3-1.7B short-chat backend=cpu file={model} runs=1\n")
        self.write(".gitignore", "/logs/\n/ops/local-paths.json\n/ops/autopilot/switch.local.json\n/DASHBOARD.md\n/.dashboard/\n/android/bin/\n")
        self.write("results/raw/.keep", "")
        git(self.top, "init", "-q", "-b", "main")
        git(self.top, "config", "user.name", "t")
        git(self.top, "config", "user.email", "t@example.com")
        git(self.top, "add", "-A")
        git(self.top, "commit", "-q", "-m", "a checkout")
        # gcloud and the lab
        buckets, self.calls = os.path.join(tmp, "buckets"), os.path.join(tmp, "gcloud.log")
        os.makedirs(os.path.join(buckets, "fake-bucket"))
        os.symlink(os.path.join(buckets, "fake-bucket"), os.path.join(buckets, BUCKET))
        fake = selftest.FAKE_GCLOUD % {"bucket_root": buckets, "log": self.calls}
        write(os.path.join(tmp, "bin", "gcloud"), fake.replace('if a[:2] == ["auth", "print-access-token"]:', REFUSES, 1), 0o755)
        write(os.path.join(tmp, "custom", "sitecustomize.py"), CUSTOM)
        write(os.path.join(tmp, "custom", "huggingface_hub.py"), HUB % (model, hashlib.sha256(b"weights\n").hexdigest()))
        self.lab = http.server.ThreadingHTTPServer(("127.0.0.1", 0), selftest.FakeDeviceRun)
        model, device, soc = phone
        self.lab.st = {"posts": [], "ops": {}, "auth": [], "executions": [], "bucket_root": buckets, "sampler_head": "", "urls": [], "props": {
            "ro.product.model": model, "ro.product.device": device, "ro.build.fingerprint": f"made/up/{device}:16/A/1:user/release-keys",
            "ro.serialno": "MADEUP01", "ro.build.version.release": "16", "ro.build.version.security_patch": "2026-09-05", "ro.soc.model": soc}}
        threading.Thread(target=self.lab.serve_forever, daemon=True).start()

    def write(self, name, text):
        return write(os.path.join(self.top, name), text)

    def run(self, words, **more):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BENCH_", "CLOUDSDK_"))}
        env.update(more, PATH=os.path.join(self.tmp, "bin") + os.pathsep + env["PATH"], PYTHONPATH=os.path.join(self.tmp, "custom"),
                   FAKE_GCLOUD_PROJECT=OTHER, MADE_UP_LAB=f"http://127.0.0.1:{self.lab.server_address[1]}", HF_HUB_OFFLINE="1")
        if self.source == "the options":
            words = [*words, "--project", PROJECT, "--bucket", BUCKET]
        elif self.source == "this computer's file":
            self.write("ops/local-paths.json", json.dumps({"cloud_project": PROJECT, "cloud_bucket": BUCKET}))
        elif self.source:
            env.update({self.source: PROJECT, self.source.replace("PROJECT", "BUCKET"): BUCKET})
        p = subprocess.run(words, cwd=self.top, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        self.code, self.said = p.returncode, p.stdout
        return self

    def asked(self):
        """The projects that gcloud worked for, its sign-in apart."""
        if not os.path.exists(self.calls + ".for"):
            return set()
        with open(self.calls + ".for") as fh:
            return {line.split()[0] for line in fh if " auth " not in line}

    def text(self, name):
        path = os.path.join(self.top, name)
        return open(path, errors="replace").read() if os.path.isfile(path) else ""

    def kept(self, names=(PROJECT, BUCKET, OTHER)):
        """{where: its first line with one of the names}: what the program printed, the commits, every file the run left."""
        texts = {"the lines": self.said, "the commits": git(self.top, "log", "-p", "--format=%an %ae %B")}
        for folder, folders, files in os.walk(self.top):
            folders[:] = [f for f in folders if f != ".git"]
            texts.update({name: self.text(name) for name in (os.path.relpath(os.path.join(folder, f), self.top) for f in files)
                          if not os.path.islink(os.path.join(self.top, name))})
        texts.pop("ops/local-paths.json", None)
        return {where: line for where, text in texts.items() for line in [next((x for x in text.splitlines() if any(n in x for n in names)), None)] if line}


class Unattended(unittest.TestCase):
    PHONES = {"slot": ("SM-S942U1", "m1q", "SM8850"), "autopilot": ("Pixel 8a", "akita", "Tensor G3"), "bisect": ("Pixel 8a", "akita", "Tensor G3")}

    def setUp(self):
        self.addCleanup(setattr, selftest, "PROJECT", selftest.PROJECT)
        selftest.PROJECT = PROJECT      # the one the stand-in lab knows: a session for any other is refused

    def start(self, job, source, times=1, **more):
        with tempfile.TemporaryDirectory(prefix="unattended-") as tmp:
            c = Checkout(tmp, source, self.PHONES[job])
            try:
                for _ in range(times):
                    c.run({"slot": ["./bench", "dashboard-job", "s26-ddp", "--once", "--cells", c.cells],
                           "autopilot": ["./bench", "autopilot", "--ddp", "akita-35", "--cells", c.cells],
                           "bisect": ["./bench", "bisect", "--good", "v0.0.1", "--bad", "v0.0.2", "--cells", c.cells, "--row", "1", "--verdict",
                                      "text:contains=phone", "--route", "ddp:akita-35", "--src", c.engine]}[job], **more)
            finally:
                c.lab.shutdown()
                c.lab.server_close()
            sessions = [c.text(os.path.join("results/raw", name, "SESSION.json")) for name in sorted(os.listdir(os.path.join(c.top, "results", "raw")))]
            got = {"code": c.code, "posts": len(c.lab.st["posts"]), "urls": {u.split("/")[2] for u in c.lab.st["urls"]}, "gcloud": c.asked(),
                   "kept": c.kept(), "account": c.kept([ACCOUNT]), "said": c.said, "ledger": c.text("logs/dashboard-job/ledger.tsv"),
                   "session": "".join(sessions)}
            if os.environ.get("SHOW"):
                print(f"==== {job}, {source}, {more}: " + json.dumps({k: list(v) if isinstance(v, set) else v for k, v in got.items() if k != "said"}, indent=1)
                      + "\n" + c.said[-7000:])
            return got

    def every(self, runs, holds, **more):
        with ThreadPoolExecutor(4) as pool:
            for (job, source), got in zip(runs, pool.map(lambda run: self.start(*run, **more), runs)):
                with self.subTest(job=job, source=source):
                    holds(job, got)

    def test_each_is_billed_to_the_named_project_and_names_it_nowhere(self):
        def holds(job, got):
            self.assertGreaterEqual(got["posts"], 1, got["said"][-3000:])
            self.assertEqual((got["urls"], got["gcloud"]), ({PROJECT}, {PROJECT}))
            self.assertEqual(got["kept"], {})
            if job != "bisect":
                self.assertIn('"admitted": true', got["session"])
                self.assertRegex(got["ledger"], r"\tOK\tok; bench matrix --ddp exit \d")
        self.every([(job, source) for job in self.PHONES for source in SOURCES if (job, source) != ("slot", "the options")], holds)     # it takes none

    def test_a_refusal_that_names_them_is_kept_without_them(self):
        def holds(job, got):
            self.assertEqual((got["posts"], got["gcloud"], got["kept"]), (0, {PROJECT}, {}), got["said"][-3000:])
            self.assertNotEqual(got["code"], 0)
            self.assertNotIn(ACCOUNT, got["ledger"] + got["session"])       # the job's own log, which stays on this computer, has it
        self.every([("slot", "this computer's file"), ("slot", "BENCH_DDP_PROJECT"), ("autopilot", "the options"),
                    ("autopilot", "this computer's file"), ("bisect", "this computer's file")], holds, NO_RIGHT="1")

    def test_the_command_that_a_second_sitting_needs_is_shown_without_them(self):
        got = self.start("autopilot", "the options", times=2)
        self.assertEqual((got["posts"], got["kept"]), (1, {}), got["said"][-3000:])
        self.assertRegex(got["said"], r"a second sitting today takes a suffix: \./bench autopilot --ddp akita-35 --project \$PROJECT --bucket \S*\$BUCKET ")

    def test_without_a_name_nothing_starts(self):
        def holds(job, got):
            self.assertEqual((got["code"], got["posts"], got["urls"], got["gcloud"]), (2, 0, set(), set()), got["said"][-3000:])
            self.assertIn("BENCH_CLOUD_PROJECT is not set, and there is no --project", got["ledger"] if job == "slot" else got["said"])
        self.every([(job, None) for job in self.PHONES], holds)


if __name__ == "__main__":
    unittest.main()
