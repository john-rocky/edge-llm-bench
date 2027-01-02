"""Weekly measurements on the stand-in Android phone."""
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import phone
from plan import plan
from test_phone import ADB, TOOLS, UTILITY, in_process_adb


# The lists name a publisher. Only its address and the calendar differ here.
SETUP = """
import datetime, os, sys
if sys.argv[0].endswith(("week.py", "run.py", "make.py")):
    class Today(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + datetime.timedelta(days=int(os.environ["DAYS"]))
    datetime.datetime = Today
    import releases
    releases.source = lambda entry: {"from": os.environ["FEED"]}
    if "--plan-only" in sys.argv:
        sys.argv.extend(["--rest", "0", "--wait", "0"])
"""

# A release can use what it prepared on the last start, even a week ago.
START = """
import pathlib, runpy, sys
_, tag, program, *args = sys.argv
# The stand-in adb resolves -m on the host. A phone passes the link to the program.
args[args.index("--model_path")] = "-m"
model = pathlib.Path(args[args.index("-m") + 1])
assert model.with_name(model.name.replace("00001", "00002")).read_bytes() == b"second"
kept = model.with_suffix(".gguf.prepared")
if kept.exists():
    assert kept.read_text() == tag, (kept, kept.read_text(), tag)
else:
    kept.write_text(tag)
sys.argv = [program, *args]
runpy.run_path(program, run_name="__main__")
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
class Week(unittest.TestCase):
    def test_three_weeks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            mine, phone, feed = root / "lists", root / "phone/data/local/tmp", root / "publisher"
            results, page = root / "results", root / "page"
            mine.mkdir()
            phone.mkdir(parents=True)
            for name in ("sh", "mv", "nproc"):
                (phone / name).write_text(UTILITY, encoding="utf-8")
            (root / "sitecustomize.py").write_text(SETUP, encoding="utf-8")
            env = dict(os.environ, HOME=temp, BENCH_MINE=str(mine), BENCH_CACHE=str(root / "cache"),
                       STANDIN_PHONE=str(root / "phone"), STANDIN_ADB="", STANDIN_TROUBLE="",
                       FEED=(feed / "releases.json").as_uri(), PYTHONPATH=os.pathsep.join(map(str, (root, TOOLS.parent))),
                       PATH=temp + os.pathsep + os.environ["PATH"])

            def tool(name, *args):
                subprocess.run([sys.executable, TOOLS / name, *args], env=env, check=True)
            model = root / "small-00001-of-00002.gguf"
            tool("engine.py", "--make-model", model, "--megabytes", "1")
            (root / "small-00002-of-00002.gguf").write_bytes(b"second")
            engine = dict(id="example-engine", label="Example engine", kinds=["example"], releases="github:example/engine",
                          programs={"android-arm64": dict(program="engine.py", archive="example-engine-{release}-android-arm64.tar.gz")},
                          run=[sys.executable, "-c", START, "{release}", "{program}", "--model_path", "{file}", "-f", "{prompt_file}", "-n", "{tokens}"],
                          processors=dict(cpu=dict(add=[], proof="on CPU")),
                          reads=dict(reply="stdout", decode_tps=r"reply eval time .*?\(([\d.,]+) tokens",
                                     reply_tokens=r"reply eval time .*?/ (\d+) tokens", prompt_tokens=r"prompt eval time .*?/ (\d+) tokens"))
            file = dict(id="example-file", model="example-2b", kind="example", facts=dict(bits="4"), **{"from": str(model)})
            for key, row in dict(runtimes=engine, models=dict(id="example-2b", label="Example 2B"), files=file).items():
                (mine / (key + ".jsonl")).write_text(json.dumps(row) + "\n", encoding="utf-8")
            for n in (1, 2, 3):
                tag = f"v{n}"
                tool("release.py", tag, feed, "--faster", str(n * 10), "--platforms", "android-arm64")
                # After the update only the separate build properties are readable.
                adb = ADB.read_text(encoding="utf-8")
                if n > 1:
                    adb = adb.replace("ro.build.fingerprint", "unused").replace('"100"', '"101"')
                (root / "adb").write_text(adb, encoding="utf-8")
                (root / "adb").chmod(0o755)
                env["DAYS"] = str(7 * (n - 1))
                done = subprocess.run([sys.executable, TOOLS.parent / "week.py", "--on", "EXAMPLE001", "--runtime", engine["id"],
                                       "--model", file["model"], "--processor", "cpu", "--task", "short-chat",
                                       "--page", page, "--results", results], env=env, text=True, capture_output=True, timeout=300)
                self.assertIn(done.returncode, (0, 10), done.stderr + done.stdout)
                answer = json.loads(done.stdout.splitlines()[-1])
                self.assertEqual((1, [], []), (answer["orders"]["done"], answer["waiting"], answer["errors"]))
                sitting, = answer["measured"]
                releases = [json.loads(p.read_bytes())["release"] for p in sorted((results / sitting).glob("[0-9]*.json"))]
                pair = [f"v{n-1}", tag] if n > 1 else [tag]
                self.assertEqual(pair + pair[::-1] + pair, releases)
                prepared = sorted(p.read_text() for p in phone.glob("edge-llm-bench/*/*.prepared"))
                self.assertEqual([f"v{i}" for i in range(1, n + 1)], prepared)
                self.assertTrue((page / "index.html").is_file())
                view = json.loads((page / "view.json").read_bytes())
                self.assertIn(tag, {v["release"] for v in view["numbers"].values()})
                if n > 1:
                    self.assertIn(f"v{n-1} -> {tag}", done.stdout)
                    self.assertEqual(1, len({v["unit"] for v in view["numbers"].values()}))
                    pairs = json.loads((page / "watch.json").read_bytes())["pairs"]
                    self.assertTrue(any(p["one_set"] and not p["note"] for p in pairs))
                    self.assertTrue(any("EXAMPLE.1/100" in p["why"] and "EXAMPLE.1/101" in p["why"] for p in pairs), pairs)


# Let the fifth launch run out of time regardless of the speed of the host.
# week.py still stops the real runner and the runner stops the phone.
CLOCK = """
import datetime, os, sys
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise AssertionError("Unexpected network access")
sys.addaudithook(offline)
if sys.argv[0].endswith(("week.py", "run.py", "-c")):
    import subprocess, time
    from pathlib import Path
    class Today(datetime.datetime):
        late = False
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(time.time() + float(os.environ["SHIFT"]) + 18000 * cls.late, tz)
    datetime.datetime = Today
    import test_phone
    test_phone.in_process_adb(Path(os.environ["HOME"]) / "adb", "adb").start()
    if "--plan" in sys.argv:
        sys.argv.extend(["--wait", "0"])
    if sys.argv[0].endswith("week.py") and (os.environ["STANDIN_TROUBLE"] == "hang@5" or os.environ["FAULT"] == "limit"):
        class Runner(subprocess.Popen):
            def send_signal(self, sig):
                # A runner killed at the deadline cannot write its closing event.
                if "--plan" in self.args and os.getenv("ABRUPT"):
                    import signal
                    sig = signal.SIGKILL
                super().send_signal(sig)

            def wait(self, timeout=None):
                if timeout and "--plan" in self.args and not Today.late:
                    count = Path(os.environ["STANDIN_COUNT"])
                    while self.poll() is None:
                        if count.exists() and count.read_text() == "5" or count.with_name("waiting").exists():
                            Today.late = True
                            raise subprocess.TimeoutExpired(self.args, timeout)
                        time.sleep(.01)
                return super().wait(timeout)
        subprocess.Popen = Runner
