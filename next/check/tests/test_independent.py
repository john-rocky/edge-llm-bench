"""Keep a reader fault in place while checking the result against the original record."""
import json
import sys
import unittest
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next import engines, make, read, read_lists
from next.check import plain, readings, table
from next.check.diagnostics import Findings
from next.choose import choose
from next.read import new, wrong
from next.tests.support import with_mac_firsts
from next.tests.test_choose import LISTS, run, sample
from next.tests.test_new import record, timed
from next.tests.test_withheld import question
from next.watch import watch


class Independent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = with_mac_firsts(read_lists.read())

    def test_open_loss_stays_with_the_alternating_file(self):
        book = read_lists.read(LISTS)
        book["ways"] = self.book["ways"]
        starts = []
        releases = [1,2,2,1,1,2,1,2,2,2]
        memory = [1000,1160,1220,1100,1200,1260,1040,1260,1260,1260]
        for i,(release,mb) in enumerate(zip(releases, memory)):
            day = 1 if i < 6 else 2 if i == 6 else 3
            starts.append(run(str(i), release=release, day=f"2026-02-0{day}", hour=i+1,
                              mark="name:other" if i == 6 else "name:leaf", passes=[sample(memory_mb=mb)]))
        view,pairs,where = choose(starts, book, made=dict(at="2027-01-01T00:00:00Z", source="demo"))
        inputs = [dict(source=x["source"][0], record=None, went="number", to=where[x["id"]], why=None) for x in starts]
        with patch.object(read_lists, "system_file"):  # No device versions in these launches.
            review = table.faults(starts, book, view, pairs, inputs, where=where)
        self.assertEqual(review, [])
        doc = watch(view, book)
        loss, = doc["meta"]["unsettled"]
        self.assertEqual((loss["from_value"], loss["changed"], round(loss["percent"],2)), (1100,"unsure",14.55))
        self.assertEqual(list(review.check_watch(doc)), [])
        loss.update(from_value=1040, changed="file")
        self.assertTrue(list(review.check_watch(doc)))

    def test_notes_of_programs_with_different_packages(self):
        """Two programs of a runtime share a cell, each with its better measure. However many packages each brings along, the notes stand in the order of the measures."""
        for mine, other in (["gpu"],["core","web"]), (["gpu"],["gpu","web"]), (["core"],["gpu","core"]), (["gpu","core"],["web"]):
            with self.subTest(mine=mine, other=other):
                book = read_lists.read(LISTS)
                book["runtimes"]["reed"]["counted_apart"] = ["read","write"]
                starts = [run("other", runtime="ash", passes=[sample(15, prefill_tps=9)])]
                for program, names, speeds in ("read",mine,(20,5)), ("write",other,(10,50)):
                    names = ["reed",*names]
                    book["runtimes"][program] = dict(id=program, runtime="reed", programs={"linux-x64":dict(python=names)})
                    starts.append(run(program, program=program, packages=dict.fromkeys(names,"1"), passes=[sample(speeds[0], prefill_tps=speeds[1])]))
                view,pairs,where = choose(starts, book, made=dict(at="2027-01-01T00:00:00Z", source="demo"))
                inputs = [dict(source=x["source"][0], record=None, went="number", to=where[x["id"]], why=None) for x in starts]
                cell, = (row["cells"]["reed"] for row in view["rows"])
                self.assertEqual(len(set(cell["show"]["newest"].values())), 2)
                with patch.object(read_lists, "system_file"):
                    self.assertEqual(table.faults(starts, book, view, pairs, inputs, where=where), [])
                    cell["beside"]["newest"].reverse()
                    self.assertTrue(table.faults(starts, book, view, pairs, inputs, where=where))

    def check(self, *records, edit=None):
        originals, sources, errors = {}, {}, Findings()
        for i,d in enumerate(records):
            path = f"{i}.json"
            originals[path,None] = d
            xs = new.launches([(str(i), path, wrong.mended(d)[0])], self.book)
            if edit: edit(xs[0])
            sources[path,None] = xs
        table.check_records(originals, sources, self.book, errors, [], {})
        return "\n".join(errors)

    def test_null_asides_before_an_altered_speed(self):
        failed = record(broken="failed", passes=[], asides=None)
        def change(x):
            if x["passes"]:
                x["passes"][0]["values"]["decode_tps"]["v"] += 1
        self.assertEqual(self.check(failed, record()), "")
        self.assertIn("1.json, launch 1, pass 1 differs in decode_tps", self.check(failed, record(), edit=change))

    def test_missing_kept_files(self):
        d = record(kind="Linux", runtime="litert-lm", asked_replies=1,
                   passes=[sample(13, memory_mb=1627, memory_steady_mb=1626)])
        self.assertEqual(self.check(d), "")
        matches = new.matches
        with patch.object(new, "matches", lambda d,k,v: k == "kept_files" or matches(d,k,v)):
            self.assertIn("memory_mb, memory_steady_mb", self.check(d))

    def test_one_requested_reply_does_not_replace_the_previous_start(self):
        p = dict(sample(13, tokens=128), role="first", outside=dict(first_text_ms=125))
        for before in (None, "same"):
            d = record(kind="macOS", asked_replies=1, start_before=before, passes=[p])
            self.assertEqual(self.check(d), "")
            with patch.object(new, "matches", return_value=before is None):
                self.assertIn("prefill_tps", self.check(d))

    def test_explicit_wait_rule(self):
        rule = dict(self.book["withheld"]["mac-first-order"], unless=dict(reply_wait=.2))
        with patch.dict(self.book["withheld"], {"wait":rule}, clear=True):
            for wait in (0, .2):
                d = record(kind="Mac", asked_replies=1, reply_wait=wait)
                d["passes"][0]["outside"] = dict(first_text_ms=125)
                self.assertEqual(self.check(d), "")
                with patch.object(new, "matches", return_value=not wait):
                    self.assertIn("prefill_tps", self.check(d))

    def test_first_text(self):
        p = dict(sample(13, tokens=128, prefill_tps=600, ttft_ms=50), outside=dict(first_text_ms=125))
        d = record(kind="Mac", asked_replies=1, passes=[p])
        self.assertEqual(self.check(d), "")
        with patch.object(read_lists, "first_text", return_value=False):
            self.assertIn("prefill_tps", self.check(d))

    def test_pause_and_previous_start(self):
        for kind,wait in (("iPhone",{}), ("iPhone",dict(reply_wait=0)), ("Mac",dict(reply_wait=.4))):
            d = dict(question(start_before="same"), kind=kind, **wait)
            self.assertEqual(self.check(d), "")
            with patch.object(new, "mark_pause", lambda x,s: x.update(paused=not s)):
                self.assertIn("paused", self.check(d))
        with patch.object(new, "mark_first"):
            self.assertIn("first reply", self.check(d))
            self.assertIn("first reply", self.check(question(task="native-benchmark-1024x256", start_before="same")))

    def test_two_ids_one_restriction(self):
        label = "too few prompt tokens for a speed"
        lines = self.book["asides"]
        line = dict(lines[label], id="also", when={"runtime":"llama.cpp"})
        d = record(passes=[sample(13, tokens=128, prefill_tps=600)])
        with patch.dict(lines, also=line):
            self.assertEqual(self.check(d), "")
            self.assertIn(label, self.check(d, edit=lambda x:x.pop("for_order")))
            self.assertEqual(self.check(dict(d, runtime="llama.cpp")), "")

    def test_order_uses_the_winning_spelling(self):
        line = dict(runtime="litert-lm", release="0.21.0", order=None)
        with patch.dict(self.book["releases"], {("litert-lm","v0.21.0"):line}):
            d = record(runtime="litert-lm", release="0.21.0", asked_replies=1)
            self.assertEqual(self.check(d), "")
            self.assertIn("order", self.check(d, edit=lambda x:x.update(order=[0,21,0])))

    def audit(self, files, change=None):
        with TemporaryDirectory() as folder, patch.dict(self.book["options"]["source_base"], value=""):
            for name,rows in files.items():
                p = Path(folder, name)
                p.parent.mkdir(exist_ok=True)
                p.write_text(rows if isinstance(rows,str) else "\n".join(map(json.dumps,rows)))
            xs, records = read.read(folder, self.book)
            if change: change(xs)
            view,pairs,where = choose(xs, self.book, made=dict(at="2027-01-03T00:00:00Z", source="demo"))
            view["left_out"].extend(make.receipts(xs, records, self.book, {}))
            return table.faults(xs,self.book,view,pairs,read.went(records,where),
                                dict(session_roots={"":Path(folder)}),where=where,records=records)

    def test_a_log_that_says_the_files_were_only_read(self):
        """The record says that they were made. The reader and the check each read the log beside it."""
        read_one = "INFO: OpenCL-based API from serialized data\nINFO: Initialized InferenceContext from serialized data\n"
        made_one = "INFO: external tensors are used for delegate inputs and outputs\n"
        d = question(runtime="litert-lm", asked_replies=2, kept_files="made", reply_wait=.2, start_before="same", start="2027-01-02T12:09:16+09:00")
        shown = []
        def look(xs): shown.append(any("memory_mb" in p["values"] for x in xs for p in x["passes"]))
        for change, log, kept in (({}, read_one*3, True), ({}, None, False), ({}, "", False), ({}, read_one + made_one*2, False), (dict(kind="Linux"), read_one, False),
                                  (dict(start="2027-01-02T12:09:16"), read_one, False), (dict(start="2027-01-02T18:00:00+09:00"), read_one, False)):
            files = {"a/0001.json":[dict(d, **change)], **({} if log is None else {"a/0001.err.txt":log})}
            with self.subTest(change=change, log=log):
                self.assertEqual(self.audit(files, look), [])
                self.assertEqual(shown.pop(), kept)
        with patch.object(new, "saved_after_all", lambda a,record,*_: record):
            self.assertIn("memory_mb", str(self.audit({"a/0001.json":[d], "a/0001.err.txt":read_one})))

    def test_exception_without_a_number(self):
        files = {"runs.jsonl":[record(id="a"), record(id="b", broken="failed", passes=[])]}
        check = table.check_passes
        def fail(originals,*args):
            if ("runs.jsonl","b") in originals: raise TypeError("serial=...")
            return check(originals,*args)
        with patch.object(table,"check_passes",fail):
            found = self.audit(files)
        self.assertEqual(found, [])
        note, = found.advisories
        self.assertEqual(note["record"], ("runs.jsonl","b"))
        self.assertIn("TypeError", note["text"])
        self.assertNotIn("serial=...", note["text"])
        with patch.object(table,"check_began",side_effect=TypeError("whole table")):
            self.assertIn("whole table", str(self.audit(files)))

    def test_old_records_pause_without_a_reply_that_counts(self):
        def marked(counts, listed=None, d=None, **x):
            x = dict(dict(id="x", kind="iPhone", task="long-context-1024-gen256", conditions=dict(reply="first"), asides=["0.2 s pause between replies"],
                          paused=True, passes=[dict(role=r, counts=c) for r,c in zip(("first","later","later"), counts)],
                          records=[dict(source=str(i), record=None) for i in range(3)]), **x)
            errors = Findings()
            readings.legacy_marks(x, {(str(i),None):d or dict(device=dict(systemName="iOS")) for i in range(3)}, errors, listed)
            return list(errors)
        self.assertEqual(marked((False,False,False)), [])
        later = dict(conditions=dict(reply="later"))
        self.assertEqual(marked((False,True,True), **later), [])
        # A reply that counts decides by the row of its launch, also when its own role is wrong.
        wrong = [dict(role="first", counts=True)]*3
        self.assertTrue(marked((), passes=wrong, paused=False, asides=[], **later))
        self.assertTrue(marked((True,False,False)))
        self.assertTrue(marked((False,False,False), paused=False, asides=[]))
        self.assertEqual(marked((), paused=False, asides=[], **later), [])
        # Only a later record says what machine it is. The reader marks each record before that.
        unnamed = dict(device=dict(modelIdentifier="my-phone"))
        self.assertEqual(marked((False,True,True), d=unnamed, paused=False, asides=[], **later), [])
        self.assertEqual(marked((False,True,True), listed="iPhone", d=unnamed, **later), [])
        self.assertEqual(marked((True,False,False), listed="macOS", kind="macOS", d=unnamed, paused=False, asides=[readings.MAC_FIRST]), [])
        for named in (dict(device=dict(systemName="ios")), dict(kind="macOS", device="my-desk", parameters={})):
            self.assertEqual(marked((False,True,True), kind="Mac", task="chat", d=named, **later), [])
        for conditions in ("unknown", [{}]):
            self.assertEqual(marked((False,True,True), d=dict(device=dict(systemName="iOS"), conditions=conditions), **later), [])

    def test_listed_and_automatic_restrictions(self):
        line = dict(id="local", label="file not public", when={"file.public":False},
                    measures=["prefill_tps","decode_tps","ttft_ms"], order=[{}])
        files = {"r.jsonl":[record(id=k, file=dict(mark="name:local", public=k=="b")) for k in ("a","b")]}
        with patch.dict(self.book["asides"], local=line):
            self.assertEqual(self.audit(files), [])
            found = self.audit(files, lambda xs:xs[0]["for_order"].pop(0))
            self.assertIn("order restrictions", str(found))

    def test_private_file_still_names_the_first_set(self):
        a = record(file=dict(mark="name:local", name="serial=..."))
        b = record(start="2026-12-30T12:00:00Z")
        # A private program, unlike a private file, rules out the record before naming.
        for first in (a, record(program="serial=...")):
            self.assertEqual(self.audit({"a/r.json":[first], "b/r.json":[b]}), [])

    def test_listed_and_automatic_clock_warning(self):
        d = record()
        d["passes"][0]["outside"] = dict(first_text_ms=100, last_text_ms=1100, texts=11)
        line = dict(id="clock", label="two clocks disagree", when={"task":"short-chat"},
                    measures=["decode_tps"], order=[{}])
        with patch.dict(self.book["asides"], clock=line):
            self.assertEqual(self.audit({"r.json":[d]}), [])
            found = self.audit({"r.json":[d]}, lambda xs:xs[0]["for_order"].pop(0))
            self.assertIn("order restrictions", str(found))

    def test_aside_uses_the_renamed_set(self):
        files = {"a/r.json":[record()], "b/r.json":[record(start="2026-12-30T12:00:00Z")]}
        line = dict(id="second", label="second set", when={"set":"b"}, order=[{}])
        with patch.dict(self.book["asides"], second=line):
            self.assertEqual(self.audit(files), [])
            with patch.object(new, "told_by_a_line"):
                self.assertIn("aside second", str(self.audit(files)))

    def test_exception_follows_both_launches_of_one_record(self):
        files = {"runs.jsonl":[question(id="a", machine="one"), question(id="b", machine="two")]}
        original = readings.original_values
        def fail(d,*args):
            if d["id"] == "b": raise TypeError("probe")
            return original(d,*args)
        with patch.object(readings,"original_values",fail):
            found = self.audit(files)
        self.assertEqual(len(found), 2)
        self.assertEqual({e["record"] for e in found}, {("runs.jsonl","b")})
        self.assertTrue(all("probe" in e["text"] for e in found))
        self.assertEqual({e["number"] for e in found}, {n.id for n in found.book.numbers if n.x["machine"] == "two"})

    def test_peak_alone_loses_its_only_value(self):
        a,b = question(id="a"), question(id="b")
        a["passes"][0]["values"]["memory_steady_mb"] = timed(300)
        b["passes"][0].update(reply_tokens=16, values=dict(memory_mb=timed(500)))
        files = {"runs.jsonl":[a,b]}
        self.assertEqual(self.audit(files), [])
        def restore(xs):
            x = next(x for x in xs if x["id"] == "runs#2#first")
            x["passes"][0]["values"]["memory_mb"] = timed(500)
        self.assertIn("memory_mb", str(self.audit(files, restore)))

    def test_memory_of_a_start_after_this_page(self):
        a, b = record(id="a"), record(id="b", start="2027-01-09T12:00:00Z")
        a["passes"][0]["values"]["memory_mb"] = timed(570)
        b["passes"][0]["values"].update(memory_mb=timed(550), memory_steady_mb=timed(525))
        self.assertEqual(self.audit({"runs.jsonl":[a,b]}), [])
        self.assertEqual(self.audit({"runs.jsonl":[a,dict(b,file=None)]}), [])

    def test_context_that_the_list_of_sets_gives(self):
        line = dict(set=record()["set"], conditions=dict(context=672))
        with patch.dict(self.book["sets"], {line["set"]:line}):
            self.assertEqual(self.audit({"runs.jsonl":[record()]}), [])

    def test_a_failure_without_a_program_keeps_the_cache_run_out(self):
        from next.read import numbers
        def x(id, way, broken=None):
            return dict(id=id, runtime="litert-lm", machine="desk", conditions=dict(reply="first"), file=dict(mark="name:a"), way=way, broken=broken, asides=[])
        built = x("built", dict(program="main", runner="a.py"))
        for way,back in ((dict(program="main", runner="a.py"),0), ({},0), (dict(runner="a.py"),0), (dict(program="other", runner="a.py"),1)):
            out = numbers.bring_back([dict(built, broken="built its cache"), x("failed", way, "It failed")], {"built":[dict(built)]})
            self.assertEqual(back, len(out), way)
        probe = dict(x("probe", dict(runner="a.py"), "No pass on record"), source=["results/raw/a/diagnostics/1.json"])
        known = dict(probe, way=built["way"], source=[*probe["source"], "results/raw/a/1.json"])
        for failed,back in ((probe,1), (known,0)):
            self.assertEqual(back, len(numbers.bring_back([dict(built, broken="built its cache"), failed], {"built":[dict(built)]})))

    def test_folder_splits_the_whole_set(self):
        a = record(id="same")
        b = dict(a, start="2026-12-30T12:00:00Z")
        files = {"a/r.json":[a], "b/r.jsonl":[b,dict(b,id="other")]}
        self.assertEqual(self.audit(files), [])
        with patch.object(read, "part"):
            self.assertIn("differs in set", str(self.audit(files)))

    def test_incomplete_native_pass(self):
        p = dict(sample(13, tokens=200, prefill_tps=500, ttft_ms=80), prompt_tokens=1024, outside=dict(end_ms=3000))
        for bad in (p, dict(p, reply_tokens=256, prompt_split="512+1"), dict(p, reply_tokens=256, outside={})):
            with self.subTest(bad=bad):
                d = record(task="native-benchmark-1024x256", program="llama_server_replies.py",
                           way=dict(runner="next/run.py"), passes=[bad])
                self.assertEqual(self.check(d), "")
                with patch.object(engines, "native_error", return_value=None):
                    self.assertIn("counts", self.check(d))

    def test_early_program_clock(self):
        d = record(runtime="litert-lm")
        runtime = self.book["runtimes"]["litert-lm"]
        for field in ("reads","programs"):
            with self.subTest(removed=field), patch.dict(runtime, {field:{}}):
                self.assertEqual(self.check(d), "")
                with patch.object(new, "parts_early", return_value=False):
                    self.assertIn("decode_tps", self.check(d))

    def test_string_count(self):
        d = record()
        d["passes"][0].update(reply_tokens="128", values=dict(decode_tps=timed(20), prefill_tps=timed(60)))
        self.assertEqual(self.check(d), "")
        amount = wrong.amount
        with patch.object(wrong, "amount", lambda v: None if isinstance(v,str) else amount(v)):
            self.assertIn("reply_tokens, total_ms", self.check(d))

    def test_short_prompt(self):
        d = record()
        d["passes"][0]["values"]["prefill_tps"] = timed(60)
        self.assertEqual(self.check(d), "")
        with patch.object(new, "fits", return_value=False):
            self.assertIn("too few prompt tokens for a speed", self.check(d))

    def test_swift_release_from_the_companion_commit(self):
        tag = "0.33.0"
        pair = self.book["packages"]["mlx-swift",tag]
        d = record(runtime="mlx", program="mlx-swift", release=tag, packages=pair["packages"])
        self.assertEqual(self.check(d), "")
        with patch.object(read_lists, "package_release", return_value=None):
            self.assertIn("differs in release, order", self.check(d))

    def test_who_ran_what_and_when(self):
        d, starts = record(), new.starts
        self.assertEqual(self.check(d), "")
        for field, other in dict(context=999, machine="Another", model="qwen3-4b", task="long-context-1024-gen256", runtime="mlx", processor="gpu",
                                 start="2026-12-01T00:00:00+00:00").items():
            self.assertNotEqual(d[field], other)
            def changed(objects, lists):
                for a, told in starts(objects, lists): yield dict(a, **{field:other}), told
            with self.subTest(field=field), patch.object(new, "starts", changed):
                self.assertRegex(self.check(d), f"differs in .*{field}")
        def moved(objects, lists):
            for a, told in starts(objects, lists): yield dict(a, conditions=dict(a["conditions"], context=4096)), told
        with patch.object(new, "starts", moved):
            self.assertIn("differs in column", self.check(d))

    def test_record_keys_survive_a_reader_classification_error(self):
        with TemporaryDirectory() as folder, patch.object(import_module("next.read.records"), "is_new", return_value=False):
            path = Path(folder, "runs.jsonl")
            for ids,keys in ((["a","b"], ["a","b"]), (["a","a"], ["line:1","line:3"])):
                path.write_text("\n\n".join(json.dumps(record(id=k)) for k in ids))
                self.assertEqual(list(plain.recorded_systems(path)), keys)


if __name__ == "__main__":
    unittest.main()
