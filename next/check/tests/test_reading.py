"""Check reported measurements, selections, comparisons and record links."""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check import command, table, plain, stand_in
from check.diagnostics import report
from check.tests.test_v5 import estimate, obj, RATE
from contextlib import redirect_stdout
from io import StringIO
from check.tests.test_table import launch, cell, number
from check.tests.test_v5 import Witness


class Impossible(Witness):
    def test_bad_clock_cannot_complete_a_turn(self):
        starts = [launch(i, rt=rt, speed=10, start=f"2026-03-01T18:0{i}:00Z")
                  for i,rt in enumerate((1,2,2), 1)]
        self.good(*starts, launch(4, start="2031-12-30T18:00:00Z", in_sequence=True),
                  launch(5, day=2, speed=40, start="2026-03-02T18:00:00Z"))
        for mode in ("newest", "fastest"):
            self.chose(5,1,mode)

    def test_week_year_and_calendar_year(self):
        self.opt["at"] = "2027-01-01T00:00:00Z"
        self.good(launch(1, start="2020-W01-1T15:00:00Z"),
                  launch(2, start="2026-W53-3T13:00:00Z", began="2026-12-30") | dict(day="2026-12-30"))
        self.assertIn("before 2020", self.view["left_out"][0]["why"])
        self.assertEqual(obj(self.docs,2)["runs"], 1)

    def test_matching_recorded_failure_is_still_a_failure(self):
        words = "The reported reply speed is impossibly high."
        self.good(launch(1), launch(2, broken=words))
        self.assertEqual(obj(self.docs)["runs"], 1)
        self.assertEqual(self.inputs[-1]["why"], words)

    def test_only_the_counted_passes_need_plausible_speeds(self):
        x = launch(1, speed=1000000)
        x["passes"].insert(0, dict(counts=False, values={RATE:dict(v=1000001, how="timed")}))
        self.good(x)
        self.assertEqual(obj(self.docs)["values"][RATE]["v"], 1000000)

    def test_microsecond_in_a_distant_year(self):
        self.opt["at"] = "9999-01-01T00:00:00Z"
        self.good(launch(1, start="9999-01-02T00:00:00Z"),
                  launch(2, start="9999-01-02T00:00:00.000001Z"))
        self.assertEqual(obj(self.docs)["runs"], 1)
        self.assertIn("more than a day", self.inputs[-1]["why"])

    def test_first_token_seconds_too_large_for_milliseconds(self):
        x = launch(2)
        x["passes"][0]["ttft_s"] = 1e308
        self.good(launch(1), x)
        self.assertEqual(obj(self.docs)["runs"], 1)
        self.assertIn("first token", self.inputs[-1]["why"])

    def test_the_check_works_from_starts_and_passes_without_a_reader_verdict(self):
        self.opt["at"] = "2026-03-01T00:00:00Z"
        for key, value, words in (("start", "2031-01-01T00:00:00Z", "more than a day"),
                                  ("start", "1970-01-01T00:00:00Z", "before 2020"),
                                  ("decode_tps", 1e308, "reply speed"),
                                  ("prefill_tps", 1e308, "prompt speed"),
                                  ("ttft_ms", 1e-300, "first token")):
            with self.subTest(key=key, value=value):
                bad = launch(4)
                if key == "start":
                    bad["start"] = value
                else:
                    bad["passes"].append(dict(counts=True, values={key: dict(v=value, how="timed")}))
                self.good(launch(1), launch(2), launch(3), bad)
                self.assertEqual(obj(self.docs)["runs"], 3)
                omitted, = self.view["left_out"]
                self.assertIn(words, omitted["why"])
                self.assertEqual(self.inputs[-1], dict(source="4.json", record=None,
                                 went="left-out", to=[], why=omitted["why"]))

    def test_the_publication_time_decides_even_when_the_reader_disagrees(self):
        x = launch(1, start="2026-03-03T00:00:00Z")
        self.good(x)
        self.view["made"]["at"] = "2026-03-01T23:59:59Z"
        self.assertIn("more than a day", str(table.faults([x], self.data, *self.docs)))
        self.view["made"]["at"] = "2026-03-02T00:00:00Z"
        self.assertEqual(table.faults([x], self.data, *self.docs), [])

    def test_missing_start_and_another_time_zone(self):
        self.opt["at"] = "2026-03-01T00:00:00Z"
        self.good(launch(1, start=None), launch(2, start="2026-03-01T20:00:00Z"))
        self.assertEqual(obj(self.docs)["runs"], 2)


