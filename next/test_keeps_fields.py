"""CLI tests using one recorded pass from each runner."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("keeps_fields.py").resolve()
RAW = SCRIPT.parents[1] / "results" / "raw"
SETS = {
    "Android": "2026-12-27-dashboard-v1-s26-native-b2-android/app-path-android",
    "iOS": "2026-12-25-dashboard-v1-iphone18pro-t-ios/device-jsonl",
    "macOS": "2026-12-19-dashboard-v1-m4max-t-mac",
    "Windows": "2026-11-08-windows-drift4-s1",
    "Linux": "2026-12-27-dashboard-v1-linux-cpu-0530-linux",
}
RATE = "decodeTokensPerSecond"


def write_lines(file, records):
    file.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


class KeepsFields(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.before = Path(temporary.name) / "before"
        self.after = Path(temporary.name) / "after"
        self.before.mkdir()
        self.after.mkdir()
        self.rows = []
        for system, folder in SETS.items():
            file = sorted((RAW / folder).glob("litert-lm*.json*"))[0]
            data = file.read_bytes()
            row = json.loads(data if file.suffix == ".json" else data.splitlines()[0])
            self.assertEqual(row["device"]["systemName"], system)
            self.rows.append(row)
        self.changed = deepcopy(self.rows)

    def check(self, status, problem=None):
        result = subprocess.run([sys.executable, "-B", SCRIPT, "--before", self.before,
                                 "--after", self.after], capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        if problem:
            faults = [line for line in result.stdout.splitlines() if line.startswith("fault ")]
            self.assertEqual(len(faults), len(SETS), result.stdout)
            for system in SETS:
                self.assertTrue(any(system in f and problem in f for f in faults), result.stdout)
        return result.stdout

    def compare(self, status, problem=None):
        write_lines(self.before / "original.jsonl", self.rows)
        write_lines(self.after / "changed.jsonl", self.changed)
        return self.check(status, problem)

    def test_unchanged(self):
        self.assertIn("new paths: 0", self.compare(0))

    def test_added(self):
        for row in self.changed:
            row["metrics"]["extra"] = False
        output = self.compare(0)
        self.assertIn("new paths: 5", output)
        self.assertEqual(output.count("metrics.extra"), 5)

    def test_renamed(self):
        for row in self.changed:
            row["metrics"]["speed"] = row["metrics"].pop(RATE)
        self.compare(1, "missing metrics." + RATE)

    def test_removed(self):
        for row in self.changed:
            del row["metrics"][RATE]
        self.compare(1, "missing metrics." + RATE)

    def test_null_in_one_record(self):
        for row in self.changed:
            row["metrics"][RATE] = None
        self.changed.extend(self.rows)
        self.rows *= 2
        self.compare(1, "missing metrics." + RATE)

    def test_changed_kind(self):
        for row in self.changed:
            row["metrics"][RATE] = True
        self.compare(1, "new kind yes or no at metrics." + RATE)

    def test_optional_gone(self):
        for row in self.changed:
            del row["metrics"][RATE]
        self.rows.extend(self.changed)
        self.changed *= 2
        self.compare(1, "optional field gone metrics." + RATE)

    def test_optional_still_present(self):
        self.rows.extend(deepcopy(self.rows))
        for row in self.rows[:5]:
            del row["metrics"][RATE]
        self.changed.extend(self.rows[:5] * 2)
        self.compare(0)

    def test_form_gone(self):
        for row in self.changed:
            row.setdefault("conditions", {})["iterationIndex"] = 999
        self.compare(1, "missing form")

    def test_forms_do_not_share_kinds(self):
        other = deepcopy(self.rows)
        for row in other:
            row.setdefault("provenance", {})["harness"] = "other"
            row["metrics"][RATE] = "slow"
        for row in self.changed:
            row["metrics"][RATE] = "fast"
        self.rows.extend(other)
        self.changed.extend(other)
        self.compare(1, "new kind text at metrics." + RATE)

    def test_fewer_records(self):
        self.rows *= 2
        self.compare(1, "fewer records 2 -> 1")

    def test_empty(self):
        write_lines(self.before / "rows.jsonl", self.rows)
        self.assertIn("no records", self.check(1))

    def test_torn_last_line(self):
        write_lines(self.before / "rows.jsonl", self.rows)
        for row in self.rows:
            file = self.after / (row["device"]["systemName"] + ".jsonl")
            file.write_text(json.dumps(row) + '\n{"sch', encoding="utf-8")
        self.check(1, "cut off")

    def test_torn_object(self):
        for row in self.rows:
            file = self.after / (row["device"]["systemName"] + ".json")
            file.write_text(json.dumps(row, indent=2)[:-10], encoding="utf-8")
        self.compare(1, "cut off")

    def test_torn_first_key(self):
        for system in SETS:
            (self.before / (system + ".json")).write_bytes(b'{"schemaVe')
        self.compare(1, "cut off")

    def test_torn_before_the_first_key(self):
        for system in SETS:
            (self.after / (system + ".json")).write_bytes(b'{"id":')
        self.compare(1, "cut off")

    def test_torn_under_the_names_that_runners_use(self):
        write_lines(self.before / "rows.jsonl", self.rows)
        half = json.dumps(self.rows[0])[:200]
        whole = "".join(json.dumps(r) + "\n" for r in self.rows)
        for name, text in (("a.records.ndjson", whole + half), ("a.jsonl.attempt1", whole + half), ("a.data", whole + half),
                           ("b.ndjson", half), ("b.json", "\ufeff" + half)):
            with self.subTest(name):
                extra = self.after / name
                extra.write_text(text, encoding="utf-8")
                if whole not in text:
                    write_lines(self.after / "rows.jsonl", self.rows)
                self.assertIn("cut off", self.check(1))
                extra.unlink()

    def test_the_lines_after_a_torn_one_are_read(self):
        write_lines(self.before / "rows.jsonl", self.rows)
        lines = [json.dumps(r) for r in self.rows]
        (self.after / "rows.jsonl").write_text("\n".join([lines[0], '{"sch', *lines[1:]]), encoding="utf-8")
        out = self.check(1)
        self.assertIn("rows.jsonl:2", out)
        self.assertEqual(out.count("fault "), 1)

    def test_a_line_cut_inside_a_letter_hides_no_other_line(self):
        less = deepcopy(self.rows[0])
        del less["metrics"][RATE]
        torn = '\n{"outputSample": "a \u2014'.encode("utf-8")[:-1]
        for name in ("rows.jsonl", "SESSION.data"):
            write_lines(self.before / name, self.rows[:1])
            (self.after / name).write_bytes(json.dumps(less).encode("utf-8") + torn)
            said = self.check(1)
            for word in ("not UTF-8", "cut off", RATE):
                self.assertIn(word, said)
            (self.before / name).unlink()
            (self.after / name).unlink()

    def test_a_long_number_is_a_number(self):
        for old, new in zip(self.rows, self.changed):
            old["metrics"]["x"], new["metrics"]["y"] = 1, 1
        for folder, rows in ((self.before, self.rows), (self.after, self.changed)):
            write_lines(folder / "s.data", rows)
            text = (folder / "s.data").read_text(encoding="utf-8")
            for key in "xy":
                text = text.replace(f'"{key}": 1}}', f'"{key}": {"9" * 5000}}}')
            (folder / "s.data").write_text(text, encoding="utf-8")
        self.check(1, "missing metrics.x")

    def test_what_is_not_read_is_said(self):
        write_lines(self.before / "rows.jsonl", self.rows)
        write_lines(self.after / "rows.jsonl", self.rows)
        (self.after / "wide.jsonl").write_bytes(json.dumps(self.rows[0]).encode("utf-16"))
        self.assertIn("not UTF-8", self.check(1))
        (self.after / "wide.jsonl").unlink()
        (self.after / "link").symlink_to(self.before, target_is_directory=True)
        self.assertIn("a link to a folder", self.check(1))

    def test_two_keys_never_look_alike(self):
        for old in self.rows:
            old["metrics"]["x"] = {"a\nb": 1, "a\\nb": 1, "c~d": 1}
        out = self.compare(1)
        for path in ("a~3b", "a\\nb", "c~0d"):
            self.assertIn("missing metrics.x." + path, out)

    def test_a_log_is_passed_over(self):
        (self.after / "log.jsonl").write_text("OK tokens=128\n", encoding="utf-8")
        self.compare(0)

    def test_task_is_part_of_the_form(self):
        first, second = deepcopy(self.rows), deepcopy(self.rows)
        for row in first:
            row["task"] = "one"
        for row in second:
            row["task"] = "two"
        self.rows, self.changed = first + second, second + second
        self.compare(1, '"one"')

    def test_a_key_named_like_a_list_place(self):
        for old, new in zip(self.rows, self.changed):
            old["metrics"]["x"], new["metrics"]["x"] = [[1], {"#": 2}], [[1], {}]
        self.compare(1, "metrics.x.#.~2")

    def test_a_dot_in_a_key(self):
        for old, new in zip(self.rows, self.changed):
            old["metrics"]["x"], new["metrics"]["x"] = {"a.b": 1}, {"a": {"b": 1}}
        self.compare(1, "metrics.x.a~1b")

    def test_seen_in_fewer_records_is_named(self):
        self.rows.extend(deepcopy(self.rows))
        for row in self.rows[:5]:
            del row["metrics"][RATE]
        third = deepcopy(self.rows[5:])
        self.rows.extend(third)
        self.changed = deepcopy(self.rows[:5]) * 2 + third
        self.assertIn(f"metrics.{RATE} seen in 2, now in 1", self.compare(0))

    def test_content_and_nested_folders(self):
        write_lines(self.before / "rows.json", [{"status": "ok"}] + self.rows)
        for row in self.rows:
            folder = self.after / row["device"]["systemName"]
            folder.mkdir()
            (folder / "SESSION.data").write_text(json.dumps(row, indent=2), encoding="utf-8")
        write_lines(self.before / "metadata.jsonl", [
            {"schemaVersion": True, "metrics": {}, "runtime": "test"},
            {"schemaVersion": 1, "metrics": {}}, {"schemaVersion": 1, "runtime": "test"},
            {"schemaVersion": 2, "metrics": {}, "runtime": "test"}, self.rows,
        ])
        self.assertIn("new paths: 0", self.check(0))

    def test_list_indices_and_number_kinds(self):
        for row in self.rows:
            row["samples"] = [{"x": 1}, {"x": "two"}, None]
        for row in self.changed:
            row["samples"] = [{"x": "one"}, {"x": 2.5}]
        self.compare(0)
        for row in self.changed:
            row["samples"].append({"x": []})
        self.compare(1, "new kind list at samples.#.x")

    def test_list_path_presence_is_per_record(self):
        for row in self.rows:
            row["samples"] = [{"x": 1}, {"x": 2}]
        for row in self.changed:
            row["samples"] = [{}]
        self.compare(1, "missing samples.#.x")


if __name__ == "__main__":
    unittest.main()
