"""Exercise each command through its public interface."""
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile

HERE = Path(__file__).resolve().parent
ENGINE = HERE / "engine.py"
ADB = HERE / "adb"
RELEASE = HERE / "release.py"
INPUT = ["-m", "model", "-f", "prompt", "-n", "16"]
ENV = {k: v for k, v in os.environ.items() if not k.startswith("STANDIN_")}


# Keep real sleeps. The engine's clock counts the time it asked to sleep,
# excluding the delay before either process next gets the processor.
# Before each sleep count only bytes the engine has already flushed.
TIMED = """
import json, os, runpy, sys, time
sleep = time.sleep
stamps = []
now = .01
def stamp():
    stamps.append((now, os.fstat(1).st_size, os.fstat(2).st_size))
def wait(seconds):
    global now
    stamp()
    sleep(seconds)
    now += seconds
time.sleep = wait
time.perf_counter = time.process_time = lambda: now
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
stamp()
with open("stamps", "w") as out:
    json.dump(stamps, out)
"""


class Standin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        (cls.root / "prompt").write_text("What is local AI?\n", encoding="utf-8")
        subprocess.run([sys.executable, ENGINE, "--make-model", "model", "--bits", "4",
                        "--megabytes", "1", "--name", "Example 2B"], cwd=cls.root, env=ENV, check=True)

    def call(self, *args, trouble="", state="", code=0):
        env = dict(ENV, STANDIN_TROUBLE=trouble, STANDIN_COUNT="counter",
                   STANDIN_PHONE="phone", STANDIN_ADB=state)
        result = subprocess.run([sys.executable, *args], cwd=self.root, env=env,
                                capture_output=True, timeout=120)
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def stats(self, *args, engine=ENGINE, trouble=""):
        command = ["-c", TIMED, engine] if trouble == "slow-start" else [engine]
        result = self.call(*command, *INPUT, "--style", "json", *args, trouble=trouble)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return json.loads(result.stdout)

    def test_model(self):
        header, zeros = (self.root / "model").read_bytes().split(b"\n", 1)
        self.assertIn(b"Example 2B", header)
        self.assertEqual(zeros, bytes(1024**2 - len(header) - 1))
        for flag in ("-m", "--draft"):
            err = self.call(ENGINE, *INPUT, flag, "prompt", code=1).stderr
            self.assertIn(b'prompt:1: invalid model. Try python engine.py --make-model "prompt"', err)
        (self.root / "broken").write_bytes(header + b"\n" + zeros[:-1] + b"x")
        err = self.call(ENGINE, *INPUT, "-m", "broken", code=1).stderr
        self.assertIn(b"broken:1: invalid model", err)

    def test_options(self):
        self.assertEqual(self.call(ENGINE, "--version").stdout.strip(), b"example-engine 0.1")
        err = self.call(ENGINE, *INPUT, "--threads", "0", code=1).stderr
        self.assertIn(b"engine.py:1: argument --threads: expected a positive integer", err)
        err = self.call(RELEASE, "v1", "feed", "--faster", "-100", code=1).stderr
        self.assertIn(b"release.py:1: invalid speed change. Try --faster 5", err)

    def test_rates(self):
        self.call(ENGINE, "--make-model", "large", "--bits", "8", "--megabytes", "2")
        for args, factor in [([], 1), (["-m", "large"], 1 / 3), (["--gpu"], 2),
                             (["--threads", "3"], 1.5), (["--cache", "8bit"], 1.2),
                             (["--draft", "model"], 1.5)]:
            row = self.stats(*args, "--seed", "7")
            rate = 800 * factor * random.Random(7).uniform(.99, 1.01)
            self.assertAlmostEqual(row["reply_tps"], rate, places=3)
            self.assertAlmostEqual(row["prompt_tps"], 4 * rate, places=3)
            self.assertEqual((row["prompt_tokens"], row["reply_tokens"]), (4, 16))
            self.assertEqual(len(row["reply"].split()), 16)
            self.assertGreaterEqual(row["first_ms"], row["load_ms"])

    def test_clock(self):
        (self.root / "long").write_text("word " * 512, encoding="utf-8")
        cmd = [sys.executable, "-c", TIMED, ENGINE, "-m", "model", "-f", "long", "-n", "161"]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            start = time.perf_counter()
            proc = subprocess.run(cmd, cwd=self.root, env=ENV, stdout=out, stderr=err, timeout=120)
            elapsed = time.perf_counter() - start
            err.seek(0)
            preamble = b"".join(err.readline() for _ in range(3))
            log = (preamble + err.read()).decode("utf-8")
            self.assertEqual(proc.returncode, 0, log)
            out.seek(0)
            reply = out.read()
        stamps = json.loads((self.root / "stamps").read_bytes())
        loaded = next(at for at, _, length in stamps if length >= len(preamble))
        self.assertAlmostEqual(loaded, .08)
        ticks, previous = [], 0
        for at, length, _ in stamps:
            ticks.extend(at for byte in reply[previous:length] if byte in b" \n")
            previous = length
        self.assertEqual(len(ticks), 161)
        self.assertIn("example-engine 0.1\nI Loading Example 2B", log.replace("\r", ""))
        self.assertIn(b"Load time: 80.00 ms", preamble)
        first = float(re.search(r"Time to first token: ([\d.]+) ms", log)[1])
        self.assertGreaterEqual(elapsed, ticks[-1] - .01)
        self.assertAlmostEqual(1000 * ticks[0], first, delta=.2 * first)
        for part, count in (("prompt", 512), ("reply", 161)):
            match = re.search(rf"{part} eval time = ([\d.]+) ms / {count} tokens "
                              r"\(([\d.]+) tokens per second\)", log)
            ms, rate = map(float, match.groups())
            self.assertAlmostEqual(ms, count * 1000 / rate, delta=.01)
            if part == "prompt":
                self.assertAlmostEqual(1000 * (ticks[0] - loaded), ms, delta=.2 * ms)
            else:
                for i in (0, 80):
                    self.assertAlmostEqual(80 / (ticks[i + 80] - ticks[i]), rate, delta=.2 * rate)

    def test_reply_only(self):
        quiet = self.call(ENGINE, *INPUT, "--style", "quiet")
        self.assertEqual(quiet.stderr, b"")
        self.assertEqual(len(quiet.stdout.split()), 16)
        self.assertGreaterEqual(len(set(quiet.stdout.split())), 10)
        bare = self.call(ENGINE, *INPUT, trouble="no-numbers")
        self.assertEqual((bare.stdout, bare.stderr), (quiet.stdout, b""))
        self.assertEqual(self.stats(trouble="no-numbers"), {"reply": quiet.stdout.decode().strip()})

    def test_bad_replies(self):
        self.assertEqual(len(set(self.stats(trouble="garbage")["reply"].split())), 1)
        row = self.stats(trouble="short")
        self.assertEqual(len(row["reply"].split()), row["reply_tokens"])
        self.assertLess(row["reply_tokens"], 16)
        changed = self.call(ENGINE, *INPUT, trouble="other-words").stderr
        self.assertIn(b"input eval time", changed)
        self.assertIn(b"output eval time", changed)
        self.assertNotIn(b"reply eval time", changed)
        with self.assertRaises(UnicodeDecodeError):
            self.call(ENGINE, *INPUT, trouble="not-utf8").stdout.decode("utf-8")

    def test_crash_once(self):
        for code in (0, 0, 139, 0):
            result = self.call(ENGINE, *INPUT, trouble="crash@3", code=code)
            self.assertEqual(len(result.stdout.split()), 8 if code else 16)
            self.assertEqual(b"timings" in result.stderr, not code)
        self.assertEqual((self.root / "counter").read_text(encoding="utf-8"), "4")

    def test_hang(self):
        with subprocess.Popen([sys.executable, ENGINE, *INPUT], cwd=self.root, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=dict(ENV, STANDIN_TROUBLE="hang")) as proc:
            # Start the check for a hang only once the engine has spoken.
            with ThreadPoolExecutor(1) as reader:
                first = reader.submit(proc.stdout.read, len(b"Local"))
                try:
                    word = first.result(timeout=120)
                    self.assertEqual(word, b"Local")
                    with self.assertRaises(subprocess.TimeoutExpired):
                        proc.wait(timeout=.7)
                finally:
                    proc.kill()
                    proc.wait()
            out = word + proc.stdout.read()
        self.assertEqual(out.split(), [b"Local"])

    def test_slow_start(self):
        folder = self.root / "cold"
        folder.mkdir()
        (folder / "model").write_bytes((self.root / "model").read_bytes())
        start = time.perf_counter()
        cold = self.stats("-m", folder / "model", trouble="slow-start")
        elapsed = time.perf_counter() - start
        self.assertTrue((folder / "model.cache").is_file())
        warm = self.stats("-m", folder / "model", trouble="slow-start")
        self.assertEqual(cold["load_ms"], warm["load_ms"] * 10)
        self.assertGreaterEqual(elapsed * 1000, cold["load_ms"] * .95)
        self.assertLess(warm["first_ms"], cold["first_ms"] / 2)

    def test_archives(self):
        files = {}
        for folder in ("release one", "release two"):
            self.call(RELEASE, "v2", folder, "--faster", "5")
            dest = self.root / folder
            release, = json.loads((dest / "releases.json").read_text(encoding="utf-8"))
            self.assertEqual((release["tag_name"], release["name"]), ("v2", "example-engine v2"))
            self.assertFalse(release["draft"] or release["prerelease"])
            datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ")
            self.assertEqual(len(release["assets"]), 4)
            for asset in release["assets"]:
                path = dest / asset["name"]
                data = path.read_bytes()
                self.assertEqual(asset["browser_download_url"], path.resolve().as_uri())
                self.assertEqual(asset["size"], len(data))
                self.assertEqual(asset["digest"], "sha256:" + hashlib.sha256(data).hexdigest())
                self.assertEqual(data, files.setdefault(path.name, data))
        self.assertEqual(len(files), 4)
        for target in ("mac-arm64.zip", "windows-x64.zip", "linux-x64.tar.gz", "android-arm64.tar.gz"):
            path = dest / ("example-engine-v2-" + target)
            if target.endswith(".zip"):
                with zipfile.ZipFile(path) as z:
                    source = z.read("engine.py")
            else:
                self.assertEqual(path.read_bytes()[4:8], bytes(4))
                with tarfile.open(path, "r:gz") as tar:
                    source = tar.extractfile("engine.py").read()
            engine = dest / "engine.py"
            if engine.exists():
                self.assertEqual(engine.read_bytes(), source)
            engine.write_bytes(source)
        self.assertEqual(self.call(engine, "--version").stdout.strip(), b"example-engine v2")
        self.assertAlmostEqual(self.stats(engine=engine)["reply_tps"] / self.stats()["reply_tps"], 1.05, places=5)

    def test_incomplete_release(self):
        self.call(RELEASE, "v1", "feed", "--platforms", "mac-arm64")
        self.call(RELEASE, "v2", "feed", "--missing", "windows-x64", "--wrong-digest", "--prerelease")
        dest = self.root / "feed"
        new, old = json.loads((dest / "releases.json").read_text(encoding="utf-8"))
        self.assertEqual(len(old["assets"]), 1)
        self.assertTrue(new["prerelease"])
        self.assertEqual(len(new["assets"]), 3)
        self.assertFalse(list(dest.glob("*windows*")))
        for asset in new["assets"]:
            data = (dest / asset["name"]).read_bytes()
            self.assertNotEqual(asset["digest"], "sha256:" + hashlib.sha256(data).hexdigest())

    def test_phone(self):
        listing = self.call(ADB, "devices", "-l").stdout
        self.assertIn(b"device product:example model:Example_Phone", listing)
        adb = [ADB, "-s", listing.splitlines()[1].split()[0].decode()]
        tmp = "/data/local/tmp/test"
        self.call(*adb, "shell", f"mkdir -p {tmp}")
        for src in (ENGINE, "model", "prompt"):
            self.call(*adb, "push", src, tmp)
        self.assertIn(b"model", self.call(*adb, "shell", "ls", tmp).stdout.split())
        self.call(*adb, "shell", "chmod", "755", f"{tmp}/engine.py")
        digest = self.call(*adb, "shell", "sha256sum", f"{tmp}/model").stdout.split()[0]
        self.call(*adb, "pull", f"{tmp}/model", "copy")
        data = (self.root / "copy").read_bytes()
        self.assertEqual(data, (self.root / "model").read_bytes())
        self.assertEqual(digest.decode(), hashlib.sha256(data).hexdigest())
        cmd = [*adb, "shell", f"{tmp}/engine.py -m {tmp}/model -f {tmp}/prompt -n 8 --style quiet"]
        self.assertEqual(len(self.call(*cmd).stdout.split()), 8)
        self.assertEqual(len(self.call(*cmd, trouble="crash", code=139).stdout.split()), 4)
        self.call(*adb, "shell", "rm", f"{tmp}/model")
        self.assertNotIn(b"model", self.call(*adb, "shell", "ls", tmp).stdout.split())

    def test_probes(self):
        for prop in ("product.model", "soc.model", "build.version.release", "build.id",
                     "build.version.incremental"):
            self.assertTrue(self.call(ADB, "shell", "getprop", "ro." + prop).stdout.strip())
        battery = self.call(ADB, "shell", "dumpsys battery").stdout
        for label in (b"level:", b"temperature:", b"status:", b"USB powered:"):
            self.assertIn(label, battery)
        self.assertIn(b"MemTotal:", self.call(ADB, "shell", "cat /proc/meminfo").stdout)
        self.assertIn(b"Available", self.call(ADB, "shell", "df -k /data").stdout)

    def test_phone_errors(self):
        err = self.call(ADB, "-s", "other", "shell", "ls", code=1).stderr
        self.assertIn(b"device 'other' not found. Try adb -s", err)
        err = self.call(ADB, "shell", "rm", "../prompt", code=1).stderr
        self.assertIn(b"invalid phone path", err)
        for mode, message in [("unplugged", b"no devices"), ("unauthorized", b"device unauthorized")]:
            listing = self.call(ADB, "devices", "-l", state=mode).stdout
            self.assertEqual(b"EXAMPLE001" in listing, mode == "unauthorized")
            self.assertEqual(b"unauthorized" in listing, mode == "unauthorized")
            self.assertIn(message, self.call(ADB, "shell", "ls", state=mode, code=1).stderr)
        err = self.call(ADB, "push", "model", "/data/local/tmp/full", state="full", code=1).stderr
        self.assertIn(b"No space left on device", err)
        for i in range(1, 7):
            listing = self.call(ADB, "devices", "-l", state="gone@5").stdout
            self.assertEqual(b"EXAMPLE001" in listing, i < 5)


if __name__ == "__main__":
    unittest.main()
