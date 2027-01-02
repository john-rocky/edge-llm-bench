"""One row of settings.tsv per launch. Catch each start before it reaches a phone or a computer."""
import contextlib
import copy
import csv
import io
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import places
import releases
import test_run

HERE = Path(__file__).resolve().parent
TREE = HERE.parent

CHIPS = {"SM-S942Q": "SM8850", "SM-S942U1": "SM8850"}
KINDS = {"litertlm": "x.litertlm", "gguf": "x.gguf", "pte": "x-xnnpack-4w.pte"}


def lines():
    with open(HERE / "testdata/settings.tsv", encoding="utf-8", newline="") as file:
        yield from csv.DictReader(file, delimiter="\t", quoting=csv.QUOTE_NONE)


def said(text):
    return [part for part in text.split("|") if part]


def holds(command, words):
    """`-t 4` stands in a command as two words, as `-t=4` or as the end of one of them."""
    parts = words.split(" ")
    return any(command[i:i + len(parts)] == parts for i in range(len(command))) or len(parts) == 2 and f"{parts[0]}={parts[1]}" in command \
        or len(parts) == 1 and any(word == parts[0] or word.startswith(parts[0] + "=") or word.endswith("/" + parts[0]) for word in command)


class Settings(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    folder, records = test_run.Runner.folder, test_run.Runner.records
    maxDiff = None

    def setUp(self):
        test_run.Runner.setUp(self)
        self.lists = self.read_folder(HERE / "lists")
        shutil.copytree(TREE / "prompts", self.root / "prompts")

    def launches(self, line):
        """The rows of the plan as (build, command, environment, folder, the record's settings)."""
        book = copy.copy(self.lists)
        self.read.return_value = book
        rid, kind = line["runtime"], book["runtimes"][line["runtime"]]["kinds"][0]
        start = line["file"].partition("*")[0]
        file = next((f for f in book["files"].values() if f["kind"] == kind and f["id"].startswith(start)), None) \
            or dict(id="own/pte/one", model="qwen3-0.6b", kind=kind, facts={"bits": 4}, **{"with": {"tokenizer": ""}})
        path = self.root / KINDS.get(kind, "model")
        if kind == "mlx":
            path.mkdir(exist_ok=True)
            (path / "config.json").write_text("{}", encoding="utf-8")
        else:
            path.write_bytes(b"1" * 64)
        file = {k: v for k, v in file.items() if k not in ("mark", "bytes", "revision", "made_for", "first_on")}
        # The stand-in cannot fill a folder of kept files.
        book["platforms"] = {k: r for k, r in book["platforms"].items() if r["setting"] != "keep_litert"}
        file["from"] = str(path)
        path.with_name("tokenizer.json").write_text("{}", encoding="utf-8")
        if "with" in file:
            file["with"] = {k: str(path) for k in file["with"]}
        book["files"] = {file["id"]: file}
        phone, here = Mock(), line["platform"] != "android-arm64"
        place = phone.Phone.return_value
        place.platform = line["platform"]
        place.facts.return_value = dict(test_run.FACTS, machine=line["machine"], chip=CHIPS.get(line["machine"]))
        place.state.return_value = {}
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, program, prepares: "/data/beside " + path.removeprefix("/data/")
        place.start.return_value = test_run.output()
        tags, self.fetched = line["release"].split(), []
        args = ["--runtime", rid, "--release", *tags, "--processor", line["processor"], "--file", file["id"], "--task", line["task"],
                "--launches", "1", "--replies", line.get("replies") or "1"] + [word for pair in said(line["asked"]) for word in ("--fact", pair)] + ([] if here else ["--on", "SERIAL42"])
        archive = self.root / "release"

        def program(entry, folder, platform):
            path = folder / entry["programs"][platform]["program"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"0" * 64)
            return path

        def fetch(entry, tag, platform):
            spec = entry["programs"][platform]
            self.fetched += releases.names_of(spec, tag) if "archive" in spec else [""]
            return archive

        def as_here(place):
            place.platform = line["platform"]

        with patch.dict(sys.modules, phone=phone), patch.object(releases, "known", return_value=[releases.describe(t)._replace(day="2026-03-01") for t in tags]), \
                patch.object(releases, "needed", return_value={}, create=True), \
                patch.object(releases, "fetch", side_effect=fetch), patch.object(releases, "program_of", side_effect=program), \
                patch.object(places.Here, "__init__", as_here), patch.object(places.Here, "facts", place.facts), \
                patch.object(places.Here, "start", place.start), patch.object(test_run.run.engines, "prepares", return_value=False), \
                patch.object(places, "cores", return_value=list(range(8))), patch("time.sleep"):
            shutil.rmtree(self.results, ignore_errors=True)
            self.said = io.StringIO()
            with contextlib.redirect_stdout(self.said), contextlib.redirect_stderr(self.said):
                test_run.run.main(["--into", str(self.results), "--wait", "0", *args])
        found = []
        if not self.results.exists():
            return found
        calls = [c.args for c in place.start.call_args_list if c.args[3] is not None]
        records = self.records()
        if line["platform"].startswith("mac-") and any(r["setting"] == "start_before" for r in test_run.run.read_lists.read()["platforms"].values()):
            self.assertEqual(len(calls), 2 * len(records))
            calls = calls[1::2]
        self.assertEqual(len(calls), len(records))
        for call, record in zip(calls, records):
            if rid == "mlx":
                self.assertEqual("usual", record["conditions"]["context"])
            command, environment, folder, _ = call
            found.append((record["settings"].get("build"), command, environment, folder, record["settings"]))
        return found

    def test_a_release_without_the_words(self):
        """Skip unsupported rest because it does not separate comparisons. Skip the release if the file requires unsupported draft decoding."""
        line = dict(next(r for r in lines() if (r["runtime"], r["release"], r["processor"]) == ("litert-lm", "v0.21.0", "cpu")), release="v0.18.0 v0.21.0", replies="2")
        for asked, told, said_so in (("rest=7", [False, True], "rest, so the runner skips rest=7\n"), ("", [True], "draft\n")):
            with self.subTest(asked):
                rests = [any(word in " ".join(command) for word in ("--sleep_between_iterations=", "--rest")) for _, command, *_ in self.launches(dict(line, asked=asked))]
                self.assertEqual(told, rests)
                self.assertEqual(1, self.said.getvalue().count("litert-lm v0.18.0 has no setting for " + said_so), self.said.getvalue())
                self.lists["files"] = {k: dict(f, facts=dict(f.get("facts", {}), draft=True)) for k, f in self.lists["files"].items()}

    def test_mac_cpu(self):
        line = dict(machine="Mac16,9", platform="mac-arm64", runtime="llama.cpp", processor="cpu", release="b13368",
                    file="qwen3-0.6b/gguf/Q4_K_M", task="short-chat", asked="")
        (_, command, env, _, settings), = self.launches(line)
        self.assertIn("--no-warmup", command)
        self.assertTrue(holds(command, "-t 8"))
        self.assertEqual(8, settings["threads"])

    def test_old_draft(self):
        for platform in ("linux-x64", "android-arm64"):
            for release, supported in (("b11468", False), ("b11469", True)):
                with self.subTest(platform=platform, release=release):
                    line = dict(machine="Another machine", platform=platform, runtime="llama.cpp", processor="cpu", release=release,
                                file="qwen3-0.6b/gguf/Q4_K_M", task="short-chat", asked="")
                    (_, command, _, _, _), = self.launches(line)
                    self.assertEqual(supported, "--spec-type" in command)

    def test_lab_phone(self):
        line = dict(machine="m1q-36", platform="android-arm64", runtime="llama.cpp", processor="cpu", release="b13368",
                    file="qwen3-0.6b/gguf/Q4_K_M", task="short-chat", asked="")
        (build, _, env, _, settings), = self.launches(line)
        self.assertEqual("snapdragon", build)
        self.assertIn("LD_LIBRARY_PATH", env)
        self.assertNotIn("LD_LIBRARY_PATH", settings)

    def test_kernels_are_built_before(self):
        """What a program compiles for a phone's GPU at its first start stays out of the starts that are measured."""
        for runtime, build in (("llama.cpp", "snapdragon"), ("litert-lm", "opencl")):
            entry = test_run.run.engines.on(self.lists["runtimes"][runtime], "android-arm64", build)
            self.assertTrue(test_run.run.engines.prepares(entry, "gpu"), runtime)

    def test_both_archives_of_a_release(self):
        """On a phone the program for the CPU and the one for the GPU come under two tags. They are one release."""
        entry = test_run.run.engines.on(self.lists["runtimes"]["litert-lm"], "android-arm64")
        def page(url, target=None):
            return [dict(tag_name="android-litert-lm-v0.21.0" + end, published_at="2026-01-01T00:00:00Z", prerelease=False, draft=False,
                         assets=[dict(name=f"litert-lm-v0.21.0{end}-android-arm64.tar.gz", browser_download_url="https://example.org/" + end, size=1, digest=None)])
                    for end in ("-pregpu", "")]
        with patch.object(releases, "request", side_effect=page):
            found = releases.known(entry, None, "android-arm64", (None, "opencl"))
        self.assertEqual([("v0.21.0", True)], [(r.name, r.there) for r in found])

    def test_the_lines(self):
        for number, line in enumerate(lines(), 2):
            with self.subTest(line=number, machine=line["machine"], runtime=line["runtime"], release=line["release"], processor=line["processor"]):
                found = self.launches(line)
                if line["refused"]:
                    self.assertEqual([], found)
                    self.assertRegex(self.said.getvalue(), line["refused"])
                    continue
                self.assertTrue(found, self.said.getvalue()[-600:])
                tags = line["release"].split()
                if line["build"] != "*":
                    self.assertEqual([None if line["build"] in ("-", "") else line["build"]] * len(tags), [build for build, *_ in found])
                if line["archive"]:
                    self.assertCountEqual([line["archive"].replace("{release}", tag) for tag in tags], self.fetched)
                if line["build"] == "*":
                    self.assertCountEqual(["vulkan", "cuda"], [build for build, *_ in found])
                for build, command, environment, folder, settings in found:
                    first, entry = line["before"].split(), test_run.run.engines.on(self.lists["runtimes"][line["runtime"]], line["platform"], build)
                    self.assertEqual(first, command[:len(first)])
                    starts, program = entry["run"][0], entry["programs"][line["platform"]]["program"]
                    self.assertEqual({"{python}": sys.executable, "{program}": Path(program).name}.get(starts, starts),
                                     Path(command[len(first)]).name if starts == "{program}" else command[len(first)], "what the command starts with")
                    wrong = ["lacks " + words for words in said(line["has"]) if not holds(command, words)]
                    wrong += ["has " + words for words in said(line["lacks"]) if holds(command, words)]
                    for pair in said(line["environment"]):
                        name, _, value = pair.partition("=")
                        value = value.replace("{folder}", folder)
                        if environment.get(name) != value:
                            wrong.append(f"{name} is {environment.get(name)}, not {value}")
                    wrong += ["sets " + name for name in said(line["environment_lacks"]) if name in environment]
                    wrong += [f"the record says {name} = {settings.get(name)}, not {value}" for name, _, value in (pair.partition("=") for pair in said(line["record"]))
                              if str(settings.get(name)) != value]
                    self.assertEqual([], wrong, json.dumps(command, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