class SecondReading(Witness):
    def test_the_source_file_decides_which_root_and_notes_to_read(self):
        with TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "A", Path(tmp) / "B"
            for root, name in ((a / "B", "one"), (b, "two")):
                (root / "device-jsonl").mkdir(parents=True)
                (root / f"device-jsonl/{name}.json").write_text(json.dumps(
                    dict(form=1, passes=[], system="iOS 27.3")))
            for root in (a, b):
                (root / "session_provenance.txt").write_text("OS Build Update: 24B5099f")
            self.opt["session_roots"] = {"B/": b, "": a}
            one = launch(1, source=["B/device-jsonl/one.json"], system="iOS 27.3")
            two = launch(2, source=["B/device-jsonl/two.json"], system="iOS 27.3", col=2)
            self.good(one)
            found = table.faults([one,two], self.data, *stand_in.produce([one,two], self.data), self.opt)
            self.assertEqual([f.get("launch") for f in found], ["2"])
            (a / "B/device-jsonl/session_provenance.txt").write_text("OS Build Update: 24B5099f")
            self.assertIn("test version", str(plain.faults([one], self.data, *self.docs, self.opt)))

    def test_a_release_on_a_launch_needs_evidence_in_its_own_record(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "runs.jsonl"
            self.opt["session_roots"] = {"": root}
            def reported(i, key):
                return launch(i, col=i, machine="Mac16,9", system="macOS 27.0 (26A428)",
                              source=[path.name], records=[dict(source=path.name, record=key)])

            first, second = reported(1, "kept"), reported(2, "wrong")
            good = dict(form=1, passes=[], id="kept", system=first["system"])
            path.write_text(json.dumps(dict(good, id="wrong")) + "\n" + json.dumps(good))
            self.good(first, second)
            old = dict(runtime="one", task="short-chat", metrics={})
            for bad in (dict(good, system="macOS 27.0"), dict(good, way=dict(system="26A5406e")),
                        dict(old, os="macOS 27.0 (26A5406e)"),
                        dict(old, device=dict(systemVersion="Version 27.0 (Build 26A5416b)", systemBuild="26A428")),
                        dict(old, device=dict(systemVersion="27.0", systemBuild="26A5416b"))):
                with self.subTest(record=bad):
                    path.write_text(json.dumps(dict(bad, id="wrong")) + "\n" + json.dumps(good))
                    found = table.faults(self.xs, self.data, *self.docs, self.opt)
                    self.assertEqual([(f.get("launch"), f.get("number")) for f in found],
                                     [("2", number(self.view, 2))])

    def test_the_check_uses_the_device_in_each_record_before_trusting_the_launch(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.jsonl"
            old = dict(runtime="one", task="short-chat", metrics={})
            phone = dict(systemName="iOS", systemVersion="27.2")
            rows = [dict(old, device=dict(phone, modelIdentifier="unknown")),
                    dict(old, device=dict(phone, modelIdentifier="iPhone19,2")),
                    dict(form=1, passes=[], machine="Mac16,9", system="macOS 27.0")]
            path.write_text("\n".join(json.dumps(dict(row, id=str(i))) for i, row in enumerate(rows, 1)))
            xs = [dict(machine=machine, source=[path.name], record=str(i))
                  for i, machine in enumerate(("iPhone19,2", "iPhone17,1", "Mac17,14"), 1)]
            found = plain.launches_on_test_systems(xs, {"": path.parent}, {})
            self.assertEqual(list(found), xs[1:])

    def test_inferred_build_does_not_hide_a_listed_test_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "1.json").write_text(json.dumps(dict(form=1, passes=[], system="iOS 27.2")))
            x = launch(1, machine="iPhone19,2", system="iOS 27.2 (24B91020)", known={"system":"list"})
            self.good(x)
            self.opt["session_roots"] = {"": root}
            self.assertIn("test version", str(table.faults([x], self.data, *self.docs, self.opt)))
            (root / "session_provenance.txt").write_text("OS Build Update: 24B91020")
            self.good(x)

    def test_only_a_recorded_release_overrides_test_notes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "1.json"
            self.opt["session_roots"] = {"": root}
            system = "macOS 27.1 (26A428)"
            path.write_text(json.dumps(dict(form=1, passes=[], system=system)))
            (root / "session_provenance.txt").write_text("BuildVersion: 26A5406e")
            x = launch(1, system=system, machine="Studio", kind="Mac")
            self.good(x)
            for raw in (dict(system="Darwin 27.0.0"), dict(system="macOS 27.1", way=dict(system=system))):
                path.write_text(json.dumps(dict(form=1, passes=[], **raw)))
                self.assertIn("test version", str(plain.faults([x], self.data, *self.docs, self.opt)))

    def test_check_both_system_fields_before_using_the_version(self):
        x = launch(1, machine="Mac16,9", system="macOS 27.0", way={"system":"macOS 27.0 (26A428)"})
        self.good(x)
        for system, other in (("", "macOS 27.1 (26A5406e)"), ("27.0", ""), ("macOS 27.0", ""),
                              ("macOS 27.1 (20A4299v)", "")):
            with self.subTest(system=system):
                obj(self.docs)["system"] = x["system"] = system
                x["way"] = {"system":other}
                self.assertIn("test version", str(plain.faults([x], self.data, *self.docs)))

    def test_the_check_reads_the_systems_even_if_the_builder_misses_a_line(self):
        x = launch(1, machine="Mac16,9", start="2026-09-08T14:00:00Z", system="macOS 27.0 (26A428)")
        self.good(x)
        obj(self.docs)["system"] = x["system"] = "macOS 27.0"
        with patch("next.read_lists.system_builds", return_value={}) as builder:
            self.assertIn("test version", str(table.faults([x], self.data, *self.docs)))
            builder.assert_not_called()

    def test_the_check_matches_the_device_name_used_in_the_system_list(self):
        self.data["machines"][0]["also"] = ["Mac16,9"]
        self.good(launch(1, system="27.0 (26A428)"))
        self.xs[0]["system"] = obj(self.docs)["system"] = "27.0"
        self.assertIn("test version", str(table.faults(self.xs, self.data, *self.docs)))

    def test_a_finding_names_the_number_or_launch_with_the_test_build(self):
        for i in (1, 2):
            with self.subTest(number=i):
                self.good(launch(1), launch(2, col=2))
                bad = number(self.view, i)
                self.xs[i-1]["system"] = obj(self.docs, i)["system"] = "macOS 27.0 (26A5406e)"
                found = table.faults(self.xs, self.data, *self.docs)
                issues = [e for e in found if "test version" in e["text"]]
                self.assertEqual(len(issues), 2)
                self.assertEqual({e.get("number") for e in issues}, {bad})
                self.assertEqual({e.get("launch") for e in issues}, {str(i), None})

    def test_a_test_record_count_needs_the_manifest(self):
        self.good()
        line = dict(what="Machine 1, 999 records", machine="ma1", source="other",
                    why=plain.TEST_SYSTEM, launches=0)
        self.view["left_out"].append(line)
        for count in (0, 999):
            line["launches"] = count
            for check in (plain, table):
                self.assertIn("list of records", str(check.faults([], self.data, *self.docs)))

    def test_system_under_test_has_a_receipt_but_cannot_supply_a_number(self):
        reason = plain.TEST_SYSTEM
        self.good(launch(1, system="macOS 27.0 (26A428)"))
        self.inputs.append(dict(source="other", record=None, went="left-out", to=[], why=reason))
        self.assertEqual(plain.faults(self.xs, self.data, *self.docs), [])
        self.assertEqual(table.faults(self.xs, self.data, *self.docs), [])
        self.inputs.pop()
        # A matching system in both the launch and the number must not pass either check.
        self.xs[0]["system"] = obj(self.docs)["system"] = "macOS 27.0 (26A5416b)"
        for check in (plain, table):
            self.assertIn("test version", str(check.faults(self.xs, self.data, *self.docs)))

    def test_system_version_without_a_build_is_checked_again(self):
        x = launch(1, machine="iPhone19,2", start="2026-10-06T09:00:00Z", system="iOS 27.2 (24B91020)")
        self.good(x)
        obj(self.docs)["system"] = x["system"] = "iOS 27.2"
        self.assertIn("test version", str(plain.faults([x], self.data, *self.docs)))

    def test_the_manifest_gives_the_count_of_records_on_a_test_system(self):
        reason = plain.TEST_SYSTEM
        records = [dict(machine="ma1", source=f"{s}/a", set=s, record=None, went="left-out", to=[], why=reason)
                   for s in ("first", "second")]
        records.append(dict(records[0], machine="ma2", source="third/a", set="third"))
        self.data["machines"].append(dict(id="ma2", label="Machine 2"))
        self.good()
        self.inputs.extend(records)
        self.view["left_out"].append(dict(what="Machine 1, 2 records", machine="ma1", why=reason, launches=0, source="first/a"))
        self.view["left_out"].append(dict(what="Machine 2, 1 record", machine="ma2", why=reason, launches=0, source="third/a"))
        self.assertEqual(table.faults([], self.data, *self.docs, records=records[::-1]), [])
        self.view["left_out"][0]["what"] = "Machine 1, 1 record"
        self.assertIn("Machine 1, 2 records", str(table.faults([], self.data, *self.docs, records=records)))

    def test_a_left_out_line_names_only_what_the_page_lists(self):
        row = dict(source="first/a", set="first", record=None, went="left-out", to=[], why="Another kind", machine="ma1", model="new/Model")
        self.good()
        self.inputs.append(row)
        line = dict(what="first/a", machine="ma1", why="Another kind", launches=0, source="first/a")
        self.view["left_out"].append(line)
        self.assertEqual(table.faults([], self.data, *self.docs, records=[row]), [])
        line["model"] = "new/Model"
        self.assertIn("shows model", str(table.faults([], self.data, *self.docs, records=[row])))

    def test_newest_broken_set_and_launch_id(self):
        self.good(launch(1),launch(2,rt=2,model="else"),
                  launch(3,rt=2,broken="First",set="a"),
                  launch(4,rt=2,broken="Later id",set="a"),
                  launch(5,rt=2,broken="Later set",set="z"))
        self.assertEqual(cell(self.view,2)["why"]["*"],"First")
        self.spoil(lambda d:cell(d[0],2)["why"].update(newest="Later id"),"shows why")

    def test_spurious_wildcard(self):
        self.good(launch(1),launch(2,rt=2))
        self.spoil(lambda d:cell(d[0])["why"].update({"*":"Nothing here"}),"shows why")

    def test_all_applicable_reasons(self):
        self.data.update(widths=[],allowances=[])
        self.good(launch(1,speed=50),launch(2,rt=2,context=2048))
        self.decision("open","no width is known; whether a longer context helps has not been measured")

    def test_descriptions_cannot_decide_apart(self):
        self.data["views"][0]["apart"] = ["prompt","details","purpose","command","notes"]
        self.good(launch(1),launch(2,rt=2,prompt="new",details={"state":42},purpose="other",
                                   command="run",notes=["new"]))
        self.decision("same")

    def test_record_and_where_coverage(self):
        self.good(launch(1,source=["common","second"]),launch(2,source=["common"]),
                  launch(3,source=["common"],broken="Stopped"))
        i = number(self.view)
        expected = {"1":[i],"2":[i],"3":"Stopped"}
        paths = {"common","second"}
        def audit(where=expected,records=paths):
            return table.faults(self.xs,self.data,*self.docs,where=where,records=records)
        self.assertEqual(audit(),[])
        self.assertIn("shows where",str(audit({"1":[i],"3":"Stopped"})))
        self.assertIn("shows where",str(audit(expected|{"3":[i]})))
        self.assertIn("missing from inputs",str(audit(records=paths|{"unread"})))
        self.assertIn("no record file",str(audit(records={"common"})))
        self.spoil(lambda d:d[2].pop(-1),"expected once in inputs")
        self.spoil(lambda d:d[2][-1].update(record="1"),"expected once in inputs",True)

    def test_release_text_orders_exclusions(self):
        self.data["releases"] = [dict(runtime="ru1",release=x) for x in ("v2","v1")]
        self.good(launch(1,broken="Broken"),launch(2,rel=2,broken="Broken"))
        self.assertEqual([e["source"] for e in self.view["left_out"]],["1.json","2.json"])
        self.spoil(lambda d:d[0]["left_out"].reverse(),"shows source")

    def test_page_types_and_finite_values(self):
        self.good(launch(1))
        self.spoil(lambda d:d[0]["made"].update(link=9),"made.link")
        self.spoil(lambda d:d[0].update(extra=[float("inf")]),"finite JSON",True)
        self.spoil(lambda d:d[0]["made"].update(at=""),"publication time")

    def test_plain_checks_best_support_without_replay(self):
        self.good(launch(1),launch(2,rt=2))
        self.pairs.clear()
        self.assertIn("without a comparable pair",str(plain.faults(self.xs,self.data,*self.docs)))
        self.assertIn("missing from pairs",str(table.faults(self.xs,self.data,*self.docs)))


    def test_unknown_unit_cannot_veto_in_a_view_requiring_unit(self):
        self.data["machines"][0]["several"] = True
        self.good(launch(1,day=2,rel=2,speed=80),launch(2,day=2,rt=2,speed=110),
                  launch(3,unit=None,rel=1,speed=160))
        self.assertNotIn(RATE,cell(self.view,2)["best"]["newest"])
        self.assertIn(RATE,cell(self.view,2)["best"]["day"])
        self.spoil(lambda d:cell(d[0],2)["best"]["day"].remove(RATE),"shows best")

    def test_opaque_manifest_split_and_other_kind(self):
        xs = [launch(1,id="late",source=["batch"]),launch(2,id="late#first",source=["batch"],
                                                         conditions={"bits":"1","reply":"first"})]
        records = [dict(source="batch",record=7,launches=["late","late#first"]),
                   dict(source="else",record=None,went="left-out",why="Another kind of measurement")]
        docs = stand_in.produce(xs,self.data,records=records)
        self.assertEqual(docs[2][0]["record"],7)
        self.assertEqual(docs[2][0]["to"],[1,2])
        self.assertEqual([],table.faults(xs,self.data,*docs,records=records))
        docs[2][-1]["why"] = "Other"
        self.assertIn("Another kind of measurement",str(table.faults(xs,self.data,*docs,records=records)))

    def test_watch_diagnosis_identifies_vote(self):
        self.good(launch(1),launch(2,rt=2))
        obj(self.docs)["watch"]["launches"][0]["values"][RATE] = 1.2
        message = table.faults(self.xs,self.data,*self.docs)[0]["text"]
        for token in ("Row " + self.view["rows"][0]["id"], "runtime ru1", "view newest", "measure decode_tps",
                      "1.2","100","watch.launches","rule per-launch timed values"):
            self.assertIn(token,message)

    def test_report_real_discrepancies_capped_with_counts(self):
        self.good(*(launch(i,set=str(i)) for i in range(1,211)))
        for n in self.view["numbers"].values():
            n["values"][RATE]["v"] = 200
        stream = StringIO()
        with redirect_stdout(stream):
            report(table.faults(self.xs,self.data,*self.docs))
        output = stream.getvalue().splitlines()
        self.assertEqual(len(output),200)
        self.assertIn("v=210",output[-1])
        for line in output[:-1]:
            for token in ("Row " + self.view["rows"][0]["id"],"runtime ru1","view ","measure decode_tps","200","100","medians of counted passes"):
                self.assertIn(token,line)

    def test_what_a_pair_says_of_the_marks(self):
        """An unresolved estimate still gives a printed answer for the marks."""
        xs = [launch(1,speed=100),launch(2,rt=2,speed=100)]
        xs[1]["passes"][0]["values"][RATE] = estimate(100,80,130)
        self.good(*xs)
        self.assertFalse(any("veto" in p for p in self.pairs))
        def rate(d):
            return next(p for p in d[1] if p["measure"] == RATE)
        self.assertEqual(rate(self.docs)["for_best"],"same")
        self.spoil(lambda d:rate(d).update(veto=[1]),"shows veto")
        self.spoil(lambda d:rate(d).pop("for_best"),"shows for_best")

    def test_the_distance_of_a_row(self):
        self.good(launch(1,speed=100),launch(2,rt=2,speed=80),launch(3,rt=3,speed=70))
        row = self.view["rows"][0]
        self.assertEqual(self.view["runtimes"][0]["id"],"ru2")
        self.assertEqual(row["gap"]["all"]["newest"][RATE],dict(pct=-20,to=number(self.view,1)))
        for edit in (lambda g:g["all"]["newest"][RATE].update(pct=999),lambda g:g["all"]["newest"][RATE].update(to=number(self.view,3)),
                     lambda g:g["all"]["newest"].pop(RATE),lambda g:g.clear()):
            self.spoil(lambda d:edit(d[0]["rows"][0]["gap"]),"shows gap")

    def test_every_field_that_a_number_has(self):
        first = launch(1,asides=["x"])
        first["passes"][0]["reply_tokens"] = 256
        self.good(first,launch(2,rt=2),launch(3,rt=2,broken="Stopped",set="a"))
        for field in ("asides","reply_tokens"):
            self.spoil(lambda d:d[0]["numbers"][str(number(d[0]))].pop(field),"shows "+field)
        self.spoil(lambda d:d[0]["left_out"][0].update(what="another model, another runtime"),"shows what")
        self.spoil(lambda d:d[0]["left_out"][0].update(launches=1.0),"shows launches")

    def test_a_copy_of_a_record(self):
        records = [dict(source="one",record=None,went="number",to=["1"],why=None),dict(source="two",record=None,went="number",to=["2"],why=None),
                   dict(source="again",record=None,went="duplicate",to=["1"],why="Duplicate of one")]
        xs = [launch(1,source=["one"]),launch(2,rt=2,source=["two"])]
        docs = stand_in.produce(xs,self.data,records=[r for r in records if r["went"] != "duplicate"])
        first,second = (next(e["to"] for e in docs[2] if e["source"] == name) for name in ("one","two"))
        docs[2].append(dict(records[2],to=first))
        self.assertEqual([],table.faults(xs,self.data,*docs,records=records))
        for change in (dict(to=second),dict(why="Duplicate of two"),dict(went="unreadable",to=[],why="Invalid JSON value")):
            bad = [*docs[2][:-1],dict(docs[2][-1],**change)]
            self.assertIn("again",str(table.faults(xs,self.data,*docs[:2],bad,records=records)),change)

    def test_a_record_of_another_machine_is_no_copy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.opt["session_roots"] = {"": root}
            def put(name, **more):
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_text(json.dumps(dict(form=1, id="2026-03-01-plan/0001", passes=[], **more)))

            put("a/0001.json", machine="ma1", unit="u1")
            self.good(launch(1, source=["a/0001.json"]))
            self.inputs.append(dict(self.inputs[0], source="b/0001.json", went="duplicate", why="Duplicate of a/0001.json"))
            for other, words in ((dict(machine="ma1", unit="u1"), None), (dict(machine="ma2", unit="u1"), "measured on ma2 and the second on ma1"),
                                 (dict(machine="ma1", unit="u2"), "another unit of it"), (dict(), None)):
                with self.subTest(other=other):
                    put("b/0001.json", **other)
                    for found in (table.faults(self.xs, self.data, *self.docs, self.opt), plain.faults(self.xs, self.data, *self.docs, self.opt)):
                        self.assertEqual(len(found), words is not None, found)
                        self.assertIn(words or "", str(found))
            (root / "b/0001.json").unlink()
            self.assertEqual(table.faults(self.xs, self.data, *self.docs, self.opt), [])

    def test_optional_changes_references(self):
        self.good(launch(1),launch(2,rel=2,speed=120))
        self.view["changes"] = [{"row":self.view["rows"][0]["id"],"runtime":"ru1","measure":RATE,"from":number(self.view,1),
                                 "to":number(self.view,2),"way":"faster","percent":20}]
        self.assertEqual([],table.faults(self.xs,self.data,*self.docs))
        for k,v in (("percent",0),("way","same"),("from",99),("measure","x")):
            self.spoil(lambda d:d[0]["changes"][0].update({k:v}),"shows change",True)

    def test_reason_variants_for_unusable_passes(self):
        for passes,why in (([],"No pass on record"),
                           ([{"counts":False,"why":"Warm"}],"No pass of it counts: Warm"),
                           ([{"counts":True,"values":{RATE:None}}],"No pass of it has a usable value")):
            self.good(launch(1,passes=passes))
            self.assertEqual(self.inputs[0]["why"],why)
            self.spoil(lambda d:d[2][0].update(why="Unknown"),"must be left out")


    def test_a_command_is_told_from_inside_the_tool(self):
        for said, wanted in ((["/Users/a b/w/edge-llm-bench-new.2/run.py", "--out=/home/ada/edge-llm-bench/results/a b.json", "--root", "/Users/ada/edge-llm-bench"], 'run.py "--out=results/a b.json" --root .'),
                             (["C:\\Users\\ada\\edge-llm-bench\\models\\y.gguf"], "models\\y.gguf"),
                             (["/Users/ada/my-edge-llm-bench/x", "~/edge-llm-benchmark/x"], "~/my-edge-llm-bench/x ~/edge-llm-benchmark/x"),
                             (["--stage=/var/folders/ab/c_d/T/x", "/private/var/folders/ab/cd/T"], "--stage=$TMPDIR/x $TMPDIR"),
                             ("python run.py --bench '~/work/edge-llm-bench-two' --out ~/work/edge-llm-bench-two/results/x.jsonl ~/models/y", "python run.py --bench '.' --out results/x.jsonl ~/models/y")):
            self.assertEqual(command.one_text(said), wanted)

    def test_a_runtime_whose_number_is_kept_beside_counts_among_those_of_the_row(self):
        self.good(launch(1),launch(2,rt=2,apart="kept beside"))
        self.assertEqual(self.view["rows"][0]["coverage"],{"day":[0,2]})
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(day=[0,1]),"shows coverage")

    def test_open_keeps_a_whole_reason_with_punctuation(self):
        label = "Paused; battery low"
        self.data["asides"] = [{"id":"x","views":[],"compare":False,"label":label}]
        self.good(launch(1,asides=["x"]),launch(2,rt=2))
        self.decision("open",label)
        self.assertEqual(self.view["rows"][0]["open"]["newest"],["Runtime 2 and Runtime 1: "+label])
        self.spoil(lambda d:d[0]["rows"][0]["open"].update(newest=["Paused","battery low"]),"shows open")


if __name__ == "__main__":
    unittest.main()
