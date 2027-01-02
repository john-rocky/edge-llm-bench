"""Run with python3 -B next/test_several_replies.py."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import unittest
from unittest.mock import Mock, patch

import engines
import places
import run
import test_run

PROGRAM = r'''
import argparse, json, os, sys, time
p = argparse.ArgumentParser()
for name in "-m", "-f": p.add_argument(name)
p.add_argument("-n", type=int)
p.add_argument("--replies", type=int)
p.add_argument("--rest", type=float)        # it takes the word and goes on at once
a, how = p.parse_args(), json.loads(os.environ["SEVERAL"])
print("loaded", file=sys.stderr, flush=True)
for k in range(1, (a.replies or 1) + 1):
    if k > how.get("gives", 99): break
    receipt = how.get("receipt") if k == 1 else None
    if a.replies: print(f"<<< reply {k} >>>", flush=not receipt)
    text = how.get(str(k), f"Reply {k}: a phone can answer without a server, because the model runs on its own chip.")
    for word in text.split(" "):
        time.sleep(.004)
        print(word, end=" ", flush=True)
        if receipt:
            until = time.monotonic() + 30
            while not os.path.exists(receipt):
                if time.monotonic() >= until:
                    sys.exit("the first word was not read")
                time.sleep(.01)
            receipt = None
    print("\n" + json.dumps(dict(prompt_tokens=3, reply_tokens=20, decode_tps=10. * k, ttft_ms=5. + k)), flush=True)
sys.exit(how.get("exit", 0))
'''


BY_PLAN = "Not counted by plan: it shows whether the speed still rises."


class Several(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    call, single, plan_only = test_run.Runner.call, test_run.Runner.single, test_run.Runner.plan_only
    folder, records, events = test_run.Runner.folder, test_run.Runner.records, test_run.Runner.events

    def setUp(self):
        test_run.Runner.setUp(self)
        program = self.root / "several.py"
        program.write_text(PROGRAM, encoding="utf-8")
        self.engine.update(run=[sys.executable, "-B", "{program}", "-m", "{file}", "-f", "{prompt_file}", "-n", "{tokens}"], processors={"cpu": []}, settings={},
                           programs={self.platform: {"program": str(program)}},
                           reads={"reply": "\\A\\s*(.*)\\n\\{\"prompt_tokens\": ", **{k: {"json": k} for k in ("prompt_tokens", "reply_tokens", "decode_tps", "ttft_ms")}},
                           replies={"add": ["--replies", "{value}"], "each": "^<<< reply \\d+ >>>$", "anew": "a new list for each question"})
        self.book["facts"]["reply"] = {"id": "reply", "label": "Reply", "apart": True, "usual": "later"}
        self.does()

    def does(self, **how):
        os.environ["SEVERAL"] = json.dumps(how)
        self.addCleanup(os.environ.pop, "SEVERAL", None)

    def one(self, *args, code=0):
        self.single("--name", f"set {len(list(self.results.glob('*')))}", *args, code=code)
        record, = self.records()
        return record, record["passes"]

    def test_platform_defaults(self):
        path = self.root / "platforms.jsonl"
        def line(place, key, value):
            return json.dumps(dict(machine=place, setting=key, value=value)) + "\n"
        path.write_text(line("kind:Mac","reply_wait",.2) + line("kind:Mac","keep_litert",True)
                        + line("kind:Mac","first_text",["short-chat*"]) + line("desk","reply_wait",0))
        book = self.read_folder(self.root)
        self.assertFalse(book.faults or book.notes)
        options = dict(keep_litert=True, first_text=["short-chat*"], reply_wait=.2)
        self.assertEqual(options, run.read_lists.platform_settings(book, "one", "Mac"))
        self.assertEqual({}, run.read_lists.platform_settings(book, "two", "Linux"))
        self.assertEqual(dict(options, reply_wait=0), run.read_lists.platform_settings(book, "desk", "Mac"))
        for key, bad in (("reply_wait",-1), ("reply_wait",True), ("reply_wait",86401),
                         ("keep_litert","false"), ("first_text","*"), ("first_text",[None])):
            path.write_text(line("kind:Mac",key,bad))
            self.assertTrue(self.read_folder(self.root).faults)

    def test_start_before_plans(self):
        path = self.root / "platforms.jsonl"
        def read(machine, value):
            path.write_text(json.dumps(dict(machine=machine, setting="start_before", value=value)))
            return self.read_folder(self.root, broken="keep")
        for who in ("kind:iPhone", "kind:Android"):
            self.assertIn("computer", " ".join(read(who, "same").faults))
        for value in (False, 1, "once", {"same": 2}):
            self.assertTrue(read("desk", value).faults)
        with patch.object(run, "now", return_value=test_run.STAMP):
            off = self.plan_only()
            self.book["platforms"] = read("desk", "same")["platforms"]
            on = self.plan_only()
            self.assertEqual(json.loads(on), dict(json.loads(off), start_before="same"))
            self.book["platforms"] = []
            self.assertEqual(self.plan_only(), off)
        path = self.root / "plan.json"
        path.write_text(on)
        self.call("--plan", str(path), "--plan-only")
        self.assertEqual(json.loads(self.out)["start_before"], "same")
        path.write_text(json.dumps(dict(json.loads(on), start_before=True)))
        self.assertIn("start_before", self.call("--plan", str(path), "--plan-only", code=2))

    def before_each(self):
        self.book["platforms"] = [dict(machine="desk", setting="start_before", value="same")]
        self.engine["reads"] = test_run.READS

    def short(self, count=1, **given):
        done = test_run.output()
        return done._replace(err=done.err.replace(b"/ 128 tokens", b"/ %d tokens" % count), **given)

    def test_a_short_start_writes_a_token_and_no_full_reply(self):
        self.before_each()
        for count, says in ((1, None), (2, None), (0, "did not say that it wrote a token"), (32, "32 tokens"), (128, "128 tokens")):
            with self.subTest(count=count), patch.object(places.Here, "start", side_effect=[self.short(count, started=-2, ended=-1), test_run.output()]):
                record, passes = self.one("--replies", "1")
                self.assertEqual(record.get("start_before"), None if says else "same")
                self.assertIn(says or "", " ".join(record["notes"]))
                self.assertTrue(passes[0]["counts"])

    def test_a_short_start_that_fails_stands_for_nothing(self):
        self.before_each()
        self.engine["processors"]["cpu"] = dict(proof="on CPU")
        whole = test_run.output(extra="on CPU")
        short = self.short(started=-2, ended=-1)
        for done, says in ((short._replace(err=short.err + b"on GPU"), "did not say that it ran on cpu"),
                           (short._replace(out=b"", err=b"on CPU", pieces=[]), "did not say that it wrote a token"),
                           (short._replace(err=short.err + b"on CPU"), None)):
            with self.subTest(says=says), patch.object(places.Here, "start", side_effect=[done, whole]):
                record, passes = self.one("--replies", "1")
                self.assertEqual(record.get("start_before"), None if says else "same")
                self.assertIn(says or "", " ".join(record["notes"]))
                self.assertTrue(passes[0]["counts"])
        real = run.measure
        for bad, says in ((dict(passes=[dict(counts=False, why="The program printed extra reply markers.", reply_tokens=1)], processor="cpu"),
                           "does not count: The program printed extra reply markers."), (ValueError("no reply"), "could not be read (no reply).")):
            answers = [bad]
            def measure(*args, **more):
                if not answers: return real(*args, **more)
                if isinstance(bad, Exception): raise answers.pop()
                return answers.pop()
            with self.subTest(says=says), patch.object(run, "measure", side_effect=measure), patch.object(places.Here, "start", side_effect=[short, whole]):
                record, passes = self.one("--replies", "1")
                self.assertNotIn("start_before", record)
                self.assertIn(f"The start before this launch {says}", record["notes"])
                self.assertTrue(passes[0]["counts"])

    def test_the_rest_before_each_start(self):
        """The start that does not count rests briefly. The whole rest stands between it and its launch, as without that start."""
        for before, rest, rests in ((True, 30, [30, 5, 30, 5, 30]), (False, 30, [30, 30]), (True, 3, [3] * 5)):
            self.book["platforms"] = [dict(machine="desk", setting="start_before", value="same")] * before
            self.engine["reads"] = test_run.READS
            order = []
            def start(*args, **more):
                order.append("start")
                return test_run.output()
            with self.subTest(before=before, rest=rest), patch.object(places.Here, "start", side_effect=start), \
                    patch.object(run.time, "sleep", side_effect=order.append):
                self.single("--replies", "1", "--launches", "3", "--rest", str(rest))
            self.assertEqual([s for s in order if s != "start"], rests)
            self.assertEqual(order.count("start"), 6 if before else 3)
            self.assertEqual(order[0], "start")

    def test_a_short_start_has_a_limit_of_its_own(self):
        self.before_each()
        for args, most in ((("--replies", "1"), None), (("--replies", "1", "--limit", "9"), 9)):
            with patch.object(places.Here, "start", side_effect=[self.short(started=-2, ended=-1), test_run.output()]) as start:
                self.single(*args)
            quick, whole = (c.args[3] for c in start.call_args_list)
            if most: self.assertEqual((quick, whole), (most, most))
            else: self.assertTrue(60 < quick < whole - 50, (quick, whole))

    def test_one_program_and_the_cutoff(self):
        self.before_each()
        for gap in (120, 120.01, 7.18):
            short = self.short(started=-gap-1, ended=1-gap)
            with patch.object(places.Here, "start", side_effect=[short, test_run.output()]) as start:
                record, _ = self.one("--replies", "1")
            self.assertEqual(start.call_count, 2)
            self.assertEqual(record.get("start_before"), "same" if gap <= 120 else None)
            self.assertEqual(record["started_before"], dict(runtime=test_run.RID, file="4",
                             release=record["release"], seconds=round(gap, 1), counted=False))
        with patch.object(places.Here, "start", return_value=test_run.output()) as start:
            self.single("--dry-run")
            start.assert_not_called()
            self.single("--try", test_run.RID)
            start.assert_called_once()

    def test_failed_start_still_counts_replies(self):
        self.before_each()
        self.engine["processors"]["cpu"] = dict(proof="loaded")
        data = Path(__file__).with_name("testdata") / "several-replies/in"
        self.engine["reads"] = test_run.load(data/"entry.json")["reads"]
        out = (data/"out.txt").read_bytes()
        done = places.Done(0, out, b"loaded\n"+(data/"err.txt").read_bytes(), 5, [(len(out),6)], 15, False, None)
        for failure in (dict(exit=2), dict(killed=True), dict(out=b"", err=b"")):
            short = done._replace(started=0, ended=2, **failure)
            with patch.object(places.Here, "start", side_effect=[short, done]):
                record, passes = self.one()
            self.assertNotIn("start_before", record)
            self.assertIn("before", " ".join(record["notes"]))
            self.assertFalse(record["started_before"]["counted"])
            self.assertTrue(passes[1]["counts"])
            event, began, end, closed = self.events()
            self.assertEqual((event["what"], event["how"], end["how"]), ("prepared", "broken", "ok"))
            self.assertTrue({"began", "at", "exit"} <= event.keys())

    def test_in_turn_without_start_before(self):
        self.engine["reads"] = test_run.READS
        self.book["runtimes"]["second"] = dict(self.engine, id="second")
        with patch.object(places.Here, "start", side_effect=[test_run.output(), test_run.output()._replace(started=5.3, ended=10)]):
            self.single("--replies", "1")
        first, second = self.records()
        self.assertNotIn("started_before", first)
        self.assertNotEqual(first["runtime"], second["runtime"])
        self.assertNotIn("start_before", second)
        self.assertEqual(second["started_before"], dict(runtime=first["runtime"], release=first["release"],
                                                        file="4", counted=True, seconds=.3))

    def test_again_after_interrupting_start_before(self):
        self.before_each()
        short = self.short(started=0, ended=.7)
        with patch.object(places.Here, "start", side_effect=[short, test_run.output(), KeyboardInterrupt]):
            self.single("--launches", "2", "--replies", "1", code=130)
        folder = self.folder()
        self.assertEqual([e["what"] for e in self.events()], ["prepared", "began", "ended", "closed"])
        self.book["platforms"] = []
        with patch.object(places.Here, "start", side_effect=[short, test_run.output()]*2):
            self.call("--again", str(folder))
        self.assertEqual([r["start_before"] for r in self.records()], ["same", "same"])
        self.assertEqual([e["what"] for e in self.events()], ["prepared", "began", "ended"]*2+["closed"])

    def test_interrupted_rest_is_still_owed(self):
        self.before_each()
        with patch.object(places.Here, "start", return_value=test_run.output()), \
                patch.object(run, "wait_for", side_effect=[({}, []), KeyboardInterrupt]):
            self.single("--replies", "1", code=130)
        self.assertEqual([e["what"] for e in self.events()], ["prepared", "closed"])
        doc = test_run.load(self.folder()/"plan.json")
        debt = run.plan.owed(doc, [self.folder()])["g1"]
        self.assertEqual((debt["state"], debt["tries"]), ("owed", 0))

    def test_wait_does_not_change_the_row(self):
        self.book["machines"] = dict(desk=dict(id="desk",kind="Mac"))
        self.book["facts"]["rest"] = dict(apart=False)
        self.engine["settings"]["rest"] = ["--rest", "{value}"]
        with patch.object(run,"now",return_value="2026-04-04T12:00:00+00:00"):
            off = self.plan_only()
            self.book["platforms"] = [dict(machine="kind:Mac",setting="first_text",value=["chat"]),
                                      dict(machine="kind:Linux",setting="reply_wait",value=.2),
                                      dict(machine="kind:Mac",setting="keep_litert",value=False)]
            self.assertEqual(off, self.plan_only())
            self.book["platforms"][1]["machine"] = "kind:Mac"
            self.assertEqual(json.loads(self.plan_only()), dict(json.loads(off),reply_wait=.2))
        data = Path(__file__).with_name("testdata") / "several-replies/in"
        self.engine["reads"] = test_run.load(data/"entry.json")["reads"]
        out = (data/"out.txt").read_bytes()
        done = places.Done(0, out, (data/"err.txt").read_bytes(), 0, [(len(out),.5)], 10, False, None)
        with patch.object(places.Here, "start", return_value=done) as start:
            new, _ = self.one("--limit","10")
            self.assertEqual(start.call_args.args[3], 10.8)
            self.assertEqual(new["reply_wait"], .2)
            self.assertEqual(new["settings"]["rest"], 0)
            self.assertEqual(new["command"][new["command"].index("--rest")+1], "0.2")
            self.assertEqual(run.plan.owed(json.loads(off), [self.folder()])["g1"]["state"], "done")
            both, _ = self.one("--fact","rest=1")
            self.assertEqual(both["settings"]["rest"], 1)
            self.assertEqual(both["command"][both["command"].index("--rest")+1], "1.2")
            start.return_value = done._replace(ended=.7)
            broken, _ = self.one(code=1)
            self.assertIn("rest 0.8 seconds",broken["broken"])
            start.return_value = done
            for settings in (dict(rest={"1": ["--pause"]}), {}):
                self.engine["settings"] = settings
                unsupported, _ = self.one()
                self.assertIn("cannot wait 0.2 seconds", " ".join(unsupported["notes"]))
                self.assertEqual(unsupported["reply_wait"],0)
                self.assertNotIn("--rest", unsupported["command"])
            del self.book["platforms"]
            old, _ = self.one()
            self.assertNotIn("reply_wait", old)
            self.assertNotIn("--rest", old["command"])
            for key in ("conditions", "settings", "way", "passes", "notes"):
                self.assertEqual(old[key], new[key])

    def test_a_rest_that_was_not_kept(self):
        """A launch that ends before the rests alone are over shows that the program did not keep them."""
        self.book["facts"]["rest"] = dict(apart=False)
        self.engine["settings"]["rest"] = ["--rest", "{value}"]
        record, _ = self.one("--replies", "2", "--fact", "rest=0.01")
        self.assertIsNone(record["broken"])
        record, _ = self.one("--replies", "2", "--fact", "rest=60", code=1)
        self.assertRegex(record["broken"], r"^it did not rest: told to rest 60 seconds in all between its replies, it ended after [\d.]+ seconds$")
        self.assertEqual([(False, record["broken"])] * 2, [(p["counts"], p["why"]) for p in record["passes"]])
        self.assertRegex(self.out, "0 of 2 replies good")

    def test_outside(self):
        first = dict(first_text_ms=210.4, last_text_ms=1105, texts=20, end_ms=1106.2)
        later = dict(first, end_ms=2000)
        self.engine["reads"]["outside"] = {"json": "clock"}
        self.assertIn("lacks outside", run.unread(self.engine, "task", ["outside"], 4))
        out = b""
        for n, extra in enumerate([dict(clock=first), dict(clock=later), {}, dict(clock=dict(first, texts=0))], 1):
            info = dict(prompt_tokens=3, reply_tokens=20, decode_tps=10, ttft_ms=6, **extra)
            out += f"<<< reply {n} >>>\nA phone can answer without a server because the model runs on its own chip.\n{json.dumps(info)}\n".encode()
        done = places.Done(0, out, b"", 0, [(len(out), 5)], 6, False, None)
        with contextlib.redirect_stdout(io.StringIO()) as trial:
            record = run.measure(self.engine, "cpu", done, 20, [], True, replies=4)
        passes = record["passes"]
        self.assertEqual([first, later, None, None], [p.get("outside") for p in passes])
        self.assertEqual(1, sum("outside" in note for note in record["notes"]))
        self.assertTrue(all(p["counts"] and "why" not in p and p["values"]["decode_tps"]["v"] == 10 for p in passes))
        self.assertFalse(any({"outside", *first} & p["values"].keys() for p in passes))
        self.assertNotRegex(trial.getvalue(), "(?m)^outside ")

    def test_memory_of_one_launch(self):
        chunks, samples = [], []
        for n in range(1, 6):
            chunks.extend([(f"<<< reply {n} >>>\nA phone ".encode(), n * 2), (b"can answer without a server ", n * 2 + .5),
                           (b'because the model runs on its own chip.\n{"prompt_tokens": 3, "reply_tokens": 20, "decode_tps": 10}\n', n * 2 + 1)])
            samples.extend([(at, n * 30) for _, at in chunks[-3:]])
        done = places.Done(0, b"".join(chunk for chunk, _ in chunks), b"", 0, [(len(chunk), at) for chunk, at in chunks],
                           12, False, 200, samples=samples, windows=[])
        with patch.object(places.Here, "start", return_value=done):
            _, passes = self.one()
        self.assertEqual([90] * 5, [p["values"]["memory_steady_mb"]["v"] for p in passes])

    def test_buffered_answers(self):
        chunks = [b'<<< reply 1 >>>\n{}\n', b'<<< reply 2 >>>\n{}\n']
        samples = [(i / 2, 90 if i in (3, 4) else 110 if i in (23, 24) else 300) for i in range(26)]
        done = places.Done(0, b"".join(chunks), b"", 0, [(len(chunks[0]), 2), (len(chunks[1]), 12)], 13,
                           False, 300, samples=samples, windows=[])
        for _ in chunks:
            numbers = dict(decode_tps=2)
            places.outside(done, numbers, 2, {}, "in JSON")
        self.assertEqual(100, numbers["memory_steady_mb"])

    def test_five_replies_of_one_start(self):
        """The first is the first reply, the three after it make the number of later replies, and the fifth is in no number."""
        # A first reply read in one piece cannot have a start time.
        receipt = self.root / "read"
        self.does(receipt=str(receipt))
        with test_run.from_first_output(receipt):
            record, passes = self.one()
        self.assertEqual([1, 2, 3, 4, 5], [p["n"] for p in passes])
        self.assertEqual(["first"] + ["later"] * 4, [p["role"] for p in passes])
        self.assertEqual([True] * 4 + [False], [p["counts"] for p in passes])
        self.assertEqual([None] * 4 + [False], [p.get("wanted") for p in passes])
        self.assertEqual([None] * 4 + [BY_PLAN], [p.get("why") for p in passes])
        self.assertEqual([10, 20, 30, 40, 50], [p["values"]["decode_tps"]["v"] for p in passes])
        self.assertEqual([(3, 20)] * 5, [(p["prompt_tokens"], p["reply_tokens"]) for p in passes])
        for p in passes:
            self.assertTrue(p["reply"].startswith(f"Reply {p['n']}: ") and p["reply"].strip().endswith("chip."), p["reply"])
        self.assertEqual((passes[0]["reply"], None, 5), (record["reply"], record["broken"], record["asked_replies"]))
        self.assertNotIn("reply", record["conditions"])
        self.assertEqual("a new list for each question", record["way"]["replies"])
        self.assertEqual(0, record["settings"]["rest"])      # Record zero explicitly so the result cannot be mistaken for a run with pauses between replies.
        self.assertEqual([True] + [False] * 4, ["start_to_reply_ms" in p["values"] for p in passes])
        self.assertFalse(any("start_to_end_ms" in p["values"] for p in passes))

    def test_the_plan(self):
        row, = json.loads(self.plan_only())["rows"]
        self.assertEqual((5, [4]), (row["asked"]["replies"], [launch["passes"] for launch in row["launches"]]))
        self.assertNotIn("reply", row["asked"]["conditions"])
        for n, wanted in ((1, 1), (2, 2), (4, 4), (7, 4)):
            with self.subTest(n):
                row, = json.loads(self.plan_only("--replies", str(n)))["rows"]
                self.assertEqual((n, wanted), (row["asked"].get("replies", 1), row["launches"][0]["passes"]))

    def test_how_many(self):
        """The command line, else the line of the machine, else five on a computer. An engine that has no words for it gives one."""
        self.assertEqual(3, len(self.one("--replies", "3")[1]))
        self.book["machines"] = {"desk": {"id": "desk", "label": "Desk", "replies": 2}}
        self.assertEqual(2, len(self.one()[1]))
        record, passes = self.one("--replies", "1")
        self.assertEqual(("first", "first", 1), (passes[0]["role"], record["conditions"]["reply"], record["asked_replies"]))
        self.assertIn("start_to_end_ms", passes[0]["values"])
        self.assertNotIn("--replies", record["command"])
        del self.engine["replies"]
        record, passes = self.one()
        self.assertEqual((1, "first", 1), (len(passes), record["conditions"]["reply"], record["asked_replies"]))
        self.assertNotIn("rest", record["settings"])

    def test_the_columns_that_a_start_fills(self):
        """The preview names the column of the first reply and that of the later ones, and so does the word about columns that no list has."""
        self.book["columns"] = {}
        for args, words in ((("--dry-run",), 2), ((), 2), (("--replies", "1"), 1)):
            said = [line.split(". No list")[0] for line in self.single(*args).splitlines() if line.startswith("column: ")]
            self.assertEqual(["column: Reply first, bits 4", "column: bits 4"][:words], said, args)

    def test_each_reply_is_judged_by_itself(self):
        self.does(**{"5": ""})       # nothing that was asked for is missing
        record, passes = self.one()
        self.assertEqual(([None] * 4 + ["The reply is empty."], None), ([p.get("why") for p in passes], record["broken"]))
        self.does(**{"3": "", "5": ""})
        record, passes = self.one(code=1)       # its third reply is still owed
        self.assertEqual([None, None, "The reply is empty.", None, "The reply is empty."], [p.get("why") for p in passes])
        self.assertEqual(([True, True, False, True, False], None), ([p["counts"] for p in passes], record["broken"]))
        self.does(**{"1": ""})
        record, passes = self.one(code=1)
        self.assertEqual(([False, True, True, True, False], None, ""), ([p["counts"] for p in passes], record["broken"], record["reply"]))
        self.does(**{str(n): "" for n in range(1, 6)})
        record, passes = self.one(code=1)
        self.assertEqual("The reply is empty.", record["broken"])

    def test_a_program_that_ends_too_soon(self):
        self.does(gives=3)
        record, passes = self.one(code=1)
        self.assertEqual([1, 2, 3, 4, 5], [p["n"] for p in passes])
        self.assertEqual([None] * 3 + ["The program gave 3 of 5 replies."] * 2, [p.get("why") for p in passes])
        self.assertEqual(([True] * 3 + [False] * 2, None), ([p["counts"] for p in passes], record["broken"]))
        self.does(gives=3, exit=3)
        record, passes = self.one(code=1)
        self.assertEqual(("The program exited with code 3.", [False] * 5), (record["broken"], [p["counts"] for p in passes]))

    def test_an_engine_that_answers_once_stands_in_the_same_group(self):
        once = {k: v for k, v in dict(self.engine, id="once").items() if k != "replies"}
        self.book["runtimes"]["once"] = once
        rows = json.loads(self.plan_only())["rows"]
        self.assertEqual({(run_id, passes) for run_id, passes in ((test_run.RID, 4), ("once", 1))},
                         {(row["asked"]["runtime"], row["launches"][0]["passes"]) for row in rows})
        self.assertEqual(1, len({row["group"] for row in rows}))
        self.assertEqual(["first"], [row["asked"]["conditions"]["reply"] for row in rows if row["asked"]["runtime"] == "once"])
        self.assertIn("once", self.single("--runtime", "once", "--fact", "reply=later", code=2))

    def test_the_entry(self):
        """The words that ask for several replies, the line before each of them, and what keeps one question from helping the next."""
        whole = dict(self.engine, run=["{program}"])
        self.assertEqual([], engines.faults_of(whole, "entry"))
        for name in ("add", "each", "anew"):
            with self.subTest(name):
                broken = dict(whole, replies={k: v for k, v in whole["replies"].items() if k != name})
                self.assertIn(f"replies.{name}", "\n".join(engines.faults_of(broken, "entry")))
        self.assertIn("{value}", "\n".join(engines.faults_of(dict(whole, replies=dict(whole["replies"], add=["--again"])), "entry")))

    def test_the_time_limit_grows(self):
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt) as start:
            self.single("--replies", "1", code=130)
            self.single("--replies", "5", "--name", "five", code=130)
        one, five = (call.args[3] for call in start.call_args_list)
        self.assertGreaterEqual(five, one + 4 * 2 * 32)


    def test_from_the_server(self):
        data = Path(__file__).with_name("testdata") / "several-replies"
        entry, clock = (test_run.load(data / "in" / name) for name in ("entry.json", "clock.json"))
        record, row = (test_run.load(data / "out" / name) for name in ("record.json", "plan-row.json"))
        out, err = ((data / "in" / name).read_bytes() for name in ("out.txt", "err.txt"))
        start = out.index(b"<think>")
        pieces = [(start, .1), (10, clock["start_to_reply_ms"] / 1000), (len(out) - start - 10, 6)]
        done = places.Done(clock["exit"], out, err, 0, pieces, clock["whole_ms"] / 1000, False, None)
        self.assertEqual([], engines.faults_of(entry, "entry"))
        measured = run.measure(entry, "cpu", done, 128, [], False, replies=5)
        for key in ("passes", "context", "reply", "broken", "asked_replies"):
            self.assertEqual(record[key], measured[key])
        self.assertEqual(["processor not proven: the entry of llama.cpp has no proof for cpu"], measured["notes"])

        self.engine["reads"] = entry["reads"]
        with patch.object(places.Here, "start", return_value=done):
            self.one()
        speed = "41.9 tokens/s, first reply 44.1"
        self.assertEqual(1, self.err.count(speed))
        self.assertEqual(1, self.out.count(speed))

    def test_server_plan(self):
        data = Path(__file__).with_name("testdata") / "several-replies"
        entry = test_run.load(data / "in/entry.json")
        row = test_run.load(data / "out/plan-row.json")
        # The saved settings came from a command with a draft switch and no thread switch.
        self.assertIs(row["asked"]["settings"].pop("draft"), False)
        row["asked"]["settings"]["threads"] = test_run.FACTS["cores"]
        q = row["asked"]
        file = {"id": q["file"], "kind": "gguf", "model": q["model"], "mark": q["file_mark"], "from": "hf:example/model/file"}
        prompt = Path(__file__).resolve().parents[1] / "prompts/text/short-chat.txt"
        self.book.update(files={q["file"]: dict(file, facts={"bits": "4"})}, runtimes={entry["id"]: entry},
                         tasks={q["task"]: dict(id=q["task"], tokens=128, prompt=str(prompt), prompt_tokens=538)})
        self.book["facts"].update(context=dict(apart=True, usual=[672]), thinking=dict(apart=False, usual=False))
        # The threads are those of the example computer, not of the one that runs this test.
        with patch.object(places.Here, "__init__", lambda place: setattr(place, "platform", "linux-x64")), \
                patch.object(places, "cores", return_value=None):
            self.call("--dry-run", "--plan-only", "--release", q["release"])
        self.assertEqual([row], json.loads(self.out)["rows"])

    def test_facts_choose_engines(self):
        self.book["runtimes"]["once"] = {k: v for k, v in dict(self.engine, id="once").items() if k != "replies"}
        for facts in (["reply=first"], ["reply=later"], ["reply=first", "reply=later"]):
            with self.subTest(facts):
                rows = json.loads(self.plan_only("--fact", *facts))["rows"]
                both, = [r for r in rows if r["asked"]["runtime"] == test_run.RID]
                self.assertEqual(5, both["asked"]["replies"])
                self.assertNotIn("reply", both["asked"]["conditions"])
                if facts == ["reply=later"]:
                    self.assertEqual([both], rows)
                    self.assertIn("runtimes.jsonl:7: here once gives the reply 'first'. Remove --fact reply=later", self.err)
                else:
                    self.assertEqual(2, len(rows))
        self.single("--runtime", test_run.RID, "--replies", "1", "--fact", "reply=later", code=2)
        self.assertIn("Remove --fact reply=later", self.err)

    def test_line_for_a_later_reply(self):
        self.book["models"] = {"example-2b": dict(id="example-2b")}
        row = dict(kind=run.KINDS[self.platform.split("-")[0]], processor="cpu", model="example-2b", task="chat")
        for conditions in ({"bits": "4"}, {"bits": "4", "reply": "later"}):
            line = run.again_line(self.book, dict(row, conditions=conditions))
            self.assertIn("reply=later", line)
            self.call(*shlex.split(line)[2:], "--plan-only")
            planned, = json.loads(self.out)["rows"]
            self.assertEqual(5, planned["asked"]["replies"])
        del self.engine["replies"]
        self.assertIsNone(run.again_line(self.book, dict(row, conditions=conditions)))

    def test_trial_and_preparation(self):
        self.engine["processors"]["cpu"] = dict(prepare=True)
        self.single("--try", test_run.RID, "--replies", "3")
        self.assertNotIn("--replies", self.out)
        self.assertIn("reply_tokens 20", self.out)
        self.assertFalse(self.results.exists())
        with patch.object(places.Here, "start", autospec=True, side_effect=places.Here.start) as start:
            record, passes = self.one("--replies", "2")
        prepare, measure = [call.args[1] for call in start.call_args_list]
        self.assertEqual("1", prepare[prepare.index("-n") + 1])
        self.assertNotIn("--replies", prepare)
        self.assertEqual("2", measure[measure.index("--replies") + 1])
        self.assertEqual((32, 2), (record["asked_tokens"], len(passes)))

    def test_saved_one_reply(self):
        self.does(exit=1)
        record, passes = self.one("--replies", "1", code=1)
        folder = self.folder()
        plan = folder / "plan.json"
        self.assertNotIn("replies", test_run.load(plan)["rows"][0]["asked"])
        self.assertNotIn("reply", passes[0])
        self.assertNotIn("replies", record["way"])
        self.does()
        for option, source in (("--again", folder), ("--plan", plan)):
            with self.subTest(option):
                self.call(option, str(source), "--replies", "6")
                saved, = self.records()
                self.assertEqual(1, saved["asked_replies"])
                self.assertEqual(record["prompt_mark"], saved["prompt_mark"])
                self.assertNotIn("--replies", saved["command"])
                self.assertEqual(record["conditions"], saved["conditions"])

    def test_machine_and_command(self):
        self.book["machines"] = dict(desk=dict(id="desk", launches=2, replies=3))
        self.call("--file", "4", "--plan-only", "--replies", "6")
        row, = json.loads(self.out)["rows"]
        self.assertEqual((6, [4, 4]), (row["asked"]["replies"], [l["passes"] for l in row["launches"]]))
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt) as start:
            self.single(code=130)
            self.single("--name", "short", "--limit", "11", code=130)
        self.assertEqual([60 + self.models["4"].stat().st_size / 5e7 + 3 * (64 + len(test_run.TEXT) / 20), 11],
                         [call.args[3] for call in start.call_args_list])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            run.main(["--replies", "0"])
        self.assertIn("run.py:1: --replies must be positive. Try --replies 2", err.getvalue())
        del self.engine["replies"]
        once, = json.loads(self.plan_only("--replies", "6"))["rows"]
        self.assertNotIn("replies", once["asked"])

    def test_the_program_and_its_engine(self):
        path = Path(self.engine["programs"][self.platform]["program"])
        mark = run.releases.mark(path, path.parent, True)
        for command, name in ((["{python}", "{programs}/ask.py", "{program}"], "ask.py"),
                              (["{program}", "{programs}/ask.py"], "ask.py"), (["{program}"], path.name)):
            self.engine["run"] = command
            with self.subTest(command), patch.object(places.Here, "start", return_value=test_run.output()) as start:
                self.engine["reads"] = test_run.READS
                record, _ = self.one("--replies", "1")
                self.assertEqual((name, name, mark, [mark]), (record["program"], record["way"]["program"], record["program_mark"], record["builds"]))
                if command[0] == "{python}":
                    self.assertEqual([sys.executable, engines.HERE / "programs/ask.py", path],
                                     [start.call_args.args[0][0], *map(Path, start.call_args.args[0][1:])])

    def test_phone_copy(self):
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = test_run.FACTS
        place.state.return_value = {}
        place.put.side_effect = lambda path: "/data/copy/" + path.name
        place.apart.side_effect = lambda path, program, prepares: path
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        self.engine["run"] = ["sh", "{programs}/ask.sh", "{program}"]
        place.start.side_effect = KeyboardInterrupt
        with patch.dict(sys.modules, phone=phone):
            self.single("--on", "SERIAL", code=130)
        place.put.assert_any_call(engines.HERE / "programs/ask.sh")
        self.assertNotIn((engines.HERE / "programs",), [call.args for call in place.put.call_args_list])
        self.assertEqual(["sh", "/data/copy/ask.sh", "/data/copy/several.py", "--replies", "2"],
                         place.start.call_args.args[0])

    def test_partial_and_unshown_replies(self):
        self.engine.update(warm_up=True, processors={"cpu": {"proof": "on CPU"}},
                           reads={"reply": "stdout", "reply_tokens": r"tokens=(\d+)", "decode_tps": r"rate=(\d+)"})
        out = b"ready\n<<< reply 1 >>>\nYes\n<<< reply 2 >>>\nNo\n<<< reply 3 >>>\nCut off"
        err = b"on CPU\n<<< reply 1 >>>\ntokens=2 rate=10\n<<< reply 2 >>>\ntokens=1 rate=30\n<<< reply 3 >>>\nrate=90"
        done = places.Done(0, out, err, 0, [(len(out), 1)], 2, False, None)
        with patch.object(places.Here, "start", return_value=done):
            record, passes = self.one("--replies", "3", code=1)
        self.assertEqual(["after start-up", "later", "later"], [p["role"] for p in passes])
        self.assertEqual([True, True, False], [p["counts"] for p in passes])
        self.assertEqual("The program gave no reply token count.", passes[2]["why"])
        self.assertEqual("Cut off", passes[2]["reply"])
        self.assertEqual(90, passes[2]["values"]["decode_tps"]["v"])
        self.assertIsNone(record["broken"])
        self.assertIn("30.0 tokens/s, first reply 10.0", self.out)
        for change, why in ((dict(killed=True), "The program was stopped after 2 seconds, its time limit."),
                            (dict(err=err[7:]), "Asked for cpu; the program does not say that it ran there.")):
            with self.subTest(change):
                result = run.measure(self.engine, "cpu", done._replace(**change), 32, [], False, replies=3)
                self.assertEqual(why, result["broken"])
                self.assertEqual([(False, why)] * 3, [(p["counts"], p["why"]) for p in result["passes"]])
        del self.engine["reads"]["reply"]
        record = run.measure(self.engine, "cpu", done, 32, [], False, replies=2)
        self.assertEqual([None, None], [p["reply"] for p in record["passes"]])
        self.assertEqual([True, True], [p["counts"] for p in record["passes"]])

    def test_each_start_has_one_vote(self):
        """However many of its replies count: three at 20 to 40 and one at 100 make 65, not 35."""
        def record(*speeds):
            return dict(passes=[dict(values=dict(decode_tps=dict(v=v)), counts=counts) for v, counts in speeds])
        many = record((10, True), (20, True), (30, True), (40, True), (90, False))
        few = record((14, True), (1, False), (100, True), (1, False), (1, False))
        self.assertEqual("65.0 tokens/s, first reply 12.0", run.speeds(dict(replies=5), [many, few], "none"))

    def test_more_than_five(self):
        self.does(**{"2": "a phone " * 25})
        record, passes = self.one("--replies", "6")
        self.assertEqual([True] * 4 + [False] * 2, [p["counts"] for p in passes])
        self.assertEqual([None] * 4 + [False] * 2, [p.get("wanted") for p in passes])
        self.assertEqual([BY_PLAN] * 2, [p["why"] for p in passes[4:]])
        self.assertIn("the reply repeats itself", self.err)
        self.assertIn("30.0 tokens/s, first reply 10.0", self.err)
        self.assertIn("30.0 tokens/s, first reply 10.0", self.out)
        self.assertIsNone(record["broken"])


if __name__ == "__main__":
    unittest.main()
