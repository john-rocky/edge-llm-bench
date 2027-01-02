"""Run with python3 -m unittest discover -s next -p test_engines.py."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import engines, read_lists
else:
    import engines
    import read_lists

HERE = Path(__file__).resolve().parent
PUBLIC = HERE / "lists" / "runtimes"
EXAMPLE = {"id": "example-engine", "label": "Example engine", "kinds": ["gguf"],
           "programs": {"linux-x64": {"program": "/bin/example-engine"}},
           "run": ["{program}", "{file}"], "reads": {"reply": "stdout"}}


class Checks(unittest.TestCase):
    def fault(self, words, **changes):
        messages = engines.faults_of({**EXAMPLE, **changes}, "example-engine.json:7")
        self.assertIn("example-engine.json:7: " + words, "\n".join(messages))

    def test_export_and_package_rules(self):
        self.fault("file_names: invalid expression", file_names="[")
        other = dict(file_names=".*", program="second", run=["{program}"], reads=dict(reply="stdout"))
        self.fault("by_file.file_names: invalid expression", by_file=dict(other, file_names="["))
        self.fault("by_file.program: give a file name", by_file=dict(other, program="../other"))
        self.fault("by_file.run: nothing fills", by_file=dict(other, run=["{wrong}"]))
        self.fault("by_file.1.program: give a file name", by_file=[other, dict(other, program="../other")])
        self.fault("by_file.0.replies.from: give the first release", by_file=[dict(other, replies={"from":{"mac-arm64":"v1"}})])
        self.fault("optional: use true or false", optional=1)
        self.fault("programs.mac-arm64.beside: give a list of file names",
                   programs={"mac-arm64": dict(program="example", beside=["../bad"])})

    def test_a_log_line_with_an_object_of_its_own(self):
        """One object is read: the last one that has a field which the rules name. Another one behind it, in a log for example, hides nothing, and
        what that object lacks is missing: no number of a warm-up and none of the model's own reply stands in for it."""
        entry = dict(reads=dict(reply="stdout", decode_tps={"json": "speed"}, ttft_ms={"json": "times.first"}))
        for out, err, wanted in ((b'{"speed": 5, "times": {"first": 2}}\n', b'log {"foo": 0}\n', (5, 2)), (b'{"speed": 5}\n{"speed": 7}\n', b"", (7, None)),
                                 (b"no object", b'{"speed": 9}', (9, None)), (b'{"speed": 5}\n{"speed": null}\n', b"", (None, None)), (b"none", b"", (None, None)),
                                 (b'Warm-up {"speed": 100}\n{"times": {"first": 3}}\n', b"", (None, 3))):
            measures = engines.reads(entry, out, err)[0]
            self.assertEqual(wanted, (measures.get("decode_tps"), measures.get("ttft_ms")), out)
        clock = dict(first_text_ms=1, last_text_ms=2, texts=2, end_ms=3)
        entry = dict(reads=dict(reply="stdout", outside={"json": "outside"}, decode_tps=[{"find": "none (.)"}, {"json": "speed"}]))
        said = json.dumps(dict(outside=clock)) + "\n"
        self.assertEqual({"outside": clock}, engines.reads(entry, said.encode(), b"")[1])
        self.assertEqual({}, engines.reads(entry, (said + '{"speed": 4}\n').encode(), b"")[1])

    def test_one_piece_of_text(self):
        """A single text chunk must have identical first and last timestamps."""
        one = dict(first_text_ms=1, last_text_ms=1, texts=1, end_ms=3)
        self.assertEqual(one, engines.outside_clock(one))
        self.assertIsNone(engines.outside_clock(dict(one, last_text_ms=2)))

    def test_defaults(self):
        def rules(n):
            return [{"set": {"threads": n}}]
        spec = dict(program="run", defaults=rules(2), builds={"other": dict(defaults=rules(3))})
        entry = dict(EXAMPLE, settings=dict(threads=["-t", "{value}"]), defaults=rules(1), programs={"linux-x64": spec})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        self.assertEqual(rules(2), engines.on(entry, "linux-x64")["defaults"])
        self.assertEqual(rules(3), engines.on(entry, "linux-x64", "other")["defaults"])
        spec["builds"]["other"]["settings"] = {}
        self.assertIn("threads", " ".join(engines.faults_of(entry, "entry")))

    def test_environment_by_processor(self):
        cpu = dict(environment=dict(A="{folder}", B="{chat}"))
        entry = dict(EXAMPLE, processors={"cpu": cpu, "gpu": []},
                     programs={"linux-x64": dict(program="tool", environment=dict(A="one", C="three"))})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        for processor, wanted in (("cpu", dict(A="here", B="hello", C="three")), ("gpu", dict(A="one", C="three"))):
            self.assertEqual({"chat"} if processor == "cpu" else set(), engines.chat_places(entry, processor, {}, 1))
            self.assertEqual(wanted, engines.command(entry, "here", dict(file="f", chat="hello"), {}, processor)[1])
        cpu["environment"]["B"] = "{typo}"
        self.assertIn("processors.cpu.environment.B", " ".join(engines.faults_of(entry, "entry")))

    def test_reply_rules(self):
        rules = dict(add=["--count={value}"], each="^Next$", anew="A fresh conversation.")
        self.fault("replies: use an object with add, each and anew.", replies=True)
        for change, why in ((dict(add="--count={value}"), "add: use arguments with {value}"),
                            (dict(add=["{value}", 2]), "add: expected text"),
                            (dict(add=["{value}", "{nothing}"]), "add: nothing fills {nothing}"),
                            (dict(each="["), "each: invalid expression"),
                            (dict(each=1), "each: missing expression"),
                            (dict(anew=" "), "anew: say how each question starts afresh"),
                            (dict(anew=True), "anew: say how each question starts afresh"),
                            (dict(ech="^Next$"), "ech: did you mean each?")):
            with self.subTest(change):
                self.fault("replies." + why, replies=dict(rules, **change))
        platform = dict(program="example", replies=rules, builds={"other": dict(replies=dict(rules, each="^More$"))})
        entry = dict(EXAMPLE, programs={"linux-x64": platform}, settings={"thinking": ["--think", "{value}"]})
        self.assertEqual([], engines.faults_of(entry, "example.json"))
        for build, each in ((None, "^Next$"), ("other", "^More$")):
            engine = engines.on(entry, "linux-x64", build)
            self.assertEqual(each, engine["replies"]["each"])
            command, _ = engines.command(engine, "", dict(file="file", replies=3), {"thinking": False}, "cpu")
            self.assertEqual(["example", "file", "--think", "false", "--count=3"], command)
        platform["builds"]["other"]["replies"]["each"] = "("
        source = json.dumps(entry, indent=2)
        line = source[:source.index('"each": "("')].count("\n") + 1
        message, = engines.faults_of(entry, "example.json", source)
        self.assertIn(f"example.json:{line}: programs.linux-x64.builds.other.replies.each: invalid expression", message)
        self.assertIn('Try "^<<< reply [0-9]+ >>>$".', message)

    def test_outside_rule(self):
        for rule in ("clock=(.*)", {"find": "(.*)"}, [{"json": "clock"}], {"json": ""}, {"json": "clock", "times": 1000}):
            with self.subTest(rule):
                self.fault("reads.outside", reads=dict(outside=rule))

    def test_words_for_off(self):
        entry = dict(EXAMPLE, settings={"draft": {"on": ["--draft", "{draft}"], "off": ["--draft", "none"]}})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        for value, words in ((True, "small.gguf"), (False, "none")):
            argv, _ = engines.command(entry, "", dict(file="a", draft="small.gguf"), {"draft": value}, "cpu")
            self.assertEqual(["--draft", words], argv[-2:])
        self.fault("settings.draft.off: expected arguments", settings={"draft": {"on": ["--draft"]}})
        self.fault("fixed: expected an object", fixed="greedy")

    def test_a_value_that_a_list_holds_as_text(self):
        """A list says false as a text too, and a value that has no words is no switch that is off."""
        switch = dict(EXAMPLE, settings={"thinking": {"on": ["--think"]}, "context": {"4096": ["-c", "4096"]}, "fast": ["--fast"]})
        for name, value, words in (("thinking", "false", []), ("thinking", False, []), ("thinking", "true", ["--think"]), ("fast", "false", []),
                                   ("context", "4096", ["-c", "4096"]), ("context", False, None), ("context", 1024, None)):
            with self.subTest(name, value=value):
                self.assertEqual(words, engines.words_for(switch, name, value))

    def test_words_for_each_value(self):
        """A value has its own words; "on" stands for every other one."""
        table = {"q8": ["--tidy"], "f16": []}
        entry = dict(EXAMPLE, settings={"cache": table})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        plain, _ = engines.command(entry, "", dict(file="a"), {}, "cpu")
        for value, words in (("q8", ["--tidy"]), ("f16", [])):
            self.assertEqual(plain + words, engines.command(entry, "", dict(file="a"), {"cache": value}, "cpu")[0])
        with self.assertRaisesRegex(ValueError, "example-engine has no words for cache=q4. It knows: q8, f16"):
            engines.command(entry, "", dict(file="a"), {"cache": "q4"}, "cpu")
        entry["settings"] = {"cache": dict(table, on=["--cache", "{value}"], off=[])}
        self.assertEqual(plain + ["--cache", "q4"], engines.command(entry, "", dict(file="a"), {"cache": "q4"}, "cpu")[0])
        self.assertEqual(plain, engines.command(entry, "", dict(file="a"), {"cache": False}, "cpu")[0])
        self.fault("settings.cache.on: expected arguments", settings={"cache": {}})

    def test_android_local_build(self):
        entry = json.loads((PUBLIC / "onnxruntime-genai.json").read_bytes())
        host, build = "android-arm64", "ort1.33.0"
        path = str(HERE / "local")
        entry["programs"][host]["builds"] = {build:dict(program=path)}
        spec = engines.on(entry, host, build)["programs"][host]
        self.assertEqual(path, spec["program"])
        self.assertNotIn("archive", spec)

    def test_builds(self):
        """One release holds several programs. A build says what differs from the platform's own."""
        spec = {"archive": "a-{release}.zip", "program": "tool", "environment": {"A": "1"},
                "builds": {"fast": {"archive": ["a-{release}-fast.zip", "fast-libraries.zip"], "processors": {"gpu": ["--gpu"], "npu": []}},
                           "same": {"archive": "a-{release}-same.zip"}, "mine": {"program": os.path.abspath("/bin/tool"), "processors": {"gpu": ["--mine"]}}}}
        entry = dict(EXAMPLE, programs={"linux-x64": spec}, processors={"cpu": []})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        every = [("cpu", None), ("gpu", "fast"), ("npu", "fast"), ("cpu", "same"), ("gpu", "mine")]
        self.assertEqual(every, engines.ways(entry, "linux-x64"))
        self.assertEqual(every, engines.ways(engines.on(entry, "linux-x64"), "linux-x64"))
        self.assertEqual([("gpu", "fast"), ("npu", "fast")], engines.ways(entry, "linux-x64", "fast"))
        self.assertEqual([("cpu", None)], engines.ways(dict(entry, programs={"mac-arm64": spec}), "linux-x64"))
        fast = engines.on(entry, "linux-x64", "fast")
        self.assertEqual(fast, engines.on(engines.on(entry, "linux-x64"), "linux-x64", "fast"))
        self.assertEqual(dict(program="tool", environment={"A": "1"}, build="fast"),
                         {k: fast["programs"]["linux-x64"].get(k) for k in ("program", "environment", "build")})
        argv, env = engines.command(fast, "", dict(file="a"), {}, "gpu")
        self.assertEqual(("--gpu", {"A": "1"}), (argv[-1], env))
        # A program of this computer does not come in the archive of the others.
        self.assertEqual({"program": os.path.abspath("/bin/tool")}, {k: v for k, v in engines.on(entry, "linux-x64", "mine")["programs"]["linux-x64"].items() if k in ("archive", "program")})
        for named in (False, True):
            if named:
                spec["build"] = "plain"
                self.assertEqual([], engines.faults_of(entry, "entry"))
                self.assertEqual([("cpu", "plain"), *every[1:]], engines.ways(entry, "linux-x64"))
                self.assertEqual([("cpu", "plain")], engines.ways(entry, "linux-x64", "plain"))
            with self.assertRaisesRegex(ValueError, "example-engine has no build slow for linux-x64. It has: " + "plain, " * named + "fast, same, mine"):
                engines.on(entry, "linux-x64", "slow")
        with self.assertRaisesRegex(ValueError, "no build slow for linux-x64. It has: one program without a name"):
            engines.on(dict(EXAMPLE, programs={"linux-x64": {"program": "/bin/tool"}}), "linux-x64", "slow")

    def test_faults_of_builds(self):
        good = {"archive": "a-{release}.zip", "program": "tool"}
        for change, fault in (({"builds": {"fast": {"procesors": {}}}}, "builds.fast.procesors: did you mean processors?"),
                              ({"builds": {"fast": {"releases": "github:ORG/other"}}}, "builds.fast.releases: "),
                              ({"builds": {"fast": {"builds": {}}}}, "builds.fast.builds: "),
                              ({"builds": {"fast": {"archive": []}}}, "builds.fast.archive: expected a name"),
                              ({"builds": {"fast": {"archive": ["a.zip", "{version}.zip"]}}}, "builds.fast.archive: nothing fills {version}"),
                              ({"builds": {"fast": "a.zip"}}, "builds.fast: use"),
                              ({"builds": []}, "builds: expected an object like"),
                              ({"build": "", "builds": {"fast": {}}}, "build: expected a name"),
                              ({"build": "fast", "builds": {"fast": {}}}, "builds.fast: this name is empty or the platform's own program has it"),
                              ({"program": "", "builds": {"fast": {}}}, "builds.fast.program: missing program")):
            with self.subTest(change):
                found = engines.faults_of(dict(EXAMPLE, programs={"linux-x64": {**good, **change}}), "entry")
                self.assertTrue([f for f in found if "programs.linux-x64." + fault in f], found)
        self.assertEqual([], engines.faults_of(dict(EXAMPLE, programs={"linux-x64": {"archive": "a.zip", "builds": {"fast": {"program": "tool"}}, "program": "b"}}), "entry"))

    def test_prepare(self):
        entry = dict(EXAMPLE, processors={"cpu": [], "gpu": {"add": ["--gpu"], "prepare": True}, "npu": {"prepare": False}})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        self.assertEqual([False, True, False, False], [engines.prepares(entry, p) for p in ("cpu", "gpu", "npu", "tpu")])
        self.fault("processors.gpu.prepare: use true or false", processors={"gpu": {"add": [], "prepare": "yes"}})
        # LiteRT-LM on a phone writes its caches beside the model with the first start, on both processors.
        shipped = json.loads((Path(__file__).resolve().parent / "lists/runtimes/litert-lm.json").read_text(encoding="utf-8"))
        self.assertEqual([True, True], [engines.prepares(engines.on(shipped, "android-arm64", build), p) for p, build in (("cpu", None), ("gpu", "opencl"))])

    def test_held(self):
        entry = dict(EXAMPLE, processors={"cpu": [], "gpu": {"add": ["--gpu"], "held": {"windows-x64": "nobody can tell which GPU ran"}}})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        self.assertEqual("nobody can tell which GPU ran", engines.held(entry, "windows-x64", "gpu"))
        self.assertEqual([None] * 3, [engines.held(entry, *place) for place in (("linux-x64", "gpu"), ("windows-x64", "cpu"), ("windows-x64", "npu"))])
        self.fault("processors.gpu.held.windows-x64: say in words why", processors={"gpu": {"add": [], "held": {"windows-x64": True}}})

    def test_where_the_reply_is(self):
        """In bytes of standard output, from its first letter to its last, whatever stands around it."""
        text = "Ladezeit: 3 ms \u2714\n> Warum?\n\n  Ja, \u00fcberall.\n\n[ 9 t/s ]\n"
        out = text.encode()
        for rule, reply in (("stdout", text.strip()), (r"^> [^\n]*\n(.*?)\[ ", "Ja, \u00fcberall."), ({"find": r"^> [^\n]*\n(.*?)\[ "}, "Ja, \u00fcberall.")):
            for noise in (b"", b"\xff\xfe "):       # what is no text moves nothing
                with self.subTest(rule, noise=noise):
                    begin, end = engines.where(dict(reads=dict(reply=rule)), noise + out, b"messages")
                    said = (noise + out)[begin:end]
                    self.assertEqual(noise.strip() + b" " + reply.encode() if noise and rule == "stdout" else reply.encode(), said)
        twice = b"> a\nfirst\n[ 1 ]\n> b\nsecond\n[ 2 ]\n"        # the last one counts, as in reads()
        begin, end = engines.where(dict(reads=dict(reply=r"^> [^\n]*\n(.*?)\n\[ ")), twice, b"")
        self.assertEqual(b"second", twice[begin:end])
        for rule, out, err, why in ((None, b"text", b"", "does not show its reply"), ("^R (.*)$", b"text", b"", "does not show its reply here"),
                                    ("^R (.*)$", b"text", b"R yes", "among the messages"), ("stdout", b" \n", b"", "is empty"),
                                    ("^R(?:x|(y))$", b"Rx", b"", "does not show its reply here"),
                                    ({"json": "a.b"}, b'{"a": {"b": "yes"}}', b"", "printed when all is over")):
            with self.subTest(why):
                self.assertIn(why, engines.where(dict(reads=dict(reply=rule) if rule else {}), out, err))

    def test_required(self):
        for key in EXAMPLE:
            problem = "expected" if key == "kinds" else "missing"
            entry = EXAMPLE.copy()
            del entry[key]
            with self.subTest(key=key):
                self.assertIn(f"{key}: {problem}", engines.faults_of(entry, "entry")[0])
        self.assertIn("entry: expected an object", engines.faults_of([], "entry")[0])
        self.fault("programs.linux-x64.program: missing program", programs={"linux-x64": {}})
        self.fault("programs.linux-arm64: use", programs={"linux-arm64": []})
        self.fault("programs.linux-x64.environment: expected an object like", programs={"linux-x64": {"program": "x", "environment": []}})
        self.fault("run: expected arguments", run="{program}")
        self.fault("processors: expected an object", processors={})
        self.fault("settings: expected an object", settings=[])
        self.fault("settings.threads: expected arguments", settings={"threads": []})
        self.fault("kinds: expected a nonempty list", kinds=[])
        self.fault("releases: use", releases="missing")
        self.fault("runner: use", runner="unknown")

    def test_matrix(self):
        entry = {k: EXAMPLE[k] for k in ("id", "label", "kinds")}
        matrix = dict(entry, runner="matrix")
        self.assertEqual([], engines.faults_of(matrix, "entry"))
        self.assertEqual(["gpu", "cpu"], engines.processors_of({"id": "x", "runner": "matrix", "also": {"a": "gpu", "b": {"mac": "gpu"}, "c": "cpu"}}))
        self.assertEqual(matrix, engines.on(matrix, "mac-arm64"))
        self.fault("label: missing", label="", runner="matrix")

    def test_expression(self):
        self.fault("reads.rate: invalid expression", reads={"rate": "("})
        for pattern, groups in [("text", 0), ("(a)(b)", 2)]:
            self.fault(f"reads.reply: expected exactly one group, found {groups}", reads={"reply": pattern})
        self.fault("reads.rate.find: missing expression", reads={"rate": {"times": 2}})
        self.fault("reads.rate.times: use a positive factor", reads={"rate": {"find": "(.)", "times": 0}})
        self.fault("reads.rate.json: use a field path", reads={"rate": {"json": "a..b"}})
        self.fault("version.read: invalid expression", version={"run": ["{program}"], "read": "["})
        self.fault("version: use", version="x")
        self.fault("version.read: missing expression", version={"run": ["{program}"], "read": {"json": "tag"}})
        self.fault("version.run: missing command", version={"read": "(.)"})

    def test_names(self):
        self.fault("proccessors: did you mean processors?", proccessors={})
        self.fault("programs.linux-x64.progam: did you mean program?", programs={"linux-x64": {"progam": "x"}})
        self.fault("programs.linux: unknown platform", programs={"linux": {"program": "x"}})
        self.fault("run: nothing fills {tokns}. Try {tokens}", run=["{tokns}"])
        self.fault("processors.cpu: nothing fills {value}", processors={"cpu": ["{value}"]})
        self.fault("settings.test: nothing fills {oops}", settings={"test": ["--x={oops}"]})
        self.fault("run: expected text", run=[3])
        self.fault("programs.windows-arm64.archive: nothing fills {file}",
                   programs={"windows-arm64": {"program": "x", "archive": "{file}.zip"}})
        self.fault("programs.mac-x64.environment.A: nothing fills {bad}",
                   programs={"mac-x64": {"program": "x", "environment": {"A": "{bad}/lib"}}})

    def test_the_clock_outside_has_its_own_names(self):
        for name in ("start_to_reply_ms", "start_to_end_ms"):
            self.fault(f'reads.{name}: the clock outside the program gives this. Use "ttft_ms"', reads={"reply": "stdout", name: "first ([0-9.]+) ms"})
        self.assertEqual([], engines.faults_of(dict(EXAMPLE, reads={"reply": "stdout", "ttft_ms": "first ([0-9.]+) ms"}), "entry"))

    def test_releases(self):
        release = {"from": "github:ORG/example-engine", "names": "b[0-9]+", "early": True}
        self.assertEqual([], engines.faults_of(dict(EXAMPLE, releases=release), "entry"))
        self.fault("releases.from: use", releases={"early": False})
        self.fault("releases.from: use", releases={"from": "https://example.org/list"})
        self.fault("releases: use", releases="file:example.json")
        self.fault("releases.early: use true or false", releases=dict(release, early=1))
        self.fault("releases.names: invalid expression", releases=dict(release, names="["))
        self.fault("releases.names: missing expression", releases=dict(release, names=3))
        self.fault("releases.name: did you mean names?", releases=dict(release, name="b"))
        text = {"names": "(b[0-9]+)-win-cuda.*", "build": "cuda"}
        self.assertEqual([], engines.faults_of(dict(EXAMPLE, release_texts=[text]), "entry"))
        self.fault("release_texts.0: use", release_texts="b[0-9]+")
        self.fault("release_texts.0: use", release_texts=[{"names": "(b[0-9]+)-cpu"}])
        self.fault("release_texts.1.names: expected exactly one group, found 0", release_texts=[text, dict(text, names="b[0-9]+")])
        self.fault("release_texts.0.name: did you mean names?", release_texts=[dict(text, name="b")])

    def test_programs_that_count_by_themselves(self):
        for names in ([], ["mlx-lm", "mlx-swift"]):
            self.assertEqual([], engines.faults_of(dict(EXAMPLE, counted_apart=names), "entry"))
        for names in ("mlx-lm", ["mlx-lm", ""], [1], None, {"mlx-lm": True}):
            with self.subTest(names):
                self.fault("counted_apart: expected the names of programs", counted_apart=names)

    def test_processor(self):
        self.fault("processors.gpu.add: expected arguments", processors={"gpu": {"add": "--gpu"}})
        self.fault("processors.gpu.proof: invalid expression", processors={"gpu": {"proof": "["}})
        self.fault("processors.gpu.proof: missing expression. Use words the program prints.",
                   processors={"gpu": {"proof": ""}})
        self.fault("processors.gpu.proof: missing expression", processors={"gpu": {"proof": []}})
        self.fault("processors.gpu.prof: did you mean proof?", processors={"gpu": {"prof": "x"}})
        self.fault("warm_up: use true or false", warm_up=0)

    def test_platform_fields(self):
        overrides = dict(run=["{program}"], processors={"gpu": []}, settings={}, reads={"rate": "(.)"},
                         version={"run": ["{program}"], "read": "(.)"}, releases="pypi:example-engine", warm_up=False)
        entry = dict(EXAMPLE, processors={"cpu": []}, settings={"threads": ["-t", "{value}"]}, warm_up=True,
                     programs={**EXAMPLE["programs"], "mac-arm64": dict(overrides, program="example-engine")})
        self.assertEqual([], engines.faults_of(entry, "entry"))
        mac = engines.on(entry, "mac-arm64")
        self.assertEqual(overrides, {key: mac[key] for key in overrides})
        self.assertEqual({"mac-arm64": entry["programs"]["mac-arm64"]}, mac["programs"])
        self.assertNotIn("program", mac)
        self.assertEqual(entry["label"], mac["label"])
        linux = engines.on(entry, "linux-x64")
        self.assertTrue(linux["warm_up"])
        self.assertEqual({"reply": "stdout"}, linux["reads"])
        self.assertNotIn("version", linux)

    def test_platform_faults(self):
        spec = dict(program="example-engine", run=[], processors={"gpu": {"proof": "("}},
                    settings={"threads": [3]}, reads={"rate": "x"}, version={"read": "x"},
                    releases={"from": "pypi:example-engine", "names": "["}, warm_up="false")
        entry = dict(EXAMPLE, programs={"mac-arm64": spec, **EXAMPLE["programs"]})
        source = json.dumps(entry, indent=2)
        faults = engines.faults_of(entry, "example-engine.json", source)
        for path, problem in [("run", "expected arguments"), ("processors.gpu.proof", "invalid expression"),
                              ("settings.threads", "expected text"), ("reads.rate", "expected exactly one group"),
                              ("version.read", "expected exactly one group"), ("releases.names", "invalid expression"),
                              ("warm_up", "use true or false")]:
            line = source[:source.index(json.dumps(path.split(".")[-1]), source.index('"mac-arm64"'))].count("\n") + 1
            self.assertIn(f"example-engine.json:{line}: programs.mac-arm64.{path}: {problem}", "\n".join(faults))

    def test_top_folder(self):
        self.fault("programs.linux-x64.program: nothing fills {release}. Write a plain path",
                   programs={"linux-x64": {"archive": "{release}.zip", "program": "{release}/example-engine"}})

    def test_override(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, BENCH_MINE=tmp):
            mine = Path(tmp) / "runtimes"
            mine.mkdir()
            name = "example-engine.json"
            (Path(tmp) / name).write_text(json.dumps(EXAMPLE), encoding="utf-8")
            (mine / name).write_text(json.dumps(dict(EXAMPLE, label="Example 2B")), encoding="utf-8")
            result = engines.load(tmp, mine)
            self.assertEqual("Example 2B", result.entries["example-engine"]["label"])
            self.assertIn("example-engine replaces", result.notes[0])
            self.assertIn(str(mine / name), result.notes[0])
            self.assertIn("example-engine", engines.load().entries)
            self.assertIn("mlx", engines.load().entries)

    def test_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "example-engine.json"
            for source, words in [('{\n "id": }', ":2: Expecting value"),
                                  ('{\n "proccessors": {}\n}', ":2: proccessors: did you mean processors?")]:
                file.write_text(source, encoding="utf-8")
                result = subprocess.run([sys.executable, str(HERE / "engines.py"), "check", str(file)],
                                        capture_output=True, encoding="utf-8")
                self.assertEqual(1, result.returncode)
                self.assertIn(str(file) + words, result.stdout)
                self.assertFalse(engines.load(tmp).entries)
            file.write_text(json.dumps(dict(EXAMPLE, reads={"rate": "(a)(b)"}), indent=2), encoding="utf-8")
            source = file.read_text(encoding="utf-8")
            line = source[:source.index('"rate"')].count("\n") + 1
            self.assertIn(f"{file}:{line}: reads.rate: expected exactly one group", engines.load(file).faults[0])


