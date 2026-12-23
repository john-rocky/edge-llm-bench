#!/usr/bin/env python3
"""The list of our LiteRT-LM patches that a Mac or iPhone release writes into its BUILD_INFO: the ones that are in the build,
and no other. bootstrap.sh runs on a made-up checkout with made-up patches. No Xcode, no network."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

BOOTSTRAP = Path(__file__).resolve().parents[1] / "ios/BenchmarkApp/scripts/bootstrap.sh"
MAX_TOKENS, TURNS, PUBLIC = (f"litert-lm-swift-{name}.patch" for name in (
    "benchmark-maxnumtokens", "benchmarkinfo-turns-v0.21.0", "engine-benchmark-public"))
FILLER = "".join(f"// line {n}\n" for n in range(12))
BENCHMARK = "init(cBenchmarkInfo: info)\n" + FILLER + "end\n"
ENGINE = FILLER + "func initializeForBenchmark() {}\n"
PACKAGE = "url: releases/download/v9.9.9/CLiteRTLM.xcframework.zip\n"


class PatchListTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.app = Path(scratch.name) / "app"
        self.lite = self.app / "Vendored/LiteRT-LM"
        (self.lite / "swift").mkdir(parents=True)
        (self.app / "patches").mkdir()
        self.git("init", "-q")

    def git(self, *command):
        return subprocess.run(["git", "-C", self.lite, "-c", "user.name=t", "-c", "user.email=t@example.org", *command],
                              check=True, capture_output=True, text=True).stdout

    def tag(self, benchmark=BENCHMARK, engine=ENGINE):
        """The tag's own files, and the three patches made against them."""
        files = {"swift/Benchmark.swift": benchmark, "swift/Engine.swift": engine, "Package.swift": PACKAGE}
        for name, text in files.items():
            (self.lite / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "tag")
        for patch, name, old, new in (
                (MAX_TOKENS, "swift/Benchmark.swift", "init(cBenchmarkInfo: info)\n", "init(cBenchmarkInfo: info)\nmaxNumTokens: Int? = nil\n"),
                (TURNS, "swift/Benchmark.swift", "end\n", "prefillTokenCounts\nend\n"),
                (PUBLIC, "swift/Engine.swift", "\nfunc initialize", "\npublic func initialize")):
            (self.lite / name).write_text(files[name].replace(old, new))
            (self.app / "patches" / patch).write_text(self.git("diff"))
            self.git("checkout", "-q", "--", name)

    def bootstrap(self):
        listed = self.app / "patches.sha256"
        ran = subprocess.run(["bash", BOOTSTRAP, self.app], capture_output=True, text=True, env={
            "PATH": os.environ["PATH"], "BOOTSTRAP_YARDSTICK_RELEASE": "1", "LITERTLM_TAG": "v9.9.9",
            "LITERTLM_PATCH_INVENTORY": str(listed)})
        self.assertEqual(ran.returncode, 0, ran.stderr)
        rows = [line.split("  ", 1) for line in listed.read_text().splitlines()]
        for sha, name in rows:
            self.assertEqual(sha, hashlib.sha256((self.app / name).read_bytes()).hexdigest())
        return [Path(name).name for _, name in rows], ran.stdout.count("Applying ")

    def test_a_patch_that_the_tag_does_not_need_is_not_listed(self):
        self.tag(BENCHMARK + "maxNumTokens: Int? = nil\n")
        self.assertEqual(self.bootstrap(), ([TURNS, PUBLIC], 2))

    def test_an_older_tag_gets_all_three(self):
        self.tag()
        self.assertEqual(self.bootstrap(), ([MAX_TOKENS, TURNS, PUBLIC], 3))

    def test_the_second_call_applies_nothing_and_lists_the_same(self):
        self.tag(BENCHMARK + "maxNumTokens: Int? = nil\n")
        first, _ = self.bootstrap()
        self.assertEqual(self.bootstrap(), (first, 0))

    def test_a_tag_that_needs_no_patch_has_an_empty_list(self):
        self.tag(BENCHMARK + "maxNumTokens: Int? = nil\nprefillTokenCounts\n", FILLER + "public func initializeForBenchmark() {}\n")
        self.assertEqual(self.bootstrap(), ([], 0))


if __name__ == "__main__":
    unittest.main()
