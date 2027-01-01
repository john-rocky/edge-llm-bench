"""Use the stand-in's adb transport, storage and engine in a temporary phone."""
import hashlib
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import phone
import places

TOOLS = Path(__file__).resolve().with_name("standin")
ADB = TOOLS / "adb"
ODD = "an 'odd' \"$value\";\nnext line"
# The stand-in runs Python files for commands it doesn't implement. Supply
# Linux's own shell and utilities so the device scripts run unchanged.
UTILITY = """
import os, sys
from pathlib import Path
cmd = Path(sys.argv[0]).name
args = [s.replace('/data/local/tmp', str(Path.cwd()), 1)
        if s.startswith('/data/local/tmp/') else s for s in sys.argv[1:]]
os.execvp(cmd, [cmd, *args])
"""


def in_process_adb():
    # Avoid a fresh interpreter per file operation. Launches still go
    # through Popen, including the actual adb process and its pipes.
    main = runpy.run_path(str(ADB))["main"]
    run = subprocess.run

    def invoke(cmd, **kwargs):
        if cmd[0] != str(ADB):
            return run(cmd, **kwargs)
        cwd, argv = Path.cwd(), sys.argv
        try:
            with redirect_stdout(io.StringIO()) as out, patch.object(os, "execvp") as execute:
                main(cmd[1:])
                if execute.called:
                    return run(execute.call_args.args[1], **kwargs)
                return subprocess.CompletedProcess(cmd, 0, out.getvalue().encode(), b"")
        except (SystemExit, OSError) as exc:
            return subprocess.CompletedProcess(cmd, 1, b"", str(exc).encode())
        finally:
            sys.argv = argv
            os.chdir(cwd)

    return patch.object(subprocess, "run", invoke)


class Selection(unittest.TestCase):
    def test_refusals(self):
        for rows, words in [("", "no matching phone"), ("one device\ntwo device", r"several phones\. Name one with --on"),
                            ("one offline", "offline.*unlock the phone and allow this computer"),
                            ("one unauthorized", "unauthorized.*unlock the phone and allow this computer")]:
            with self.subTest(rows=rows), patch.object(phone.Phone, "_call", return_value="List\n" + rows):
                with self.assertRaisesRegex(RuntimeError, "phone.py:1: adb devices shows " + words):
                    phone.Phone()