class Output(unittest.TestCase):
    def test_parts(self):
        entry = dict(EXAMPLE, replies={"each": r"^next (\d+)$"})
        banner = "prêt\r\nnext 1\r\n".encode()
        out = banner + b"one\r\nnext 2\r\ntwo"
        err = b"rate=9\nnext 2\nrate=2"
        # The messages come with the line of their mark, which can hold a time.
        self.assertEqual([(len(banner), b"one\r\n", b""), (len(out) - 3, b"two", b"next 2\nrate=2")],
                         engines.parts(entry, out, err))
        self.assertEqual([], engines.parts(entry, b"starting", err))

    def test_last(self):
        rules = {"rate": r"rate=(\S+)", "reply_tokens": r"tokens=(\S+)", "missing": r"absent=(.)"}
        result = engines.reads({"reads": rules}, b"rate=9\ntokens=1,100", b"rate=4 rate=1,234.5")
        self.assertIsInstance(result[1]["reply_tokens"], int)
        self.assertEqual(({"rate": 1234.5}, {"reply_tokens": 1100}, "", ["the program does not show its reply"]), result)

    def test_invalid(self):
        for value in ["inf", "NaN", "0", "-3", "bad"]:
            with self.subTest(value=value):
                m, c, _, notes = engines.reads({"reads": {"rate": r"rate=(\S+)"}},
                                              ("rate=1 rate=" + value).encode(), b"")
                self.assertFalse(m or c)
                self.assertIn("rate: ignored", notes[-1])
                self.assertIn(value, notes[-1])

    def test_json(self):
        rules = {"ttft_ms": {"json": "timings.first_ms"}, "reply": {"json": "text"},
                 "reply_tokens": {"json": "count"}}
        result = engines.reads({"reads": rules}, b'{"count": 2}\n{bad}',
                               b'event: {\n"text": "hi", "timings": {"first_ms": 4.5}}\nend')
        self.assertEqual(({"ttft_ms": 4.5}, {}, "hi", []), result)
        for place, reply in (("0", "one"), ("1", "two"), ("2", ""), ("-1", ""), ("x", ""), ("", "")):
            with self.subTest(place):
                self.assertEqual(reply, engines.reads({"reads": {"reply": {"json": f"choices.{place}.text"}}}, b'{"choices": [{"text": "one"}, {"text": "two"}]}', b"")[2])

    def test_outside(self):
        entry = dict(EXAMPLE, reads=dict(reply="stdout", outside={"json": "times.0"}))
        clock = dict(first_text_ms=0, last_text_ms=2, texts=2, end_ms=2)
        def read(value):
            return engines.reads(entry, b"yes", json.dumps(dict(times=[value])).encode())
        self.assertEqual(({}, dict(outside=clock), "yes", []), read(clock))
        self.assertEqual(({}, {}, "yes", []), engines.reads(entry, b"yes", b""))
        for wrong in (None, "2", [1, 2], {}, dict(clock, texts=0), dict(clock, texts=True), dict(clock, texts=2.5), dict(clock, first_text_ms=-1),
                      dict(clock, first_text_ms=3), dict(clock, end_ms=1), dict(clock, end_ms=float("inf")), dict(clock, last_text_ms=float("nan")),
                      dict(clock, end_ms=None), dict(clock, first_text_ms=False), dict(clock, end_ms="2")):
            with self.subTest(wrong):
                m, fields, reply, notes = read(wrong)
                self.assertEqual(({}, {}, "yes", 1), (m, fields, reply, len(notes)))
                self.assertIn("outside", notes[0])

    def test_reply(self):
        self.assertEqual("a\ufffdb", engines.reads(EXAMPLE, b"a\xffb", b"noise")[2])
        self.assertEqual("a\nb", engines.reads({"reads": {"reply": "<(.*?)>"}}, b"<c><a\nb>", b"")[2])

    def test_proof(self):
        entry = dict(EXAMPLE, processors={"gpu": {"add": ["--gpu"], "proof": "^running on (GPU)$"}, "cpu": []})
        entry = engines.on(entry, "linux-x64")
        self.assertIsNone(engines.ran_on(entry, "cpu", b"", b""))
        self.assertIs(engines.ran_on(entry, "gpu", b"running on CPU", b""), False)
        self.assertIs(engines.ran_on(entry, "gpu", b"start\nrunning on GPU", b""), True)
        self.assertIs(engines.ran_on(entry, "gpu", b"", b"running on GPU\nend"), True)


