#!/usr/bin/env python3
"""The third-party notices inside the Mac and iPhone bundles: which file is packed, and which is refused. No Xcode, no network."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH / "ios/BenchmarkApp/scripts/release"))
import release_files


class AppleNoticesTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)

    def put(self, path, text):
        file = self.work / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    TEXT = ("edge-llm-bench\nVersion or revision: abc\nLicense: MIT\n\n--- LICENSE ---\nMIT\n\n\n"
            "llama.cpp and ggml\nVersion or revision: b13368\nLicense: MIT\n\n--- LICENSE ---\nMIT\n\n\n"
            "LiteRT-LM\nVersion or revision: v0.21.0 (a38b996)\nLicense: Apache-2.0\n\n--- LICENSE ---\nA\n")
    REQUIRED = ("LiteRT-LM=v0.21.0", "llama.cpp and ggml=b13368")

    def add(self, text, *required):
        bundle = self.work / "bundle"
        bundle.mkdir(exist_ok=True)
        with redirect_stdout(io.StringIO()):
            release_files.add_notices(self.put("notices.txt", text), bundle, *(required or self.REQUIRED))
        return bundle / "LICENSES.txt"

    def test_the_file_is_copied_into_the_bundle(self):
        self.assertEqual(self.add(self.TEXT).read_text(), self.TEXT)

    def test_an_entry_may_point_to_the_text_of_one_above(self):
        # the last entry of an iPhone notice file
        points = ("\n\nSwift runtime, b.a\nVersion or revision: 27.0\nLicense: Apache-2.0\n\n"
                  "The license terms are reproduced\nin the preceding Swift runtime section.\n")
        above = "\n\nSwift runtime, a.dylib\nVersion or revision: 27.0\nLicense: Apache-2.0\n\n--- LICENSE ---\nA\n"
        self.assertEqual(self.add(self.TEXT + above + points).read_text(), self.TEXT + above + points)
        with self.assertRaisesRegex(ValueError, "without a licence text: Swift runtime, b.a"):
            self.add(self.TEXT + points)

    def test_a_stale_missing_or_empty_entry_is_refused(self):
        for text, required, message in (
                (self.TEXT, ("llama.cpp and ggml=b12986",), "this release holds b12986"),
                (self.TEXT, ("mlx-swift=0.33.0",), "no entry named mlx-swift"),
                (self.TEXT.replace("--- LICENSE ---\nA\n", ""), (), "without a licence text: LiteRT-LM"),
                (self.TEXT.replace("--- LICENSE ---\nA\n", "--- LICENSE ---\n\n"), (), "without a licence text"),
                ("just words\n", (), "no entry")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.add(text, *required)

    def test_both_package_steps_pack_the_file(self):
        folder = BENCH / "ios/BenchmarkApp/scripts/release"
        for script, after in (("package_mac.sh", "write-manifest"), ("package_ios.sh", "ios-write-manifest")):
            with self.subTest(script=script):
                text = (folder / script).read_text()
                self.assertLess(text.index("pack_notices "), text.index(f"release_python {after}"))

    def pack(self, **env):
        """pack_notices as the package steps call it, under their shell options."""
        folder = BENCH / "ios/BenchmarkApp/scripts/release"
        function = re.search(r"(?ms)^pack_notices\(\).*?^}$", (folder / "release_common.sh").read_text())[0]
        for name in ("work/mac", "work/release", "bundle"):
            (self.work / name).mkdir(parents=True, exist_ok=True)
        script = (f'set -euo pipefail\nrelease_python() {{ {sys.executable} -B "{folder}/release_files.py" "$@"; }}\n'
                  f'{function}\npack_notices "{self.work}/bundle" LICENSES-abc.txt "llama.cpp and ggml=b13368"\necho on\n')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "RUN": str(self.work / "work/mac"), **env})

    def test_no_file_or_a_stale_one_stops_the_packaging(self):
        for stale, words in ((None, "No notice file at"), ("b12986", "this release holds b13368")):
            if stale:
                self.put("work/release/LICENSES-abc.txt", self.TEXT.replace("b13368", stale))
            with self.subTest(stale=stale):
                ran = self.pack()
                self.assertNotEqual(ran.returncode, 0)
                self.assertEqual(ran.stdout, "")
                self.assertIn(words, ran.stderr)
                self.assertFalse((self.work / "bundle/LICENSES.txt").exists())

    def test_the_first_packaging_of_a_build_says_later(self):
        ran = self.pack(BENCH_RELEASE_LICENSES="later")
        self.assertEqual((ran.returncode, ran.stdout), (0, "on\n"), ran.stderr)
        self.assertIn("NOT FOR A RELEASE", ran.stderr)
        self.assertFalse((self.work / "bundle/LICENSES.txt").exists())

    def test_the_found_and_the_named_file_are_packed(self):
        self.put("work/release/LICENSES-abc.txt", self.TEXT)
        self.assertEqual(self.pack().returncode, 0)
        self.assertEqual((self.work / "bundle/LICENSES.txt").read_text(), self.TEXT)
        stale = self.put("named.txt", self.TEXT.replace("b13368", "b1"))
        self.assertNotEqual(self.pack(BENCH_RELEASE_LICENSES=str(stale)).returncode, 0)  # a named file must fit


if __name__ == "__main__":
    unittest.main()