"""

# Only the state query fails. In particular, adb can still give the lock back.
FAULT = """
    if cmd == "df" and "OLD" in os.environ and Path(os.environ["OLD"]).exists():
        print("data 8000000 5902848 2097152 74% /data")
        return
    fault = os.environ.get("FAULT")
    count = Path(os.environ["STANDIN_COUNT"])
    if fault and count.exists() and (fault != "limit" or count.read_text() == "4"):
        target = ["dumpsys", "battery"] if fault == "once" else ["cat", "/proc/meminfo"]
        if [cmd, *args] == target:
            import datetime, time
            log = count.with_name("queries")
            first = not log.exists()
            with log.open("a") as out:
                print(count.read_text(), time.monotonic(), datetime.datetime.now().timestamp(), file=out)
            if fault == "limit":
                log.with_name("waiting").touch()
                time.sleep(60)
            if fault == "empty":
                return
            if first or fault == "failed":
                sys.exit("state query failed on " + SERIAL)
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
class TwoNights(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name).resolve()
        self.results = root / "results"
        self.page = root / "page"
        self.mine = root / "lists"
        self.mine.mkdir()
        phone = root / "phone/data/local/tmp"
        phone.mkdir(parents=True)
        for name in ("sh", "mv", "nproc"):
            (phone / name).write_text(UTILITY, encoding="utf-8")
        (root / "sitecustomize.py").write_text(CLOCK, encoding="utf-8")
        adb = ADB.read_text(encoding="utf-8").replace('    if cmd == "getprop":', FAULT + '    if cmd == "getprop":')
        (root / "adb").write_text(adb, encoding="utf-8")
        (root / "adb").chmod(0o755)
        self.env = dict(os.environ, HOME=str(root), BENCH_MINE=str(self.mine), BENCH_CACHE=str(root / "cache"),
                        STANDIN_PHONE=str(root / "phone"), STANDIN_ADB="", STANDIN_COUNT=str(root / "count"),
                        PYTHONPATH=os.pathsep.join(map(str, (root, TOOLS.parent))), PATH=str(root) + os.pathsep + os.environ["PATH"])
        self.env.pop("BENCH_NIGHT", None)
        # The second night is at noon today: the page leaves out a record that starts more than a day after it was built.
        self.noon = datetime.now().replace(hour=12, minute=0, second=0).timestamp() - 86400
        model = root / "model"
        subprocess.run([sys.executable, TOOLS / "engine.py", "--make-model", model], check=True)
        self.put("models", dict(id="example-2b", label="Example"))
        self.put("files", dict(id="example-file", model="example-2b", kind="example", facts=dict(bits="4"), **{"from": str(model)}))
        self.put("runtimes", dict(id="standin", label="Stand-in", kinds=["example"],
                 programs={"android-arm64": dict(program=str(TOOLS / "engine.py"))},
                 run=["python3", "{program}", "-m", "{file}", "-f", "{prompt_file}", "-n", "{tokens}"],
                 processors=dict(cpu=dict(add=[], proof="on CPU")),
                 reads=dict(reply="stdout", decode_tps=r"reply eval time .*?\(([\d.,]+) tokens")))

    def put(self, table, *rows):
        (self.mine / (table + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def rows(self, count, launches, listed=False):
        self.tasks = [f"chat-{i}" for i in range(count)]
        self.put("tasks", *(dict(id=k, label=k, prompt="prompts/text/short-chat.txt", tokens=32) for k in self.tasks))
        self.put("machines", dict(id="Example Phone", label="Example Phone", kind="Android", launches=launches, rest=0,
                                  complete={"cpu": dict(launches=launches, passes=launches)}))
        self.args = ["--runtime", "standin", "--processor", "cpu", "--task", *self.tasks]
        if listed:
            # The other rules would look for new releases online.
            rules = (TOOLS.parent / "lists/nights.jsonl").read_text(encoding="utf-8").splitlines()
            self.put("nights", *(dict(id=json.loads(line)["id"], out=True) for line in rules if line.startswith("{")),
                     dict(id="example", machine="Example Phone", days=7, trial=True,
                                    when=dict(runtime="standin", task=self.tasks, model="example-2b", processor="cpu", bits="4")))
            self.args = []

    def night(self, day, fault=""):
        env = dict(self.env, SHIFT=str(self.noon + day * 86400 - time.time()), FAULT=dict(limit="", waiting="limit").get(fault, fault),
                   STANDIN_TROUBLE="hang@5" if fault == "limit" else "count@0")
        cmd = [sys.executable, TOOLS.parent / "week.py", "--on", "EXAMPLE001", "--until", "17:00",
               "--page", self.page, "--results", self.results, *self.args]
        done = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=180)
        self.assertIn(done.returncode, (0, 10) if fault in ("", "once") else (1,), done.stderr + done.stdout)
        last = done.stdout.splitlines()[-1]
        self.assertNotIn("EXAMPLE001", last)
        self.assertIn(last, (self.results / "orders/answers.txt").read_text(encoding="utf-8"))
        answer = json.loads(last)
        self.assertTrue((self.page / "view.json").is_file(), done.stdout + done.stderr)
        seats = [self.results / s for s in answer["measured"]]
        records = [json.loads(p.read_bytes()) for f in seats for p in sorted(f.glob("[0-9]*.json"))]
        numbers = json.loads((self.page / "view.json").read_bytes())["numbers"]
        inputs = json.loads((self.page / "inputs.json").read_bytes())
        used = {item["source"]: item["to"] for item in inputs if item["went"] == "number"}
        for record in records:
            self.assertFalse(record["broken"])
            self.assertTrue(record["passes"][0]["counts"])
            self.assertTrue(record["reply"])
            path = record["id"]
            number, = used[path + ".json"]
            self.assertEqual(record["set"], numbers[str(number)]["session"])
            self.assertTrue((self.results / (path + ".out.txt")).is_file())
            self.assertTrue((self.results / (path + ".err.txt")).is_file())
        return answer, seats, records, numbers

    def replay(self, fault, launches, finished, partial=0):
        first, seats, records, page = self.night(0, fault)
        calls = int((self.root / "count").read_text())
        second, more, resumed, rebuilt = self.night(1)
        self.assertEqual([], second["errors"] + second["waiting"] + second["given_up"])
        # A partial comparison starts afresh. Its earlier replies stay in their own sitting.
        tasks = [k for k in self.tasks for _ in range(launches)]
        split = finished * launches
        self.assertEqual(tasks[:split + partial], [r["task"] for r in records])
        self.assertEqual(len(records) + int(fault == "limit"), calls)
        self.assertEqual(tasks[split:], [r["task"] for r in resumed])
        self.assertEqual(calls + len(resumed), int((self.root / "count").read_text()))
        for numbers, count in ((page, finished), (rebuilt, len(self.tasks))):
            whole = [n for n in numbers.values() if n["runs"] == launches]
            self.assertEqual(count, len(whole))
            for n in whole:
                speed = n["values"]["decode_tps"]
                self.assertGreater(speed["v"], 0)
                self.assertEqual(launches, speed.get("runs", n["runs"]))
            self.assertIn(seats[0].name, {n["session"] for n in whole})

        debt = {}
        for path in (self.results / "orders").glob("*.json"):
            order = json.loads(path.read_bytes())
            wanted = order["wanted"]
            ours = [f for f in seats + more if json.loads((f / "plan.json").read_bytes())["week"] == order["id"]]
            self.assertEqual({"done"}, {d["state"] for d in plan.owed(wanted, ours).values()})
            before = plan.owed(wanted, [f for f in ours if f in seats])
            for row in wanted["rows"]:
                debt[row["asked"]["task"]] = before[row["group"]]
        self.assertEqual(["done"] * finished + ["owed"] * (len(self.tasks) - finished),
                         [debt[k]["state"] for k in self.tasks])
        why = debt[self.tasks[finished if first["waiting"] else 0]]["why"]
        self.assertEqual([why], why.splitlines())
        self.assertNotIn("EXAMPLE001", why)
        if first["waiting"]:
            self.assertEqual(why, first["waiting"][0]["why"])
        else:
            self.assertIn(why, first["errors"] + first.get("notes", []))
        return why, seats, records

    def limit(self, listed):
        self.rows(3, 3, listed)
        why, seats, _ = self.replay("limit", launches=3, finished=1, partial=1)
        state = plan.state(seats[-1])
        self.assertEqual("stopped", state["closed"])
        short, = [r for r in state["rows"].values() if r["state"] == "short"]
        self.assertEqual(1, short["good"])
        self.assertIn("time limit", why)

    def test_limit(self):
        self.limit(listed=False)

    def test_limit_while_the_phone_is_asked(self):
        self.rows(3, 3)
        why, seats, records = self.replay("waiting", launches=3, finished=1, partial=1)
        self.assertEqual({}, records[-1]["state"]["after"])
        self.assertEqual("stopped", plan.state(seats[-1])["closed"])
        self.assertIn("time limit", why)

    def test_limit_in_the_list(self):
        self.limit(listed=True)

    def test_limit_without_a_closing_event(self):
        self.env["ABRUPT"] = "1"
        self.limit(listed=False)

    def reading(self, fault, listed=False):
        self.rows(3 if listed else 10, 1, listed)
        why, seats, records = self.replay(fault, launches=1, finished=10 if fault == "once" else 1)
        self.assertIn("phone", why)
        queries = [line.split() for line in (self.root / "queries").read_text().splitlines()]
        self.assertEqual(["1", "1"], [q[0] for q in queries[:2]])
        delay = float(queries[1][1]) - float(queries[0][1])
        self.assertGreaterEqual(delay, .5)
        self.assertLess(delay, 30)
        events = [json.loads(line) for line in (seats[0] / "events.jsonl").read_bytes().splitlines()]
        end = next(e for e in events if e["what"] == "ended")
        self.assertLessEqual(datetime.fromisoformat(end["at"]).timestamp(), float(queries[0][2]))
        if fault == "once":
            self.assertEqual(84, records[0]["state"]["after"].get("battery"))
            self.assertIn("second try", why)
        else:
            self.assertIn(len(queries), (2, 3))
            self.assertEqual({}, records[0]["state"]["after"])
            self.assertIn("two tries", why)

    def test_second_read(self):
        self.reading("once")

    def test_no_reading(self):
        self.reading("empty")

    def test_last_launch_in_an_order(self):
        self.reading("failed", listed=True)

    def run_night(self, day, *extra):
        # Give night.py its own working directory with no upstream.
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        env = dict(self.env, SHIFT=str(self.noon + day * 86400 - time.time()), STANDIN_TROUBLE="count@0")
        cmd = [sys.executable, "-c", "import sys; from tools import night; sys.exit(night.main())",
               "--on", "EXAMPLE001", "--until", "17:00", "--page", self.page, "--results", self.results, *extra, *self.args]
        done = subprocess.run(cmd, env=env, cwd=self.root, text=True, capture_output=True, timeout=180)
        self.assertEqual(0, done.returncode, done.stderr + done.stdout)
        return done.stdout

    def test_next_row_after_a_failed_check(self):
        self.rows(3, 1, listed=True)
        check = 'from pathlib import Path; exit(Path("count").exists())'
        self.run_night(0, "--wait-with", shlex.join([sys.executable, "-c", check]))
        self.put("tasks", *(dict(id=k, label=k, prompt="prompts/text/short-chat.txt", tokens=32) for k in reversed(self.tasks)))
        _, _, records, _ = self.night(1)
        self.assertEqual(self.tasks[1:], [r["task"] for r in records])

    def test_phone_needed_during_second_row(self):
        self.rows(3, 3, listed=True)
        # Launch four starts the second row. The phone is needed from then until tomorrow.
        check = self.root / "ready.py"
        check.write_text("""from pathlib import Path
count = int(Path("count").read_text()) if Path("count").exists() else 0
with Path("checks").open("a") as out:
    print(count, file=out)
raise SystemExit(count >= 4 and not Path("back").exists())
""", encoding="utf-8")
        command = shlex.join([sys.executable, str(check)])
        for day, expected, calls in ((0, self.tasks[:2], "0 3 6"), (1, self.tasks[2:], "0 3 6 6 9")):
            if day:
                (self.root / "back").touch()
            said = self.run_night(day, "--wait-with", command)
            self.assertEqual(calls.split(), (self.root / "checks").read_text().split())
            answer = json.loads((self.results / "orders/answers.txt").read_bytes().splitlines()[-1])
            self.assertFalse(answer["errors"] + answer["given_up"], said)
            self.assertEqual({"done": len(expected), "open": 0, "given_up": 0}, answer["orders"])
            if not day:
                self.assertIn("not ready", said)
                self.assertIn("next night", said)
            seats = [self.results / name for name in answer["measured"]]
            self.assertEqual(expected, [json.loads((f / "plan.json").read_bytes())["rows"][0]["asked"]["task"] for f in seats])
            self.assertTrue(all(plan.state(f)["closed"] == "done" for f in seats))
            numbers = json.loads((self.page / "view.json").read_bytes())["numbers"]
            self.assertEqual([3] * (2 + day), [n["runs"] for n in numbers.values()])
            self.assertEqual(2 + day, len(list((self.results / "orders").glob("*.json"))))

    def test_only_night_makes_room(self):
        self.rows(1, 1)
        old = self.root / "old"
        old.write_bytes(bytes(1 << 20))
        with patch.dict(os.environ, self.env), in_process_adb():
            device = phone.Phone(adb=ADB)
            try: copy = self.root / "phone" / device.put(old).lstrip("/")
            finally: device.release()
        self.env["OLD"] = str(copy)
        answer, _, records, _ = self.night(0, "full")
        self.assertTrue(copy.exists())
        self.assertFalse(records)
        self.assertIn("phone.py clean", answer["waiting"][0]["why"])
        self.run_night(1)
        self.assertFalse(copy.exists())
        self.assertEqual("1", (self.root / "count").read_text())


if __name__ == "__main__":
    unittest.main()