def log(name):
    return (HERE / "testdata" / (name + ".txt")).read_bytes()


# A program that prints the question again, turns a spinner, and writes its numbers as text behind the reply.
TALKS = dict(EXAMPLE, reads={
    "prefill_tps": r"(?:\[ Prompt: |prompt eval time =.*?ms per token,\s*|\"prompt_per_second\":\s*)([\w.,+-]+)",
    "decode_tps": r"(?:\| Generation: |(?<!prompt )eval time =.*?ms per token,\s*|\"predicted_per_second\":\s*)([\w.,+-]+)",
    "prompt_tokens": r"(?:prompt eval time =.*?ms /\s*|\"prompt_n\":\s*)(\d+)",
    "reply_tokens": r"(?:(?<!prompt )eval time =.*?ms /\s*|\"predicted_n\":\s*)(\d+)",
    "ttft_ms": r"\"prompt_ms\":\s*([\w.,+-]+)",
    "reply": r"^> (?:{prompt}|.*? \.\.\. \(truncated\)|[^\n]*)\s*\n\s*(?:[-|/\\ ]\x08)*(.*?)(?=\s*(?:\d+\.\d+\.\d+\.\d+ I slot |common_memory_breakdown_print:|\[ Prompt: ))"})


class Entries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = engines.load(PUBLIC)
        if result.faults:
            raise AssertionError(result.faults)
        cls.entries = result.entries

    def entry(self, key, platform="mac-arm64"):
        return engines.on(self.entries[key], platform)

    def test_iphone_question_clock(self):
        # Parsing app output needs no downloads or installed app.
        with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]), patch.dict(sys.modules, fetch=unittest.mock.Mock()):
            import iphone
        for runtime in ("llama.cpp", "litert-lm", "mlx-swift"):
            entry = self.entry(runtime, "ios-arm64")
            for ms in (230, None):
                metrics = dict(totalGenerationTimeSeconds=1, stopReason="stop", promptTokenCount=20,
                               generatedTokenCount=10, promptTokensPerSecond=125, decodeTokensPerSecond=12)
                if ms: metrics["firstTokenLatencyMS"] = ms
                if runtime == "litert-lm": metrics["firstTokenDecodedMS"] = 200
                row = dict(metrics=metrics, outputSample="Text", parameters=dict(maxTokens=10),
                           conditions=dict(chatTemplate="jinja", thinking=True))
                iphone.question_pass(row, {"--runtime":runtime, "--tokens":"10", "--thinking":"true"})
                numbers, fields, _, notes = engines.reads(entry, json.dumps(row).encode(), b"")
                self.assertEqual(fields.get("outside"), dict(first_text_ms=ms) if ms else None)
                self.assertFalse(any("outside:" in note for note in notes))
                if runtime == "litert-lm": self.assertEqual(numbers["ttft_ms"], 200)

    def sample(self, entry, name, prefill, decode, prompt, generated, first=None, chat=None):
        m, c, reply, notes = engines.reads(entry, log(name), b"", chat=chat)
        self.assertEqual([] if "reply" in entry["reads"] else ["the program does not show its reply"], notes)
        self.assertEqual({"prompt_tokens": prompt, "reply_tokens": generated}, c)
        if first is not None:
            self.assertAlmostEqual(first, m.pop("ttft_ms"))
        self.assertEqual({"prefill_tps": prefill, "decode_tps": decode}, m)
        return reply

    def test_llama(self):
        entry = dict(self.entry("llama.cpp", "android-arm64"), reads=TALKS["reads"])
        m, c, reply, notes = engines.reads(entry, log("llama-reply"), log("llama-cpu"))
        self.assertEqual(({"prefill_tps": 2.4, "decode_tps": 0.4}, {}, []), (m, c, notes))
        self.assertEqual("[Start thinking]\n\nThinking Process:\n\n1.  **Analyze the Request:**", reply)
        self.sample(entry, "llama-server", 657.1665744327615, 76.58473105492753, 19, 128, 28.912)
        self.assertEqual(["{program}", "--version"], entry["version"]["run"])
        self.assertIsNone(re.search(entry["version"]["read"], "version: 1.2.0-dev"))
        for name, build in [("llama-version", "13793"), ("llama-server", "13368")]:
            self.assertEqual([build], re.findall(entry["version"]["read"], log(name).decode("utf-8")))
        self.assertEqual({"from": "github:ggml-org/llama.cpp", "names": "b[0-9]+", "early": True}, entry["releases"])

    def test_a_question_printed_again(self):
        """Some programs print the question before they answer: all of it, or its first letters and a mark. None of it is their reply."""
        entry = TALKS
        many = "Read this. " + "One more sentence of a few words.\n" * 40 + "What did you read?"
        wide = "a" + "\u0142" * 400
        cut = lambda text: text.encode()[:500] + b" ... (truncated)"
        for question, echo in (("Why?", b"Why?"), ("First line.\nWhy?\n", b"First line.\nWhy?"), ("One.\n\n  Two?", b"One.\r\n\r\n  Two?"),
                               (many, cut(many)), (wide, cut(wide)), ("What is \u0142?", b"What is ??")):
            for spinner in (b"", b"|\b \b", b"|\b/\b-\b\\\b \b"):
                for reply in ("Yes.\n\n> so they say\nIt is.", "- one\n- two", ""):
                    with self.subTest(echo=echo[-20:], spinner=spinner, reply=reply):
                        out = b"banner\n\n> " + echo + b"\n\n" + spinner + reply.encode() + b"\n\n[ Prompt: 100.0 t/s | Generation: 50.0 t/s ]\n"
                        self.assertEqual(reply, engines.reads(entry, out, b"", question)[2])
                        span = engines.where(entry, out, b"", question)
                        self.assertEqual(reply.encode() or "the reply is empty", out[slice(*span)] if reply else span)

    def test_numbers_behind_the_reply(self):
        entry = TALKS
        text = self.sample(entry, "llama-cli", 362.7, 193, 20, 128)
        self.assertTrue(text.startswith("Imagine you"))
        self.assertTrue(text.endswith("The cloud does the"))
        lines = log("llama-cli").splitlines(keepends=True)
        rates = engines.reads(entry, b"", b"".join(lines[:-1]))[0]
        self.assertEqual({"prefill_tps": 362.75, "decode_tps": 192.97}, rates)

    def test_buffers(self):
        entry = self.entry("llama.cpp")
        cpu = log("llama-cpu")
        self.assertIs(engines.ran_on(entry, "cpu", b"", cpu), True)
        self.assertIs(engines.ran_on(entry, "gpu", b"", cpu), False)
        self.assertIs(engines.ran_on(entry, "cpu", b"", cpu.splitlines()[0]), False)
        self.assertIs(engines.ran_on(entry, "gpu", b"", log("llama-npu")), False)
        lines = log("llama-gpu").splitlines()
        self.assertTrue(any(b"MTL" in line for line in lines))
        for line in lines:
            with self.subTest(line=line):
                # The listed archives for the other systems hold no program for their GPU.
                self.assertIs(engines.ran_on(entry, "gpu", b"", line), b"MTL" in line)
                self.assertIs(engines.ran_on(entry, "cpu", cpu, line), False)
                for other in [line.replace(b"model", b"compute"), re.sub(rb"[\d.]+ MiB", b"0.00 MiB", line)]:
                    self.assertIs(engines.ran_on(entry, "gpu", b"", other), False)

    def test_litert_desktop(self):
        for platform in ("mac-arm64", "linux-x64", "windows-x64"):
            entry = self.entry("litert-lm", platform)
            spec = entry["programs"][platform]
            self.assertEqual(("pypi:litert-lm", "litert-lm", "python"),
                             (entry["releases"], spec["python"], spec["program"]))
            self.assertEqual(["0.21.0"], re.findall(entry["version"]["read"], "0.21.0\n", re.M))
            values = dict(file="q.litertlm", prompt_file="question {value}", tokens=24, program="python", replies=5)
            asks = f"{HERE / 'programs'}/litert_lm_replies.py"
            argv = ["python", asks, "q.litertlm", "--prompt-file", "question {value}", "--tokens", "24", "--backend", "cpu"]
            self.assertEqual((argv + ["--replies", "5"], {}), engines.command(entry, ".", values, {}, "cpu"))
            values["replies"] = 1
            self.assertEqual((argv, {}), engines.command(entry, ".", values, {}, "cpu"))
            extra = dict(threads=8, context=4096, draft=True, thinking=False)
            self.assertEqual(argv + ["--threads", "8", "--context", "4096", "--draft", "on", "--thinking", "false"],
                             engines.command(entry, ".", values, extra, "cpu")[0])
            self.assertEqual(argv[:-1] + ["gpu"], engines.command(entry, ".", values, {}, "gpu")[0])
            for processor, name in (("cpu", b"TfLiteXNNPackDelegate"), ("cpu", b"YNNPackDelegate"), ("gpu", b"LITERT_WEBGPU"), ("gpu", b"LITERT_CL")):
                said = b"I0000 Replacing 406 out of 406 node(s) with delegate (%s) node, yielding 1 partitions for subgraph 0 (%s).\n"
                both = said % (name, b"prefill_128") + said % (name, b"decode")
                other = "gpu" if processor == "cpu" else "cpu"
                self.assertIs(engines.ran_on(entry, processor, b"", both), True)
                self.assertIs(engines.ran_on(entry, other, b"", both), False)
                self.assertIs(engines.ran_on(entry, processor, b"", said % (name, b"prefill_128")), False)
                # A file made for the GPU alone has an executor of its own, which names itself after each reply.
                alone = b"W0000 Failed to get decode profile summary: UNIMPLEMENTED: GetProfileSummary not implemented for backend: GpuArtisan\n"
                self.assertIs(engines.ran_on(entry, processor, b"", alone), processor == "gpu")
                # Half on the other processor is neither the one nor the other.
                self.assertIs(engines.ran_on(entry, processor, b"", both + said % (b"LITERT_WEBGPU" if processor == "cpu" else b"TfLiteXNNPackDelegate", b"decode")), False)

    def test_litert_phone(self):
        entry = self.entry("litert-lm", "android-arm64")
        self.assertEqual({"from": "github:john-rocky/edge-llm-bench", "names": "android-litert-lm-(v[0-9.]+)(?:-pregpu)?"}, entry["releases"])
        own = {"cpu": entry, "gpu": engines.on(self.entries["litert-lm"], "android-arm64", "opencl")}
        self.assertNotIn("version", entry)
        # Nothing in this piece of a log says when the engine was opened: a middling step stands for the first one.
        m, c, _, notes = engines.reads(entry, log("litert-turns"), b"")
        self.assertEqual((dict(prompt_tokens=19, reply_tokens=128), []), (c, notes))
        self.assertEqual([(108.6, None, 122.7), (175., 154.9, None), (49.8, 49.4, None)],
                         [tuple(m[k][end] and round(m[k][end], 1) for end in ("v", "low", "high")) for k in ("prefill_tps", "ttft_ms", "decode_tps")])
        self.assertEqual("hello", engines.reads(entry, b"hello", b"I0000 1 litert_lm_lib.cc:261] Captured model output: hello\n\nI0000 1 litert_lm_lib.cc:582] BenchmarkInfo:\n")[2])
        values = dict(file="q.litertlm", prompt_file="in", tokens=40)
        options = dict(thinking=False, threads=4, context=2048, draft=True)
        for processor, other in [("cpu", "gpu"), ("gpu", "cpu")]:
            argv, env = engines.command(own[processor], "/data", values, options, processor)
            self.assertEqual(["/data/litert_lm_advanced_main", "--model_path=q.litertlm", "--input_prompt_file=in",
                              "--max_output_tokens=40", "--num_iterations=1", "--async=false", "--benchmark",
                              "--benchmark_prefill_tokens=0", "--benchmark_decode_tokens=0", "--use_session=false",
                              "--backend=" + processor, "--enable_thinking=false", "--num_cpu_threads=4",
                              "--max_num_tokens=2048", "--speculative_decoding=on"], argv)
            self.assertEqual({"LD_LIBRARY_PATH": "/data"}, env)
            for line in log("litert-" + processor).splitlines():
                self.assertIs(engines.ran_on(own[processor], processor, b"", line), True)
                self.assertIs(engines.ran_on(own[other], other, b"", line), False)
        for processor, entry in own.items():
            self.assertIs(engines.ran_on(entry, processor, log("litert-cpu"), log("litert-gpu")), False)
            self.assertIs(engines.ran_on(entry, processor, b"", log("litert-turns")), False)

    def test_proof_quoted_in_a_captured_reply(self):
        entry = self.entry("litert-lm", "android-arm64")
        proof = log("litert-cpu").splitlines()[0]
        words = proof[proof.index(b"Replacing"):]
        err = (b"I0000 1 litert_lm_lib.cc:1] Creating conversation\n"
               b"I0000 1 litert_lm_lib.cc:2] Captured model output: " + words +
               b"\nI0000 1 litert_lm_lib.cc:3] BenchmarkInfo:\n")
        for out, expected in ((proof, True), (words, False)):
            logs = engines.messages(entry, out, err, engines.parts(entry, out, err))
            self.assertIs(engines.ran_on(entry, "cpu", *logs), expected)

    def test_litert_prepare_with_a_quoted_processor(self):
        entry = self.entry("litert-lm", "android-arm64")
        proof = log("litert-cpu")
        err = (b"I0000 1 litert_lm_lib.cc:1] Creating conversation\n"
               b"I0000 1 litert_lm_lib.cc:2] Captured model output: " + proof +
               b"\nI0000 1 litert_lm_lib.cc:3] BenchmarkInfo:\n")
        self.assertFalse(engines.ran_on(entry, "cpu", proof, err))
        self.assertTrue(engines.ran_on(entry, "cpu", proof, err + proof))

    def test_replies_among_the_messages(self):
        """LiteRT-LM on a phone prints its replies one after the other without a mark. Its messages say where each begins, and hold it once more."""
        entry = self.entry("litert-lm", "android-arm64")
        # The two rounds of the sample, and what the program says over both at the end.
        first, second = (b"  Time to first token:" + part for part in log("litert-turns").split(b"  Time to first token:")[1:3])
        second, total = second.split(b"I0000", 1)
        words = ["Yes: it runs on the phone.\n\n1. No server\n", "It runs on the phone \u2014 nothing is sent."]
        line = "I0000 00:00:1700000000.000001     101 litert_lm_lib.cc:%d] %s\n"
        def round_of(text, numbers):
            return (line % (1595, "Creating conversation") + line % (1612, "Running single-turn conversation")
                    + line % (261, "Captured model output: " + text + "\n") + line % (582, "BenchmarkInfo:")).encode() + numbers
        out = "".join(words).encode()
        for end in b"\n", b"\r\n":        # adb on Windows writes the second
            said, err = (x.replace(b"\n", end) for x in (out, b"INFO: loading\n" + round_of(words[0], first) + round_of(words[1], second) + b"I0000" + total))
            parts = engines.parts(entry, said, err)
            got = [engines.reads(entry, *part[1:], log=err) for part in parts]
            # The log does not say when the engine was opened, so the first token has no time of its own. The engine's sum stands for it.
            self.assertEqual([(45.40, 185, 163, 19, 128), (49.76, 175, 155, 19, 128)],
                             [(round(m["decode_tps"]["v"], 2), round(m["ttft_ms"]["v"]), round(m["ttft_ms"]["low"]), c["prompt_tokens"], c["reply_tokens"]) for m, c, _, _ in got])
            self.assertEqual([w.strip() for w in words], [reply.replace("\r\n", "\n").strip() for _, _, reply, _ in got])
            self.assertEqual([[], []], [notes for *_, notes in got])
            # The output has the times. The first reply begins at its beginning, and nobody knows where the second does.
            self.assertEqual((0, len(words[0].rstrip().encode().replace(b"\n", end))), engines.where(entry, *parts[0][1:]))
            self.assertIn("among the messages", engines.where(entry, *parts[1][1:]))
            self.assertEqual([0, len(said)], [at for at, *_ in parts])
        # One reply is read in the same way.
        one, = engines.parts(entry, words[1].encode(), round_of(words[1], second))
        self.assertEqual((words[1], (0, len(words[1].encode()))), (engines.reads(entry, *one[1:])[2], engines.where(entry, *one[1:])))
        # A reply that began and never came to its end is none.
        begun = (line % (1595, "Creating conversation") + "INFO: stopped\n").encode()
        self.assertEqual([], engines.parts(entry, b"", b"INFO: loading\n" + begun))
        self.assertEqual(1, len(engines.parts(entry, words[0].encode(), round_of(words[0], first) + begun)))
        self.assertEqual(["--num_iterations=1", "--num_iterations=2"],
                         [w for w in engines.command(entry, "/data", dict(file="q", prompt_file="in", tokens=40, replies=2), {}, "cpu")[0] if "iterations" in w])

    def test_executorch(self):
        entry = self.entry("executorch", "android-arm64")
        self.assertEqual({"from": "github:john-rocky/edge-llm-bench", "names": "(?:macos|android|linux)-executorch-(v[0-9.]+)"}, entry["releases"])
        # The program counts the steps after the first token, so its reply is one token longer.
        text = self.sample(entry, "executorch-stats", 413.043, 58.6334, 19, 128, 46, chat="<|im_start|>assistant\n")
        self.assertTrue(text.startswith("First, I"))
        self.sample(entry, "executorch-report", 261, 7, 1106, 256, 4240)
        for platform in ("mac-arm64", "android-arm64", "linux-x64"):
            entry = self.entry("executorch", platform)
            values = dict(file="model.pte", tokenizer="tok", chat_file="in", tokens=128)
            self.assertEqual((["/run/llama_main", "--model_path", "model.pte", "--tokenizer_path", "tok",
                               "--prompt_file", "in", "--temperature", "0", "--max_new_tokens", "128",
                               "--cpu_threads", "4"], {}), engines.command(entry, "/run", values, {"threads": 4}, "cpu"))
            self.assertIsNone(engines.ran_on(entry, "cpu", log("executorch-stats"), b""))

    def test_gemma4_report(self):
        cpu = self.entry("executorch")
        f = {"from":"https://example.com/Gemma%2D4-E2B.pte?download=1"}
        entry = engines.for_file(cpu, f, "v1.6.0")
        self.assertNotIn("replies", entry)
        reply = "猫\n  Generation: 1 ms (5 tokens, 5000 tok/s)\n"
        out = (reply + "\n").encode()
        measures, counts, text, notes = engines.reads(entry, out, log("executorch-report"))
        self.assertEqual((dict(prompt_tokens=1106, reply_tokens=256), reply, []), (counts, text, notes))
        self.assertAlmostEqual(1106 / 4.24, measures["prefill_tps"])
        self.assertAlmostEqual(256 / 38.55, measures["decode_tps"])
        self.assertEqual((4240, 42790), (measures["ttft_ms"], measures["total_ms"]))
        qwen = engines.for_file(cpu, {"from":"hf:org/gemma4/Qwen3.pte"}, "v1.7.0")
        self.assertEqual("et_llama_passes", qwen["programs"]["mac-arm64"]["program"])

    def test_gemma4_passes(self):
        entry = engines.for_file(self.entry("executorch", "android-arm64"), {"from":"gemma4-E2B.pte"}, "v1.7.0")
        # Galaxy S26 short chat. The report rounds times and speeds. The closing lines keep milliseconds.
        readings = [("3027.448", "3027.597", "3031.636", 147.848, 4039.559),
                    ("3151.638", "3151.707", "3155.726", 67.669, 4018.893)]
        replies = ["Imagine a smartphone,\na smart camera", "電話で AI\n"]
        out, err = b"", b"model loaded\n"
        for n, (start, first, end, ms, generation) in enumerate(readings, 1):
            begin = f"ET_PASS pass={n} passes=2 rest_s={120*(n-1)} process_started_at=1798573025.435\n".encode()
            last = (f"ET_PASS_END pass={n} started_at=179857{start} first_token_at=179857{first} ended_at=179857{end} "
                    f"prompt_tokens=20 generated_tokens=128 prefill_ms={ms} generation_ms={generation}\n").encode()
            out += begin + replies[n-1].encode() + b"\n" + last
            err += begin + (f"=== Gemma 4 Performance Report ===\n  Prefill: {ms:.1f} ms (20 tokens, {20000/ms:.0f} tok/s)\n"
                            f"  Generation: {generation/1000:.2f} s (128 tokens, 32 tok/s)\n  TTFT: {ms:.1f} ms\n"
                            f"  Total: {(ms+generation)/1000:.2f} s\n").encode() + last
        tail = b"ET_PASSES_END passes=2\n"
        parts = engines.parts(entry, out + tail, err + tail)
        self.assertEqual(2, len(parts))
        for i, (offset, said, log_part) in enumerate(parts):
            measures, counts, text, notes = engines.reads(entry, said, log_part)
            self.assertEqual((replies[i], [], dict(prompt_tokens=20, reply_tokens=128)), (text, notes, counts))
            self.assertAlmostEqual(20000 / readings[i][3], measures["prefill_tps"])
            self.assertAlmostEqual(128000 / readings[i][4], measures["decode_tps"])
            self.assertEqual(readings[i][3], measures["ttft_ms"])
            self.assertEqual([4190, 4090][i], measures["total_ms"])
            start, end = engines.where(entry, said, log_part)
            self.assertEqual(text.strip().encode(), out[offset+start:offset+end])
            report = log_part.partition(b"\n")[2].partition(b"ET_PASS_END")[0]
            one = engines.reads(entry, said, report)[0]
            self.assertEqual(round(readings[i][3], 1), one["ttft_ms"])
            self.assertAlmostEqual(20000 / one["ttft_ms"], one["prefill_tps"])
        extra = b"ET_PASS pass=3 passes=3 rest_s=0 process_started_at=1.000\n"
        for wrong in (extra + err, err + extra, err.replace(b"(128 tokens", b"(127 tokens"),
                      err.replace(b"(20 tokens", b"(21 tokens"), err.replace(b"4.04 s", b"4.14 s")):
            with self.subTest(err=wrong):
                self.assertIsNone(engines.parts(entry, out + tail, wrong + tail))
        single = engines.for_file(self.entry("executorch"), {"from":"gemma4.pte"}, "v1.6.0")
        self.assertIsNone(engines.parts(single, out + tail, err + tail))
        def inflated(data): return data.replace(b"generated_tokens=128", b"generated_tokens=129") + tail
        self.assertIsNone(engines.parts(entry, inflated(out), inflated(err)))
        self.assertIsNone(engines.parts(entry, out, err))
        self.assertIsNone(engines.parts(entry, out + tail, err.replace(b"pass=2", b"pass=3") + tail))

    def test_several_packages(self):
        entry = self.entry("mlx")
        def faults(releases, python):
            spec = dict(entry["programs"]["mac-arm64"], python=python)
            return [f for f in map(str, engines.faults_of(dict(entry, releases=releases, programs={"mac-arm64": spec}), "entry")) if "python" in f]
        self.assertEqual([], faults("pypi:mlx", ["mlx", "mlx-lm"]))
        self.assertEqual([], faults({"from": "pypi:mlx"}, ["mlx", "mlx-lm"]))
        self.assertEqual(["mlx-lm"], engines.packages(dict(python="mlx-lm")))
        self.assertEqual([], faults("pypi:mlx-lm", "mlx-lm"))
        for releases, python in (("pypi:mlx-lm", ["mlx", "mlx-lm"]), ("pypi:mlx", ["mlx", "mlx"]), ("pypi:mlx", []), ("pypi:mlx", ["mlx", 3])):
            with self.subTest(releases, python=python):
                self.assertTrue(faults(releases, python))

    def test_mlx(self):
        entry = self.entry("mlx")
        self.assertEqual("pypi:mlx", entry["releases"])
        self.assertEqual((["mlx", "mlx-lm"], "python"), tuple(entry["programs"]["mac-arm64"][k] for k in ("python", "program")))
        values = dict(file="Example 2B", program="python", prompt_file="{tokens}", tokens=40, draft="draft file", replies=5)
        self.assertNotIn("context", entry["settings"])
        settings = dict(draft=True, kv_cache=4, thinking=False)
        argv, env = engines.command(entry, ".", values, settings, "gpu")
        self.assertEqual(["python", f"{HERE / 'programs'}/mlx_replies.py", "Example 2B", "--prompt-file", "{tokens}", "--tokens", "40",
                          "--draft-model", "draft file", "--kv-bits", "4", "--thinking", "false", "--replies", "5"], argv)
        self.assertEqual({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}, env)
        self.assertIsNone(engines.ran_on(entry, "gpu", b"", b""))

    def test_outside(self):
        for name in ("llama.cpp", "litert-lm", "mlx"):
            for platform in self.entries[name]["programs"]:
                with self.subTest(name, platform=platform):
                    self.assertEqual(None if platform == "android-arm64" else {"json": "outside"}, self.entry(name, platform)["reads"].get("outside"))

    def test_replies(self):
        """What the three programs of next/programs print, read by the entry that starts them."""
        said = b'<<< reply 1 >>>\nOn-device AI {\"a\": 1}\nmeans\n{"prompt_tokens": 21, "reply_tokens": 32, "prefill_tps": 26.45, "decode_tps": 27.69, "ttft_ms": 1315.54}\n'
        said += b'<<< reply 2 >>>\nmeans\n{"prompt_tokens": 21, "reply_tokens": 32, "prefill_tps": 142.78, "decode_tps": 52.45, "ttft_ms": 167.13}\n'
        for key, start in (("llama.cpp", b"0.01.074.742 I srv    load_model: initializing, n_slots = 1, n_ctx_slot = 768, kv_unified = 'false'\n"), ("mlx", b"")):
            entry = self.entry(key)
            with self.subTest(key):
                (at, one, _), (_, two, _) = engines.parts(entry, said, start)
                self.assertEqual(16, at)
                self.assertEqual(({"prefill_tps": 26.45, "decode_tps": 27.69, "ttft_ms": 1315.54}, {"prompt_tokens": 21, "reply_tokens": 32}, 'On-device AI {"a": 1}\nmeans', []),
                                 engines.reads(entry, one, b""))
                self.assertEqual(52.45, engines.reads(entry, two, b"")[0]["decode_tps"])
                if start:
                    self.assertEqual(768, engines.reads(entry, said, start)[1]["context_tokens"])

    def test_timings_among_the_messages(self):
        entry = self.entry("llama.cpp", "linux-x64")
        marks = [b"<<< reply %d >>>\n" % n for n in (1, 2)]
        out = b"".join(mark + b"On the phone.\n" for mark in marks)
        err = b"".join(mark + b'{"prompt_tokens": 21, "decode_tps": %d}\n' % n for n, mark in enumerate(marks, 1))
        got = [engines.reads(entry, one, log) for _, one, log in engines.parts(entry, out, err)]
        self.assertEqual([(1, "On the phone."), (2, "On the phone.")], [(m["decode_tps"], r) for m, _, r, _ in got])

    def test_quoted_context(self):
        for platform, out in (("mac-arm64", b'Here is n_ctx_slot = 8192\n{"prompt_tokens": 21}\n'),
                              ("android-arm64", b'{"choices":[{"message":{"content":"n_ctx_slot = 8192"}}]}')):
            entry = self.entry("llama.cpp", platform)
            _, fields, reply, _ = engines.reads(entry, out, b"")
            self.assertNotIn("context_tokens", fields)
            self.assertIn("n_ctx_slot = 8192", reply)

    def test_log_beside_json_reply(self):
        entry = self.entry("llama.cpp", "android-arm64")
        out = b'n_ctx_slot = 768\n{"choices":[{"message":{"content":"\\n\\"n_ctx_slot = 8192\\""}}]}'
        self.assertEqual(768, engines.reads(entry, out, b"")[1].get("context_tokens"))
        reads = dict(reply={"json": "reply"}, reply_tokens={"json": "reply_tokens"}, decode_tps=r'"reply_tps": ([\d.]+)')
        out = b'{"reply": "Hello", "reply_tokens": 16, "reply_tps": 805.511}'
        self.assertEqual(({"decode_tps": 805.511}, {"reply_tokens": 16}, "Hello", []),
                         engines.reads(dict(entry, reads=reads), out, b""))

    def test_json_strings_are_not_messages(self):
        entry = self.entry("llama.cpp", "android-arm64")
        words = 'Example: "n_ctx_slot = 8192"'
        data = dict(prompt=words, choices=[dict(message=dict(content=words))], model="load_tensors: CPU model buffer size =")
        out = b"n_ctx_slot = 768\n" + json.dumps(data).encode()
        _, fields, reply, _ = engines.reads(entry, out, b"")
        self.assertEqual((768, words), (fields["context_tokens"], reply))
        logs = engines.messages(entry, out, b"", [])
        self.assertNotIn(b"8192", logs[0])
        self.assertIs(engines.ran_on(entry, "cpu", *logs), False)

    def test_command(self):
        entry = self.entry("llama.cpp", "linux-x64")
        values = dict(file="Example 2B", program="/bin/llama-server", prompt_file="one prompt", tokens=128, draft="draft file", replies=5)
        settings = dict(threads=4, context=2048, draft=True, draft_kind="model", kv_cache="q8_0", thinking=False)
        argv, env = engines.command(entry, "/run", values, settings, "cpu")
        self.assertEqual([sys.executable, f"{HERE / 'programs'}/llama_server_replies.py", "/bin/llama-server", "--prompt-file", "one prompt",
                          "--tokens", "128", "--no-warmup", "-lv", "4", "-m", "Example 2B", "--device", "none", "-ngl", "0", "-t", "4", "-tb", "4",
                          "-c", "2048", "-md", "draft file", "--spec-type", "draft-simple", "-ctk", "q8_0", "-ctv", "q8_0",
                          "--thinking", "false", "--replies", "5"], argv)
        self.assertEqual({"LD_LIBRARY_PATH": "/run"}, env)
        entry = self.entry("llama.cpp", "android-arm64")
        values = dict(file="Example 2B", program="/bin/llama-server", programs="/data/programs", prompt_file="one prompt", tokens=128, draft="draft file", replies=2)
        settings = dict(threads=4, context=2048, draft=True, draft_kind="heads", kv_cache="q8_0", thinking=False)
        argv, env = engines.command(entry, "/run", values, settings, "cpu")
        self.assertEqual(["sh", "/data/programs/llama_server_replies.sh", "/bin/llama-server", "--prompt-file", "one prompt",
                          "--tokens", "128", "-lv", "4", "-m", "Example 2B", "--device", "none", "-ngl", "0", "-t", "4", "-tb", "4",
                          "-c", "2048", "-md", "draft file", "--spec-type", "draft-mtp", "-ctk", "q8_0", "-ctv", "q8_0",
                          "--thinking", "false", "--replies", "2"], argv)
        self.assertEqual({"LD_LIBRARY_PATH": "/run"}, env)
        self.assertEqual((["/bin/example-engine", "Example 2B"], {}),
                         engines.command(EXAMPLE, "", {"file": "Example 2B"}, {"x": "usual"}, "cpu"))

    def test_platform(self):
        for key, row in self.entries.items():
            for platform in row["programs"]:
                # llama.cpp's server warms itself up where it is not told to leave that out, and its first reply is called so.
                here = engines.on(row, platform)
                self.assertEqual(key == "llama.cpp" and "--no-warmup" not in here["run"], here.get("warm_up", False), (key, platform))
        values = dict(file="Example 2B", prompt_file="a", tokens=3)
        for platform, program in [("windows-x64", r"dir\llama-server.exe"), ("mac-arm64", "dir/llama-server"),
                                  ("linux-x64", "dir/llama-server"), ("android-arm64", "dir/llama-server")]:
            entry = self.entry("llama.cpp", platform)
            gpu = platform == "mac-arm64"
            self.assertEqual(["cpu", "gpu"] if gpu else ["cpu"], sorted(entry["processors"]))
            argv, env = engines.command(entry, "dir", values, {"draft": False}, "gpu" if gpu else "cpu")
            self.assertEqual(program, argv[2])
            self.assertEqual(["-ngl", "99" if gpu else "0", "--spec-type", "none"], argv[-4:])
            self.assertNotIn("-md", argv)
            self.assertEqual({"LD_LIBRARY_PATH": "dir"} if platform in ("linux-x64", "android-arm64") else {}, env)

    def test_half_on_the_other_processor(self):
        """The proof is as strict on a phone as on a computer: any part of the reading or the writing elsewhere, and it is neither."""
        said = "I0000 Replacing 406 out of 406 node(s) with delegate (%s) node, yielding 1 partitions for subgraph 0 (%s).\n"
        for platform, cl in (("mac-arm64", "LITERT_WEBGPU"), ("android-arm64", "LITERT_CL")):
            here = {"cpu": "TfLiteXNNPackDelegate", "gpu": cl}
            for processor, other in (("cpu", "gpu"), ("gpu", "cpu")):
                entry = engines.on(self.entries["litert-lm"], platform, "opencl" if (platform, processor) == ("android-arm64", "gpu") else None)
                for part in ("prefill_128", "decode"):
                    with self.subTest(platform, processor=processor, part=part):
                        whole = "".join(said % (here[processor], p) for p in ("prefill_128", "decode"))
                        self.assertIs(engines.ran_on(entry, processor, b"", whole.encode()), True)
                        self.assertIs(engines.ran_on(entry, processor, b"", (whole + said % (here[other], part)).encode()), False)
                        # The tables of words lie on the CPU in every case.
                        self.assertIs(engines.ran_on(entry, processor, b"", (whole + said % (here["cpu"], part.split("_")[0] + "_embedder")).encode()), True)

    def test_chips_of_the_shipped_lists(self):
        entry = engines.on(self.entries["llama.cpp"], "android-arm64", "snapdragon")
        for processor in ("gpu", "npu"):
            self.assertTrue(re.search(engines.chips(entry, processor), "SM8850"))
            self.assertIsNone(re.search(engines.chips(entry, processor), "Tensor G3"))
        self.assertIsNone(engines.chips(entry, "cpu"))
        wrong = json.loads(json.dumps(self.entries["llama.cpp"]))
        wrong["programs"]["android-arm64"]["builds"]["snapdragon"]["processors"]["npu"]["chip"] = "("
        fault, = engines.faults_of(wrong, "entry")
        self.assertIn("builds.snapdragon.processors.npu.chip", fault)

    def test_setting_without_words(self):
        entry = dict(EXAMPLE, settings={"context": [], "threads": ["-t", "{value}"]})
        with self.assertRaises(ValueError) as why:
            engines.command(entry, ".", {"file": "x"}, {"context": 1024}, "cpu")
        self.assertEqual("example-engine.json:1: unsupported setting context. Use threads.", str(why.exception))

    def test_refusals(self):
        for values, settings, processor, words in [
                ({}, {}, "cpu", "nothing fills {file}. Supply values['file']."),
                ({"file": "x"}, {"unknown": 1}, "cpu", "unsupported setting unknown. Remove it."),
                ({"file": "x"}, {}, "gpu", "unsupported processor gpu. Try cpu."),
                ({"platform": "mac-x64"}, {}, "cpu", "unsupported platform mac-x64. Set platform to linux-x64.")]:
            with self.assertRaises(ValueError) as why:
                engines.command(EXAMPLE, ".", values, settings, processor)
            self.assertEqual("example-engine.json:1: " + words, str(why.exception))


