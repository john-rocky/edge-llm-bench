#!/usr/bin/env python3
"""scripts/hash_ddp_serials.py on a temp git checkout with made-up serials: each form a planted plain serial
takes is found by --check, the rewrite changes those bytes only, and --check then passes.

  python3 scripts/test_hash_ddp_serials.py -v
"""
import gzip
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hash_ddp_serials as h  # noqa: E402

UNIT, OTHER = "FAKEUNIT0001", "99FAKEUNIT02"
HASH, OTHER_HASH = h.serial_sha256(UNIT), h.serial_sha256(OTHER)
RECORD = ('{\n  "device" : {"ddp": {"deviceId": "akita-35",\t"serial": "%s"}, "x":1.50},\n'
          '  "conditions": {"ddp": {"serial":"%s", "runIndex": 1}}\n}' % (UNIT, UNIT))


class HashDdpSerials(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        subprocess.run(["git", "init", "-q", self.root], check=True)

    def put(self, path, data):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        data = data.encode() if isinstance(data, str) else data
        with open(full, "wb") as fh:
            fh.write(gzip.compress(data) if path.endswith(".gz") else data)
        subprocess.run(["git", "-C", self.root, "add", path], check=True)

    def get(self, path):
        with open(os.path.join(self.root, path), "rb") as fh:
            return fh.read().decode()

    def run_script(self, *args):
        r = subprocess.run([sys.executable, os.path.join(HERE, "hash_ddp_serials.py"), "--root", self.root, *args],
                           capture_output=True, text=True)
        self.assertNotIn(UNIT, r.stdout + r.stderr)  # the output never names a value
        self.assertNotIn(OTHER, r.stdout + r.stderr)
        return r.returncode, r.stdout

    def test_rewrite_changes_the_serials_and_nothing_else(self):
        before = {
            "results/raw/c/app-path-android/r.json": RECORD,
            "results/raw/c/ddp/s/provenance.txt": "ro.product.model: Pixel 8a\r\nro.serialno: %s\r\nkernel: x\r\n" % UNIT,
            "results/raw/c/table.md": "| akita-35 | %s | X%s |" % (UNIT, UNIT),
            "docs/note.md": "unit %s, again (%s)\n" % (UNIT, UNIT),
        }
        for path, text in before.items():
            self.put(path, text)
        rc, out = self.run_script("--check")
        self.assertEqual(rc, 1, out)
        self.assertIn("4 with a plain serial, 1 distinct values", out)
        rc, out = self.run_script()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.get("results/raw/c/app-path-android/r.json"),
                         RECORD.replace('"serial"', '"serialSha256"').replace(UNIT, HASH))
        self.assertEqual(self.get("results/raw/c/ddp/s/provenance.txt"),
                         "ro.product.model: Pixel 8a\r\nro.serialnoSha256: %s\r\nkernel: x\r\n" % HASH)
        self.assertEqual(self.get("results/raw/c/table.md"), "| akita-35 | %s | X%s |" % (HASH, UNIT))
        self.assertEqual(self.get("docs/note.md"), "unit %s, again (%s)\n" % (HASH, HASH))
        rc, out = self.run_script("--check")
        self.assertEqual(rc, 0, out)

    def test_each_planted_form_is_found(self):
        self.put("results/raw/c/r.json", '{"device": {"serialSha256": "%s"}}\n' % HASH)
        self.assertEqual(self.run_script("--check")[0], 0)
        planted = {
            "field of a unit no hash names": ("results/raw/c/a.json", '{"device": {"ddp": {"serial": "%s"}}}' % OTHER),
            "provenance line": ("results/raw/c/p.txt", "ro.serialno: %s\n" % OTHER),
            "getprop line": ("results/raw/c/getprop.txt", "[ro.boot.serialno]: [%s]\n" % OTHER),
            "a known unit in prose outside results": ("docs/n.md", "ran on %s.\n" % UNIT),
            "a known unit in a .gz": ("results/raw/c/x.log.gz", "serial=%s\n" % UNIT),
            "a known unit in a file name": ("results/raw/c/%s.txt" % UNIT, "x\n"),
            "an iPhone's UDID": ("results/raw/c/u.log", "id 00008999-000000000000000F\n"),
        }
        for name, (path, text) in planted.items():
            with self.subTest(name):
                self.put(path, text)
                rc, out = self.run_script("--check")
                self.assertEqual(rc, 1, out)
                self.assertIn("1 with a plain serial", out)
                subprocess.run(["git", "-C", self.root, "rm", "-q", "-f", path], check=True)

    def test_placeholders_and_other_strings_pass(self):
        self.put("results/raw/c/a.json", '{"serial": "<serial>", "device": {"ddp": {"serial": ""}}}\n')
        self.put("results/raw/c/s.sh", 'SERIAL="<serial>"\nro.serialno: $SERIAL\n')
        self.put("results/raw/c/logcat.txt", "cmdline: androidboot.serialno=%s end\n" % HASH)
        self.put("docs/n.md", "ABCDEF123456 and abcdef123456 are no unit's serial\n")
        self.assertEqual(self.run_script("--check")[0], 0)

    def test_the_clouds_names_are_found_and_replaced(self):
        answer = ('{"name": "projects/fake-proj-1/locations/global/sessions/s",\n'
                  ' "path": "gs://fake-proj-1-bkt/automation/x", "project": "fake-proj-1"}\n')
        record = '{"conditions": {"ddp": {"modelObject": "gs://fake-proj-1-bkt/automation/m"}}}\n'
        self.put("results/raw/c/ddp/session-1.json", answer)
        self.put("results/raw/c/device-jsonl/r.json", record)
        self.put("results/raw/c/ddp/placeholders.json",
                 '["projects/$PROJECT/x", "gs://$BUCKET/y", "projects/<project>/z", "projects/_/buckets"]\n')
        self.put("docs/n.md", "a public object: gs://some-public-bucket/file\n")
        rc, out = self.run_script("--check")
        self.assertEqual(rc, 1, out)
        self.assertIn("2 files with a plain project or bucket name", out)
        self.assertNotIn("fake-proj-1", out)
        self.assertEqual(self.run_script()[0], 0)
        self.assertEqual(self.get("results/raw/c/ddp/session-1.json"),
                         '{"name": "projects/$PROJECT/locations/global/sessions/s",\n'
                         ' "path": "gs://$BUCKET/automation/x", "project": "$PROJECT"}\n')
        self.assertEqual(self.get("results/raw/c/device-jsonl/r.json"),
                         record.replace("fake-proj-1-bkt", "$BUCKET"))
        self.assertEqual(self.run_script("--check")[0], 0)

    def test_a_copy_in_another_case_gets_the_units_hash(self):
        self.put("results/raw/c/r.json", '{"device": {"serialSha256": "%s"}}\n' % HASH)
        self.put("docs/n.md", "ran on %s and %s\n" % (UNIT.lower(), UNIT.title()))
        self.assertNotEqual(UNIT.title(), UNIT)
        rc, out = self.run_script("--check")
        self.assertEqual(rc, 1, out)
        self.assertNotIn(UNIT.lower(), out)
        self.assertEqual(self.run_script()[0], 0)
        self.assertEqual(self.get("docs/n.md"), "ran on %s and %s\n" % (HASH, HASH))
        self.assertEqual(self.run_script("--check")[0], 0)

    def test_a_logcats_boot_form_is_found_and_hashed(self):
        self.put("results/raw/c/logcat.txt", "cmdline: androidboot.serialno=%s end\n" % OTHER)
        rc, out = self.run_script("--check")
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.run_script()[0], 0)
        self.assertEqual(self.get("results/raw/c/logcat.txt"),
                         "cmdline: androidboot.serialno=%s end\n" % OTHER_HASH)
        self.assertEqual(self.run_script("--check")[0], 0)


if __name__ == "__main__":
    unittest.main()