@unittest.skipUnless(sys.platform.startswith("linux"), "the device scripts use Linux /proc and setsid")
class Android(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.host = Path(temp.name)
        self.device = self.host / "phone"
        self.root = self.device / phone.ROOT.lstrip("/")
        self.root.parent.mkdir(parents=True)
        for name in ("sh", "mv", "nproc"):
            (self.root.parent / name).write_text(UTILITY, encoding="utf-8")
        programs = self.host / "bin"
        programs.mkdir()
        (programs / "ln").write_text(f"#!/bin/sh\n[ \"$1\" = -s ] && exec {shutil.which('ln')} \"$@\"\necho 'ln: cannot create hard link: Permission denied' >&2\nexit 1\n", encoding="utf-8")
        (programs / "ln").chmod(0o755)
        env = patch.dict(os.environ, STANDIN_PHONE=str(self.device), STANDIN_ADB="", STANDIN_TROUBLE="", PATH=f"{programs}:{os.environ['PATH']}")
        env.start()
        self.addCleanup(env.stop)
        adb = in_process_adb()
        adb.start()
        self.addCleanup(adb.stop)
        locks = patch.object(places, "LOCKS", self.host / "locks")
        locks.start()
        self.addCleanup(locks.stop)
        self.p = phone.Phone(adb=ADB)
        self.addCleanup(self.p.release)

    def test_facts(self):
        facts = self.p.facts()
        self.assertEqual(self.p.platform, "android-arm64")
        self.assertEqual(facts["unit"], hashlib.sha256(b"EXAMPLE001").hexdigest()[:10])
        self.assertNotIn("EXAMPLE001", str(facts))
        self.assertGreater(facts["cores"], 0)
        self.assertEqual(facts["memory_mb"], 8000)
        self.assertEqual(facts["machine"], "Example Phone")
        self.assertEqual(facts["chip"], "Example Chip")
        self.assertEqual(facts["system"], "Android 15 (EXAMPLE.1/100)")
        self.assertGreater(facts["cable_ms"], 0)
        self.assertEqual(facts["cable_ms"], self.p.facts()["cable_ms"])
        told = self.p._shell
        for nothing in ("", " "):       # a phone that has the property and says nothing in it
            with patch.object(self.p, "_shell", side_effect=lambda *args, **more: told(*args, **more).replace("[Example Chip]", f"[{nothing}]")):
                self.assertIsNone(self.p.facts()["chip"])

    def test_state(self):
        state = self.p.state()
        state.pop("clock_limit", None)      # read from this computer here
        self.assertEqual(state, dict(on_power=True, battery=84, battery_c=31, warm=None, others=False, free_mb=4000))
        for thermal, cpu, args, warm, busy in [(0, 50, "other", "Battery", False),
                                              (2, 50.1, "other", "thermal status is 2", True),
                                              (1, 0, phone.ROOT + "/program", "thermal status is 1", True),
                                              (0, 0, "/data/local/tmp/llmbench/program", "Battery", True)]:
            with patch.object(self.p, "_shell", side_effect=["MemAvailable: 8192 kB",
                              "policy0/scaling_max_freq:900\npolicy0/cpuinfo_max_freq:1000\npolicy4/scaling_max_freq:3000\n"
                              "policy4/cpuinfo_max_freq:3000",
                              "AC powered: false\nlevel: 4\nscale: 5\ntemperature: 370",
                              f"Thermal Status: {thermal}", f"PID %CPU ARGS\n42 {cpu} {args}"]):
                state = self.p.state()
                self.assertEqual(state["thermal"], thermal)
                self.assertIn(warm, state["warm"])
                self.assertEqual((state["others"], "busy_with" in state, state["clock_limit"]), (busy, busy, .9))
                self.assertFalse(state["on_power"])
                self.assertEqual(state["battery"], 80)

    def test_small_load(self):
        """Flag another benchmark at any load and other processes above 50% of one core."""
        for used, others in (("10", False), ("50", False), ("51", True)):
            with patch.object(self.p, "_shell", side_effect=["", "", "", "", f"42 {used} other"]):
                state = self.p.state()
            self.assertEqual((others, False), (state["others"], "busy" in state))

    def test_resident(self):
        for seconds in (1.7, 9, 30):    # a busy computer looks less often
            script = f"import time; print('a', flush=True); held=bytearray(32<<20); time.sleep({seconds}); print('b')"
            done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60 + 5 * seconds)
            numbers = {}
            places.outside(done, numbers, 2, {}, (0, 3))
            if len(done.samples) > 2 and "memory_steady_mb" in numbers: break
        self.assertGreater(len(done.samples), 2)
        self.assertLess(len(done.samples), 3 + (done.ended - done.started) / .5)       # a look each half second, and one at the end
        self.assertGreater(max(size for _, size, *_ in done.samples), 32)     # the last look can come when the program has let go of it
        self.assertGreater(numbers["memory_steady_mb"], 32)

    def test_the_lowest_clock_limit_during_a_launch(self):
        """The limit can fall while a program runs and be back when it ends, so a look at each end is not enough."""
        clocks = self.host / "cpufreq"
        script = "import sys, time\nfor now in (1200000, 1400000, 2000000):\n    time.sleep(.6)\n    open(sys.argv[1], 'w').write(f'{now}\\n')\ntime.sleep(.6)"
        def run(files, *before):
            for name, text in files.items():
                (clocks / name).parent.mkdir(parents=True, exist_ok=True)
                (clocks / name).write_text(text, encoding="utf-8")
            with patch.object(phone, "RUN", phone.RUN.replace("/sys/devices/system/cpu/cpufreq", str(clocks))):
                return self.p.start([*before, sys.executable, "-c", script, str(self.host / "cpufreq/policy4/scaling_max_freq")] if files else ["true"], {}, phone.ROOT, 60)
        self.assertIsNone(run({}).clock_limit)      # a phone that does not say it
        some = sorted(os.sched_getaffinity(0))
        files = {"policy0/cpuinfo_max_freq": "1704000\n", "policy0/scaling_max_freq": "1684000\n", "policy0/related_cpus": f"{some[0]}\n",
                 "policy4/cpuinfo_max_freq": "2000000\n", "policy4/scaling_max_freq": "2000000\n", "policy4/related_cpus": f"{some[1]} {some[-1]}\n"}
        done = run(files)
        self.assertEqual((.98, .6), done.clock_limit)
        self.assertGreater(len(done.samples), 2)
        # Only the groups of cores count that the program can use. One that does not say its cores counts always.
        self.assertEqual((.98, .98), run(files, "taskset", "-c", str(some[0])).clock_limit)
        self.assertEqual((1.0, .6), run(files, "taskset", "-c", str(some[-1])).clock_limit)
        for now, share in ((950000, .94), (1000000, .99), (1000500, 1.0)):      # Round down so a limit just below 95% or 100% stays below it.
            near = dict(files, **{"policy0/cpuinfo_max_freq": "1000500\n", "policy0/scaling_max_freq": f"{now}\n"})
            self.assertEqual((share, share), run(near, "taskset", "-c", str(some[0])).clock_limit)
        # A group that is switched off during the launch: its file opens and gives nothing.
        (clocks / "policy6/scaling_max_freq").mkdir(parents=True)
        off = {"policy6/cpuinfo_max_freq": "2000000\n", "policy6/related_cpus": f"{some[0]}\n"}
        self.assertEqual((.98, .6), run(dict(files, **off)).clock_limit)
        (clocks / "policy4/related_cpus").unlink()
        self.assertEqual((.98, .6), run({k: v for k, v in files.items() if k != "policy4/related_cpus"}, "taskset", "-c", str(some[0])).clock_limit)

    def test_launch(self):
        path = self.host / ODD
        path.mkdir()
        (path / ODD).mkdir()
        (path / ODD / ODD).write_text("ok", encoding="utf-8")
        folder = self.p.put(path) + "/" + ODD
        script = """import os, sys, time
from pathlib import Path
text = sys.argv[1]
assert text == os.environ["TEST"]
assert Path(text).read_text(encoding="utf-8") == "ok"
sys.stderr.buffer.write(b"error\\xff")
sys.stdout.buffer.write(text.encode())
sys.stdout.flush()
buf = bytearray(32 * 1024 * 1024)
time.sleep(1)       # longer than the time between two looks at its memory, also where Python starts slowly
sys.stdout.buffer.write(b"\\xfe")
sys.exit(42)
"""
        done = self.p.start([sys.executable, "-c", script, ODD], {"TEST": ODD}, folder, 20)
        self.assertEqual(done.exit, 42)
        self.assertEqual(done.out, ODD.encode() + b"\xfe")
        self.assertEqual(done.err, b"error\xff")
        self.assertGreater(done.peak_mb, 32)
        self.assertFalse(done.killed)
        self.assertEqual([len(ODD.encode()), 1], [length for length, _ in done.pieces])
        (_, first), (_, last) = done.pieces
        self.assertLess(done.started, first)
        self.assertGreater(last - first, .35)       # a busy computer reads the first one late
        self.assertLessEqual(last, done.ended)

    def test_missing_folder(self):
        with self.assertRaisesRegex(RuntimeError, "cannot enter the program folder.*adb shell ls"):
            self.p.start(["true"], {}, phone.ROOT + "/missing", 60)

    def test_missing_exit(self):
        # A cable can fail after stdout has already arrived.
        script = """from pathlib import Path
count = Path("count")
count.write_bytes(count.read_bytes() + b"x" if count.exists() else b"x")
print("ok")
"""
        with patch.object(phone, "RUN", phone.RUN.replace("printf", ":")):
            with self.assertRaisesRegex(phone.CableError, "lost the phone.*Reconnect"):
                self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
        self.assertEqual((self.root / "count").read_bytes(), b"x")

    def test_engine(self):
        model = self.host / "model"
        prompt = self.host / ODD
        prompt.write_text(ODD, encoding="utf-8")
        engine = TOOLS / "engine.py"
        subprocess.run([sys.executable, engine, "--make-model", model], check=True)
        cmd = [sys.executable, self.p.put(engine), "-m", self.p.put(model), "-f",
               self.p.put(prompt), "-n", "4", "--threads", "4"]
        done = self.p.start(cmd, {"STANDIN_TROUBLE": "crash"}, phone.ROOT, 60)
        self.assertEqual(done.exit, 139)
        self.assertEqual(done.out, b"Local AI ")
        self.assertIn(b"Example 2B", done.err)

    @unittest.skipUnless(shutil.which("taskset"), "taskset unavailable")
    def test_taskset(self):
        cores = set(range(4, 8)) & os.sched_getaffinity(0)
        if not cores:
            self.skipTest("CPUs 4 to 7 unavailable")
        script = "import os, sys; print(sorted(os.sched_getaffinity(0)), *sys.argv[1:])"
        cmd = ["taskset", "f0", sys.executable, "-c", script, "--threads", "4"]
        done = self.p.start(cmd, {}, phone.ROOT, 60)
        self.assertEqual(done.out, f"{sorted(cores)} --threads 4\n".encode())
        self.assertEqual(done.exit, 0)

    def test_timeout(self):
        script = """import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", '''from pathlib import Path; import time
while not Path('over').exists(): time.sleep(.02)
Path('leak').touch()'''])
print('started', flush=True)
time.sleep(60)
"""
        for limit in (.8, 4, 16):       # a busy computer needs longer to begin
            try:
                done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, limit)
            except phone.CableError:
                continue
            if done.out: break
        self.assertTrue(done.killed)
        self.assertEqual(done.out, b"started\n")
        (self.root / "over").touch()
        time.sleep(.85)
        self.assertFalse((self.root / "leak").exists())

    def test_adb_on_windows(self):
        """There adb writes everything as text: every \\n comes with a \\r before it, in the output of a program and in what the phone says of its files."""
        windows = self.host / "adb-windows"
        windows.write_text(f"""#!{sys.executable}
import subprocess, sys, threading
p = subprocess.Popen([{str(ADB)!r}, *sys.argv[1:]], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
def copy(source, out):
    while part := source.read1(65536):
        for byte in part.replace(b"\\n", b"\\r\\n"):       # no reader gets the two together
            out.write(bytes([byte])); out.flush()
threads = [threading.Thread(target=copy, args=pair) for pair in ((p.stdout, sys.stdout.buffer), (p.stderr, sys.stderr.buffer))]
[t.start() for t in threads]; [t.join() for t in threads]
sys.exit(p.wait())
""", encoding="utf-8")
        windows.chmod(0o755)
        self.p.release()
        self.p = phone.Phone(adb=windows)
        file = self.host / "model"
        file.write_bytes(b"payload")
        path = self.p.put(file)
        self.p.release()
        self.p = phone.Phone(adb=windows)
        with patch.object(self.p, "_upload", side_effect=AssertionError("it is there already")):
            self.assertEqual(path, self.p.put(file))
        script = "import sys; sys.stdout.buffer.write(b'one\\r\\ntwo\\n'); sys.stderr.buffer.write(b'speed 5\\nend\\n'); sys.exit(3)"
        done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
        self.assertEqual((3, b"one\r\ntwo\n", b"speed 5\nend\n"), (done.exit, done.out, done.err))
        self.assertEqual(len(done.out), sum(length for length, _ in done.pieces))

    def test_ctrl_c(self):
        # Only the computer receives Ctrl-C. The grandchild must still die.
        child = """from pathlib import Path
import os, signal, sys, time
os.kill(int(sys.argv[1]), signal.SIGINT)
time.sleep(.8)
Path("leak").touch()
"""
        parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])"
        with self.assertRaises(KeyboardInterrupt):
            self.p.start([sys.executable, "-c", parent, child, str(os.getpid())], {}, phone.ROOT, 60)
        time.sleep(.9)
        self.assertFalse((self.root / "leak").exists())

    def test_lock(self):
        with self.assertRaisesRegex(RuntimeError, f"process {os.getpid()} holds the phone since"):
            phone.Phone(adb=ADB)
        lock = self.root / "lock"
        owner = next(lock.iterdir()).rename(lock / "1-123-456")        # the clock of that computer says nothing
        with self.assertRaisesRegex(RuntimeError, "process 123 holds the phone since"):
            phone.Phone(adb=ADB)
        os.utime(owner, (time.time() - 86500,) * 2)
        self.p.start(["true"], {}, phone.ROOT, 60)        # a set that takes longer than a day still has the phone
        with self.assertRaisesRegex(RuntimeError, "process 123 holds the phone since"):
            phone.Phone(adb=ADB)
        os.utime(owner, (time.time() - 86500,) * 2)
        other = phone.Phone("EXAMPLE001", adb=ADB)
        self.p.release()
        self.assertTrue(lock.exists())
        other.release()
        self.assertFalse(lock.exists())

    def test_lock_is_a_link(self):
        self.p.release()
        elsewhere = self.host / "elsewhere"
        (elsewhere / "notes").mkdir(parents=True)
        (self.root / "lock").symlink_to(elsewhere)
        with self.assertRaises(RuntimeError):
            phone.Phone(adb=ADB)
        self.assertTrue((elsewhere / "notes").is_dir())

    def test_left_by_a_killed_run(self):
        """A run that was killed says no goodbye. The next one of the same computer sees that it is gone and does not wait for a day."""
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        self.assertEqual((True, False), (places.running(os.getpid()), places.running(ended.pid)))
        lock, (now, _, number, here) = self.root / "lock", self.p._owner.split("-")
        self.assertEqual(here, places.own_name())
        with patch.object(places, "LOCKS", self.host / "another computer"):
            self.assertNotEqual(here, places.own_name())       # also when both have the same name in the network
        for pid, computer, taken in ((os.getpid(), here, False), (ended.pid, "0123abcd", False), (ended.pid, here, True)):
            with self.subTest(pid=pid, computer=computer):
                owner, = lock.iterdir()
                owner.rename(lock / f"{now}-{pid}-{number}-{computer}")
                if not taken:
                    with self.assertRaisesRegex(RuntimeError, f"process {pid} holds the phone since"):
                        phone.Phone(adb=ADB)
                    continue
                other = phone.Phone(adb=ADB)
                self.assertEqual([other._owner], [p.name for p in lock.iterdir()])
                other.release()
                self.assertFalse(lock.exists())

    def test_a_note_that_names_no_file_of_ours(self):
        """A line of .kept that leads out of its folder, or is no list of files, was not written by this program."""
        path = self.p.put(self.model("model.bin"))
        folder = Path(path).parent.name
        mine = self.root.parent / "mine"
        mine.write_text("mine")
        stamp = [mine.stat().st_size, int(mine.stat().st_mtime)]
        with (self.root / ".kept").open("a", encoding="utf-8") as notes:
            for files in ({"../../mine": stamp}, {"x/../../../mine": stamp}, {str(mine): stamp}, ["model.bin"], {"": stamp}):
                notes.write("\n" + json.dumps(dict(folder=folder, files=files)) + "\n")
        self.again()
        self.clean()
        self.assertEqual("mine", mine.read_text())
        self.assertFalse((self.root / folder).exists())

    def model(self, name, data=b"weights"):
        file = self.host / name
        file.write_bytes(data)
        return file

    def test_cache(self):
        file = self.host / ODD
        file.write_bytes(b"payload")
        sha = hashlib.sha256(file.read_bytes()).hexdigest()
        path = self.p.put(file, sha)
        self.assertEqual(phone.ROOT, "/data/local/tmp/edge-llm-bench")
        self.assertEqual(path, f"{phone.ROOT}/{sha[:16]}/{ODD}")
        dest = self.root / sha[:16]
        self.assertEqual((dest / ODD).read_bytes(), b"payload")
        os.utime(dest, (1, 1))
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.p.put(file), path)
        self.assertGreater(dest.stat().st_mtime, 1)
        with self.assertRaisesRegex(RuntimeError, "wrong sha256.*sha256sum"):
            self.p.put(file, "0" * 64)

    def test_one_content_under_two_names(self):
        """Each name has a copy of its own, and is found again. Android makes no hard link for a program that adb starts."""
        one, two = self.host / "model.gguf", self.host / "copy.gguf"
        for file in (one, two):
            file.write_bytes(b"payload")
        mark = hashlib.sha256(b"payload").hexdigest()[:16]
        paths = [self.p.put(file) for file in (one, two)]
        self.assertEqual([f"{phone.ROOT}/{mark}/model.gguf", f"{phone.ROOT}/{mark}-2/copy.gguf"], paths)
        with patch.dict(os.environ, STANDIN_ADB="full"):        # nothing is copied again
            self.assertEqual(paths, [self.p.put(file) for file in (one, two)])
            self.again()
            self.assertEqual(paths, [self.p.put(file) for file in (one, two)])
        self.assertEqual(2, self.clean().count(" 7 bytes"))
        self.assertEqual([".kept", "lock"], sorted(f.name for f in self.root.iterdir()))

    def again(self):
        """Another session with the phone."""
        self.p.release()
        self.p = phone.Phone(adb=ADB)

    def clean(self, keep=0):
        with patch("sys.stdout", io.StringIO()) as output:
            self.p.clean(keep)
        return output.getvalue()

    def test_a_file_of_a_cache_keeps_the_name_of_its_link(self):
        """The Hugging Face cache has `snapshots/<commit>/model.litertlm`, a link to `blobs/<digest>`. An engine can read the kind of a file from its name."""
        blob = self.model("0a" * 32)
        link = self.host / "snapshot" / "model.litertlm"
        link.parent.mkdir()
        try:
            link.symlink_to(Path("..") / blob.name)
        except OSError:
            self.skipTest("no links here")
        path = self.p.put(link)
        self.assertEqual(f"{phone.ROOT}/{hashlib.sha256(b'weights').hexdigest()[:16]}/model.litertlm", path)
        self.assertEqual(b"weights", (self.device / path.lstrip("/")).read_bytes())
        with patch.dict(os.environ, STANDIN_ADB="full"):        # nothing is copied again
            self.assertEqual(path, self.p.put(link))
        self.assertEqual("model.litertlm", Path(self.p.apart(path, phone.ROOT + "/0123/main")).name)

    def test_other_content_under_the_name(self):
        """The name of a folder is no proof of what lies in it. Looked at once in a session. What somebody else put there stays, and the
        file goes beside it."""
        file = self.host / "model"
        file.write_bytes(b"payload")
        path = self.device / self.p.put(file).lstrip("/")
        path.unlink()
        path.write_bytes(b"other")
        self.again()
        beside = self.device / self.p.put(file).lstrip("/")
        self.assertEqual((b"other", b"payload"), (path.read_bytes(), beside.read_bytes()))
        self.assertEqual(path.parent.name + "-2", beside.parent.name)
        call = self.p._call
        with patch.object(self.p, "_call", side_effect=call) as calls:
            self.p.put(file)
        self.assertNotIn("sha256sum", str(calls.call_args_list))
        # The same without a word of it in .kept.
        (self.root / ".kept").unlink()
        self.again()
        self.assertEqual(path.parent.name + "-3", Path(self.p.put(file)).parent.name)
        self.assertEqual((b"other", b"payload"), (path.read_bytes(), beside.read_bytes()))

    def test_each_program_writes_beside_its_own_link(self):
        """A program that keeps what it prepared beside the file, under the name of the file alone: another release never reads it."""
        model = self.host / "a model.bin"
        model.write_bytes(b"weights")
        script = ("import sys; from pathlib import Path; file = Path(sys.argv[1]); kept = Path(str(file) + '.prepared'); "      # as the engines name them
                  "print(file.read_bytes().decode(), kept.read_text() if kept.exists() else 'prepares'); kept.write_text('by ' + sys.argv[2])")
        path, folders = self.p.put(model), {}
        for release, words in (("one", "prepares"), ("two", "prepares"), ("one", "by one"), ("two", "by two")):
            file = self.p.apart(path, f"{phone.ROOT}/{release}/bin/program")
            folders[release] = self.root / Path(file).parent.name
            done = self.p.start([sys.executable, "-c", script, file, release], {}, phone.ROOT, 60)
            self.assertEqual((0, "weights " + words), (done.exit, done.out.decode().strip()))
        self.assertEqual({"a model.bin"}, set(os.listdir(self.root / Path(path).parent.name)))
        self.assertEqual([{"a model.bin", "a model.bin.prepared"}] * 2, [set(os.listdir(folder)) for folder in folders.values()])
        (folders["two"] / "notes").write_bytes(b"mine")
        self.again()
        said = self.clean()
        self.assertFalse(folders["one"].exists())
        self.assertEqual(["notes"], os.listdir(folders["two"]))
        self.assertIn(folders["two"].name + " keeps files that this program did not put there.", said)
        self.assertFalse((self.root / Path(path).parent.name).exists())

    def test_what_others_put_beside_a_model(self):
        """What lay beside the link before a launch, or was changed since the last one, is not what the program wrote, also when it is
        changed again during a launch. What comes during a launch is the program's where its name begins with the name of the model."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        write = "import sys; from pathlib import Path; p = Path(sys.argv[1]); [p.with_name(n).write_text('own') for n in sys.argv[2:]]"
        start = lambda file, *names: self.p.start([sys.executable, "-c", write, file, *names], {}, phone.ROOT, 60)
        program = phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(model), program)
        folder = self.root / Path(file).parent.name
        own, changed = ["model.bin.prepared", "model.bin_cache"], "model.bin.changed"
        start(file, *own, changed)
        (folder / changed).write_text("by somebody else")
        (folder / "notes").write_text("mine")
        self.again()
        self.assertEqual(file, self.p.apart(self.p.put(model), program))
        start(file, own[0], "model.bin.second", changed, "notes", "report")
        self.again()
        self.clean()
        self.assertEqual({changed, "notes", "report"}, set(os.listdir(folder)))

    def test_a_launch_that_was_interrupted(self):
        """What the program had written by then can be taken away too."""
        model = self.model("model.bin")
        file = self.p.apart(self.p.put(model), phone.ROOT + "/0123/main")
        folder = self.root / Path(file).parent.name
        write = "import sys, time; from pathlib import Path; Path(sys.argv[1] + '.prepared').write_text('own'); time.sleep(20)"
        wait = subprocess.Popen.wait
        def interrupt(process, timeout=None):
            if timeout == 9:
                while not (folder / "model.bin.prepared").exists():
                    time.sleep(.02)
                raise KeyboardInterrupt
            return wait(process, timeout)
        with patch.object(subprocess.Popen, "wait", interrupt), self.assertRaises(KeyboardInterrupt):
            self.p.start([sys.executable, "-c", write, file], {}, phone.ROOT, 9)
        self.again()
        self.clean()
        self.assertFalse(folder.exists())

    def test_a_link_that_leads_elsewhere(self):
        """Nothing is written through a link that somebody put in the place of this program's own folder or link."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        program, elsewhere = phone.ROOT + "/0123/main", self.host / "private"
        folder = self.root / Path(self.p.apart(self.p.put(model), program)).parent.name
        elsewhere.mkdir()
        for place in (folder / "model.bin", folder):
            with self.subTest(place.name):
                place.unlink() if place.is_symlink() else place.rename(self.host / "old")
                place.symlink_to(elsewhere)
                with self.assertRaisesRegex(ValueError, "0123.*is not what this program put there"):
                    self.p.apart(self.p.put(model), program)
                self.assertEqual([], os.listdir(elsewhere))

    def test_a_prepared_file_that_became_a_link(self):
        """The next start would write through it into a file of somebody else."""
        model = self.model("model.bin")
        program, write = phone.ROOT + "/0123/main", "import sys; from pathlib import Path; Path(sys.argv[1]).with_name('prepared').write_text('own')"
        file = self.p.apart(self.p.put(model), program)
        self.p.start([sys.executable, "-c", write, file], {}, phone.ROOT, 60)
        prepared, personal = self.root / Path(file).parent.name / "prepared", self.host / "personal"
        personal.write_text("mine")
        prepared.unlink()
        prepared.symlink_to(personal)
        with self.assertRaisesRegex(ValueError, "is not what this program put there"):
            self.p.apart(self.p.put(model), program)
        self.assertEqual("mine", personal.read_text())

    def test_a_file_that_was_changed_since(self):
        """Also in the same session, and also where size and second are the same: it is not handed over, and it stays."""
        model = self.model("model.bin")
        path = self.device / self.p.put(model).lstrip("/")
        when = path.stat().st_mtime_ns
        path.write_bytes(b"changed")
        os.utime(path, ns=(when, when // 10 ** 9 * 10 ** 9 + (when + 1000) % 10 ** 9))
        other = self.device / self.p.put(model).lstrip("/")
        self.assertNotEqual(path, other)
        self.assertEqual((b"changed", b"weights"), (path.read_bytes(), other.read_bytes()))
        self.again()
        self.clean()
        self.assertEqual((True, False), (path.exists(), other.exists()))

    def test_a_folder_of_that_name_is_there(self):
        """Somebody else's folder and somebody else's link are left as they are."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        path = self.p.put(model)
        name = "0123." + Path(path).parent.name
        (self.root / name).mkdir()
        (self.root / name / "model.bin").symlink_to("elsewhere")
        self.again()
        self.p.put(model)
        file = self.device / self.p.apart(path, phone.ROOT + "/0123").lstrip("/")
        self.assertEqual((name + "-2", b"weights"), (file.parent.name, file.read_bytes()))
        file.unlink()
        file.symlink_to("elsewhere")            # another link under our name since
        self.again()
        self.clean()
        self.assertEqual(["elsewhere"] * 2, [os.readlink(self.root / folder / "model.bin") for folder in (name, name + "-2")])

    def test_leaves_what_others_put_there(self):
        """Neither a name alike nor the name of a folder nor an old note says whose a file is."""
        strangers = (".partial", ".partial-1-2-3", "0123456789abcdef", "someone-else")
        for name in strangers:
            (self.root / name).mkdir()
            (self.root / name / "notes").write_bytes(b"mine")
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        folder = self.root / Path(self.p.put(model)).parent.name
        mine = {"model.bin.xnnpack_cache", "model.bin_backup", "model.bin.notes", "my notes"}
        for name in mine:
            (folder / name).write_bytes(b"mine")
        (folder / "empty").mkdir()
        self.assertIn(folder.name + " keeps files that this program did not put there.", self.clean())
        self.assertEqual(mine | {"empty"}, set(os.listdir(folder)))
        (folder / "model.bin").write_bytes(b"weights")          # a file of somebody else under the old name
        self.again()
        self.clean()
        self.assertTrue((folder / "model.bin").exists())
        self.assertTrue(all((self.root / name / "notes").exists() for name in strangers))

    def test_leaves_a_replacement_and_what_stands_behind_a_link(self):
        home = self.host / "program"
        (home / "sub/deep").mkdir(parents=True)
        for name in ("run", "sub/report", "sub/deep/one"):
            (home / name).write_bytes(b"ours")
        folder = self.root / Path(self.p.put(home)).name
        (folder / "run").write_bytes(b"mine")
        os.utime(folder / "run", (10, 10))
        personal = self.device / "personal"
        (folder / "sub").rename(personal)
        (folder / "sub").symlink_to(personal, target_is_directory=True)
        self.assertNotEqual(folder.name, Path(self.p.put(home)).name)       # another copy, and the note of this one stays
        self.again()
        self.clean()
        self.assertEqual({"run", "sub"}, set(os.listdir(folder)))
        self.assertEqual((b"ours", b"ours"), ((personal / "report").read_bytes(), (personal / "deep/one").read_bytes()))

    def test_every_name_is_written_down_first(self):
        file, call, seen = self.host / "model", self.p._call, []
        file.write_bytes(b"payload")

        def look(*args, **kw):
            kept = self.root / ".kept"
            rows = [json.loads(line) for line in kept.read_text().splitlines() if line] if kept.exists() else []
            words = " ".join(args)
            if args[0] == "push":
                seen.append(("push", rows[-1]["folder"] in words, list(rows[-1]["files"])))
            elif "mv " in words:
                seen.append(("mv", rows[-1]["folder"] in words, list(rows[-1]["files"])))
            return call(*args, **kw)

        with patch.object(self.p, "_call", look):
            self.p.put(file)
        self.assertEqual([("push", True, ["model"]), ("mv", True, ["model"])], seen)

    def test_what_a_dead_session_left(self):
        """A copy that broke off goes with the next cleaning, and only what stands in .kept of it."""
        file = self.host / "model"
        file.write_bytes(b"payload")
        call = self.p._call

        def cut_off(*args, **kw):
            if args[0] == "push":
                call(*args, **kw)
                raise KeyboardInterrupt
            return call(*args, **kw)

        with patch.object(self.p, "_call", cut_off), self.assertRaises(KeyboardInterrupt):
            self.p.put(file)
        lock = self.root / "lock"
        os.utime(next(lock.iterdir()).rename(lock / "1-123-456"), (1, 1))       # that session never said goodbye
        self.p._kept = None
        self.p = phone.Phone(adb=ADB)
        left, = self.root.glob(".partial-*")
        self.assertEqual(["model"], os.listdir(left))
        self.clean()
        self.assertFalse(left.exists())

    def test_reply_lost_after_the_move(self):
        file = self.host / "model"
        file.write_bytes(b"payload")
        call, lost = self.p._call, []

        def lose(*args, **kw):
            result = call(*args, **kw)
            if "mv " in " ".join(args) and not lost:
                lost.append(args)
                raise phone.CableError(phone.LOST)
            return result

        with patch.object(self.p, "_call", lose), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            path = self.device / self.p.put(file).lstrip("/")
        self.assertEqual((b"payload", 16), (path.read_bytes(), len(path.parent.name)))
        self.assertEqual({".kept", "lock", path.parent.name}, set(os.listdir(self.root)))

    def test_note_is_a_link(self):
        journal, file = self.device / "journal", self.host / "model"
        journal.write_bytes(b"mine")
        file.write_bytes(b"payload")
        (self.root / ".kept").symlink_to(journal)
        with self.assertRaisesRegex(RuntimeError, "kept is a link"):
            self.p.put(file)
        self.assertEqual(b"mine", journal.read_bytes())

    def test_clean(self):
        files = [self.host / name for name in ("old", "fresh")]
        for file in files:
            file.write_bytes(file.name.encode() * 4096)
        old, fresh = (self.root / Path(self.p.put(file)).parent.name for file in files)
        keep, outside = self.root / "user", self.root.parent / ("e" * 16)
        for folder in (outside, keep):
            folder.mkdir()
            (folder / "item").write_bytes(bytes(16384))
        with (self.root / ".kept").open("a") as note:
            note.write('\ntorn {"folder"\n' + json.dumps({"folder": "../" + outside.name, "files": {"item": None}}) + "\n")
        os.utime(old, (10, 10))
        listing = self.clean(25000 / phone.GB)
        self.assertIn(f"{keep.name} has no note, so it stays.", listing)
        self.assertIn(f"{old.name} 12288 bytes", listing)
        self.assertNotIn(fresh.name, listing)
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in (fresh, keep, outside / "item")))
        self.p.release()
        env = dict(os.environ, PATH=str(TOOLS) + os.pathsep + os.environ["PATH"])
        clean = [sys.executable, "-B", phone.__file__, "clean", "--keep-gb", "0", "--on"]
        other = subprocess.run([*clean, "EXAMPLE002"], env=env, encoding="utf-8", capture_output=True)
        self.assertEqual((1, True), (other.returncode, "no matching phone" in other.stderr))
        listing = subprocess.check_output([*clean, "EXAMPLE001"], env=env, encoding="utf-8")
        self.assertIn(fresh.name, listing)
        self.assertFalse(fresh.exists())
        self.assertTrue(keep.exists() and (outside / "item").exists())

    def test_storage(self):
        path = self.host / "input"
        path.write_bytes(b"text")
        shell = self.p._shell

        def low(cmd, *args, **kw):
            return "data 8 7 1 90% /data" if cmd == "df" else shell(cmd, *args, **kw)

        with patch.object(self.p, "_shell", low):
            with self.assertRaisesRegex(RuntimeError, "1024 bytes free, need 2147483652.*phone.py clean"):
                self.p.put(path)
        with patch.dict(os.environ, STANDIN_ADB="full"):
            with self.assertRaisesRegex(RuntimeError, "phone storage full.*phone.py clean"):
                self.p.put(path)

    def test_bad_copy(self):
        path = self.host / "input"
        path.write_bytes(b"text")
        call = self.p._call

        def damage(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push":
                (self.device / args[-1].lstrip("/")).write_bytes(b"bad")
            return result

        with patch.object(self.p, "_call", damage):
            with self.assertRaisesRegex(RuntimeError, "phone sha256 mismatch.*sha256sum"):
                self.p.put(path)
        self.assertFalse((self.root / phone.digest(path)[:16]).exists())

    def test_loss(self):
        counter = self.device / "calls"
        counter.write_text("2", encoding="utf-8")
        path = self.host / "input"
        path.write_bytes(b"payload")
        with patch.dict(os.environ, STANDIN_ADB="gone@5"), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            with self.assertRaisesRegex(RuntimeError, "lost the phone.*Reconnect.*adb devices"):
                self.p.put(path)
            self.assertEqual(clock.sleep.call_count, 2)
            self.assertEqual(counter.read_text(encoding="utf-8"), "7")
            self.assertFalse((self.root / phone.digest(path)[:16]).exists())
            with self.assertRaisesRegex(RuntimeError, "lost the phone.*Reconnect.*adb devices") as exc:
                self.p.start(["true"], {}, phone.ROOT, 60)
            self.assertNotIn("EXAMPLE001", str(exc.exception))
            self.assertEqual(counter.read_text(encoding="utf-8"), "8")

    def test_reconnect(self):
        path = self.host / "input"
        path.write_bytes(b"payload")
        (self.device / "calls").write_text("2", encoding="utf-8")
        with patch.dict(os.environ, STANDIN_ADB="gone@5"), patch("phone.time", wraps=time) as clock:
            clock.sleep.side_effect = lambda _: os.environ.update(STANDIN_ADB="")
            result = self.p.put(path)
            clock.sleep.assert_called_once()
        self.assertEqual((self.device / result.lstrip("/")).read_bytes(), path.read_bytes())

    def test_what_stays_does_not_count_as_gone(self):
        """A folder with older notes is the oldest. It stays, and the next one goes in its place."""
        old, middle, fresh = (self.root / Path(self.p.put(self.model(name, bytes(4096) + name.encode()))).parent.name for name in ("old", "middle", "fresh"))
        text = (self.root / ".kept").read_text(encoding="utf-8")
        number = str((old / "old").stat().st_ino)
        self.assertIn(number, text)
        (self.root / ".kept").write_text(text.replace(number, "1" + number), encoding="utf-8")
        for when, folder in enumerate((old, middle, fresh)):
            os.utime(folder, (10 + when, 10 + when))
        self.again()
        said = self.clean(9000 / phone.GB)
        self.assertEqual((True, False, True), (old.exists(), middle.exists(), fresh.exists()), said)
        self.assertNotIn("more than asked", said)
        self.assertRegex(self.clean(1 / phone.GB), r"\d+ bytes more than asked are still there")
        self.assertEqual((True, False), (old.exists(), fresh.exists()))

    def test_a_finished_part_goes_by_its_stamp(self):
        """Only the file that was on its way when the cable was cut is known by its name alone."""
        home, call, pushed = self.host / "program", self.p._call, []
        home.mkdir()
        for name in ("one", "two"):
            (home / name).write_bytes(b"ours")
        def stop(*args, **kw):
            done = call(*args, **kw)
            if args[0] == "push" and not pushed.append(args) and len(pushed) == 2:
                raise KeyboardInterrupt
            return done
        with patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(home)
        folder, = self.root.glob(".partial-*")
        self.assertEqual({"one", "two"}, set(os.listdir(folder)))
        (folder / "one").write_bytes(b"mine")
        self.again()
        self.assertEqual(["one"], os.listdir(folder))

    def test_parts_go_by_their_names(self):
        """A push gives a file a new number each time. The folder for parts was made by this program, so what it noted there goes,
        and the folder goes too when the cable was cut before the first byte. A name that it did not note stays."""
        call = self.p._call
        for case in ("before", "after", "beside"):
            with self.subTest(case):
                def stop(*args, **kw):
                    if args[0] == "push":
                        if case != "before":
                            call(*args, **kw)
                        raise KeyboardInterrupt
                    return call(*args, **kw)
                with patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
                    self.p.put(self.model("file"))
                folder, = self.root.glob(".partial-*")
                self.assertEqual([] if case == "before" else ["file"], os.listdir(folder))
                if case == "beside":
                    (folder / "notes").write_bytes(b"mine")
                    os.replace(folder / "file", self.host / "moved")
                    (folder / "file").write_bytes(b"the next push")
                self.again()
                self.assertEqual(["notes"] if case == "beside" else [], [p.name for p in self.root.glob(".partial-*/*")])
                self.assertEqual(case == "beside", folder.exists())

    def test_full_push_and_note(self):
        call = self.p._call
        failed = []
        def full(*args, **kw):
            if args[0] == "push":
                failed.append("push")
                raise RuntimeError("push full")
            if failed and ">>.kept" in args[-1]:
                failed.append("note")
                raise RuntimeError("note full")
            return call(*args, **kw)
        with patch.object(self.p, "_call", full):
            with self.assertRaisesRegex(RuntimeError, "push full"):
                try:
                    self.p.put(self.model("model"))
                finally:
                    self.p.release()
        self.assertEqual(failed, ["push", "note"])
        self.p = phone.Phone(adb=ADB)

    def test_second_name(self):
        journal = self.host / "journal"
        journal.write_bytes(b"mine")
        os.link(journal, self.root / ".kept")
        with self.assertRaisesRegex(RuntimeError, "kept.*link.*away"):
            self.p.put(self.model("file"))
        self.assertEqual(journal.read_bytes(), b"mine")

    def test_old_phone(self):
        file = self.model("file")
        path = self.device / self.p.put(file).lstrip("/")
        row = dict(folder=path.parent.name, files={"file": [7, int(path.stat().st_mtime)]})
        (self.root / ".kept").write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.device / self.p.put(file).lstrip("/"), path)
        self.assertIn("by hand", self.clean())
        self.assertTrue(path.exists())
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.device / self.p.put(file).lstrip("/"), path)

    def test_phone_restored_time(self):
        file = self.model("file")
        path = self.device / self.p.put(file).lstrip("/")
        when = path.stat().st_mtime_ns
        time.sleep(.02)
        path.write_bytes(b"changed")
        os.utime(path, ns=(when, when))
        self.assertNotEqual(self.device / self.p.put(file).lstrip("/"), path)
        self.clean()
        self.assertEqual(path.read_bytes(), b"changed")

    def test_unrelated_journal(self):
        journal = self.root / ".kept"
        journal.write_bytes(b"personal notes")
        with self.assertRaisesRegex(RuntimeError, "kept.*recognize.*away"):
            self.p.put(self.model("model"))
        self.assertEqual(journal.read_bytes(), b"personal notes")

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", int)() == 0, "needs a folder that this user cannot open")
    def test_a_folder_that_cannot_be_read(self):
        """It is not said to be empty: people would delete it by hand."""
        folder = self.root / Path(self.p.put(self.model("file"))).parent.name
        (folder / "closed").mkdir()
        (folder / "closed/mine").write_bytes(b"mine")
        (folder / "closed").chmod(0)
        self.addCleanup((folder / "closed").chmod, 0o700)
        said = self.clean()
        self.assertFalse((folder / "file").exists())
        self.assertNotIn("empty", said)
        self.assertIn(folder.name + " keeps files that this program did not put there. Check all entries", said)
        shutil.rmtree(folder / "closed", ignore_errors=True)

    def test_empty_folders_are_said(self):
        folder = self.root / Path(self.p.put(self.model("file"))).parent.name
        (folder / "empty").mkdir()
        self.assertIn(folder.name + " holds nothing but empty folders", self.clean())
        self.assertTrue((folder / "empty").is_dir())

    def test_a_name_without_a_stamp(self):
        """It proves something in a folder for parts alone."""
        rows = []
        for name in (".partial-old", "0123456789abcdef"):
            (self.root / name).mkdir()
            (self.root / name / "file").write_bytes(b"content")
            rows.append(json.dumps(dict(folder=name, files={"file": None})))
        (self.root / ".kept").write_text("\n".join(rows), encoding="utf-8")
        self.assertIn("0123456789abcdef keeps files", self.clean())
        self.assertFalse((self.root / ".partial-old").exists())
        self.assertEqual(b"content", (self.root / "0123456789abcdef/file").read_bytes())

    def test_second_name_after_read(self):
        self.p._read()
        journal = self.host / "journal"
        journal.write_bytes(b"mine")
        os.link(journal, self.root / ".kept")
        with self.assertRaisesRegex(RuntimeError, "kept.*link.*away"):
            self.p.put(self.model("file"))
        self.assertEqual(journal.read_bytes(), b"mine")


if __name__ == "__main__":
    unittest.main()
