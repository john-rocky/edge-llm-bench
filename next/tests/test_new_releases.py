"""A release check can leave out a note without leaving out a row."""
import json
import os
import sys
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import leave_out, make
from next.tests import test_left_out, test_two_macs as mac

GPU = dict(machine=mac.M4, processor="gpu", runtime="llama.cpp", release="b13368",
           since="2026-12-29", regular_since="2026-12-31", before="b13367")
CPU = dict(GPU, processor="cpu")
AT = [mac.M4, "gpu", "llama.cpp", None]


class Publication(unittest.TestCase):
    def setUp(self):
        test_left_out.Omission.setUp(self)
        # These records include their passes and need no Android logs or thermal readings.
        if not (mac.NEXT.parent / "android/bench/parsers.py").exists():
            imports = patch.dict(sys.modules, parsers=Mock(), device_probe=Mock(THERMAL_NAMES={}))
            imports.start()
            self.addCleanup(imports.stop)
        place = dict(machine=mac.M4, runtime="llama.cpp")
        lines = [dict(place, release="b13367"), dict(place, release="b13368", since="2026-12-31")]
        folder = self.root / "lists"
        mac.write(folder / "standards.jsonl", "".join(json.dumps(line) + "\n" for line in lines))
        standards = patch.dict(os.environ, BENCH_MINE=str(folder))
        standards.start()
        self.addCleanup(standards.stop)

    def publish(self, *bad, at=AT, draw=None):
        def add(view):
            view["new_releases"] = [*bad, CPU]
            view["list"] = {m["id"]: [r["id"] for r in view["rows"]
                                      if any(c.get("show", {}).get(m["id"]) for c in r["cells"].values())]
                            for m in view["views"]}
            view["totals"] = {mode: len(rows) for mode, rows in view["list"].items()}

        test_left_out.Omission.build(self, add, draw)
        self.assertEqual(self.view["new_releases"], [CPU])
        self.assertEqual(self.view["withheld"], [])
        self.assertEqual(self.view["withheld_parts"], [])
        for key in ("list", "totals"):
            self.assertEqual(self.view[key], self.first[key])
        self.assertEqual(self.audit["count"], 0)
        faults = [f for batch in self.audit["passes"] for f in batch]
        self.assertEqual([(f["of"], f["at"]) for f in faults], [("new_releases", at)] * len(bad))
        for fault in faults:
            self.assertIn(fault["text"], self.log)
            self.assertNotIn(fault["text"], (self.out / "index.html").read_text())

    def test_leave_out_one_program_at_one_place(self):
        named = dict(GPU, program="other")
        for program, kept in [(None, named), ("other", GPU)]:
            view = dict(new_releases=[GPU, named])
            journal = leave_out.Journal()
            journal.collect([dict(of="new_releases", text="bad day", at=[*AT[:3], program])])
            journal.scrub(view)
            self.assertEqual(view["new_releases"], [kept])

    def test_wrong_day(self):
        self.publish(dict(GPU, since="2026-12-30"))
        self.assertIn("New release left out at Mac16,9 / gpu / llama.cpp: since is '2026-12-30', "
                      "expected '2026-12-29'.", self.log.splitlines())

    def test_wrong_release(self):
        self.publish(dict(GPU, release="b13367"))

    def test_wrong_before(self):
        self.publish(dict(GPU, before="b13366"))

    def test_wrong_regular_since(self):
        self.publish(dict(GPU, regular_since="2027-01-01"))

    def test_no_such_place(self):
        self.publish(dict(GPU, machine=mac.M5), at=[mac.M5, *AT[1:]])

    def test_not_a_dictionary(self):
        self.publish("bad", at=[None] * 4)

    def test_missing_field(self):
        self.publish({k: v for k, v in GPU.items() if k != "since"})

    def test_missing_machine(self):
        self.publish({k: v for k, v in GPU.items() if k != "machine"}, at=[None, *AT[1:]])
        self.assertIn("New release missing at Mac16,9 / gpu / llama.cpp: b13368 since 2026-12-29.",
                      self.log.splitlines())

    def test_impossible_day(self):
        self.publish(dict(GPU, since="2026-12-32"))

    def test_duplicate(self):
        self.publish(GPU, dict(GPU))

    def test_empty_list_publishes(self):
        test_left_out.Omission.build(self, lambda view: view.update(new_releases=[]))
        self.assertFalse(self.view.get("new_releases"))
        self.assertEqual(test_left_out.visible(self.view), test_left_out.visible(self.first))
        self.assertEqual(self.audit["passes"], [[]])

    def test_bad_date_leaves_both_processors_in_doubt(self):
        with (self.root / "lists/standards.jsonl").open("a") as out:
            print(json.dumps(dict(machine=mac.M4, runtime="llama.cpp", release="b13367", since="2026-12-32")), file=out)
        test_left_out.Omission.build(self)
        self.assertEqual(self.log.count("standards.jsonl:3:"), 1, self.log)
        self.assertFalse(self.clean.get("new_releases"))
        self.assertFalse(self.view.get("new_releases"))
        self.assertEqual(self.audit["passes"], [[]])

    def test_bad_standard_leaves_other_moves_in_place(self):
        with (self.root / "lists/standards.jsonl").open("a") as out:
            print(json.dumps(dict(machine=mac.M4, runtime="llama.cpp", processor="gpu", version="b13367")), file=out)
            print(json.dumps(dict(machine="kind:Mac", runtime="mlx", release="0.33.1", id=[])), file=out)
        test_left_out.Omission.build(self)
        self.assertEqual(self.log.count("standards.jsonl:3:"), 1, self.log)
        self.assertEqual(self.log.count("standards.jsonl:4:"), 1, self.log)
        self.assertIn("missing release", self.log)
        self.assertIn("unknown field 'id'", self.log)
        self.assertEqual(self.clean["new_releases"], [CPU])
        self.assertEqual(self.view["new_releases"], [CPU])

    def test_lines_without_a_place_are_reported_once(self):
        with (self.root / "lists/standards.jsonl").open("a") as out:
            print('{"runtime":"llama.cpp","release":"b13367"}', file=out)
            print('{"machine":"Mac16,9","release":"b13367"}', file=out)
            print('{', file=out)
        test_left_out.Omission.build(self)
        for n in (3, 4, 5):
            self.assertEqual(self.log.count(f"standards.jsonl:{n}:"), 1, self.log)
        self.assertCountEqual(self.view["new_releases"], [GPU, CPU])
        self.assertEqual(self.audit["passes"], [[]])

    def test_another_broken_list_still_stops_the_build(self):
        mac.write(self.root / "lists/standards.jsonl", "{\n")
        mac.write(self.root / "lists/options.jsonl", '{"id":"inside","value":"false"}\n')
        log = StringIO()
        with redirect_stderr(log):
            rc = make.main(["--records", str(self.raw), "--out", str(self.out)])
        self.assertEqual(rc, 1)
        self.assertIn("options.jsonl:1:", log.getvalue())
        self.assertNotIn("standards.jsonl:", log.getvalue())
        self.assertFalse(self.out.exists())

    def test_drawn_finding(self):
        def draw(view, n):
            if n == 1:
                return [dict(of="new_releases", at=AT, text="Incorrect row count.")]
            return []

        self.publish(GPU, draw=draw)
        self.assertNotIn("missing", self.log.lower())

    def test_from_records_to_written_page(self):
        folder = self.root / "records"
        mac.records(folder, mac.M4, context=True)
        log = StringIO()
        with patch.object(make, "RAW", folder), redirect_stderr(log):
            rc = make.main(["--records", str(folder), "--out", str(self.out),
                            "--made-at", "2027-01-01T00:00:00Z"])
        self.assertEqual(rc, 0, log.getvalue())
        self.assertEqual(make.not_to_publish(self.out), [])
        view = json.loads((self.out / "view.json").read_bytes())
        self.assertEqual(view["new_releases"], [{k: v for k, v in GPU.items() if k != "before"}])
        self.assertIn("new_releases", (self.out / "index.html").read_text().split('id="words"')[0])
        self.assertNotIn("New release", log.getvalue())
        self.assertTrue(view["rows"])
        self.assertEqual(view["withheld"], [])
        self.assertEqual(json.loads(self.report.read_bytes())["passes"], [[]])


if __name__ == "__main__":
    unittest.main()