class FirstToken(unittest.TestCase):
    """LiteRT-LM reads the end of a question in the first step of its reply and parts its clocks before that step. The list `measures` means the
    question up to the first token, and the reply behind it: what another engine that took the same time says of itself."""
    LINE = "I0000 00:00:%.6f   22814 litert_lm_lib.cc:%d] %s\n"
    SAME = dict(prefill_tps=50., ttft_ms=460., decode_tps=100.)       # 23 tokens read in 460 ms, 127 more written in 1270 ms

    def log(self, copied=0., again=(), release=21, asked=1798490110., tokens=128, late=0.):
        """One conversation: 160 ms to read, a first step of 300 ms, then 10 ms for each token. copied: seconds between its two clocks,
        late: between the end of the reply and the line that says it."""
        first = asked + .46 + copied
        ended, write = first + .01 * (tokens - 1), .3 + .01 * (tokens - 1)
        text = self.LINE % (asked, 1595, "Creating conversation") + self.LINE % (asked, 1612, "Running single-turn conversation")
        text += self.LINE % (ended, 261, "Captured model output: Yes, it does.\n") + self.LINE % (ended + sum(n / speed for n, speed in again) + late, 582, "BenchmarkInfo:")
        text += "  Time to first token: 0.17 s\n" + (f"  Init to first token: {first - 1798490100:.2f} s\n" if release > 20 else "") + "  Prefill Turns (Total 1 turns):\n"
        for n, (count, speed) in enumerate(((23, 143.75), *again), 1):
            text += f"    Prefill Turn {n}: Processed {count} tokens in {1000 * count / speed}ms duration.\n      Prefill Speed: {speed} tokens/sec.\n"
        return text + f"  Decode Turns (Total 1 turns):\n    Decode Turn 1: Processed {tokens} tokens in {write}s duration.\n      Decode Speed: {tokens / write:.6f} tokens/sec.\n"

    def read(self, *rounds, end=b"\n", key="android-arm64"):
        entry = engines.on(engines.load(PUBLIC).entries["litert-lm"], key)
        err = (self.LINE % (1798490100, 400, "Creating engine") + "".join(rounds) + self.LINE % (1798490190, 835, "Aggregated BenchmarkInfo (median of 2 iterations):")
               + "  Time to first token: 0.18 s\n  Init to first token: 99.75 s\n    Prefill Turn 1:\n      Prefill Speed: 1.00 tokens/sec.\n").encode().replace(b"\n", end)
        parts = engines.parts(entry, b"Yes, it does.\n" * len(rounds), err)
        self.assertEqual(len(rounds), len(parts))
        got = [engines.reads(entry, *part[1:], log=err) for part in parts]
        self.assertEqual([[]] * len(rounds), [notes for *_, notes in got])
        return [{k: v if isinstance(v, dict) else round(v, 1) for k, v in m.items()} for m, *_ in got]

    def test_the_same_times_give_the_same_numbers(self):
        for end in b"\n", b"\r\n":
            self.assertEqual([self.SAME] * 2, self.read(self.log(), self.log(asked=1798490150.), end=end))

    def test_what_the_engine_reads_again_behind_the_reply(self):
        self.assertEqual([self.SAME], self.read(self.log(again=((2, 11.62), (16, 80.)))))

    def test_work_between_the_two_clocks_is_no_reading(self):
        """A copied state makes the first token late. It is none of the question's speed and none of the reply's."""
        self.assertEqual([dict(self.SAME, ttft_ms=560.)], self.read(self.log(copied=.1)))

    def test_a_first_step_that_the_clocks_do_not_part(self):
        """The end of the reply came late, so nothing says how much of the first step lies in the reply's clock."""
        got, = self.read(self.log(late=1.))
        self.assertEqual(460., got["ttft_ms"])
        self.assertEqual([50., round(23 / (.16 + 1.57 / 128), 1), 143.8], [round(got["prefill_tps"][k], 1) for k in ("low", "v", "high")])
        self.assertEqual([round(127 / 1.57, 1), round(128 / 1.57, 1), 100.], [round(got["decode_tps"][k], 1) for k in ("low", "v", "high")])

    def test_a_release_without_that_clock(self):
        got, = self.read(self.log(release=20))
        self.assertEqual((None, 143.8), (got["prefill_tps"]["low"], round(got["prefill_tps"]["high"], 1)))
        self.assertEqual((160., None), (round(got["ttft_ms"]["low"], 1), got["ttft_ms"]["high"]))
        self.assertEqual((80.9, None), (round(got["decode_tps"]["low"], 1), got["decode_tps"]["high"]))
        self.assertTrue(got["prefill_tps"]["v"] < got["prefill_tps"]["high"] and got["ttft_ms"]["v"] > got["ttft_ms"]["low"])

    def test_times_that_cannot_be(self):
        """A first token before the question was read, or behind the end of the reply, settles nothing."""
        said = 23, 128, 143.75, 128 / 1.57
        for first, ended in ((.15, 1.73), (1.8, 1.73)):
            with self.subTest(first):
                self.assertEqual(engines.at_first_token(*said, None), engines.at_first_token(*said, (first, ended)))

    def test_one_token(self):
        got, = self.read(self.log(tokens=1))
        self.assertEqual({k: self.SAME[k] for k in ("prefill_tps", "ttft_ms")}, got)

    def test_the_program_on_a_computer(self):
        entry = engines.load(PUBLIC).entries["litert-lm"]
        said = dict(prompt_tokens=23, reply_tokens=128, prefill_tps=143.75, decode_tps=128 / 1.57, first_s=.46, ended_s=1.73)
        m, c, reply, notes = engines.reads(entry, b"Yes.\n" + json.dumps(said).encode(), b"")
        self.assertEqual((self.SAME, "Yes.", []), ({k: round(v, 1) for k, v in m.items()}, reply, notes))
        for gone in ("prompt_tokens", "prefill_tps"):       # half of it gives no speed at all
            m, _, _, notes = engines.reads(entry, b"Yes.\n" + json.dumps({k: v for k, v in said.items() if k != gone}).encode(), b"")
            self.assertEqual({}, m)
            self.assertIn("first token", " ".join(notes))

    def test_rules(self):
        """The first rule that finds something counts, and a program may count one token less than it writes."""
        entry = {"reads": {"reply": "stdout", "reply_tokens": [{"find": "steps: (\\d+)", "plus": 1}, "tokens: (\\d+)"]}}
        for said, count in ((b"steps: 127 tokens: 5", 128), (b"tokens: 5", 5), (b"steps: 0", 1), (b"none", None)):
            self.assertEqual(count, engines.reads(entry, said, b"")[1].get("reply_tokens"))
        example = dict(EXAMPLE, reads={"reply": "stdout", "first_token": {"first": "first: (.*) s", "ended": "end: (.*) s"}})
        self.assertEqual([], engines.faults_of(example, "one.json"))
        for wrong, words in (({"first": "first: (.*) s"}, "ended"), ("first: (.*)", "ended"), ({"first": "a (.*)", "ended": "b (.*)", "last": "c (.*)"}, "last"),
                             ({"first": "a (.*)", "ended": "b (.*)", "again": "c (.*)"}, "two groups"),
                             ({"first": "a (.*)", "ended": "b (.*)", "began": "c (.*)"}, "asked")):
            with self.subTest(wrong):
                fault, = engines.faults_of(dict(example, reads={"reply": "stdout", "first_token": wrong}), "one.json")
                self.assertIn(words, fault)
                self.assertIn("reads.first_token", fault)
        for wrong, words in (([], "rule"), ([{"find": "a (.*)", "plus": "1"}], "plus")):
            fault, = engines.faults_of(dict(EXAMPLE, reads={"reply": "stdout", "reply_tokens": wrong}), "one.json")
            self.assertIn(words, fault)
        # The clock follows the place of the reply, so one rule finds it.
        fault, = engines.faults_of(dict(EXAMPLE, reads={"reply": ["one: (.*)", "two: (.*)"]}), "one.json")
        self.assertIn("reads.reply", fault)

    def test_nothing_read_again(self):
        """A program that always prints the line, with no tokens at no speed."""
        entry = {"reads": {"reply": r"\A(.*)", "prompt_tokens": r"^read (\d+)$", "prefill_tps": r"^at (.+)$", "reply_tokens": r"^wrote (\d+)$", "decode_tps": r"^with (.+)$",
                           "first_token": {"first": "^first (.*)$", "ended": "^ended (.*)$", "again": "^again (\\d+) at (\\d+)$"}}}
        said = b"Yes.\nread 23\nat 100\nwrote 11\nwith 20\nfirst .5\nended 3\n"
        measures = engines.reads(entry, said, b"")[0]
        self.assertEqual({"prefill_tps", "ttft_ms", "decode_tps"}, set(measures))
        self.assertEqual(measures, engines.reads(entry, said + b"again 0 at 0\n", b"")[0])

    def test_a_line_that_says_what_was_read_again(self):
        """Its rule can name the start and the end of a line, as every other one."""
        entry = {"reads": {"reply": "stdout", "prompt_tokens": "^read (\\d+)$", "prefill_tps": "^at (\\d+)$", "reply_tokens": "^wrote (\\d+)$", "decode_tps": "^with (\\d+)$",
                           "first_token": {"first": "^first (.*)$", "ended": "^ended (.*)$", "again": "^again (\\d+) at (\\d+)$"}}}
        m, _, _, notes = engines.reads(entry, b"Yes.\nread 23\nat 100\nwrote 11\nwith 20\nfirst .5\nended 3\nagain 20 at 10\nagain 5 at 10\n", b"")
        self.assertEqual(([], 500., round(10 / (.55 - .27), 3)), (notes, m["ttft_ms"], round(m["decode_tps"], 3)))

    def test_processors_of_an_engine_that_another_program_measures(self):
        """Its entry has no words for them. It says them beside the names that the engine has in that program's records."""
        for key, processors in (("core-ai", ["gpu", "npu"]), ("litert", ["cpu"])):
            self.assertEqual([(p, None) for p in processors], engines.ways(read_lists.read(PUBLIC.parent)["runtimes"][key], "mac-arm64"))
        self.assertEqual([("cpu", None)], engines.ways(dict(EXAMPLE, also={"example-gpu": "gpu"}), "linux-x64"))

    def test_onnx_mac_processors_have_separate_package_sets(self):
        runtimes = read_lists.read(PUBLIC.parent)["runtimes"]
        for key, processor in (("onnxruntime-genai", "cpu"), ("onnxruntime-genai-ep-webgpu", "gpu")):
            self.assertEqual([(processor, None)], engines.ways(runtimes[key], "mac-arm64"))


if __name__ == "__main__":
    unittest.main()
