"""Check expected picks, warnings and release history. Witness.good checks silence and permutation stability.
Witness.spoil changes one output, demands a relevant diagnosis and rejects parser failures.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check import table, stand_in
from check.diagnostics import report
from check.tests.test_table import launch, sample, cell, shown, number, reading
from check.tests.test_v5 import Witness, estimate, obj, RATE, TOTAL, limit, pair
from check.tests.test_v10 import aside

DUEL = "ru2~ru1"


class RankingAndHistory(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"][0].update(label="Decode",digits=1)
        self.data["measures"][1].update(label="Time",digits=0)

    def test_row_strongest_and_shown(self):
        # The newest and fastest whole replies both come from v2.
        # v1 wins decode but cannot be used for the displayed time.
        xs = [launch(1,rel=2,day=2,speed=90,ms=30),launch(2,rel=1,speed=130,ms=90),
              launch(3,rt=2,day=2,speed=105,ms=40)]
        self.good(*xs)
        for v in ("newest","fastest","day"):
            self.assertEqual(shown(self.view,v),number(self.view,1))
            self.assertEqual(cell(self.view,2)["best"].get(v,[]),[])
            self.assertEqual(cell(self.view,2)["best_in"].get(DUEL,{}).get(v,[]),[])
            self.words([dict(text="older version faster: 130.0",measure=RATE)],v)
            p = pair(self.docs,v=v,a=3,z=2)
            self.assertEqual((p["strongest"],p["order"],p["may"]),(True,"b",True))
            self.spoil(lambda d:pair(d,v=v,a=3,z=2).pop("strongest"),"shows strongest")
            self.spoil(lambda d:pair(d,v=v,a=3,z=2).update(order="same"),"shows order")
            self.spoil(lambda d:cell(d[0],2)["best"].update({v:[RATE]}),"shows best")
            self.spoil(lambda d:cell(d[0],2)["best_in"].update({DUEL:{v:[RATE]}}),"shows best_in")
            self.spoil(lambda d:d[1].remove(pair(d,v=v,a=3,z=2)),"missing from pairs")
        for view in self.data["views"]:
            view["against"] = "shown"
        self.good(*xs)
        self.assertFalse(any(p.get("strongest") for p in self.pairs))
        self.assertEqual(cell(self.view,2)["best"]["day"],[RATE])
        self.spoil(lambda d:cell(d[0],2)["best"].pop("day"),"shows best")

    def test_group_outsider_and_inside(self):
        self.data["views"][-1]["against"] = "group"
        for field,text in ((dict(day=1),"day"),(dict(day=2,unit="v"),"unit"),
                           (dict(day=2,system="other"),"system build")):
            self.good(launch(1,day=2,rel=2,speed=90),launch(2,rt=2,day=2,speed=110),
                      launch(3,rel=1,speed=140,**field))
            self.words([dict(text=f"older version faster on another {text}: 140.0",measure=RATE)],"day")
            self.assertFalse(any(p.get("strongest") and p["view"]=="day" for p in self.pairs))
            self.assertIn(RATE,cell(self.view,2)["best"]["day"])
            self.spoil(lambda d:cell(d[0],2)["best"]["day"].remove(RATE),"shows best")
        self.good(launch(1,rel=2,speed=90),launch(2,rt=2,speed=110),launch(3,rel=1,speed=140))
        self.assertTrue(pair(self.docs,v="day",a=2,z=3)["strongest"])
        self.spoil(lambda d:pair(d,v="day",a=2,z=3).update(strongest=False),"shows strongest")

    def test_directed_hidden_pair_cannot_supply_support(self):
        # B is the first listed runtime. The extra pair nevertheless starts with A.
        self.good(launch(1,rt=2,rel=2,ms=None,speed=80),launch(2,rt=2,rel=1,ms=100),
                  launch(3,ms=10))
        p = pair(self.docs,m=TOTAL,a=3,z=2)
        self.assertEqual((p["strongest"],p["order"]),(True,"a"))
        self.assertNotIn(TOTAL,cell(self.view)["best"]["newest"])
        self.spoil(lambda d:cell(d[0])["best"]["newest"].append(TOTAL),"without a comparable pair",True)

    def test_different_file_setting_and_eligibility(self):
        for kwargs,what in ((dict(mark=2),"file"),(dict(settings={"s":2}),"setting")):
            xs = [launch(1,ms=20,speed=70,settings={"s":1}),launch(2,ms=80,speed=95.45,**kwargs),
                  launch(3,rt=2,speed=85),launch(4,mark=9,speed=300),
                  launch(6,mark=2,settings={"s":3},speed=200,asides=["cold"])]
            self.good(*xs)
            self.words([dict(text=f"another {what} faster: 95.5",measure=RATE)])
            self.assertEqual(pair(self.docs,a=3,z=2)["order"],"b")
            self.spoil(lambda d:pair(d,a=3,z=2).update(b=number(d[0],4)),"missing from pairs")
            # A file that nobody checked takes part too, and says so; one that failed its check does not.
            self.good(*xs,launch(5,mark=7,speed=250))
            self.words([dict(text="another file faster: 250.0 (answers not checked)",measure=RATE)])
            self.assertEqual(pair(self.docs,a=3,z=5)["order"],"b")

    def test_veto_and_compare_false(self):
        candidate = launch(1,rel=1,passes=[dict(counts=True,values={RATE:estimate(150,99,200)})])
        xs = [candidate,launch(2,rel=2,speed=90),launch(3,rt=2,speed=105)]
        self.good(*xs)
        self.assertEqual(pair(self.docs,a=3,z=1)["why"],"an estimate that does not decide it")
        self.assertNotIn(RATE,cell(self.view,2)["best"]["newest"])
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].append(RATE),"shows best")
        self.data["asides"] = [aside("x","Bad clock",(),False)]
        candidate["asides"] = ["x"]
        self.good(*xs)
        self.assertIn(RATE,cell(self.view,2)["best"]["newest"])
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].remove(RATE),"shows best")

    def test_contributors_counts_notes_and_completeness(self):
        self.data["machines"][0]["complete"] = {"*":{"launches":3,"passes":6}}
        weak = sample(0)
        xs = [launch(1,passes=[sample(140),sample(120)]),launch(2,passes=[sample(110),sample(100)]),
              launch(3,passes=[weak,sample(700,how="estimate"),sample(0,counts=False)])]
        xs.extend(launch(i,rt=2,passes=[sample(),sample()]) for i in range(4,7))
        self.good(*xs)
        n = obj(self.docs)
        self.assertEqual(n["values"][RATE],dict(v=130,how="estimate",low=None,high=None,runs=3,passes=5))
        self.assertTrue(n["complete"])
        self.assertEqual(n["watch"]["complete"],{RATE:False,TOTAL:True})
        self.assertEqual(n["notes"],["Decode: no usable value in 1 of 6 passes"])
        self.words([dict(text="estimate",measure=RATE),dict(text="5 of 6 passes",measure=RATE)])
        self.decision("open","too few runs; an estimate that does not decide it")
        self.decision("same",m=TOTAL)
        for k in ("runs","passes"):
            self.spoil(lambda d:obj(d)["values"][RATE].update({k:6}),"shows "+k)
        self.spoil(lambda d:obj(d).pop("notes"),"no usable value")
        self.data["machines"][0]["complete"]["*"]["launches"] = 2
        self.good(*xs)
        self.words([dict(text="estimate",measure=RATE),dict(text="5 of 6 passes",measure=RATE)])

    def test_words_on_hidden_number(self):
        x = launch(1,rel=None,mark=9,asides=["x"],passes=[sample(how="estimate")])
        x["file"]["public"] = False
        self.data["machines"][0]["complete"] = {"pr1":{"launches":2}}
        self.data["asides"] = [aside("x","Clock fell")]
        self.good(x,launch(2,rel=1),launch(3,rel=1))
        self.assertEqual(obj(self.docs)["words"],["not a release","1 of 2 runs","file not public",
                                                  "answers failed the check","Decode: estimate","Clock fell"])
        self.spoil(lambda d:obj(d)["words"].pop(2),"shows words")
        self.spoil(lambda d:obj(d).pop("words"),"shows words")
        self.good(x)
        self.words(["not a release","1 of 2 runs","file not public","answers failed the check",
                    dict(text="estimate",measure=RATE),"Clock fell"])

    def test_passed_over_newer_and_faster(self):
        self.data["asides"] = [aside("x","Hot")]
        self.good(launch(1,day=1,ms=60),launch(2,day=2,ms=20,asides=["x"]),
                  launch(3,day=3,ms=40,mark=9))
        self.words(["a newer one is not shown: answers failed the check"])
        self.words(["a faster one is not shown: Hot"],"fastest")
        self.good(launch(1,ms=10),launch(2,day=2,ms=20,mark=2))
        self.assertEqual(shown(self.view),number(self.view,1))
        self.words([])

    def test_unknown_reservation(self):
        self.data["allowances"] = []
        xs = [launch(1,context=None,speed=120),launch(2,rt=2)]
        self.good(*xs)
        self.decision("open","context not recorded")
        self.data["allowances"] = [limit("ru1",30,None,up_to=1),limit("ru2",20,0)]
        self.good(*xs)
        self.decision("same")
        self.data["allowances"][1]["slower"] = 0
        self.good(*xs)
        self.decision("b")
        self.data["allowances"] = []
        self.good(launch(1,context=None,speed=90),launch(2,rt=2))
        self.decision("a")

    def test_three_allowances_multiply(self):
        self.data["allowances"] = [dict(fact=k,machine="ma1",processor="pr1",measure=RATE,percent=10)
                                   for k in ("unit","system","day")]
        self.data["allowances"].append(dict(fact="unit",percent=60))
        for speed,order in ((139.755,"same"),(139.7550001,"b")):
            self.good(launch(1,day=2,speed=speed,unit="v",system="later"),launch(2,rt=2))
            self.decision(order)
        self.good(launch(1,speed=106),launch(2,rt=2))
        self.decision("b")

    def test_several_requires_unit(self):
        self.data["machines"][0]["several"] = True
        self.good(launch(1,unit=None),launch(2,rt=2,unit=None))
        self.assertIsNone(self.view["rows"][0]["day"])
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[0,2])
        self.spoil(lambda d:cell(d[0])["show"]["day"].update({RATE:number(d[0])}),"selection")
        self.good(launch(1,unit=None),launch(2,rt=2),launch(3,rt=3))
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[2,3])
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(day=[3,3]),"coverage")

    def test_null_before_even_pre_epoch_start(self):
        missing = launch(1,start=None,set="a")
        old = launch(2,start="1960-01-01T00:00:00Z",set="b")
        self.assertLess(table.instant(missing), table.instant(old))
        self.good(missing, old)
        self.assertIn("before 2020", self.view["left_out"][0]["why"])
        self.good(missing, dict(old, start="2020-01-01T00:00:00Z"))
        self.chose(2,1)
        self.assertIsNone(obj(self.docs)["watch"]["launches"][0]["start"])
        self.good(launch(1,command="later"),launch(2,start=None,command="first"))
        self.assertEqual(obj(self.docs)["command"],"first")
        self.spoil(lambda d:obj(d).update(command="later"),"shows command")

    def test_left_out_ids(self):
        x = launch(1,broken="Stopped")
        self.good(x)
        for k in ("machine","processor","model","task","runtime"):
            self.assertEqual(self.view["left_out"][0][k],x[k])
            self.spoil(lambda d:d[0]["left_out"][0].pop(k),"shows "+k)
        del x["task"]
        self.good(x)
        self.assertNotIn("task",self.view["left_out"][0])
        self.spoil(lambda d:d[0]["left_out"][0].update(task="fake"),"shows task")

    def test_history_compares_best_in_listed_options(self):
        self.data["options"] = [dict(id="title",value="Speeds"),dict(id="legend",value="Near ties")]
        versions = [launch(i,rel=i,settings={"threads":2}) for i in range(1,9)] + [launch(11,rel=7,settings={"threads":3},day=8)]
        for x in versions:          # a file known by its name alone would be another one in each release
            x["file"]["mark"] = "rev:1"
        self.data["answers"].append(dict(mark="rev:1",ok=True,text="checked 1"))
        self.good(*versions,launch(9,rt=2,speed=80),launch(10,rt=3,speed=125),launch(12,rel=6,mark=2,day=9))
        c = cell(self.view)
        self.assertEqual(c["history"],[number(self.view,i) for i in range(8,2,-1)])
        self.assertEqual(self.view["compares"],[dict(id="all",label="All runtimes"),
            dict(id=DUEL,label="Runtime 2 and Runtime 1",runtimes=["ru2","ru1"]),
            dict(id="ru2~ru3",label="Runtime 2 and Runtime 3",runtimes=["ru2","ru3"])])
        self.assertEqual(c["best"]["newest"],[TOTAL])
        self.assertEqual(c["best_in"][DUEL]["newest"],[RATE,TOTAL])
        self.spoil(lambda d:cell(d[0])["best_in"][DUEL]["newest"].remove(RATE),"shows best_in")
        self.spoil(lambda d:cell(d[0])["history"].append(number(d[0],2)),"shows history")
        self.spoil(lambda d:cell(d[0])["history"].__setitem__(1,number(d[0],11)),"shows history")
        for k in ("title","legend","compares"):
            self.spoil(lambda d:d[0].pop(k),"shows "+k)
        self.assertTrue(self.view["conditions"][0]["listed"])
        self.spoil(lambda d:d[0]["conditions"][0].pop("listed"),"shows listed")
        self.good(launch(1,col=7))
        self.assertFalse(self.view["conditions"][-1]["listed"])
        self.spoil(lambda d:d[0]["conditions"][-1].update(listed=True),"shows listed")

    def test_open_grouping(self):
        self.data["measures"].append(dict(id="memory",label="Memory",better="low",digits=0))
        self.data["widths"] = [dict(measure=RATE,machine="ma1",percent=5)]
        xs = [launch(1),launch(2,rt=2)]
        for x in xs:
            x["passes"][0]["values"]["memory"] = reading(18)
        self.good(*xs)
        self.assertEqual(self.view["rows"][0]["open"]["day"],
                         ["Runtime 2 and Runtime 1, Time, Memory: no width is known"])
        self.spoil(lambda d:d[0]["rows"][0]["open"]["day"].clear(),"shows open")
        self.data["widths"] = []
        self.good(*xs)
        self.assertEqual(self.view["rows"][0]["open"]["day"],
                         ["Runtime 2 and Runtime 1: no width is known"])
        self.spoil(lambda d:d[0]["rows"][0].pop("open"),"shows open")

    def test_null_and_missing_directions(self):
        for slow in (dict(slower=None),{}):
            self.data["allowances"] = [dict(fact="context",runtime="ru1",faster=0,**slow)]
            self.good(launch(1,speed=110),launch(2,rt=2,context=2048))
            self.decision("open","what a longer context costs has not been measured")
            self.good(launch(1),launch(2,rt=2,context=2048,speed=110))
            self.decision("a")
        for fast in (dict(faster=None),{}):
            self.data["allowances"] = [dict(fact="context",runtime="ru1",slower=0,**fast)]
            self.good(launch(1),launch(2,rt=2,context=2048,speed=110))
            self.decision("open","whether a longer context helps has not been measured")

    def test_notes_stay_in_number(self):
        self.good(launch(1,notes=["Warm","Warm"]),launch(2,notes=["Warm","Busy"]))
        self.assertEqual(obj(self.docs)["notes"],["Warm","Busy"])
        self.words([])
        self.spoil(lambda d:cell(d[0])["beside"].update(newest=["Warm","Busy"]),"shows beside")
        self.spoil(lambda d:obj(d)["notes"].reverse(),"shows notes")

    def test_same_file_different_records(self):
        xs = [launch(1,rt=1,id="batch#k",source=["batch.jsonl"]),
              launch(2,rt=2,id="batch#l",source=["batch.jsonl"]),
              launch(3,id="batch#m",source=["batch.jsonl"],broken="Stopped")]
        self.good(*xs)
        self.assertEqual([e["record"] for e in self.inputs],["k","l","m"])
        self.assertNotEqual(self.inputs[0]["to"],self.inputs[1]["to"])
        self.spoil(lambda d:d[2][0].update(record="l"),"expected once in inputs",True)
        self.spoil(lambda d:d[2].pop(1),"expected once in inputs",True)
        self.spoil(lambda d:d[2][1].update(to=d[2][0]["to"]),"one distinct number")
        self.spoil(lambda d:d[2][2].update(went="number",to=[1],why=None),"must be left out")
        self.inputs.append(dict(source="batch.jsonl",record="n",went="unreadable",to=[],why="Bad JSON"))
        self.inputs.append(dict(source="batch.jsonl",record="o",went="duplicate",to=[],why="Duplicate of batch.jsonl"))
        self.assertFalse(table.faults(xs,self.data,*self.docs))
        manifest = [dict(source="batch.jsonl",record=i,launch=x["id"]) for i,x in enumerate(xs,1)]
        manifest.extend(self.inputs[-2:])
        docs = stand_in.produce(xs,self.data,records=manifest)
        self.assertEqual([],table.faults(xs,self.data,*docs,records=manifest))
        docs[2].pop()
        self.assertIn("missing from inputs",str(table.faults(xs,self.data,*docs,records=manifest)))
        self.good(launch(4))
        self.assertIsNone(self.inputs[0]["record"])
        self.spoil(lambda d:d[2][0].update(record="bogus"),"wrong launch",True)

    def test_literal_usual(self):
        self.data["usuals"] = [dict(fact="flag",runtime="ru1",machine="ma1",usual=[10,20])]
        self.good(launch(1,conditions=dict(bits="1",flag="usual")),launch(2,rt=2))
        self.assertEqual([r["condition"] for r in self.view["rows"]],["co1"])
        self.spoil(lambda d:d[0]["rows"][0].update(condition="co2"),"rows in list order")
        self.decision("same")

    def test_groups_before_representatives(self):
        for field,label in (("unit","unit"),("system","system build")):
            self.good(launch(1,speed=40),launch(2,rt=2),
                      launch(3,start="2026-03-01T19:00:00Z",speed=44.9,**{field:"second"}))
            self.chose(1,3,"day")
            self.chose(3,1,"newest")
            self.assertIn(dict(text=f"newer that day on another {label}: 44.9",measure=RATE),cell(self.view)["beside"]["day"])
            self.spoil(lambda d:cell(d[0])["beside"]["day"].clear(),"shows beside")

    def test_largest_then_latest_group(self):
        xs = [launch(1),launch(2,rt=2),launch(3,rt=3),
              launch(4,unit="second",start="2026-03-01T16:00:00Z"),launch(5,rt=2,unit="second")]
        self.good(*xs)
        self.chose(1,4,"day")
        self.good(*xs,launch(6,rt=3,unit="second"))
        self.chose(4,1,"day")
        self.good(*xs,launch(7,day=2),launch(8,day=2,rt=2))
        self.chose(7,1,"day")

    def test_missing_shorter_direction(self):
        xs = [launch(1,speed=125),launch(2,rt=2,context=2048)]
        self.data["allowances"] = [limit("ru2",10,None)]
        self.good(*xs)
        self.decision("b")
        for lines in ([],[limit("ru2",10,10,machine="else")]):
            self.data["allowances"] = lines
            self.good(*xs)
            self.decision("open","what a longer context costs has not been measured")
            self.assertFalse(cell(self.view)["best"])
        del self.data["allowances"]
        self.good(*xs)
        self.decision("open","The list allowances is missing")

    def test_watch_and_missing_builds(self):
        first = launch(1,builds=["q","b"],way={"tool":"B","same":"x"},out={RATE:"First"},
                       passes=[sample(1.000000001)|dict(prompt_tokens=15,reply_tokens=33)],guest=True)
        last = launch(2,builds=["a","q"],way={"tool":"A","same":"x"},out={RATE:"Later","*":"Bad"},
                      passes=[sample(2,how="estimate")|dict(prompt_tokens=25,reply_tokens=37),
                              sample(100,counts=False)|dict(prompt_tokens=90,reply_tokens=90)],
                      refused=True,lab=True)
        self.good(last,first)
        watch = obj(self.docs)["watch"]
        self.assertEqual(watch,dict(launches=[
            dict(id="1",start=first["start"],values={RATE:1.000000001,TOTAL:50}),
            dict(id="2",start=last["start"],values={TOTAL:50})],
            order=[1],builds=["a","b","q"],way={"tool":"A and B","same":"x"},
            out={RATE:"First","*":"Bad"},prompt_tokens=20,reply_tokens=35,
            guest=True,refused=True,lab=True,complete={RATE:True,TOTAL:True}))
        for k in watch:
            self.spoil(lambda d:obj(d)["watch"].pop(k),"shows watch."+k)
        self.spoil(lambda d:obj(d)["watch"]["launches"][0]["values"].update({RATE:1}),"shows watch.launches")
        self.good(last,first,launch(3,rt=2))
        self.spoil(lambda d:obj(d).pop("watch"),"shows watch")
        # Allow make.write_view to omit watch from every result.
        for n in self.docs[0]["numbers"].values():
            n.pop("watch")
        self.assertEqual(table.faults(self.xs,self.data,*self.docs,{}),[])
        del first["builds"]
        self.good(first,last)
        self.assertNotIn("builds",obj(self.docs)["watch"])
        self.spoil(lambda d:obj(d)["watch"].update(builds=[]),"shows watch.builds")
        self.good(launch(1))
        self.assertEqual(obj(self.docs)["watch"]["way"],{})
        self.assertEqual(obj(self.docs)["watch"]["out"],{})
        self.spoil(lambda d:obj(d)["watch"].update(guest=False),"shows watch.guest")

    def test_diagnostic_scope_sentence_and_cap(self):
        self.good(launch(1),launch(2,rt=2))
        obj(self.docs)["values"][RATE]["v"] = 123
        errors = [e["text"] for e in table.faults(self.xs,self.data,*self.docs)]
        msg = next(e for e in errors if "shows v " in e)
        for token in ("Row ","runtime ru1","view newest","measure decode_tps","123","100","rule medians of counted passes"):
            self.assertIn(token,msg)
        stream = StringIO()
        with redirect_stdout(stream):
            report([msg]*211 + [next(e for e in errors if e != msg)]*5)
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines),200)
        self.assertIn("216 discrepancies",lines[-1])
        self.assertIn("v=211",lines[-1])


if __name__ == "__main__":
    unittest.main()
