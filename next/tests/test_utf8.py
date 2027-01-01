"""The builder names the encoding of every file that it reads or writes: Windows uses the code page of its language otherwise."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

NEXT = Path(__file__).resolve().parents[1]


class Utf8(unittest.TestCase):
    @unittest.skipIf(sys.version_info < (3, 10), "Python tells of a missing encoding since 3.10")
    def test_every_file_names_its_encoding(self):
        seed = json.loads((Path(__file__).parent / "fixtures/two_macs/mac.json").read_bytes())[0]
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / "results/raw"
            (raw / "one").mkdir(parents=True)
            (raw / "one/a.jsonl").write_text(json.dumps(seed) + "\n", encoding="utf-8")
            run = subprocess.run([sys.executable, "-X", "warn_default_encoding", "-B", str(NEXT / "make.py"), "--records", str(raw),
                                  "--out", str(Path(folder) / "page")], capture_output=True, text=True, encoding="utf-8",
                                 env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        self.assertEqual([line for line in run.stderr.splitlines() if "EncodingWarning" in line], [])


if __name__ == "__main__":
    unittest.main()
