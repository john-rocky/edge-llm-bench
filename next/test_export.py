"""Offline tests. The real summary and the exporter each run in their own process."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIX = HERE / "export_test"
SCRIPTS = HERE.parent / "scripts"
LISTS = (HERE / "lists", FIX / "lists")


def contents(folder):
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None
            for p in folder.rglob("*")}


class Export(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "raw"
        self.src = self.root / "records"
        self.src.mkdir()
        self.record = json.loads((FIX / "input/5.json").read_bytes())

    def put(self, record, filename="5.json"):
        (self.src / filename).write_text(json.dumps(record), encoding="utf-8")

    def export(self, src=FIX / "input", out=None, lists=LISTS, code=0):
        args = [sys.executable, "-B", HERE / "export.py", "--set", src, "--out", out or self.out]
        for folder in lists:
            args.extend(["--lists", folder])
        env = dict(os.environ, PYTHONPATH=str(FIX), BENCH_MINE=str(FIX / "lists"))
        run = subprocess.run(args, env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, code, run.stderr)
        return run.stderr

    def test_exported_bytes_match_fixtures(self):
        self.export()
        expected, actual = contents(FIX / "expected"), contents(self.out)
        self.assertEqual(actual.keys(), expected.keys())
        for path in sorted(expected):
            self.assertEqual(actual[path], expected[path], path)

    def test_summary_reads_exported_passes(self):
        self.export()
        dest = self.root / "summary"
        subprocess.run([sys.executable, "-B", SCRIPTS / "build_summary.py",
                        "--raw-dir", self.out, "--out-dir", dest], check=True, stdout=subprocess.PIPE)
        with (dest / "device-runs.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        expected = [json.loads(line) for f in sorted((FIX / "expected/demo").glob("*.jsonl"))
                    for line in f.read_bytes().splitlines()]
        self.assertEqual([r["source_record"] for r in rows], [d["id"] for d in expected])
        for r, d in zip(rows, expected):
            for field, value in dict(runtime=d["runtime"], platform=d["platform"], engine_version=d["engineVersion"],
                                     model_file=d["model"]["file"], model_sha256=d["model"]["sha256"]).items():
                self.assertEqual(r[field], value)
            for field, metric in (("decode_tps", "decodeTokensPerSecond"), ("prefill_tps", "promptTokensPerSecond"),
                                  ("prompt_tokens", "promptTokenCount"), ("gen_tokens", "generatedTokenCount")):
                if metric in d["metrics"]:
                    self.assertEqual(float(r[field]), d["metrics"][metric])

    def test_processor_names_match_the_legacy_reader(self):
        sys.path.insert(0, str(SCRIPTS))
        import bench_common
        import render_leaderboard

        def processor(platform, name):
            arm = bench_common.plain_arm(bench_common.arm_of_record({"runtime": name}))
            return render_leaderboard.place(platform, arm).lower().replace("integrated gpu", "igpu")

        seen = set()
        entries = [json.loads(line) for line in (HERE / "lists/today_names.jsonl").read_bytes().splitlines()]
        for i, entry in enumerate(entries):
            runtime, platform, chip = (entry[k] for k in ("runtime", "platform", "processor"))
            key = runtime, platform, chip, str(entry.get("when"))
            self.assertNotIn(key, seen)
            seen.add(key)
            system = "macOS" if platform == "mac" else platform
            self.put(dict(self.record, runtime=runtime, processor=chip, system=system, id=str(i), settings=entry.get("when", {})), f"{i}.json")
            self.assertEqual(processor(platform, runtime + "-" + chip), chip, key)
        self.assertTrue(seen)
        self.export(self.src)
        for i, entry in enumerate(entries):
            row = json.loads((self.out / "demo" / f"{i}.jsonl").read_bytes())
            self.assertEqual(row["runtime"], entry["name"])
            self.assertEqual(processor(row["platform"], row["runtime"]), entry["processor"], entry)
        self.assertEqual(processor("mac", "mlx-cpu"), "gpu")

    def test_repeatable_export(self):
        self.export()
        second = self.root / "again"
        self.export(out=second, lists=(FIX / "lists",))      # one more layer; it does not take the place of the others
        self.assertEqual(contents(self.out), contents(second))

    @unittest.skipIf(os.name == "nt", "no such permissions there")
    def test_others_may_read_it(self):
        self.export()
        self.assertEqual((self.out / "demo").stat().st_mode & 0o555, 0o555)

    def test_one_runtime_with_two_programs_or_thread_counts(self):
        cases = [("macOS 27.0", "mlx", "gpu", "mlx_lm.generate", {}, "mlx-lm"),
                 ("macOS 27.0", "mlx", "gpu", "mlx-lm", {}, "mlx-lm"),
                 ("macOS 27.0", "mlx", "gpu", "another", {}, "mlx-swift"),
                 ("Windows 11", "litert-lm", "cpu", "p", {"threads": 4}, "litert-lm-cpu"),
                 ("Windows 11", "litert-lm", "cpu", "p", {"threads": 8}, "litert-lm-cpu-threads8"),
                 ("Windows 11", "litert-lm", "cpu", "p", {"threads": 16}, "litert-lm-cpu-threads16")]
        for i, (system, runtime, processor, program, settings, _) in enumerate(cases):
            self.put(dict(self.record, id=str(i), system=system, runtime=runtime, processor=processor, program=program,
                          settings=settings), f"{i}.json")
        self.export(self.src)
        names = [json.loads((self.out / f"demo/{i}.jsonl").read_bytes())["runtime"] for i in range(len(cases))]
        self.assertEqual(names, [c[-1] for c in cases])

    def test_the_makers_name_of_the_machine(self):
        # Use the manufacturer's model identifier when available. Omit an unlisted local machine name.
        for i, said in enumerate(({"maker_name": "Maker 7"}, {"maker_name": ""}, {})):
            self.put(dict(self.record, id=str(i), **said), f"{i}.json")
        self.export(self.src)
        for i, name in enumerate(("Maker 7", None, None)):
            row = json.loads((self.out / f"demo/{i}.jsonl").read_bytes())
            self.assertEqual(row["device"].get("modelIdentifier"), name)
        self.assertNotIn("maker_name", json.loads((self.out / "demo/EXPORT.json").read_bytes())["under_next"])

    def test_the_platform_is_the_kind_of_the_machine(self):
        # the record's own word, else the machine's line in the lists, else the system
        cases = [("iPhone", "Mac16,9", "Linux 6", "ios"), (None, "Mac16,9", "Linux 6", "mac"), (None, "none", "Linux 6", "linux"),
                 ("Windows", "none", None, "windows"), (None, "none", "iPadOS 26", "ios"), (None, "none", None, None)]
        for i, (kind, machine, system, _) in enumerate(cases):
            self.put({k: v for k, v in dict(self.record, id=str(i), kind=kind, machine=machine, system=system).items() if v}, f"{i}.json")
        self.export(self.src)
        self.assertEqual([json.loads((self.out / f"demo/{i}.jsonl").read_bytes()).get("platform") for i in range(len(cases))], [c[3] for c in cases])
        self.assertNotIn("kind", json.loads((self.out / "demo/EXPORT.json").read_bytes())["under_next"])

    def test_a_machine_goes_out_under_the_name_of_the_repository_s_list(self):
        mine = self.root / "mine"
        mine.mkdir()
        lines = [json.loads(x) for x in (HERE / "lists/machines.jsonl").read_text(encoding="utf-8").splitlines()]
        laptop = next(x for x in lines if x["kind"] == "Windows")
        (mine / "machines.jsonl").write_text(json.dumps(dict(laptop, id="my own", also=["Stealth 16 AI+ B3WI", "Maker X1"])) + "\n", encoding="utf-8")
        cases = [("Stealth 16 AI+ B3WI", "my own", laptop["id"]), (laptop["id"], "my own", laptop["id"]), ("Maker X1", "my own", "Maker X1"),
                 (None, "Mac16,9", "Mac16,9")]
        for i, (maker, machine, _) in enumerate(cases):
            self.put({k: v for k, v in dict(self.record, id=str(i), maker_name=maker, machine=machine).items() if v}, f"{i}.json")
        self.export(self.src, lists=(*LISTS, mine))
        self.assertEqual([json.loads((self.out / f"demo/{i}.jsonl").read_bytes())["device"]["modelIdentifier"] for i in range(len(cases))], [c[2] for c in cases])

    def test_a_name_given_at_home_never_goes_out(self):
        mine = self.root / "mine"
        mine.mkdir()
        (mine / "machines.jsonl").write_text(json.dumps(dict(id="Finch-desk", label="Desk", kind="Linux", also=["Maker X1"])) + "\n", encoding="utf-8")
        laptop = next(x for x in map(json.loads, (HERE / "lists/machines.jsonl").read_text(encoding="utf-8").splitlines()) if x["kind"] == "Windows")
        for i, (maker, name) in enumerate((("Stealth 16 AI+ B3WI", laptop["id"]), ("Maker X1", "Maker X1"), (None, None))):
            with self.subTest(maker=maker):
                record = dict(self.record, id="r", machine="Finch-desk", kind=None, system="OtherOS 1", maker_name=maker)
                self.put({k: v for k, v in record.items() if v})
                said = self.export(self.src, out=self.root / str(i), lists=(*LISTS, mine))
                files = contents(self.root / str(i) / "demo")
                self.assertEqual([f for f, data in files.items() if b"Finch" in data], [])
                row = json.loads(files["5.jsonl"])
                self.assertEqual((row["device"].get("modelIdentifier"), row["conditions"]["next"]["launch"].get("machine")), (name, name))
                self.assertEqual(row["platform"], "linux")      # the line at home still tells the kind
                self.assertEqual("written without a machine" in said and "5.json" in said, name is None)
                self.assertNotIn("Finch", said)

    def test_a_place_of_this_computer_is_only_its_last_name(self):
        root = str(HERE.parent)
        words = {"/dev/shm/x/y.litertlm": "…/y.litertlm", "--model=/mnt/My Disk/z.gguf": "--model=…/z.gguf", "-L/opt/own/lib/": "-L…/lib",
                 "D:\\Own Files\\a\\w.gguf": "…/w.gguf", "\\\\server\\share\\v.gguf": "…/v.gguf", "D:/own/u.gguf": "…/u.gguf",
                 '{"cache":"/srv/own/c"}': '{"cache":"…/c"}', root + "/cache/program/tool": "cache/program/tool",
                 "~/.cache/hub/a.gguf": "~/.cache/hub/a.gguf", "/data/local/tmp/edge-llm-bench/a.gguf": "/data/local/tmp/edge-llm-bench/a.gguf",
                 "/data/local/tmp/a:/srv/own/b": "/data/local/tmp/a:…/b", "cache/releases/tool": "cache/releases/tool",
                 "https://example.com/a/b": "https://example.com/a/b", "org/model": "org/model", "/no_think What is 1/2?": "/no_think What is 1/2?"}
        reply = "Look in /usr/share/doc. "
        self.put(dict(self.record, command=list(words), file=dict(self.record["file"], path="/dev/shm/x/y.litertlm"),
                      notes=["no /mnt/My Disk/other.log beside /srv/own/q.txt: 3 / 4"], reply=reply + "/dev/shm/x/y.litertlm"))
        self.put(dict(self.record, id="bad", broken="cannot read /srv/own/q.txt"), "6.json")
        before = contents(self.src)
        # a checkout can lie below the home folder, and a record with that folder's name stops the export: here home is another one
        with patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root)):
            self.export(self.src)
        self.assertEqual(contents(self.src), before)
        row = json.loads((self.out / "demo/5.jsonl").read_bytes())
        launch = row["conditions"]["next"]["launch"]
        self.assertEqual(launch["command"], list(words.values()))
        self.assertEqual((launch["file"]["path"], launch["notes"]), ("…/y.litertlm", ["no …/other.log beside …/q.txt: 3 / 4"]))
        self.assertEqual((launch["reply"], row["outputSample"]), (reply + "…/y.litertlm",) * 2)
        self.assertEqual([x["why"] for x in json.loads((self.out / "demo/EXPORT.json").read_bytes())["left_out"]], ["cannot read …/q.txt"])

    def test_legacy_reader_finds_the_build(self):
        sys.path[:0] = [str(HERE), str(SCRIPTS)]
        from device_system import build_of
        from places import system_text
        cases = [("Windows", "Microsoft Windows 11 Home 10.0.26300.10251", "", "26300.10251"),
                 ("Windows", "Windows Server 2025 10.0.26100.1742", "", "26100.1742"), ("Windows", "Microsoft Windows 11 Home 10.0.26200", "", ""),
                 ("Linux", "6.8.0-155-generic", "#155-Ubuntu SMP PREEMPT_DYNAMIC", "#155-Ubuntu"),
                 ("Android", "16", "BP4A.251205.006/S942QOPS1AZH9", "BP4A.251205.006/S942QOPS1AZH9"), ("Android", "16", "", ""),
                 ("macOS", "Version 27.0 (Build 26A5416b)", "", "26A5416b"), ("iOS", "27.2", "24B5099f", "24B5099f")]
        for i, (name, version, build, _) in enumerate(cases):
            self.put(dict(self.record, id=str(i), system=system_text(name, version, build)), f"{i}.json")
        self.export(self.src)
        for i, (name, version, build, want) in enumerate(cases):
            device = json.loads((self.out / f"demo/{i}.jsonl").read_bytes())["device"]
            self.assertEqual((device["systemName"], build_of(device, str(self.root / "no/such/record"))), (name, want))
            # and the text of the exported record is the text of the new one
            self.assertEqual(system_text(name, device["systemVersion"], build_of(device)), system_text(name, version, build))

    def test_a_draft_model_never_passes_as_usual(self):
        self.put(dict(self.record, conditions={"draft": True}))
        (self.root / "usuals.jsonl").write_bytes(b'{"runtime":"*","machine":"*","fact":"draft","usual":true}\n')
        self.export(self.src, lists=(*LISTS, self.root))
        manifest = json.loads((self.out / "demo/EXPORT.json").read_bytes())
        self.assertEqual([e["why"] for e in manifest["left_out"]], ["this form has no place for: draft"])

    def test_a_reply_never_breaks_a_line(self):
        self.put(dict(self.record, reply="a\u2028b\u2029c\x85d"))
        self.export(self.src)
        lines = (self.out / "demo/5.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(x)["outputSample"] for x in lines], ["a\u2028b\u2029c\x85d"])

    def test_one_bad_launch_does_not_stop_the_others(self):
        self.put(self.record)
        self.put(dict(self.record, id="bad", broken="no start", passes=None), "6.json")
        both = [dict(self.record["passes"][0], values={"decode_tps": {"v": 2, "how": "timed"},
                                                       "ttft_ms": {"v": float("nan"), "how": "timed"}})]
        self.put(dict(self.record, id="half", passes=both, file=dict(self.record["file"], revision="")), "7.json")
        self.export(self.src)
        row = json.loads((self.out / "demo/7.jsonl").read_bytes())
        self.assertNotIn("firstTokenLatencyMS", row["metrics"])
        self.assertNotIn("modelRevision", row)
        self.assertEqual(sorted(json.loads((self.out / "demo/EXPORT.json").read_bytes())["files"]), ["5.jsonl", "7.jsonl"])

    def test_occupied_output_is_unchanged(self):
        self.out.write_bytes(b"occupied")
        before = contents(self.root)
        self.export(code=2)
        self.assertEqual(contents(self.root), before)
        self.out.unlink()
        (self.out / "demo").mkdir(parents=True)
        before = contents(self.root)
        self.export(code=2)
        self.assertEqual(contents(self.root), before)

    def test_bad_inputs_leave_nothing(self):
        self.put({"form": 2})
        self.export(self.src, code=2)
        self.assertFalse(self.out.exists())
        self.put(self.record)
        for change in ({"set": "other", "id": "other"}, {"broken": "still a duplicate"},
                       {"id": "other", "passes": self.record["passes"] * 2},
                       {"id": "other", "broken": "bad", "command": [str(Path.home() / "x")]}):
            self.put({**self.record, **change}, "99.json")
            self.export(self.src, code=2)
            self.assertFalse(self.out.exists())
        (self.src / "99.json").write_bytes(b'{"form":1')
        self.export(self.src, code=2)
        self.assertFalse(self.out.exists())
        for name in (".hidden", ".."):
            self.put(dict(self.record, set=name))
            self.put({"form": 2}, "99.json")
            self.export(self.src, code=2)
        self.put(dict(self.record, set="../escape"))
        self.put({"form": 2}, "99.json")
        self.export(self.src, code=2)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "escape").exists())

    def test_columns_and_precedence(self):
        self.put(dict(self.record, conditions={"kernel": "special", "tune": 7, "system": "ok"}))
        self.put(dict(self.record, id="other", start=None, file=None, conditions={"draft": True}), "11.json")
        self.put(dict(self.record, id="third", conditions={"tune": 7, "strange": False, "z": 1}), "9.json")
        (self.root / "facts.jsonl").write_bytes(b'{"id":"tune","label":"Tune","apart":true}\n')
        (self.root / "usuals.jsonl").write_bytes(
            b'{"runtime":"core-ai","machine":"tablet","fact":"tune","usual":7}\n')
        self.export(self.src, lists=(*LISTS, self.root))
        manifest = json.loads((self.out / "demo/EXPORT.json").read_bytes())
        self.assertEqual([e["why"] for e in manifest["left_out"]], [
            "this form has no place for: kernel", "this form has no place for: strange, z",
            "the record does not say its start"])
        self.assertEqual(manifest["written"], 0)

    def test_mixed_passes(self):
        def trial(n, value, **extra):
            return dict(n=n, counts=True, role="later", values=dict(decode_tps={"how": "timed", "v": value}, **extra))
        passes = [trial(7, None, prefill_tps={"how": "timed", "v": 8}), trial(5, 0), trial(4, True),
                  trial(6, float("inf")), trial(8, float("nan")),
                  trial(3, 2, ttft_ms={"how": "estimate", "v": 10}), trial(2, -1)]
        self.put(dict(self.record, passes=passes, system="macOS 15", context=None))
        self.export(self.src)
        rows = list(map(json.loads, (self.out / "demo/5.jsonl").read_bytes().splitlines()))
        self.assertEqual([d["id"] for d in rows], ["demo/5#3", "demo/5#7"])
        self.assertNotIn("firstTokenLatencyMS", rows[0]["metrics"])
        self.assertNotIn("decodeTokensPerSecond", rows[1]["metrics"])
        self.assertEqual(rows[0]["platform"], "mac")
        self.assertNotIn("outputSample", rows[0])
        self.assertNotIn("contextTokens", rows[0]["conditions"])
        manifest = json.loads((self.out / "demo/EXPORT.json").read_bytes())
        self.assertEqual([e["pass"] for e in manifest["left_out"]], [2, 4, 5, 6, 8])
        self.assertIn("values.ttft_ms", manifest["under_next"])

    def test_name_overlay_and_sample(self):
        self.put(dict(self.record, reply="猫" * 201, file={"name": "f", "mark": "rev:a@1"}))
        path = self.root / "today_names.jsonl"
        line = b'{"id":"core-ai ios npu","runtime":"core-ai","processor":"npu","platform":"ios","name":"custom"}\n'
        path.write_bytes(line * 2)
        lists = (*LISTS, self.root)
        self.assertIn("today_names.jsonl:2", self.export(self.src, lists=lists, code=2))
        self.assertFalse(self.out.exists())
        path.write_bytes(line)
        self.export(self.src, lists=lists)
        row = json.loads((self.out / "demo/5.jsonl").read_bytes())
        self.assertEqual(row["runtime"], "custom")
        self.assertEqual(row["outputSample"], "猫" * 200)
        self.assertNotIn("sha256", row["model"])

    def test_each_pass_goes_out_with_its_own_reply(self):
        """Of a launch with several replies: the reply of the pass, or none where the program showed none, and the number of the last pass."""
        one = self.record["passes"][0]
        passes = [dict(one, n=n, role="later" if n > 1 else "first", reply=None if n == 3 else f"reply {n}") for n in range(1, 6)]
        passes[4].update(counts=False, wanted=False, why="Not counted by plan")
        self.put(dict(self.record, passes=passes, reply="reply 1"))
        self.export(self.src)
        rows = list(map(json.loads, (self.out / "demo/5.jsonl").read_bytes().splitlines()))
        self.assertEqual([(d["conditions"]["iterationIndex"], d["conditions"]["countedPass"], d.get("outputSample")) for d in rows],
                         [(1, 5, "reply 1"), (2, 5, "reply 2"), (3, 5, None), (4, 5, "reply 4")])
        self.assertEqual(json.loads((self.out / "demo/EXPORT.json").read_bytes())["left_out"],
                         [{"source": "5.json", "pass": 5, "why": "Not counted by plan"}])

    def test_one_counted_in_many(self):
        first = dict(n=1, counts=False, role="first", why="not counted", values={})
        second = dict(self.record["passes"][0], n=2, role="later")
        self.put(dict(self.record, passes=[first, second], system="OtherOS 1.2"))
        self.put({"form": 2}, "1.json")
        (self.src / "plan.json").write_bytes(b"ignored")
        self.export(self.src)
        row = json.loads((self.out / "demo/5.jsonl").read_bytes())
        self.assertEqual(row["platform"], "OtherOS")
        self.assertEqual(row["conditions"]["countedPass"], 2)      # the launch's last pass, also where another one is not here
        self.assertNotIn("outputSample", row)
        manifest = json.loads((self.out / "demo/EXPORT.json").read_bytes())
        self.assertEqual(manifest["left_out"], [{"source": "5.json", "pass": 1, "why": "not counted"}])


if __name__ == "__main__":
    unittest.main()
