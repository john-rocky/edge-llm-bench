#!/usr/bin/env python3
"""Tests for pre-launch CPU readings and launch-specific JSONL annotation."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mac_host_busy import annotate_records, busy_others, main


class SnapshotTests(unittest.TestCase):
    def test_threshold_and_excluded_process_trees(self):
        ps = """\
 90.0  103  102 /bin/engine-worker
  0.1  102  101 /bin/yardstick
 50.0  101    1 /bin/runner
 35.0  104    1 /bin/excluded
 95.0  105  104 /bin/child
 99.0  106    1 /bin/python3
 80.0  107  106 /bin/ps
 19.9  108    1 /bin/below
 20.0  109    1 /bin/edge
120.4  110    1 /Applications/Other App
"""
        with patch("mac_host_busy.os.getpid", return_value=106), \
             patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, ps)):
            self.assertEqual(busy_others([101, 104]), ["Other App:120%", "edge:20%"])

    def test_idle_reading_is_empty_list(self):
        with patch("mac_host_busy.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "19.9 1 0 idle\n")):
            self.assertEqual(busy_others(), [])

    def test_failed_read_has_no_json_output(self):
        for failure in (OSError("ps unavailable"), subprocess.CalledProcessError(1, "ps"),
                        subprocess.TimeoutExpired("ps", 10), None):
            with self.subTest(failure=failure), \
                 patch("mac_host_busy.subprocess.run", side_effect=failure,
                       return_value=subprocess.CompletedProcess([], 0, "")), \
                 patch.object(sys, "argv", ["mac_host_busy.py", "snapshot", "123"]), \
                 contextlib.redirect_stdout(io.StringIO()) as stdout, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(), 1)
                self.assertEqual(stdout.getvalue(), "")


class AnnotationTests(unittest.TestCase):
    def test_only_new_lines_updated_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            previous = b'{ "conditions": {"busyOthers": ["old:21%"]}, "id": 1 }\n'
            new = [{"id": 2, "conditions": {"warm": False}, "metrics": {"rate": 42.5}},
                   {"id": 3, "outputSample": "日本語"}]
            before = previous + b"".join((json.dumps(r) + "\n").encode() for r in new)
            output.write_bytes(before)
            output.chmod(0o640)
            real_replace = os.replace

            def check_replace(src, dst):
                self.assertEqual(Path(src).parent, output.parent)
                self.assertEqual(Path(dst), output)
                self.assertEqual(output.read_bytes(), before)
                real_replace(src, dst)

            with patch("bench_common._os.replace", side_effect=check_replace) as replace:
                annotate_records(output, ["other:20%"], len(previous))
                replace.assert_called_once()
            self.assertTrue(output.read_bytes().startswith(previous))
            expected = [dict(r, conditions={**r.get("conditions", {}), "busyOthers": ["other:20%"]}) for r in new]
            self.assertEqual([json.loads(line) for line in output.read_bytes().splitlines()[1:]], expected)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o640)
            self.assertEqual(list(output.parent.iterdir()), [output])

    def test_empty_reading_is_stamped(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            output.write_text('{"id": 1}\n', encoding="utf-8")
            annotate_records(output, [])
            self.assertEqual(json.loads(output.read_text()), {"id": 1, "conditions": {"busyOthers": []}})

    def test_no_records_is_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            with patch("bench_common._os.replace") as replace:
                annotate_records(output, [])
                self.assertFalse(output.exists())
                output.write_bytes(b'{}\n')
                annotate_records(output, [], 3)
                self.assertEqual(output.read_bytes(), b'{}\n')
                replace.assert_not_called()

    def test_partial_last_line_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            partial = '{"note": "é'.encode("utf-8")[:-1]
            output.write_bytes(b'{}\n' + partial)
            annotate_records(output, [])
            first, tail = output.read_bytes().split(b"\n", 1)
            self.assertEqual(json.loads(first), {"conditions": {"busyOthers": []}})
            self.assertEqual(tail, partial)

    def test_failed_annotation_keeps_original_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "cell.jsonl"
            before = b'{}\n{invalid}\n'
            output.write_bytes(before)
            with self.assertRaises(ValueError):
                annotate_records(output, [])
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(list(output.parent.iterdir()), [output])
            before = b'{}\n'
            output.write_bytes(before)
            with patch("bench_common._os.replace", side_effect=OSError("rename failed")):
                with self.assertRaises(OSError):
                    annotate_records(output, [])
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(list(output.parent.iterdir()), [output])


if __name__ == "__main__":
    unittest.main()
