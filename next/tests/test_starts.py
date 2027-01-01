"""How a start is called, what its system is, who says that it built a cache, and which files are records at all."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.read import read
from next.check.records import TEST_SYSTEM
from next.read.measure import BUILT_LOG, BUILT_MARK, NO_LOG, NOT_BUILT, NOT_MARKED
from next.read.numbers import CACHED
from next.tests.test_read import modern, record

READ = '''import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2] + "/scripts"]
from next.read import read
print(json.dumps(read(sys.argv[3], {})))'''


class Starts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raw = Path(tmp.name) / "results/raw"

    def put(self, name, *rows):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    def read(self, lists={}):
        return read(self.raw.parents[1], lists)

    def test_the_file_names_the_start(self):
        for name in ("set/a.jsonl", "set/a.jsonl.attempt1", "set/b.json"):
            self.put(name, record(id=name))
        self.assertEqual([x["id"] for x in self.read()[0]], ["set/a", "set/a.jsonl.attempt1", "set/b"])

    def test_later_starts_of_one_file_have_a_number(self):
        starts = [record(id=f"r{n}", timestamp=f"2026-03-03T11:{n:02}:00Z", runtime=f"one{n}") for n in range(11)]
        self.put("set/a.jsonl", *starts)
        launches, inputs = self.read()
        self.assertEqual({x["runtime"]: x["id"] for x in launches},
                         {f"one{n}": "set/a" + (f"#{n + 1}" if n else "") for n in range(11)})
        self.assertEqual([e["to"] for e in inputs], [["set/a" + (f"#{n + 1}" if n else "")] for n in range(11)])

    def test_two_endings_of_one_name(self):
        self.put("set/a.json", record(id="1"))
        self.put("set/a.jsonl", record(id="2", timestamp="2026-03-03T12:00:00Z"))
        launches, inputs = self.read()
        self.assertEqual(len({x["id"] for x in launches}), 2)
        self.assertEqual({t for e in inputs for t in e["to"]}, {x["id"] for x in launches})

    def test_one_start_in_two_files(self):
        def reply(n):
            x = record(id=f"r{n}", device=dict(systemName="Android", modelIdentifier="SM-S942Q", systemVersion="16"))
            x["conditions"].update(launchID="one", passNumber=n, countedPass=2)
            return x
        self.put("set/app-path-android/x_iter2.json", reply(1))        # the order of the names is not the order of the replies
        self.put("set/app-path-android/x_iter1.json", reply(2))
        launches, inputs = self.read()
        self.assertEqual({x["id"] for x in launches}, {"set/app-path-android/x_iter1", "set/app-path-android/x_iter1#first"})
        for x in launches:
            self.assertEqual(x["source"], ["set/app-path-android/x_iter1.json", "set/app-path-android/x_iter2.json"])
            self.assertEqual([p["n"] for p in x["passes"]], [1, 2])
        self.assertEqual([e["to"] for e in inputs], [["set/app-path-android/x_iter1", "set/app-path-android/x_iter1#first"]] * 2)

    def test_a_new_record_is_called_by_its_file(self):
        self.put("set/0001.json", modern(id="elsewhere/7"))
        x, = self.read()[0]
        self.assertEqual((x["id"], x["details"]["id"]), ("set/0001", "elsewhere/7"))

    def test_a_list_of_passes_makes_a_new_record(self):
        self.put("set/0001.json", modern(id="set/0001"))
        self.put("set/plan.json", {"form": 2, "rows": []})
        self.put("set/events.jsonl", {"what": "began", "launch": 1}, {"what": "ended", "launch": 1})
        self.put("out/EXPORT.json", {"form": 1, "passes": 2, "left_out": []})
        self.assertEqual([(e["source"], e["went"]) for e in self.read()[1]], [("out/EXPORT.json", "left-out"), ("set/0001.json", "number")])
        self.put("set/0002.json", {"form": 1, "passes": 2})        # neither a record nor a file that a set is known to hold
        self.assertEqual([(e["source"], e["went"]) for e in self.read()[1]], [("out/EXPORT.json", "left-out"), ("set/0001.json", "number"), ("set/0002.json", "unreadable")])

    def test_one_wording_of_a_system(self):
        for name, version, build, wanted in (
                ("macOS", "Version 27.0 (Build 26A428)", None, "macOS 27.0 (26A428)"),
                ("iOS", "18.3.2", None, "iOS 18.3.2"),
                ("iOS", "27.0 (24A437)", None, "iOS 27.0 (24A437)"),
                ("Android", "16", "BP4A.251205.006/S942QOPS1AZH9", "Android 16 (BP4A.251205.006/S942QOPS1AZH9)"),
                ("Android", "16", None, "Android 16"),
                ("Windows", "Microsoft Windows 11 Home 10.0.26300.10251", None, "Windows 11 (26300.10251)"),
                ("Windows", "Microsoft Windows 11 Home 10.0.26200", None, "Windows 11"),
                ("Linux", "6.8.0-155-generic", "#155-Ubuntu SMP PREEMPT_DYNAMIC Wed Dec  2 12:32:28 UTC 2026", "Linux 6.8.0-155-generic (#155-Ubuntu)")):
            with self.subTest(wanted):
                device = dict(modelIdentifier="one", systemName=name, systemVersion=version, **({"systemBuild": build} if build else {}))
                self.put("set/a.jsonl", record(device=device))
                self.assertEqual(self.read()[0][0]["system"], wanted)

    def test_system_build_location_matches_legacy_reader(self):
        phone = dict(modelIdentifier="iPhone19,2", systemName="iOS", systemVersion="27.2")
        self.put("set/device-jsonl/a.jsonl", record(device=phone))
        (self.raw / "set/session_provenance.txt").write_text("osBuildUpdate: 24B91020\n", encoding="utf-8")
        x, = self.read()[0]
        self.assertEqual((x["system"], x["known"]["system"]), ("iOS 27.2 (24B91020)", "list"))
        self.put("other/device-jsonl/a.jsonl", record(id="second", device=phone))
        (self.raw / "other/session_provenance.txt").write_text("osBuildUpdate: 24B5099f\n", encoding="utf-8")
        self.assertEqual([r["why"] for r in self.read()[1] if r["source"].startswith("other/")], [TEST_SYSTEM])
        # The fingerprint of a rented phone is not read, and no record borrows the build of another one.
        lab = dict(modelIdentifier="SM-S942Q", systemName="Android", systemVersion="16", ddp={"buildFingerprint": "a/b/c:16/BP4A/X:user/k"})
        self.put("set/device-jsonl/a.jsonl", record(id="1", device=lab), record(id="2", runtime="two", device=dict(lab, systemBuild="X")))
        self.assertEqual({x["system"] for x in self.read()[0]}, {"Android 16", "Android 16 (X)"})

    def test_a_missing_build_comes_from_this_set_or_the_second_system_field(self):
        ipad = dict(modelIdentifier="iPad99,1", systemName="iPadOS", systemVersion="27.1")
        mac = dict(modelIdentifier="Mac16,9", systemName="macOS", systemVersion="27.0")
        self.put("mixed/device-jsonl/a.jsonl", record(id="tablet", device=ipad),
                 modern(id="phone", system="iOS 27.1"), modern(id="named", system="iOS 27.1 (24A437)"),
                 modern(id="mixed evidence", system="iOS 27.1", way={"system":"iOS 27.1 (24A437)"}))
        (self.raw / "mixed/session_provenance.txt").write_text("osBuildUpdate=24A437\nOS Build Update: 24B5099f\n")
        self.put("early/a.json", record(id="early", device=dict(mac, systemVersion="27.1")))
        (self.raw / "early/session_provenance.txt").write_text("BuildVersion:\t26A5406e\n")
        self.put("late/a.jsonl", record(id="late", device=mac),
                 modern(id="also late", machine="Mac16,9", system="27.0"))
        (self.raw / "late/session_provenance.txt").write_text("BuildVersion: 26A428\n")
        self.put("other/a.jsonl", modern(id="way", system="", way={"system":"macOS 27.1 (26A5406e)"}),
                 modern(id="released", machine="Mac16,9", system="macOS 27.0", way={"system":"27.0 (26A428)"}),
                 record(id="other", device=ipad))
        self.put("build/a.jsonl", modern(id="build", system="", way={"system":"26C91"}))
        launches, entries = self.read()
        self.assertEqual({e["record"] or e["source"] for e in entries if e["why"] == TEST_SYSTEM},
                         {"tablet", "phone", "early/a.json", "way", "mixed evidence"})
        self.assertEqual({x["records"][0]["record"]: x["system"] for x in launches}, {
            "late": "macOS 27.0 (26A428)", "also late": "27.0 (26A428)", "named": "iOS 27.1 (24A437)",
            "released": "macOS 27.0 (26A428)", "other": "iPadOS 27.1", "build": "26C91"})

    def test_notes_only_supply_a_build_for_the_recorded_version(self):
        from next.check.plain import launches_on_test_systems
        phone = dict(modelIdentifier="iPhone19,2", systemName="iOS")
        old = "OS Build Update: 24A437\nOS Version: 27.0\n"
        new = "osBuildUpdate=24B5099f\nosVersionNumber=27.2\n"
        for folder, version, notes in (("old", "27.2", old), ("new", "27.0", new), ("both", "27.0", old + new)):
            self.put(folder + "/device-jsonl/a.json", record(id=folder, schemaVersion=1, device=dict(phone, systemVersion=version)))
            (self.raw / folder / "session_provenance.txt").write_text(notes)
        self.put("mac/device-jsonl/a.json", modern(machine="Mac16,9", system="macOS 27.0"))
        (self.raw / "mac/session_provenance.txt").write_text("ProductVersion: 27.1\nBuildVersion: 26A428")
        with self.subTest("reader"):
            launches, entries = self.read()
            self.assertEqual({x["set"]: x["system"] for x in launches},
                             {"new": "iOS 27.0", "both": "iOS 27.0 (24A437)"})
            self.assertEqual({e["set"] for e in entries if e["why"] == TEST_SYSTEM}, {"old", "mac"})
            self.assertEqual(next(x["way"]["system"] for x in launches if x["set"] == "new"), "unknown")
        with self.subTest("check"):
            xs = [dict(source=[name + "/device-jsonl/a.json"], machine="Mac16,9" if name == "mac" else "iPhone19,2")
                  for name in ("old", "new", "mac", "both")]
            self.assertEqual(list(launches_on_test_systems(xs, {"": self.raw}, {})), [xs[0], xs[2]])

    def test_both_readings_require_the_systems_file_but_allow_an_empty_one(self):
        from next import read_lists
        from next.check.plain import launches_on_test_systems
        self.put("set/a.json", modern(system="iOS 27.0 (24A437)"))
        path = self.raw.parents[1] / "methodology/device-systems.tsv"
        path.parent.mkdir()
        with patch.object(read_lists, "_HERE", path.parents[1] / "next"), patch.dict(os.environ, BENCH_SOURCE=""):
            with self.subTest("reader"), self.assertRaisesRegex(FileNotFoundError, "device-systems.tsv"):
                self.read()
            with self.subTest("check"), self.assertRaisesRegex(FileNotFoundError, "device-systems.tsv"):
                list(launches_on_test_systems([dict(system="iOS 27.0 (24A437)")], None, {}))
            path.touch()
            launches, _ = self.read()
            self.assertEqual(len(launches), 1)
            self.assertEqual(list(launches_on_test_systems(launches, None, {})), [])

    def test_a_set_can_itself_be_the_records_folder(self):
        device = dict(modelIdentifier="iPhone99,1", systemName="iOS", systemVersion="27.1")
        self.put("device-jsonl/a.jsonl", record(id="unnamed", device=device),
                 record(id="named", device=dict(device, systemBuild="24A437")))
        (self.raw / "session_provenance.txt").write_text("OS Build Update: 24A437\nosBuildUpdate=20A4299v\n")
        launches, entries = self.read()
        self.assertEqual([x["system"] for x in launches], ["iOS 27.1 (24A437)"])
        self.assertEqual(entries[0]["why"], TEST_SYSTEM)

    def test_root_notes_cannot_decide_the_build_of_another_set(self):
        self.put("other/device-jsonl/a.jsonl", modern(id="old", system="iOS 18.3.2"),
                 modern(id="unknown", machine="iPhone19,2", system="iOS 27.2"))
        for build in ("24B5099f", "24A437"):
            with self.subTest(build=build):
                (self.raw / "session_provenance.txt").write_text("OS Build Update: " + build)
                launches, entries = self.read()
                self.assertEqual([x["system"] for x in launches], ["iOS 18.3.2"])
                self.assertEqual([(e["record"], e["why"]) for e in entries if not e["to"]],
                                 [("unknown", TEST_SYSTEM)])

    def test_nested_captures_take_the_nearest_notes(self):
        phone = dict(modelIdentifier="iPhone19,2", systemName="iOS", systemVersion="27.3")
        for name, build in (("batch", "24A437"), ("batch/fresh", "24B5099f")):
            self.put(name + "/device-jsonl/a.jsonl", record(id=name, device=phone),
                     modern(id=name + "-new", system="iOS 27.3"))
            (self.raw / name / "session_provenance.txt").write_text("OS Build Update: " + build)
        launches, entries = self.read()
        self.assertEqual([x["system"] for x in launches], ["iOS 27.3 (24A437)"] * 2)
        self.assertEqual([(e["record"], e["why"]) for e in entries if not e["to"]],
                         [("batch/fresh", TEST_SYSTEM), ("batch/fresh-new", TEST_SYSTEM)])

    def test_a_mac_kind_and_both_legacy_version_fields_identify_tests(self):
        device = dict(systemName="macOS", modelIdentifier="Studio",
                      systemVersion="Version 27.0 (Build 26A5416b)", systemBuild="26A428")
        older = device.copy()
        older["osVersion"] = older.pop("systemVersion")
        self.put("set/a.jsonl", modern(id="named", machine="Studio", kind="Mac", system="Darwin 27.0.0"),
                 record(id="embedded", device=device), record(id="older", device=older),
                 record(id="released", device=dict(device, systemVersion="27.0")))
        (self.raw / "set/session_provenance.txt").write_text("BuildVersion: 26A5406e")
        launches, entries = self.read()
        self.assertEqual([x["system"] for x in launches], ["macOS 27.0 (26A428)"])
        self.assertEqual([e["record"] for e in entries if e["why"] == TEST_SYSTEM], ["named", "embedded", "older"])

    def test_only_the_released_system_can_set_the_day(self):
        device = dict(modelIdentifier="one", systemName="macOS", systemVersion="Version 27.0 (Build 26A5416b)")
        self.put("example/a.jsonl", record(id="embedded", device=device),
                 record(id="separate", device=dict(device, systemVersion="27.0", systemBuild="26A5406e")),
                 modern(id="new", machine="one", system="iOS 27.0 (24A5418b)"),
                 modern(id="future", machine="one", system="Other 33Z5000x"),
                 modern(id="kept", machine="one", system="macOS 27.0 (26C91)", start="2026-03-05T16:00:00Z"))
        launches, entries = self.read()
        self.assertEqual([(x["system"], x["day"]) for x in launches], [("macOS 27.0 (26C91)", "2026-03-05")])
        self.assertEqual([(e["went"], e["why"], e["to"]) for e in entries[:-1]], [("left-out", TEST_SYSTEM, [])] * 4)
        self.assertTrue(entries[-1]["to"])

    def test_only_a_whole_build_in_the_system_counts(self):
        builds = ["24B91020", "24A437", "26A428", "26C91", "24B5099", "24b5099f",
                  "24B5099F", "24B5099ff", "124B5099f", "24B55099f"]
        tests = ["20A4299v", "24B4099f", "24B0000a", "26A9999z"]
        self.put("a.jsonl", *(modern(id=b, system=f"iOS 27.2 ({b})", release="24B5099f") for b in builds + tests))
        launches, entries = self.read()
        self.assertEqual([e["record"] for e in entries if e["why"] == TEST_SYSTEM], tests)
        self.assertEqual(len(launches), len(builds))

    def test_an_unknown_build_is_not_proof_of_a_test(self):
        from next import read as reader
        self.put("set/a.json", modern(machine="iPhone19,2", system="iOS 27.2"))
        launches, (entry,) = self.read()
        self.assertEqual(launches, [])
        self.assertEqual(entry["why"], TEST_SYSTEM)
        self.assertEqual(entry["why"], reader.TEST_SYSTEM)
        self.assertTrue(entry["why"].endswith(", or not known to be a released one."))

    def test_any_test_build_for_the_machine_and_version_rules_out_an_unnamed_build(self):
        phone = dict(modelIdentifier="iPhone19,2", systemName="iOS", systemVersion="27.2")
        self.put("example/a.jsonl",
                 record(id="first", timestamp="2026-10-06T01:00:00Z", device=phone),
                 modern(id="last", machine="iPhone19,2", start="2026-12-31T23:00:00Z", system="iOS 27.2"),
                 record(id="before", timestamp="2026-10-05T23:00:00Z", device=phone),
                 record(id="other version", timestamp="2026-10-06T01:00:00Z", device=dict(phone, systemVersion="27.0")),
                 modern(id="cloud", machine="iPhone17,1", system="iOS 18.3.2"),
                 modern(id="other device", machine="other", start="2026-12-31T23:00:00Z", system="iOS 27.2"),
                 modern(id="named", machine="iPhone19,2", start="2026-12-31T23:00:00Z", system="iOS 27.2 (24B91020)"))
        launches, entries = self.read()
        self.assertEqual({e["record"] for e in entries if e["why"] == TEST_SYSTEM}, {"first", "last", "before"})
        self.assertEqual(len(launches), 4)

    def test_the_system_list_can_use_the_short_name_of_a_cloud_phone(self):
        from next import read_lists
        tables = read_lists.read()
        self.put("example/a.json", modern(machine="iPhone17,1", system="iOS 18.3.2"))
        self.assertEqual(len(self.read(tables)[0]), 1)
        root = self.raw.parents[1]
        path = root / "methodology/device-systems.tsv"
        path.parent.mkdir()
        path.write_text("platform\tdevice\tfirst_day\tlast_day\tos_version\tos_build\n"
                        "ios\tiPhone17,1\t2026-03-03\t2026-03-03\t18.3.2\t20A4299v\n")
        with patch.object(read_lists, "_HERE", root / "next"):
            self.assertEqual(self.read(tables)[1][0]["why"], TEST_SYSTEM)

    def test_a_version_alone_needs_no_clock_or_system_name(self):
        for folder in ("2026-09-08-mac", "other"):
            self.put(folder + "/a.jsonl",
                     *(modern(id=folder + system, set=folder, machine="Mac16,9", system=system, start=None, day=None)
                       for system in ("27.0", "macOS 27.0")),
                     record(id=folder, timestamp=None, device=dict(modelIdentifier="Mac16,9", systemVersion="27.0")))
        self.put("other/b.json", modern(machine="Mac16,9", set="other", system="macOS 27.0 (26A428)"))
        launches, entries = self.read()
        self.assertEqual(sum(e["why"] == TEST_SYSTEM for e in entries), 6)
        self.assertEqual(len(launches), 1)

    def test_a_home_in_an_id_costs_only_its_record(self):
        from next import make
        out = self.raw.parents[1] / "page"
        old = json.loads((Path(__file__).parent / "fixtures/two_macs/mac.json").read_bytes())[0]
        new = modern(file=dict(name="one", mark="name:one"))
        for name, good in (("old", old), ("new", new)):
            self.put(name + "/a.jsonl", dict(good, id="/Users/ada/" + name), good,
                     dict(good, id="/home/ada/" + name, system="iOS 27.1 (24B5099f)",
                          device=dict(systemName="iOS", modelIdentifier="test", systemBuild="24B5099f")))
        self.assertNotIn("ada/", json.dumps(self.read()))
        self.assertEqual(make.main(["--records", str(self.raw), "--out", str(out)]), 0)
        entries = json.loads((out / "inputs.json").read_bytes())
        self.assertNotIn("ada/", json.dumps(entries))
        self.assertEqual([e["went"] for e in entries], ["left-out", "number", "left-out"] * 2)
        self.assertEqual(len({(e["source"], e["record"]) for e in entries}), 6)

    def test_home_in_a_record_key_cannot_collide_with_a_position(self):
        self.put("example/a.json", {r"C:\Users\ada\one": modern(id="bad"), "item:1": modern(id="good")})
        launches, entries = self.read()
        self.assertEqual(len(launches), 1)
        self.assertEqual([e["went"] for e in entries], ["left-out", "number"])
        self.assertNotEqual(entries[0]["record"], entries[1]["record"])
        self.assertNotIn("ada", json.dumps(entries))

    def test_private_starts_cannot_date_or_name_a_machine_for_another_record(self):
        self.put("example/a.jsonl",
                 modern(id="early", kind="Early", start="2026-08-31T14:00:00Z", way={"sampler":"serial: hidden"}),
                 modern(id="good", kind="Good", start="2026-09-08T14:00:00Z"),
                 modern(id="late", kind="Late", start="2026-09-09T14:00:00Z", runtime="serial: hidden"),
                 modern(id="else", machine="secret machine", start="2026-08-30T14:00:00Z", observed_settings={"x":"s/n: hidden"}))
        self.put("example/app-path-new/b.json", record(id="old", timestamp=None))
        launches, entries = self.read()
        self.assertEqual(sum(e["went"] == "left-out" for e in entries), 4)
        self.assertEqual({(x["machine"], x["day"], x.get("began")) for x in launches},
                         {("new", "2026-09-08", "2026-09-08"), ("new-machine", None, None)})
        self.assertEqual({x["machine"]:x["kind"] for x in launches}, {"new":"Good", "new-machine":"New OS"})

    def test_both_phones_return_with_a_released_build(self):
        from next import read_lists
        from next.choose import choose
        phones = {"iPhone18,1", "iPhone19,2"}
        self.put("example/a.jsonl", *(modern(id=m, machine=m, system="iOS 27.2 (24B91020)") for m in sorted(phones)))
        lists = read_lists.read()
        for m in phones:        # whether the list hides them for now is another matter
            lists["machines"][m].pop("public", None)
        view, _, _ = choose(self.read(lists)[0], lists)
        self.assertEqual({r["machine"] for r in view["rows"]}, phones)

    def test_one_count_per_machine_across_folders(self):
        from next import make, read_lists
        machines = ["Mac16,9", "Mac17,14", "Mac16,9"]
        receipts = [dict(machine=m, set=str(i), source=f"{i}/a.json", went="left-out", why=TEST_SYSTEM, to=[])
                    for i, m in enumerate(machines)]
        lines = make.receipts([], receipts, read_lists.read(), {})
        self.assertEqual(len(lines), 2)
        self.assertEqual({e["machine"]: e["what"].rpartition(", ")[2] for e in lines}, {"Mac16,9": "2 records", "Mac17,14": "1 record"})
        self.assertEqual({e["launches"] for e in lines}, {0})

    def test_page_offers_only_machines_with_results(self):
        from next import make
        out = self.raw.parents[1] / "page"
        seed = json.loads((Path(__file__).parent / "fixtures/two_macs/mac.json").read_bytes())[0]
        self.put("released/a.jsonl", seed)
        seed["device"].update(modelIdentifier="Mac17,14", systemVersion="Version 27.0 (Build 26A5416b)")
        self.put("early/b.jsonl", dict(seed, id="early"))
        self.put("early/c.json", modern(machine="Unlisted", system="iOS 27.2 (24B5099f)"))
        self.assertEqual(make.main(["--records", str(self.raw), "--out", str(out)]), 0)
        view = json.loads((out / "view.json").read_bytes())
        self.assertEqual({r["machine"] for r in view["rows"]}, {"Mac16,9"})
        self.assertTrue((out / "index.html").is_file())
        if node := os.environ.get("NODE") or shutil.which("node"):
            page = Path(__file__).resolve().parents[1] / "page/page.js"
            script = 'console.log(require(process.argv[1]).readAddress(require(process.argv[2]), "#machine=Mac17%2C14").machine)'
            chosen = subprocess.check_output([node, "-e", script, str(page), str(out / "view.json")], text=True)
            self.assertEqual(chosen.strip(), "Mac16,9")

    def test_one_start_in_two_spellings(self):
        for n, when in ((1, "2026-12-29T13:00:00Z"), (2, "2026-12-29T13:00:00")):
            x = record(id=f"r{n}", timestamp=when, device=dict(systemName="Android", modelIdentifier="SM-S942Q", systemVersion="16"))
            x["conditions"].update(passNumber=n, countedPass=2)
            self.put(f"set/app-path-android/x_iter{n}.json", x)
        launches, _ = self.read()
        self.assertEqual([len(x["source"]) for x in launches], [2, 2])

    def beside_it(self, x):
        """A second launch of the same number, which loaded the cache."""
        (self.raw / "set/app-path-android/loaded.log").write_text("XNNPack weight cache loaded from a\n", encoding="utf-8")
        return dict(x, id="b", timestamp="2026-03-03T11:10:00.1+0530", metrics=dict(x["metrics"], firstEver=False), provenance={"rawLog": "loaded.log"})

    def test_a_number_whose_launches_all_built_the_cache(self):
        x = record(schemaVersion=1, runtime="litert-lm-cpu", provenance={"rawLog": "0.log"},
                   device=dict(systemName="Android", modelIdentifier="SM-S942Q", systemVersion="16"))
        x["conditions"] = {"contextTokens": 2048}
        self.put("set/app-path-android/a.json", x)
        (self.raw / "set/app-path-android/0.log").write_text("XNNPack weight cache build for a\n", encoding="utf-8")
        a, = self.read()[0]
        self.assertEqual((a["broken"], CACHED in a["asides"], [p["counts"] for p in a["passes"]]), (None, True, [True]))
        self.put("set/app-path-android/b.json", self.beside_it(x))
        self.assertEqual([(a["broken"], CACHED in a["asides"]) for a in self.read()[0]], [("No pass of it counts: " + BUILT_LOG, False), (None, False)])

    def test_who_says_that_a_cache_was_built(self):
        built, loaded, silent = "XNNPack weight cache build for a", "XNNPack weight cache loaded from a", "nothing of it"
        counted = "The launch counts"
        for n, (marked, log, wanted, note) in enumerate(((True, loaded, counted, NOT_BUILT), (False, built, BUILT_LOG, NOT_MARKED), (None, built, BUILT_LOG, None),
                                          (True, built, BUILT_LOG, None), (True, silent, BUILT_MARK, None), (True, None, BUILT_MARK, NO_LOG),
                                          (False, loaded, counted, None), (False, None, counted, NO_LOG))):
            with self.subTest(marked=marked, log=log):
                x = record(schemaVersion=1, runtime="litert-lm-cpu", provenance={"rawLog": f"{n}.log"},
                           device=dict(systemName="Android", modelIdentifier="SM-S942Q", systemVersion="16"))
                x["conditions"] = {"contextTokens": 2048}
                if marked is not None:
                    x["metrics"]["firstEver"] = marked
                self.put("set/app-path-android/a.json", x)
                if log:
                    (self.raw / f"set/app-path-android/{n}.log").write_text(log + "\n", encoding="utf-8")
                self.put("set/app-path-android/b.json", self.beside_it(x))
                a, _ = self.read()[0]
                self.assertEqual(a["broken"], None if wanted == counted else "No pass of it counts: " + wanted)
                self.assertEqual([n for n in a["notes"] if n in (NO_LOG, NOT_BUILT, NOT_MARKED)], [note] if note else [])

    def test_a_draft_model_inside_the_file(self):
        x = record()
        x["model"]["sha256"] = "a" * 64
        x["conditions"].update(speculativeDecoding=True, drafter={"where": "inside", "mode": "on", "guessedTokens": 7})
        self.put("set/a.jsonl", x)
        a, = self.read()[0]
        self.assertIsNone(a["broken"])
        self.assertEqual(a["draft"], {"where": "inside", "mark": "sha256:" + "a" * 64, "mode": "on"})
        self.assertEqual((a["file"]["mark"], a["conditions"]["draft"]), ("sha256:" + "a" * 64, True))

    def test_a_program_that_says_gpu_means_either(self):
        names = dict(runtimes=[dict(id="litert-lm", also={"litert-lm-gpu": "gpu", "litert-lm-gpu-igpu": "igpu"})])
        for asked, said, processor, broken in (("igpu", "gpu", "igpu", None), ("gpu", "gpu", "gpu", None), ("gpu", "cpu", "cpu", "ran on cpu, asked for gpu"),
                                               ("igpu", "cpu", "cpu", "ran on cpu, asked for igpu")):
            with self.subTest(asked=asked, said=said):
                x = record(runtime="litert-lm-gpu" + ("-igpu" if asked == "igpu" else ""))
                x["conditions"] = {"contextTokens": 2048, "backend": said}
                self.put("set/a.jsonl", x)
                a, = self.read(names)[0]
                self.assertEqual((a["processor"], a["broken"]), (processor, broken))

class WhereTheFolderLies(unittest.TestCase):
    """Check paths reported by the legacy scripts for records inside and outside the checkout."""
    def setUp(self):
        import build_summary
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.checkout = self.top / "checkout"
        self.checkout.mkdir()
        for part in Path(build_summary.ROOT).iterdir():
            if part.name not in ("results", "next", ".git", "mine", "a"):      # below these two the test writes sets of its own
                (self.checkout / part.name).symlink_to(part)

    def table(self, folder):
        """Two kinds of prompt in one cell, a set that its own check refused, and a console that shows a CPU run on the GPU."""
        def bench(i, **conditions):
            x = record(id=f"r{i}", schemaVersion="1.0", runtime="llama.cpp", timestamp=f"2026-03-03T1{i}:00:00Z", task="native-benchmark-1024x256",
                       device=dict(systemName="macOS", modelIdentifier="Mac16,9", systemVersion="27.0", systemBuild="26A1"))
            x["conditions"].update(processor="gpu", backend="gpu", **conditions)
            x["metrics"].update(promptTokenCount=1024, generatedTokenCount=256)
            return x
        log = f"{folder.relative_to(self.checkout) if folder.is_relative_to(self.checkout) else 'results/raw'}/2026-03-04-refused-mac/logs/c.txt"
        cpu = bench(3)
        cpu["runtime"], cpu["provenance"] = "llama.cpp-cpu", dict(rawLog=log)
        cpu["conditions"].update(processor="cpu", backend="cpu")
        for name, text in (("2026-03-03-one-mac/filled.jsonl", json.dumps(bench(1))),
                           ("2026-03-03-one-mac/text.jsonl", json.dumps(bench(2, nativePrompt="text"))),
                           ("2026-03-04-refused-mac/cpu.jsonl", json.dumps(cpu)),
                           ("2026-03-04-refused-mac/logs/c.txt", "load_tensors: Metal model buffer size = 12.5 MiB\n"),
                           ("2026-03-04-refused-mac/SESSION.json", json.dumps(dict(admitted=False)))):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        done = subprocess.run([sys.executable, "-B", "-c", READ, str(Path(__file__).resolve().parents[2]), str(self.checkout), str(folder)],
                              capture_output=True, text=True, env=dict(os.environ, BENCH_SOURCE=str(self.checkout)))
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return json.loads(done.stdout)

    def test_the_same_records_say_the_same_wherever_they_lie(self):
        outside = self.table(self.top / "elsewhere")
        said = {x["id"]: x["asides"] for x in outside[0]}
        self.assertIn("filled prompt", said["2026-03-03-one-mac/filled"])
        self.assertNotIn("filled prompt", said["2026-03-03-one-mac/text"])
        self.assertIn("set refused by its own check", said["2026-03-04-refused-mac/cpu"])
        self.assertTrue(all(x.get("way") for x in outside[0]))
        for place in ("mine/results", "a", "results/raw/of/my/own"):
            with self.subTest(place):
                self.assertEqual(self.table(self.checkout / place), outside)

    def test_a_folder_of_links_is_the_folder(self):
        from next.read.measure import one_folder
        folder, linked, other = (self.top / name for name in ("whole", "linked", "other"))
        for place in (folder, other):
            (place / "a-set-mac").mkdir(parents=True)
            (place / "a-set-mac/a.json").write_text("{}", encoding="utf-8")
        (linked / "a-set-mac").mkdir(parents=True)
        os.link(folder / "a-set-mac/a.json", linked / "a-set-mac/a.json")
        (self.top / "path").symlink_to(folder)
        self.assertEqual([one_folder(self.top / name, folder) for name in ("whole", "path", "linked", "other", "nowhere")], [True, True, True, False, False])


if __name__ == "__main__":
    unittest.main()
