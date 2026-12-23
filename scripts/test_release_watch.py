"""./bench release-watch: every runtime is followed at the places where its next release appears, and the table says what is older.

No network: the answers of GitHub, PyPI and Maven are made up. What --json gives to version_trigger.py is tested in
version_trigger_selftest.py.
"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_watch as watch  # noqa: E402

LINES = {line.name: line for line in watch.WATCHED}


def pypi(**releases):
    """PyPI's answer: {version: (day, withdrawn?) or None for a version without files}."""
    return json.dumps({"info": {"version": "0.0.1"}, "releases": {
        v.replace("_", "."): [{"upload_time_iso_8601": f"{d[0]}T01:02:03Z", "yanked": d[1]}] if d else [] for v, d in releases.items()}})


def maven(day, *versions):
    found = "".join(f"<version>{v}</version>" for v in versions)
    return f"<metadata><versioning><versions>{found}</versions><lastUpdated>{day}010203</lastUpdated></versioning></metadata>"


class ReleaseWatch(unittest.TestCase):
    def setUp(self):
        self.answers, self.asked = {}, []
        for line in watch.WATCHED:      # everything at our own pins
            for place in line.places:
                if place.endswith("@main"):
                    self.on_main(("2026-10-01", "a" * 40, "Before our revision"))
                else:
                    self.at(place, max(line.pins(self.arms()), key=watch.numbers).partition("-")[0])
        change = patch.object(watch, "said_by", self.said_by)
        change.start()
        self.addCleanup(change.stop)
        build = patch.object(watch, "llama_build", lambda: (self.arms()["llama.cpp"]["tag"], {"published_at": "2026-12-16T00:00:00Z"}))
        build.start()
        self.addCleanup(build.stop)

    @staticmethod
    def arms():
        with open(os.path.join(watch.ROOT, "environment.lock.json"), encoding="utf-8") as fh:
            return json.load(fh)["arms"]

    def at(self, place, version, day="2026-12-20"):
        """What a place answers from now on."""
        kind, _, name = place.partition(":")
        if kind == "github":
            self.answers[f"repos/{name}/releases/latest"] = json.dumps({"tag_name": version, "published_at": f"{day}T00:00:00Z"})
        elif kind == "pypi":
            self.answers[f"https://pypi.org/pypi/{name}/json"] = pypi(**{version: (day, False)})
        else:
            group, _, library = name.partition(":")
            self.answers[f"/{group.replace('.', '/')}/{library}/maven-metadata.xml"] = maven(day.replace("-", ""), version)

    def on_main(self, *commits, path=None):
        """Core AI's main: the commits (day, sha, title) that touch `path` (every named file)."""
        repo, (ours,) = "repos/apple/coreai-models", LINES["core-ai main"].pins(self.arms())
        self.answers[f"{repo}/commits/{ours}"] = json.dumps({"commit": {"committer": {"date": "2026-10-07T21:53:42Z"}}})
        answer = json.dumps([{"sha": sha, "commit": {"committer": {"date": f"{day}T00:00:00Z"}, "message": f"{title}\n\nmore"}}
                             for day, sha, title in commits])
        for name in [path] if path else watch.ON_MAIN["apple/coreai-models"]:
            self.answers[f"{repo}/commits?sha=main&path={name}&per_page=100"] = answer

    def said_by(self, command, what):
        self.asked.append(command[-1])
        for address, answer in self.answers.items():
            if command[-1].endswith(address):
                if answer is None:
                    break
                return answer
        raise watch.NotRead(f"{what}: no answer in 60 s")

    def table(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = watch.main([])
        return code, out.getvalue()

    def found(self, name):
        return next(f for f in watch.look() if f.name == name)

    def test_versions_are_compared_as_numbers(self):
        for pin, newest, older in (
                ("0.9.1", "0.10.0", True), ("v0.21.0", "0.21.0", False), ("0.17.0", "v0.20.0", True), ("1.0", "1.0.0", False),
                ("b9999", "b13368", True), ("b13368", "b13368", False), ("0.33.0", "0.32.9", False),
                ("1.0.0-10-gbd3c539", "1.0.0", False), ("1.0.0-10-gbd3c539", "1.0.1", True), ("60bd0d78", "3.33.0", True)):
            with self.subTest(pin=pin, newest=newest):
                self.assertEqual(watch.behind(pin, newest), older)
        for word in ("1.7.0rc1", "nightly", "v1.2.0-beta", "0.20.0.dev3", "60bd0d78", ""):
            self.assertIsNone(watch.numbers(word), word)

    def test_pypi(self):
        """Its list has no order, and it holds versions that nobody should install."""
        self.answers["https://pypi.org/pypi/mlx/json"] = pypi(**{
            "0.10.0": ("2026-03-01", False), "0.33.0": ("2026-12-18", False), "0.9.1": ("2026-02-01", False),
            "0.34.0rc1": ("2026-12-20", False), "0.35.0": ("2026-12-21", True), "0.36.0": None})
        self.assertEqual(watch.newest_at("pypi:mlx"), ("0.33.0", "2026-12-18"))
        for answer in ("{}", "[]", "no JSON", pypi(**{"1.0.0rc1": ("2026-12-01", False)})):
            self.answers["https://pypi.org/pypi/mlx/json"] = answer
            with self.assertRaises(watch.NotRead):
                watch.newest_at("pypi:mlx")

    def test_maven(self):
        self.answers = {"https://repo1.maven.org/maven2/org/pytorch/executorch-android/maven-metadata.xml": maven(
            "20261223", "1.5.1", "1.7.0", "1.10.0-rc1", "0.7.0")}
        self.answers["https://dl.google.com/dl/android/maven2/com/google/ai/edge/litert/litert-gpu/maven-metadata.xml"] = maven(
            "20261217", "2.5.0")
        self.assertEqual(watch.newest_at("maven:org.pytorch:executorch-android"), ("1.7.0", "2026-12-23"))
        self.assertEqual(watch.newest_at("maven:com.google.ai.edge.litert:litert-gpu"), ("2.5.0", "2026-12-17"))

    def test_a_name_that_is_no_version_is_not_the_newest(self):
        self.at("github:microsoft/onnxruntime", "nightly")
        with self.assertRaisesRegex(watch.NotRead, "names no final version \\('nightly'\\)"):
            watch.newest_at("github:microsoft/onnxruntime")
        with self.assertRaisesRegex(watch.NotRead, "no such kind of place"):
            watch.newest_at("ftp:somewhere")

    def test_every_pin_is_read_as_a_version(self):
        for line in watch.WATCHED:
            with self.subTest(line.name):
                pins = line.pins(self.arms())
                if line.places[0].endswith("@main"):
                    self.assertRegex(" ".join(pins), "^[0-9a-f]{9}$")
                else:
                    self.assertTrue(pins and all(watch.numbers(p) for p in pins), pins)

    def test_the_next_step_names_our_version(self):
        found = {f.name: f for f in watch.look()}
        self.assertIn(f"--baseline engine:{found['litert-lm'].pins[-1]} ", found["litert-lm"].action)
        self.assertEqual([f.name for f in found.values() if "{" in f.action], [])

    def test_all_level(self):
        lines = [line._replace(pins=lambda arms, pins=line.pins: pins(arms)[:1]) for line in watch.WATCHED]      # one platform each
        with patch.object(watch, "WATCHED", lines):
            code, said = self.table()
        self.assertEqual(code, 0, said)
        self.assertIn("all pins current.", said)
        self.assertNotIn("DRIFT", said)     # a commit after core-ai's newest release is not older than it

    def test_onnx_runtime_and_python_mlx(self):
        """The releases that nobody was told of: each is one line with both versions, its day and the next step."""
        for name, place in (("onnxruntime", "github:microsoft/onnxruntime"), ("onnxruntime-genai", "github:microsoft/onnxruntime-genai"),
                            ("mlx", "pypi:mlx"), ("mlx-lm", "pypi:mlx-lm")):
            with self.subTest(name):
                self.assertIn(place, LINES[name].places)
                self.at(place, "99.1.0", "2026-11-13")
                code, said = self.table()
                line, = (x for x in said.splitlines() if x.split()[:1] == [name])
                self.assertEqual(code, 0)
                self.assertRegex(line, r"^\S+ +\d+\.\d+\.\d+.* 99\.1\.0 +<-- DRIFT, the newest is from 2026-11-13$")
                self.assertIn(f"next: {LINES[name].action}\n", said)
                self.assertNotIn("all pins current", said)

    def test_the_newest_of_all_places_counts(self):
        self.at("maven:org.pytorch:executorch-android", "99.0.0", "2026-12-23")
        found = self.found("executorch")
        self.assertEqual((found.newest, found.day, found.behind, found.why), ("99.0.0", "2026-12-23", True, None))

    def test_a_repair_on_main_without_a_release(self):
        """Core AI: that main goes on says nothing; the commits that touch a file of our export do, and all of them are named, since the
        newest may be about another model."""
        ours, = LINES["core-ai main"].pins(self.arms())
        found = self.found("core-ai main")
        self.assertEqual((found.runtime, found.newest, found.behind, found.news), ("core-ai", ours, False, []))
        files = watch.ON_MAIN["apple/coreai-models"]
        repair = "2026-12-21", "3af45d0e9" + "0" * 31, "Keep KV-cache state reads first"
        self.on_main(repair, ("2026-10-01", "a" * 40, "Before our revision"), path=files[0])
        self.on_main(("2026-12-22", "802ee4a3b" + "0" * 31, "Another model"), ("2026-12-22", "1" * 40, "In the same second"), repair,
                     path=files[3])
        found = self.found("core-ai main")
        self.assertEqual((found.newest, found.day, found.behind), ("802ee4a3b", "2026-12-22", True))
        self.assertEqual(found.news, ["802ee4a3b 2026-12-22 Another model", "111111111 2026-12-22 In the same second",
                                      "3af45d0e9 2026-12-21 Keep KV-cache state reads first"])
        self.assertFalse(self.found("core-ai").behind)
        code, said = self.table()
        self.assertEqual((code, said.count("3af45d0e9 2026-12-21 Keep KV-cache state reads first\n")), (0, 1))
        self.on_main(path=files[3])
        found = self.found("core-ai main")
        self.assertEqual((found.newest, found.behind), (None, False))
        self.assertIn(f"no commit on main touches {files[3]}", found.why)
        self.assertEqual(self.table()[0], 2)

    def test_one_platform_behind_is_behind(self):
        arms = self.arms()
        arms["onnxruntime-genai"]["mac"]["packages"]["onnxruntime-genai"] = "0.20.0"
        self.at("github:microsoft/onnxruntime-genai", "v0.20.0")
        self.at("pypi:onnxruntime-genai", "0.20.0")
        with patch.object(watch.json, "load", return_value={"arms": arms}):
            found = self.found("onnxruntime-genai")
        self.assertEqual((found.pins[-1], found.behind), ("0.20.0", len(found.pins) > 1))

    def test_a_place_without_an_answer_costs_its_own_line(self):
        """Not known is not level: no "all pins current", and no older version of another place in its stead."""
        self.answers["https://pypi.org/pypi/onnxruntime/json"] = None
        self.at("pypi:mlx", "99.1.0")
        found = self.found("onnxruntime")
        self.assertEqual((found.newest, found.day, found.behind), (None, None, False))
        self.assertTrue(self.found("mlx").behind)
        code, said = self.table()
        self.assertEqual(code, 2)
        self.assertIn("Could not look up onnxruntime: pypi:onnxruntime: no answer in 60 s. Nothing says these pins are current.", said)
        self.assertNotIn("all pins current", said)

    def test_a_lock_without_the_pin(self):
        """The table says it and does not end with "all level"; --json has no need of our pins."""
        arms = self.arms()
        del arms["onnxruntime-genai"]["mac"]["packages"]["onnxruntime"], arms["uzu"]
        with patch.object(watch.json, "load", return_value={"arms": arms}):
            found, (code, said) = {f.name: f for f in watch.look()}, self.table()
        for name in ("onnxruntime", "uzu"):
            self.assertEqual((found[name].pins, found[name].newest, found[name].behind), ([], None, False))
            self.assertIn("environment.lock.json does not say which version we run", found[name].why)
        self.assertEqual(found["mlx"].why, None)
        self.assertEqual(code, 2)
        self.assertIn("Could not look up onnxruntime, uzu:", said)
        with patch.object(watch, "open", side_effect=AssertionError("--json read a file"), create=True):
            self.assertEqual(watch.newest()["not_read"], {})

    def test_the_file_for_version_trigger_keeps_its_sources(self):
        """It acts on these four, so a version that is on Maven alone does not reach it."""
        self.at("maven:org.pytorch:executorch-android", "99.0.0")
        self.at("pypi:mlx", "99.1.0")
        self.assertEqual(watch.FOLLOWED, {"llama.cpp": "ggml-org/llama.cpp", "executorch": "pytorch/executorch",
                                          "mlx-swift": "ml-explore/mlx-swift", "mlx-swift-lm": "ml-explore/mlx-swift-lm"})
        found = watch.newest()
        self.assertEqual((found["executorch"], found["mlx"], found["not_read"]), (self.arms()["executorch"]["tag"], "99.1.0", {}))
        self.assertEqual(set(found), {line.name for line in watch.WATCHED} - {"core-ai main"} | {"releases", "not_read"})


if __name__ == "__main__":
    unittest.main()
