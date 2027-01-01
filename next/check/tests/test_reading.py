"""Check reported measurements, selections, comparisons and record links."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check import command, table, plain, stand_in
from check.diagnostics import report
from check.tests.test_v5 import estimate, obj, RATE
from contextlib import redirect_stdout
from io import StringIO
from check.tests.test_table import launch, cell, number
from check.tests.test_v5 import Witness


class SecondReading(Witness):
    def test_system_under_test_has_a_receipt_but_cannot_supply_a_number(self):
        reason = "Measured on a test version of the system."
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
        reason = "Measured on a test version of the system."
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
