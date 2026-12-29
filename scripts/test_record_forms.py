#!/usr/bin/env python3
"""Checks of scripts/record_forms.py on made-up runs: which way of writing a run down is new, what the list holds, and what
scripts/session_check.py says before a set of runs is committed. Of results/ only the head of the summary is read.

  python3 scripts/test_record_forms.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import record_forms as forms  # noqa: E402
import session_check  # noqa: E402
import session_check_selftest as made  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def run(**over):
    """One run as the summary has it, all values text."""
    row = {"source": "results/raw/2026-11-02-a-mac/litert-lm_org_a_short-chat_ctx2048.jsonl", "campaign": "results/raw/2026-11-02-a-mac", "timestamp": "2026-11-02T01:00:00Z",
           "platform": "mac", "runtime": "litert-lm", "engine_version": "v0.21.0", "task": "short-chat", "model_id": "org/a", "model_file": "a_int4.litertlm", "context_tokens": "2048",
           "quantization": "int4 weights (a_int4.litertlm)", "device": "Mac16,9", "os_version": "26.5", "decode_tps": "50.0", "prompt_version": "",
           "run_flags": "", "run_settings": "threads=4", "reply_most_tps": "51.0", "cpu_mask": "", "beside": ""}
    row.update(over)
    return row


def known(*rows):
    return forms.joined(forms.Known(1, set(), {}, {}), rows)


class WaysTest(unittest.TestCase):
    def new(self, *rows, had=(run(),)):
        return list(forms.unlisted(rows, known(*had)))

    def test_a_commit_is_one_word_wherever_it_stands(self):
        for text, said in ((f"main@{COMMIT}", "main@commit"), ("main-7c1fe-own", "main-commit-own"), ("0.4.1-3-gbd1c9", "9.9.9-9-gcommit"), ("0.4.1 + a-sample@0a1b2c3", "9.9.9 + a-sample@commit"),
                           ("head-lm0a1b2c3d-rte4f5a6b7-xnn8c9d0e1f-cpuonly", "head-lmcommit-rtcommit-xnncommit-cpuonly"), ("20261227", "9"), ("b13683", "b9"), ("mlx-affine-4bit-g64", "mlx-affine-9bit-g9")):
            with self.subTest(text):
                self.assertEqual(forms.shape(text), said)

    def test_a_run_that_counts_nowhere_is_no_example_and_no_news(self):
        empty = run(run_flags="began-hot," + forms.INCOMPLETE, decode_tps="", engine_version="b1", cpu_mask="f0")
        self.assertEqual(self.new(empty), [])
        self.assertIn("decode_tps", known(run(), empty).always["mac litert-lm chat"])

    def test_a_run_is_named_once_for_a_way_that_stands_twice_on_it(self):
        twice = run(run_flags="engine-exit-1,engine-exit-9", run_settings="poll=0; poll=1")
        self.assertEqual([len(runs) for runs in forms.unlisted([twice], known(run(run_flags="began-hot"))).values()], [1, 1])

    def test_a_line_break_in_a_name_stays_out_of_the_list(self):
        odd = run(task="vl\ndescribe\tthis")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "record-forms.tsv")
            forms.write(path, known(run(), odd))
            self.assertEqual(forms.unlisted([odd], forms.read(path)), {})

    def test_a_new_model_file_length_or_release_named_like_the_ones_before_is_no_new_way(self):
        self.assertEqual(self.new(run(model_id="org/b", model_file="b_int4.gguf", quantization="int4 weights (b_int4.gguf)"), run(engine_version="v0.22.1", campaign="results/raw/2026-11-03-a-mac"),
                                  run(run_settings="threads=8"), run(device="Mac17,1", os_version="27.0")), [])
        self.assertEqual(self.new(run(task="long-context-2048-gen256-noref"), had=(run(task="long-context-1024-gen256"),)), [])

    def test_every_new_way_is_named(self):
        for over, way in (({"platform": "linux"}, ("kind", "linux litert-lm chat", "")),
                          ({"task": "endurance-chat-30m"}, ("kind", "mac litert-lm endurance-chat-30m", "")),
                          ({"cpu_mask": "f0"}, ("field", "mac", "cpu_mask")),
                          ({"prompt_version": "noref-2026-10-12"}, ("word", "prompt_version", "noref-2026-10-12")),
                          ({"engine_version": "0.33.1"}, ("version", "litert-lm", "9.9.9")),
                          ({"engine_version": COMMIT}, ("version", "litert-lm", "commit")),
                          ({"engine_version": "b13683"}, ("version", "litert-lm", "b9")),
                          ({"quantization": "int8 body, int4 output"}, ("bits", "", "int9 body, int9 output")),
                          ({"run_flags": "began-hot"}, ("flag", "", "began-hot")),
                          ({"run_settings": "threads=4; poll=0 (a note; with a semicolon)"}, ("setting", "", "poll")),
                          ({"decode_tps": ""}, ("empty", "mac litert-lm chat", "decode_tps"))):
            with self.subTest(way):
                rows = run(campaign="results/raw/2026-11-01-a-mac"), run(**over)
                got = forms.unlisted(rows, known(run()))
                self.assertEqual(got.get(way), [rows[1]])       # and only the run that is written so
                self.assertTrue(forms.sentence(way) and forms.REASON[way[0]])
                self.assertTrue(way[0] in ("word", "flag") or way[2] == "cpu_mask" or len(got) == 1, got)       # a first word or flag fills its column too

    def test_two_releases_side_by_side_are_new_once_and_name_the_one_beside(self):
        beside = run(engine_version="v0.22.0", source="results/raw/2026-11-02-a-mac/litert-lm_org_a_short-chat_ctx2048_besidev0_22_0.jsonl")
        self.assertEqual(forms.unlisted((run(), beside), known(run())), {("two at once", "mac", "litert-lm"): [beside]})
        self.assertEqual(self.new(run(), beside, had=(run(), beside)), [])
        self.assertEqual(self.new(run(), dict(beside, model_id="org/b")), [])       # of two models: no pair

    def test_two_files_are_grouped_by_the_page_model_and_the_exact_task(self):
        a = run(model_id="unsloth/Qwen3-0.6B-GGUF", model_file="Qwen3-0.6B-Q4.gguf")
        b = run(model_id="other/Qwen3-0.6B-GGUF", model_file="Qwen3-0.6B-Q8.gguf")
        way = ("two files", "mac litert-lm", "chat")
        self.assertEqual(forms.unlisted([a, b], known(a))[way], [a, b])
        self.assertNotIn(way, forms.unlisted([a, b], known(a, b)))
        self.assertFalse(forms.stops(way))
        self.assertIn(way, forms.ways([a, dict(b, model_file="")]))
        for change in ({"engine_version": "v0.22.0"}, {"device": "Mac17,1"},
                       {"campaign": "results/raw/2026-11-03-b-mac"}, {"task": "short-chat-longer"}):
            with self.subTest(change):
                self.assertNotIn(way, forms.ways([a, dict(b, **change)]))

    def test_one_address_is_new_once_for_several_models(self):
        address = "mlboydaisuke/edge-llm-bench-files"
        a = run(model_id=address, model_file="Qwen3-0.6B.gguf")
        b = run(model_id=address, model_file="Gemma-4-E2B.gguf", runtime="llama.cpp")
        way = ("one address", "", address)
        self.assertEqual(forms.unlisted([a, b], known(a))[way], [a, b])
        self.assertNotIn(way, forms.unlisted([a, b], known(a, b)))
        later = dict(b, campaign="results/raw/2026-11-03-b-mac")
        self.assertEqual(forms.unlisted([later], known(a))[way], [later])
        learned, refused = forms.allow({"later": [later]}, known(a, b))
        self.assertEqual(refused, [])
        self.assertNotIn(way, forms.unlisted([later], learned))
        self.assertEqual(known(a, later).ways[way], "2026-11-03")
        self.assertFalse(forms.stops(way))

    def test_a_run_that_does_not_say_which_row_it_belongs_to(self):
        self.assertEqual(self.new(run(engine_version="")), [("empty", "mac litert-lm chat", "engine_version")])
        old = {"campaign": "results/raw/2026-09-01-a-mac", "engine_version": ""}
        self.assertEqual(self.new(run(**old), had=(run(), run(**old))), [])         # the first sets did not say it
        self.assertEqual([forms.never(("empty", "mac litert-lm chat", k)) for k in ("engine_version", "model_file", "decode_tps")], [True, True, False])
        self.assertFalse(forms.never(("field", "mac", "engine_version")))
        self.assertEqual([forms.stops(way) for way in (("empty", "mac litert-lm chat", "engine_version"), ("empty", "mac litert-lm chat", "decode_tps"),
                                                       ("kind", "linux litert-lm chat", ""), ("two at once", "mac", "litert-lm"), ("word", "beside", "x"))],
                         [True, False, True, False, False])

    def test_a_run_without_a_mark_or_a_limit_is_no_news_where_every_run_had_one(self):
        self.assertEqual(self.new(run(), run(reply_most_tps=""), had=(run(run_flags="began-hot"),)), [])

    def test_a_commit_is_a_commit_and_what_stands_in_brackets_does_not_count(self):
        for had, now in (("main@7c1fe", "main@1a2b3c4 (built from main; with (two) brackets)"), ("main-7c1fe-own", "main-1234567-own"), ("0.4.1-3-gbd1c9", "0.4.1-12-gab34cd5")):
            with self.subTest(now):
                self.assertEqual(self.new(run(engine_version=now), had=(run(engine_version=had),)) if "(" not in now else
                                 self.new(run(engine_version=now), had=(run(engine_version=f"{had} (x)"),)), [])

    def test_bits_are_compared_part_by_part(self):
        had = run(quantization="body INT4 block 32; embedding INT8 per channel"), run(quantization="body FLOAT16, INT8 per channel; embedding INT4 block 32")
        self.assertEqual(self.new(run(quantization="body INT4 block 32, FLOAT16 / INT8 per channel; embedding INT4 block 32"), had=had), [])
        self.assertEqual(self.new(run(quantization="body INT4 block 32; embedding INT8 per channel; head NF4"), had=had), [("bits", "", "NF9"), ("bits", "", "head")])

    def test_the_bits_of_the_files_with_the_lfm2_recipe_are_listed(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "android", "bench"))
        import parsers
        for word in forms.bits_words(parsers.EXECUTORCH_RECIPES["et1.5.1-mlx-4w-g64-bf16"]["label"]):
            self.assertIn(("bits", "", word), forms.listed().ways)

    def test_every_listed_kind_has_a_word_for_every_field(self):
        for name, kind, _ in forms.listed().ways:
            if name == "kind":
                for column in forms.KEY_OF_KIND:
                    with self.subTest(kind=kind, column=column):
                        self.assertIn(forms.word_for(column, *kind.split(" ", 2)), ("needed", "none", "wanted"))

    def test_needed_starts_on_the_measured_day_and_wanted_is_only_said(self):
        rules = (("model_file", "*", "litert-*", "chat", "needed", "2026-12-01", ""),
                 ("model_file", "*", "*", "*", "none", "", "no separate file"),
                 ("context_tokens", "*", "*", "*", "wanted", "", "engine default"),
                 ("run_settings", "*", "*", "*", "none", "", "no override"))
        had = forms.joined(forms.Known(1, set(), {}, {}, rules=rules), [run()])
        row = run(model_file="", context_tokens="", run_settings="")
        missing_file = ("empty", "mac litert-lm chat", "model_file")
        missing_context = ("empty", "mac litert-lm chat", "context_tokens")
        now = dict(row, timestamp="2026-12-01T00:00:00Z")
        self.assertEqual(list(forms.unlisted([row], had)), [missing_context])
        self.assertEqual(list(forms.unlisted([now], had)), [missing_context, missing_file])
        self.assertTrue(forms.never(missing_file, had))
        self.assertFalse(forms.never(missing_context, had))
        new, refused = forms.allow({"a": [row], "b": [run()]}, had)
        self.assertEqual(refused, [])
        self.assertEqual(forms.unlisted([row], new), {})
        self.assertEqual(forms.unlisted([now], had._replace(rules=None)), {})

    def test_a_column_that_the_table_got_or_lost_after_the_list_says_nothing_about_the_runs(self):
        had = known(run())
        self.assertEqual(forms.unlisted([run(power_w="9.5"), {k: v for k, v in run().items() if k != "decode_tps"}], had), {})
        with patch.object(forms, "WORDS", (*forms.WORDS, "power_way")):
            self.assertEqual(forms.unlisted([run(power_way="meter")], had), {})
        self.assertEqual(forms.unlisted([run(beside="two-samplers")], had).keys(), {("field", "mac", "beside"), ("word", "beside", "two-samplers")})      # there, and empty until now

    def test_without_a_list_nothing_is_asked(self):
        self.assertEqual(forms.unlisted([run()], None), {})
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(forms.listed(tmp))


class ListTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = temp.name
        os.mkdir(os.path.join(self.top, "methodology"))
        self.path = os.path.join(self.top, forms.LIST_REL)

    def write(self, *rows):
        return forms.write(self.path, forms.joined(forms.read(self.path) or forms.Known(0, set(), {}, {}), rows))[0]

    def test_the_file_gives_back_what_was_written_and_its_number_rises_with_a_change(self):
        rows = run(), run(campaign="results/raw/2026-12-01-b-mac", run_flags="began-hot")
        self.assertEqual([self.write(rows[0]), self.write(rows[0]), self.write(*rows), self.write(*rows), self.write(rows[0])], [1, 1, 2, 2, 2])       # it loses nothing
        got = forms.listed(self.top)
        self.assertEqual(got, forms.Known(2, set(run()), forms.days(rows), forms.always(rows), {}, forms.address_history(rows, {})[0], forms.relation_history({}, rows)))
        self.assertEqual(got.ways["flag", "", "began-hot"], "2026-12-01")
        self.assertEqual(got.ways["kind", "mac litert-lm chat", ""], "2026-11-02")       # the first day of a way

    def test_a_name_with_a_tab_or_a_new_line_reads_back_and_a_damaged_list_is_said(self):
        odd = run(run_settings="po\tll=1", prompt_version="noref\n2027", quantization="int4\tweights")
        self.write(run(), odd)
        self.assertEqual(forms.unlisted([odd], forms.read(self.path)), {})
        for text in ("", "<<<<<<< ours\n", "number\tx\n"):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(text)
            with self.subTest(text), self.assertRaisesRegex(ValueError, "record-forms.tsv is damaged"):
                forms.read(self.path)

    def test_a_way_is_added_a_new_kind_only_when_it_is_asked_for_and_a_run_without_its_row_never(self):
        had, word, kind = known(run()), run(prompt_version="noref-2027-01-01"), run(platform="linux")
        got, out = forms.allow({"a": [word]}, had)
        self.assertEqual((got.ways["word", "prompt_version", "noref-2027-01-01"], out), ("2026-11-02", []))
        self.assertEqual(forms.unlisted([word], got), {})
        got, out = forms.allow({"a": [kind], "b": [word]}, had)
        self.assertEqual(out, [("kind", "linux litert-lm chat", "")])
        self.assertIn(("word", "prompt_version", "noref-2027-01-01"), got.ways)          # the other set is an example all the same
        self.assertNotIn(("field", "linux", "decode_tps"), got.ways)
        self.assertEqual(forms.allow({"a": [kind]}, had, new_kind=True)[1], [])
        self.assertEqual(forms.allow({"a": [run(engine_version="", run_flags="began-hot")]}, had, new_kind=True), (had, [("empty", "mac litert-lm chat", "engine_version")]))
        got, out = forms.allow({"a": [run(decode_tps="")]}, had)
        self.assertEqual((out, "decode_tps" in got.always["mac litert-lm chat"]), ([], False))       # from now on it may be empty

    def test_relations_need_ten_distinct_runs_on_the_same_clock_and_drop_when_allowed(self):
        measured = [run(source_record=str(i), ttft_how="estimate", ttft_ms="100.5", ttft_engine_ms="100",
                        prefill_tps="500", first_step_max_ms="20") for i in range(10)]
        broken = dict(measured[-1], source_record="later", ttft_ms="103", prefill_tps="", first_step_max_ms="80")
        expected = {("relation", "mac litert-lm chat estimate", relation): [broken] for relation in forms.RELATIONS}
        self.write(*measured[:-1])
        had = forms.read(self.path)
        _, refused = forms.allow({"again": measured[:-1]}, had)
        self.assertEqual(refused, [])
        self.assertFalse(any(way[0] == "relation" for way in forms.unlisted([broken], forms.joined(had, measured[:-1]))))
        self.write(measured[-1])
        had = forms.read(self.path)
        got = forms.unlisted([measured[0], broken, dict(broken, ttft_how="timed")], had)
        self.assertEqual({way: rows for way, rows in got.items() if way[0] == "relation"}, expected)
        self.assertTrue(all(not forms.stops(way) for way in expected))
        new, refused = forms.allow({"later": [broken]}, had)
        self.assertEqual(refused, [])
        forms.write(self.path, forms.joined(new, measured))
        self.assertFalse(any(way[0] == "relation" for way in forms.unlisted([broken], forms.read(self.path))))

    def test_the_list_of_this_repository_knows_every_column_of_the_summary(self):
        with open(os.path.join(forms.ROOT, forms.SUMMARY_REL), encoding="utf-8") as fh:
            self.assertEqual(set(fh.readline().strip().split(",")) - forms.listed().columns, set(), "run python3 scripts/record_forms.py --columns")

    def test_a_list_that_is_there_is_not_written_anew_and_a_column_brings_no_way_with_it(self):
        self.write(run())
        had = forms.read(self.path)
        with patch.object(forms, "summary", return_value=[run(power_w="9.5", platform="linux")]), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                forms.main(["--write", "--list", self.path])
            self.assertEqual(forms.main(["--columns", "--list", self.path]), 0)
        self.assertEqual(forms.read(self.path), had._replace(number=2, columns=had.columns | {"power_w"}))


class SetTest(unittest.TestCase):
    """A set of runs on disk, asked by the command and by the check before a commit."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = os.path.realpath(temp.name)
        subprocess.run(["git", "init", "-q", self.top], check=True)
        raw = os.path.join(self.top, "results", "raw")
        os.makedirs(raw)
        os.mkdir(os.path.join(self.top, "methodology"))
        self.folder = made.payload_dir(raw, "2099-03-02-dashboard-v1-m4max-mac", "none")
        for name in (n for n in os.listdir(self.folder) if n.endswith(".jsonl")):
            path = os.path.join(self.folder, name)
            with open(path, encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh]
            for r in records:
                r["device"]["systemVersion"] = "26.5"
            made.write_jsonl(self.folder, name, records)
        rows = forms.folder_rows([self.folder])[self.folder]
        self.assertEqual({os.path.dirname(r["source"]) for r in rows}, {self.folder})       # each run names its own file
        self.write = lambda rows: forms.write(os.path.join(self.top, forms.LIST_REL), known(*rows))
        self.rows = rows

    def check(self):
        found = session_check.Check(self.folder, {"dir_rows": {}, "screens": {}, "repos": {}})
        found.check_forms()
        return found

    def test_the_check_says_it_and_holds_the_rows_only_when_the_list_is_in_force(self):
        self.write(self.rows)
        self.assertEqual((self.check().marks, self.check().findings), ([], []))
        llama = [r for r in self.rows if r["runtime"] == "llama.cpp"]
        self.write([r for r in self.rows if r not in llama])
        said = self.check()
        self.assertEqual({m["rule"] for m in said.marks}, {"new-form"})
        self.assertIn(f"the first runs of their kind: mac llama.cpp chat ({len(llama)} runs)", [m["detail"] for m in said.marks])
        self.assertEqual(said.findings, [])
        with patch.object(forms, "HOLDS", True):
            held = self.check()
        self.assertEqual([(f["severity"], f["detail"], f["records"]) for f in held.findings],        # the first runs of their kind wait, the other row goes out
                         [("HOLD", f"the first runs of their kind: mac llama.cpp chat ({len(llama)} runs)", [os.path.basename(llama[0]["source"])])])
        self.assertEqual(held.marks, [m for m in said.marks if not m["detail"].startswith("the first runs of their kind")])      # the rest is only said
        self.assertTrue(held.marks)

    def test_a_new_bits_notice_names_a_real_file(self):
        self.write(self.rows)
        changed = dict(self.rows[0], quantization="UD-Q4_K_XL", model_file="model-UD-Q4_K_XL.gguf")
        notice = "a file's bits described in another form: UD-Q9_K_XL (for example, model-UD-Q4_K_XL.gguf)"
        out = io.StringIO()
        with patch.object(forms, "folder_rows", return_value={self.folder: [changed]}):
            self.assertIn(f"{notice} (1 run)", [m["detail"] for m in self.check().marks])
            with contextlib.redirect_stdout(out):
                self.assertEqual(forms.main([self.folder, "--list", os.path.join(self.top, forms.LIST_REL)]), 1)
        self.assertIn(notice, out.getvalue())

    def test_a_run_that_does_not_say_its_row_has_a_rule_of_its_own(self):
        self.write(self.rows)
        with patch.object(forms, "HOLDS", True), patch.object(forms, "folder_rows", return_value={self.folder: [dict(self.rows[0], os_version="")]}):
            found = self.check().findings
        self.assertEqual([(f["rule"], f["severity"]) for f in found], [("row-unknown", "HOLD")])

    def test_a_damaged_list_is_said_and_holds_nothing(self):
        with open(os.path.join(self.top, forms.LIST_REL), "w", encoding="utf-8"):
            pass
        with patch.object(forms, "HOLDS", True):
            said = self.check()
        self.assertEqual(([m["detail"] for m in said.marks], said.findings), (["record-forms.tsv is damaged: take it from git again"], []))

    def test_a_damaged_kind_table_is_said_and_holds_nothing(self):
        self.write(self.rows)
        with open(os.path.join(self.top, forms.KINDS_REL), "w", encoding="utf-8") as fh:
            fh.write("# Field rules\ncolumn\tplatform\truntime\ttask\tword\tsince\twhy\nmodel_file\t*\t*\t*\tneeded\tyesterday\t\n")
        with patch.object(forms, "HOLDS", True):
            said = self.check()
        self.assertEqual(([m["detail"] for m in said.marks], said.findings), (["record-kinds.tsv is damaged: take it from git again"], []))

    def test_a_run_with_or_without_a_helper_model_follows_its_plain_runtime(self):
        rules = forms.read_kinds()
        for column in sorted({rule[0] for rule in rules}):
            for platform, runtime in (("mac", "mlx-swift"), ("mac", "llama.cpp"), ("mac", "litert-lm"), ("ios", "mlx-swift"), ("android", "litert-lm-gpu")):
                for half in ("on", "off", "adaptive"):
                    with self.subTest(column=column, platform=platform, runtime=runtime, half=half):
                        self.assertEqual(forms.kind_rule(rules, column, (platform, f"{runtime}-drafter-{half}", "chat")),
                                         forms.kind_rule(rules, column, (platform, runtime, "chat")))
        self.assertEqual({(column, forms.word_for(column, "mac", f"mlx-vlm-drafter-{half}", "text")) for column in ("context_tokens", "model_sha256") for half in ("on", "off")},
                         {("context_tokens", "none"), ("model_sha256", "wanted")})

    def test_a_set_that_cannot_be_read_is_said_and_does_not_end_the_check(self):
        self.write(self.rows)
        with patch.object(forms, "folder_rows", side_effect=KeyError("metrics")):
            said = self.check()
            with patch.object(forms, "HOLDS", True):
                held = self.check()
        self.assertEqual([m["detail"] for m in said.marks], ["the summary's reader cannot take its runs (KeyError: 'metrics')"])
        self.assertEqual([(f["rule"], f["severity"]) for f in held.findings], [("new-form", "HOLD")])

    def test_a_computer_without_links_copies_the_folder(self):
        with patch.object(forms.os, "symlink", side_effect=OSError("no privilege")):
            self.assertEqual(forms.folder_rows([self.folder])[self.folder], self.rows)

    def test_the_file_of_a_run_is_found_behind_either_sign(self):
        for source in ("raw/a-mac/in/x.jsonl", "raw\\a-mac\\in\\x.jsonl"):
            self.assertEqual(forms.own_path("home", "a-mac", source), os.path.join("home", "in", "x.jsonl"))

    def test_a_checkout_without_the_list_is_not_asked(self):
        self.assertEqual((self.check().marks, self.check().findings), ([], []))

    def test_the_command_says_adds_and_is_quiet_after(self):
        self.write([r for r in self.rows if r["runtime"] == "mlx-swift"])

        def command(*words):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return forms.main([self.folder, "--list", os.path.join(self.top, forms.LIST_REL), *words]), out.getvalue()
        self.assertEqual(command()[0], 1)
        code, said = command("--allow")
        self.assertEqual((code, "NOT ADDED: the first runs of their kind: mac llama.cpp chat" in said), (1, True))
        with patch.object(forms, "read_kinds", return_value=()):
            code, said = command("--allow", "--new-kind")
        self.assertEqual(code, 1)
        self.assertIn("mac llama.cpp chat: record-kinds.tsv has no word for model_file", said)
        with patch.object(forms, "read_kinds", return_value=None):
            self.assertEqual(command("--allow", "--new-kind")[0], 0)
            self.assertEqual(command(), (0, f"every way of {len(self.rows)} runs is in the list\n"))
        self.assertLess(forms.listed(self.top).ways["kind", "mac llama.cpp chat", ""], "2099")      # tried before a real one came


if __name__ == "__main__":
    unittest.main()
