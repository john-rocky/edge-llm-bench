"""Check expected results across views and detect edits to a valid publication."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check import table, stand_in
from check.column import read
from check.tests.test_table import launch, sample, cell, shown, number, reading
from check.tests.test_v5 import Witness, estimate, obj, RATE, TOTAL, FIRST, limit, pair
from check.tests.test_v10 import aside


class ViewsAndEvidence(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"][0].update(label="Decode",digits=1)
        self.data["measures"][1].update(label="Time",digits=0)

    def test_hidden_opponent_must_be_fastest_representative(self):
        self.data["asides"] = [aside("trial","Trial",["newest"])]
        self.good(launch(1,day=1,speed=85),launch(2,day=2,speed=160,asides=["trial"]),
                  launch(3,day=1,rt=2,speed=110),launch(4,day=3,rel=2,mark=9,speed=900))
        self.chose(1,2)
        self.chose(2,1,"fastest")
        for mode in ("newest","day"):
            extra = pair(self.docs,v=mode,a=3,z=2)
            self.assertTrue(extra["strongest"])
            self.assertEqual(extra["order"],"b")
            self.assertNotIn(RATE,cell(self.view,2)["best"][mode])
            self.assertIn(dict(text="another setting faster: 160.0",measure=RATE),cell(self.view)["beside"][mode])
            self.spoil(lambda d:pair(d,v=mode,a=3,z=2).update(b=number(d[0],4)),"missing from pairs")
            self.spoil(lambda d:cell(d[0],2)["best"][mode].insert(0,RATE),"shows best")

    def test_newest_kind_even_without_a_machine_line(self):
        self.data["widths"] = [dict(machine="kind:Android",percent=1),dict(machine="*",percent=5)]
        self.data["allowances"] = [limit("ru1",0,0,id="android",machine="kind:Android")]
        xs = [launch(1,machine="phone",kind="Old",context=2048,speed=102),
              launch(2,machine="phone",rt=2,day=2,kind="Android"),launch(3,machine="phone",day=3,broken="late")]
        self.good(*xs)
        self.decision("b")
        self.assertEqual(self.view["machines"][-1]["kind"],"Android")
        self.spoil(lambda d:d[0]["machines"][-1].update(kind="Old"),"shows kind")
        for x in xs:
            x.pop("kind",None)
        self.good(*xs)
        self.decision("open","whether a longer context helps has not been measured")
        self.assertIn("width of this machine not measured",cell(self.view)["beside"]["newest"])

    def test_ratio_only_caps_an_observation(self):
        self.data["allowances"] = [limit("*","ratio",None,id="cap",ratio_times=1.2)]
        a,b = launch(1,speed=157.5),launch(2,rt=2,context=1280)
        self.good(a,b)
        self.decision("open","what a longer context costs has not been measured")
        self.data["allowances"].append(limit("ru2",150,None,id="bound"))
        self.good(a,b)
        self.decision("same")
        a["passes"] = [sample(157.5000001)]
        self.good(a,b)
        self.decision("b")

    def test_exact_answer_line_and_fallback(self):
        for mark,expected in ((1,"checked"),(9,"failed the check"),(8,None)):
            for row in self.data["answers"]:
                row.pop("text",None)
            self.good(launch(1,mark=mark))
            self.assertEqual(obj(self.docs).get("answers"),expected)
            self.spoil(lambda d:obj(d).update(answers="50 of 50"),"shows answers")
        self.data["answers"][0]["text"] = "48 correct"
        self.good(launch(1))
        self.assertEqual(obj(self.docs)["answers"],"48 correct")
        self.spoil(lambda d:obj(d).pop("answers"),"shows answers")

    def test_two_replies_one_record_and_sixth_measure(self):
        self.data["facts"].append(dict(id="reply",label="Reply",usual="later",apart=True))
        self.data["columns"].append(dict(id="first",label="First",when={"bits":"1","reply":"first"}))
        steady = "memory_steady_mb"
        for m in (FIRST,"prefill_tps","memory_mb",steady):
            self.data["measures"].append(dict(id=m,label=m,better="low",digits=0))
        for base,key in (("one",None),("batch#xyz","xyz")):
            xs = []
            for suffix,role,val in (("","later",100),("#first","first",200)):
                x = launch(1,id=base+suffix,conditions=dict(bits="1",reply=role))
                x["passes"][0]["values"][steady] = reading(val)
                xs.append(x)
            self.good(*xs)
            self.assertEqual((len(self.inputs),len(self.view["rows"])),(1,2))
            self.assertEqual(self.inputs[0]["record"],key)
            self.assertEqual(set(self.inputs[0]["to"]),{1,2})
            for i in range(2):
                dest = cell(self.view,row=i)["show"]["newest"][steady]
                self.assertEqual(self.view["numbers"][str(dest)]["values"][steady]["v"],100*(i+1))
            self.inputs[0]["to"].reverse()
            self.assertEqual(table.faults(xs,self.data,*self.docs),[])
            self.spoil(lambda d:d[2][0]["to"].pop(),"destination count")
            self.spoil(lambda d:d[2].append(d[2][0].copy()),"expected once in inputs",True)
            self.spoil(lambda d:obj(d,base)["values"][steady].update(v=200),"shows v")

    def test_failed_release_precedes_class_and_day_is_local(self):
        old = launch(1,rel=1,mark=6,day=1)
        failed = launch(2,rel=2,mark=9,day=2,passes=[sample(180),sample(200)])
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        self.good(old,failed,launch(3,rt=2,day=2))
        self.chose(1,2)
        self.chose(1,2,"fastest")
        self.chose(2,1,"day")
        self.words(["1 of 2 passes","answers not checked","older release",
                    "a newer release is not shown: its file failed the check of its answers","another day"])
        self.words(["answers failed the check"],"day")
        self.good(failed)
        self.words(["answers failed the check"])
        self.assertEqual(cell(self.view)["why"]["fastest"],"The only file failed the check of its answers")
        self.spoil(lambda d:cell(d[0])["why"].clear(),"shows why")

    def test_custom_view_makes_own_representatives(self):
        self.data["views"].append(dict(id="four",label="Fourth",pick="newest"))
        self.data["asides"] = [aside("hot","Heat",["newest","four"])]
        self.good(launch(1,ms=100),launch(2,ms=10,day=2,asides=["hot"]),launch(3,day=2,rt=2))
        self.chose(1,2)
        self.chose(1,2,"four")
        self.chose(2,1,"fastest")
        self.chose(2,1,"day")
        self.words(["a newer one is not shown: Heat",dict(text="another setting faster: 10",measure=TOTAL),"another day"])
        self.words(["Heat"],"fastest")

    def test_unknown_cannot_make_the_day(self):
        self.good(launch(1),launch(2,rt=2),launch(3,rt=8),launch(4,day=2),launch(5,day=2,rt=8))
        row = self.view["rows"][0]
        self.assertEqual(row["coverage"]["day"],[2,2])
        self.assertEqual(row["day"],"2026-03-01")
        self.chose(3,5,"day",rt=8)
        self.decision("open","ru8 is not in the list",a=2,z=3,v="day")
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(day=[3,3]),"coverage")
        self.spoil(lambda d:d[0]["rows"][0].update(day="2026-03-02"),"newest shared day")

    def test_wildcard_has_a_listed_row_for_each_value(self):
        self.data["facts"].append(dict(id="context",apart=True,label="Size",usual="usual"))
        self.data["columns"].append(dict(id="sizes",label="Sizes",when={"bits":"1","context":"*"}))
        self.good(*(launch(i,rt=r,conditions={"bits":"1","context":c},context=c)
                    for i,(c,r) in enumerate(((1280,1),(1280,2),(4096,1),(4096,2)),1)))
        rows = self.view["rows"]
        self.assertEqual(len(rows),2)
        self.assertNotEqual(rows[0]["condition"],rows[1]["condition"])
        self.assertTrue(all(c["listed"] for c in self.view["conditions"]))
        self.decision("same",a=2,z=1)
        self.spoil(lambda d:d[0]["rows"].pop(),"rows in list order")
        self.spoil(lambda d:d[0]["conditions"][-1].update(listed=False),"shows listed")

    def test_split_only_for_conflicting_program_marks(self):
        a,b,c = launch(1,program_mark="alpha"),launch(2),launch(3,program_mark="beta")
        self.good(a,b)
        self.assertEqual(obj(self.docs)["runs"],2)
        self.spoil(lambda d:obj(d).update(runs=1),"shows runs")
        self.good(a,b,c,launch(4,program_mark="alpha"))
        self.assertEqual(len(cell(self.view)["all"]),3)
        self.assertEqual(obj(self.docs)["launches"],["1","4"])
        self.spoil(lambda d:d[2][1].update(to=d[2][0]["to"]),"one distinct number")

    def test_precedence_counts_and_clock_exception(self):
        ext = lambda v:sample(v,how="outside")
        a = launch(1,passes=[sample(1000,how="estimate"),ext(105),ext(115)])
        b = launch(2,passes=[ext(130)])
        c = launch(3,rt=2)
        self.good(a,b,c)
        self.assertEqual(obj(self.docs)["values"][RATE],dict(v=120,low=110,high=130,how="outside",runs=2,passes=3))
        self.assertNotIn(RATE,obj(self.docs)["watch"]["launches"][0]["values"])
        self.words([dict(text="another clock",measure=RATE)])
        self.decision("open","timed by another clock")
        self.spoil(lambda d:obj(d)["values"][RATE].update(how="timed"),"shows how")
        self.data["runtimes"][1]["outside_agrees"] = True
        self.good(a,b,c)
        self.decision("b")
        a["passes"].append(sample(80))
        self.good(a,b,c)
        self.assertEqual(obj(self.docs)["values"][RATE],dict(v=540,low=None,high=None,how="estimate",runs=1,passes=2))
        self.decision("open","an estimate that does not decide it",best="b",may=False)
        self.good(b,launch(4,rt=2,passes=[ext(130)]))
        self.decision("same")

    def test_first_fit_up_to_and_least(self):
        self.data["widths"][0]["least"] = 33
        self.data["allowances"] = [limit("ru1",10,0,id="short",up_to=1.4),
            limit("ru1",25,0,id="first",up_to=2),limit("ru1",0,0,id="exact",machine="ma1")]
        for speed,order in ((133,("open","the two are 33 t/s or less apart","b")),(133.01,("b",))):
            self.good(launch(1,speed=speed),launch(2,rt=2,context=2048))
            self.decision(*order)
        del self.data["widths"][0]["least"]
        for speed,order in ((131.25,"same"),(131.250001,"b")):
            self.good(launch(1,speed=speed),launch(2,rt=2,context=2048))
            self.decision(order)
        self.good(launch(1,context=None))
        self.words(["context not recorded"])
        self.spoil(lambda d:obj(d).pop("words"),"shows words")

    def test_estimate_veto_with_another_barrier(self):
        a = launch(1)
        a["passes"][0]["values"][RATE] = estimate(100,96,105)
        self.good(a,launch(2,rt=2))
        self.decision("same")
        a["passes"][0]["values"][RATE]["high"] = 130
        self.data["views"][0]["apart"] = ["unit"]
        self.good(a,launch(2,rt=2,unit="x"),launch(3,rt=3,speed=50,unit="x"))
        self.decision("open","another unit; an estimate that does not decide it",a=2,z=1)
        self.assertNotIn(RATE,cell(self.view,2)["best"]["newest"])
        self.assertIn(RATE,cell(self.view,2)["best"]["fastest"])
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].insert(0,RATE),"shows best")

    def test_machine_first_reasons_and_per_measure_form(self):
        self.data["reasons"] = [dict(machine="*",processor="pr1",runtime="ru2",model="mo1",text="Other"),
                                dict(machine="ma1",processor="*",runtime="*",model="*",text="Machine")]
        self.good(launch(1),launch(2,rt=2,col=2),launch(3,rt=2,broken="Stopped"))
        self.assertEqual(cell(self.view,2)["why"]["*"],"Machine")
        self.assertEqual(cell(self.view)["why"]["day"],"No day on which two runtimes were measured together")
        cell(self.view,2)["why"]["*"] = {RATE:"Machine",TOTAL:"Machine"}
        self.assertFalse(table.faults(self.xs,self.data,*self.docs))
        self.spoil(lambda d:cell(d[0],2)["why"]["*"].update({TOTAL:"Other"}),"shows why")
        self.spoil(lambda d:cell(d[0])["why"].update(day="Not measured that day"),"shows why")

    def test_cross_row_open_end_command_link_release(self):
        self.data["options"] = [dict(id="source_base",value="https://example.test/results/")]
        self.data["releases"] = [dict(runtime="ru1",release="v1",label="One")]
        x = launch(1,command=["runner","two words","-x"])
        x["passes"][0]["values"][RATE] = estimate(110,100,None)
        self.good(x,launch(2,rt=2,col=2))
        n = obj(self.docs)
        self.assertEqual(n["values"][RATE]["high"],None)
        self.assertEqual(pair(self.docs)["row_b"],self.view["rows"][0]["id"])
        for k,want in dict(source="https://example.test/results/1.json",command='runner "two words" -x',
                           release="v1",label="One").items():
            self.assertEqual(n[k],want)
            self.spoil(lambda d:obj(d).pop(k),"shows "+k)
        self.spoil(lambda d:pair(d).pop("row_b"),"shows row_b")
        self.spoil(lambda d:obj(d)["values"][RATE].pop("high"),"shows high")
        self.good()
        self.assertEqual((self.pairs,self.inputs),([],[]))
        for i in (1,2):
            bad = list(self.docs)
            bad[i] = {}
            self.assertIn("incorrect type",str(table.faults([],self.data,*bad)))

    def test_two_day_views(self):
        self.data["views"].append(dict(id="loose",one_day=True,label="Loose",pick="newest",apart=[]))
        self.good(launch(1),launch(2,rt=2),launch(3,day=2),launch(4,rt=2,unit="x",day=2))
        row = self.view["rows"][0]
        self.assertEqual(row["day"],dict(day="2026-03-01",loose="2026-03-02"))
        self.assertNotIn("days",row)
        self.chose(3,1,"loose")
        self.chose(1,3,"day")
        self.spoil(lambda d:d[0]["rows"][0].pop("day"),"newest shared day")

    def test_private_machine_and_missing_measures(self):
        self.data["machines"][0]["public"] = False
        self.good(launch(1),launch(2,broken="Private information"))
        for k in ("machines","rows","numbers","left_out"):
            self.assertFalse(self.view[k])
        self.assertEqual([e["why"] for e in self.inputs],["Not part of this table"]*2)
        self.spoil(lambda d:d[2][1].update(why="Private information"),"must be left out")
        self.spoil(lambda d:d[0]["machines"].append(self.data["machines"][0]),"machines in list order")
        self.opt["inside"] = True
        self.data.pop("measures")
        x = launch(1)
        x["passes"][0]["values"]["extra"] = reading(4)
        with self.assertRaisesRegex(ValueError, "decode_tps.*digits"):
            stand_in.produce([x,launch(2,rt=2)],self.data,self.opt)

    def test_untimed_continue_past_equal_first_measure(self):
        self.data["measures"].append(dict(id="cost",label="Cost",better="low",digits=0))
        a,b = launch(1,ms=None),launch(2,ms=None,mark=2)
        b["passes"][0]["values"]["cost"] = reading(40)
        self.good(a,b)
        self.chose(2,1)
        a["passes"][0]["values"]["cost"] = reading(41)
        self.good(a,b)
        self.chose(2,1,"fastest")

    def test_aside_lines_control_comparison(self):
        for label,compare in (("measured beside another release",True),("set refused by its own check",False)):
            self.data["asides"] = [aside("arbitrary",label,compare=compare)]
            self.good(launch(1,asides=["arbitrary"]),launch(2,rt=2))
            self.words([label])
            self.decision("same" if compare else "open","" if compare else label)
            self.good(launch(1,asides=["arbitrary"],day=2),launch(2,day=1))
            self.chose(2,1)
            self.chose(2,1,"fastest")

    def test_overlay_and_broken_lists(self):
        line = limit("ru1",15,0,id="a")
        lines = read({"allowances":[line,line|dict(id="b")]},{"allowances":[line|dict(slower=0)]})
        self.assertEqual(list(lines["allowances"]),["a","b"])
        self.assertEqual(lines["allowances"]["a"]["slower"],0)
        for k,bad in (("allowances",[line,line|dict(machine="other")]),
                      ("files",[dict(id="a",mark="x"),dict(id="b",mark="y",also=["x"])]),
                      ("columns",[dict(id="bad",when={"unknown":"*"})])):
            with self.assertRaisesRegex(ValueError,k+", line "):
                read({"facts":[],k:bad})


if __name__ == "__main__":
    unittest.main()
