"""Each good publication is also audited after corruption."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check import stand_in, table
from check.column import read
from check.compare import COST, HELP
from check.tests.test_table import launch, sample, number, cell
from check.tests.test_v5 import Witness, obj, pair, RATE, TOTAL, FIRST, estimate
from check.tests.test_v10 import aside
from next import read_lists


class FileIdentityAndPublication(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"][0].update(label="Decode",digits=1)
        self.data["measures"][1].update(label="Time",digits=0)

    def test_aliases_with_and_without_more_settings(self):
        self.data["files"] = [dict(id="f",mark="sha256:1",also=["sha256:2"])]
        one, two = (dict(name="binary",mark="sha256:%d" % i) for i in (1,2))
        old = [launch(i,ms=5,file=two) for i in (1,2)]
        new = launch(3,ms=80,day=2,file=one,settings={"threads":3})
        self.good(*old,new,launch(4,rt=2,day=2))
        self.assertEqual(obj(self.docs)["runs"],2)
        for v in ("newest","fastest","day"):
            self.chose(3,1,v)
        old[0]["settings"] = old[1]["settings"] = {"threads":4}
        self.good(*old,new)
        self.chose(1,3)
        self.chose(1,3,"fastest")

    def test_same_set_and_alias_only_in_draft(self):
        self.data["files"] = [dict(id="f",mark="sha256:1",also=["sha256:2","name:3"])]
        one, two = (dict(name="binary",mark="sha256:%d" % i) for i in (1,2))
        self.good(launch(1,file=one),launch(2,file=two))
        self.assertEqual(obj(self.docs)["runs"],2)
        self.spoil(lambda d:obj(d).update(runs=1),"shows runs")
        self.good(launch(1,ms=10,draft={"mark":"sha256:2","mode":"on","most":1}),
                  launch(2,day=2,ms=40,draft={"mark":"sha256:1","mode":"on","most":1}))
        self.chose(2,1)
        # A name among the other names of a file says nothing about the content.
        self.good(launch(1,file=one),launch(2,mark=3))
        self.assertEqual(obj(self.docs)["runs"],1)

    def test_a_revision_alone_is_a_file_of_its_own(self):
        f = dict(name="binary",repository="r",revision="abc",path="p")
        a = launch(1,ms=10,file=dict(f,mark="rev:r@abc/p"))
        b = launch(2,day=2,ms=50,file=dict(f,mark="sha256:aa"))
        self.good(a,b)
        self.chose(1,2)
        self.good(a,b,launch(3,day=3,ms=60,file=dict(f,mark="sha256:bb")))
        self.chose(1,2)
        self.good(a,dict(b,file=dict(b["file"],revision="other")))
        self.chose(1,2)

    def test_measured_total_at_common_length(self):
        self.data["measures"].append(dict(id=FIRST,label="Delay",better="low",digits=0))
        def timed(i,delay,rate,total):
            p = sample(rate,total)
            p["reply_tokens"] = 100
            p["values"][FIRST] = dict(v=delay,how="timed")
            return launch(i,settings=dict(sampler=i),passes=[p])
        self.good(timed(1,190.5,34.58574,3050),timed(2,189,34.58775,3054.8))
        self.chose(1,2)

    def test_values_come_from_conditions(self):
        self.data["facts"].extend([dict(id=k,label=k.title(),usual=u,apart=True)
                                    for k,u in (("reply","later"),("context","usual"),("thinking",False))])
        self.good(launch(1,conditions=dict(bits="1",reply="later",context=16384,thinking=True)),
                  launch(2,rt=2,conditions=dict(bits="1",reply="first",context="usual"),context=None))
        self.decision("open","Reply: first beside later; Context: usual beside 16384; "
                      "Thinking: not told beside true; this column is not in the list")
        for v in ("newest","fastest"):
            self.words(["context not recorded"],v,2)
        self.assertEqual(obj(self.docs,2)["words"],["context not recorded"])
        self.spoil(lambda d:obj(d,2).pop("words"),"shows words")

    def test_order_once_and_scope(self):
        self.data["allowances"] = []
        a = launch(1,context=1280,speed=50,ms=10)
        b = launch(2,rt=2,context=4096,speed=100,ms=100)
        self.good(a,b)
        self.words(["context 1,280",COST,HELP])
        self.words(["context 4,096",COST,HELP],rt=2)
        b["conditions"]["bits"] = "2"
        self.good(a,b)
        self.words([])
        self.assertFalse(cell(self.view,2,1)["beside"])
        self.assertIn(HELP,pair(self.docs)["why"])
        self.opt["across"] = ["bits"]
        self.good(a,b)
        self.words([COST,HELP])
        self.assertEqual(cell(self.view,2,1)["beside"]["newest"],[COST,HELP])

    def test_hidden_opponent_has_no_length_annotation(self):
        self.data["allowances"] = []
        self.good(launch(1,rel=2,speed=100),launch(2,rel=1,speed=150,context=2048),
                  launch(3,rt=2,speed=125))
        self.assertTrue(pair(self.docs,a=3,z=2)["strongest"])
        self.assertIn(HELP,pair(self.docs,a=3,z=2)["why"])
        self.words([],rt=2)

    def test_lists_then_text(self):
        self.data["sets"] = [dict(set=s) for s in ["z","a"]]
        self.data["releases"] = [dict(runtime="ru1",release=r) for r in ["v2","v1"]]
        self.good(launch(1,broken="Z",set="z"),launch(2,broken="B",set="a"),
                  launch(3,broken="A",set="a",rel=2),launch(4,broken="A",set="a"),
                  launch(5,rt=2,broken="Z"),launch(6,rt=4,broken="A"))
        self.assertEqual([e["source"] for e in self.view["left_out"]],
                         ["5.json","4.json","2.json","3.json","1.json","6.json"])
        self.spoil(lambda d:d[0]["left_out"].reverse(),"shows source")

    def test_folder_runtime_and_reader_order(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as tmp:
            root = Path(tmp)
            (root/"runtimes").mkdir()
            for k,lines in self.data.items():
                if k=="runtimes":
                    for r in lines:
                        (root/"runtimes"/(r["id"]+".json")).write_text(json.dumps(r))
                    lines = [dict(id=r["id"]) for r in lines]
                (root/(k+".jsonl")).write_text("\n".join(map(json.dumps,lines)))
            self.data = read(root)
        self.assertIsInstance(self.data,read_lists.Lists)
        self.assertFalse(self.data.faults)
        self.assertEqual(list(self.data["runtimes"]),["ru2","ru1","ru3"])
        xs = [launch(i+1,conditions=c) for i,c in enumerate([{"bits":10},{"bits":3},{}])]
        self.good(*xs)
        cols = read_lists.columns_in_order(self.data,[read_lists.column_of(self.data,x["conditions"],
                                                                       x["runtime"],x["machine"]) for x in xs])
        self.assertEqual([r["condition"] for r in self.view["rows"]],[c.id for c in cols])
        self.assertEqual([c["when"] for c in self.view["conditions"][-3:]],[{},{"bits":"3"},{"bits":"10"}])
        self.spoil(lambda d:d[0]["conditions"][-3]["when"].update(bits=None),"shows when")
        self.spoil(lambda d:d[0]["conditions"].reverse(),"conditions in list order")

    def test_explicit_multi_record_split(self):
        keys = [dict(source="batch",record=k) for k in (19,"opaque")]
        self.data["facts"].append(dict(id="reply",label="Reply",usual="later",apart=True))
        self.data["columns"].append(dict(id="first",label="First",when=dict(bits="1",reply="first")))
        xs = [launch(1,id="job"+suffix,source=["batch"],records=keys,conditions=dict(bits="1",reply=role),
                     passes=[sample(55,counts=role=="later"),sample(99,counts=role=="first")])
              for suffix,role in [("","later"),("#first","first")]]
        self.good(*xs,launch(3,rt=2,source=["batch"],records=[dict(source="batch",record="third")]))
        self.assertEqual(obj(self.docs,"job")["records"],2)
        for e in self.inputs:
            if e["record"]!="third":
                self.assertEqual(set(e["to"]),{number(self.view,"job"),number(self.view,"job#first")})
        self.spoil(lambda d:next(e for e in d[2] if e["record"]==19)["to"].pop(),"destination count")
        self.spoil(lambda d:next(e for e in d[2] if e["record"]==19).update(record=20),"expected once")
        self.spoil(lambda d:obj(d,"job#first")["values"][RATE].update(v=55),"shows v")

    def test_opaque_path_only(self):
        self.good(launch(1,source=["batch"]),launch(2,rt=2,source=["batch"]),launch(3,rt=3))
        a,b = self.inputs[:2]
        a["record"],b["record"] = "unknown",17
        a["to"],b["to"] = b["to"],a["to"]
        self.assertEqual([],table.faults(self.xs,self.data,*self.docs))
        self.spoil(lambda d:d[2][0].update(to=d[2][1]["to"]),"expected once")
        self.spoil(lambda d:d[2][0].update(to=d[2][2]["to"]),"destinations")
        a["to"] += b["to"]
        self.assertEqual([],table.faults(self.xs,self.data,*self.docs))

    def test_broken_half_has_no_separate_receipt(self):
        self.good(launch(1,id="batch#1",source=["batch"]),
                  launch(2,id="batch#1#first",source=["batch"],broken="The launch built its cache."),
                  launch(3,id="batch#2",source=["batch"],rt=2))
        self.assertEqual(len(self.inputs),2)
        self.assertTrue(all(e["went"]=="number" for e in self.inputs))
        self.spoil(lambda d:d[2].pop(),"expected once")

    def test_keyed_records_cannot_trade_numbers(self):
        xs = [launch(i,rt=i,source=["batch"],records=[dict(source="batch",record=100*i)])
              for i in (1,2)]
        self.good(*xs)
        def swap(docs):
            a,b = docs[2]
            a["to"],b["to"] = b["to"],a["to"]
        self.spoil(swap,"shows runtime")

    def test_no_warning_when_already_beaten(self):
        self.data["asides"] = [aside("bad","Not comparable",(),False)]
        self.good(launch(1,speed=80),launch(2,rt=2,speed=100),
                  launch(3,rt=3,speed=110,asides=["bad"]))
        self.assertNotIn(RATE,cell(self.view)["best"]["newest"])
        self.words([])
        self.words([dict(measure=RATE,text="not compared with a better one: Runtime 3 110.0")],rt=2)

    def test_better_and_worse(self):
        self.data["asides"] = [aside("x","Bad clock",(),False)]
        self.data["allowances"] = []
        for cause in ("runs","word","length"):
            for better in (True,False):
                with self.subTest(cause=cause,better=better):
                    self.data["machines"][0]["complete"] = {"*":{"passes":2}}
                    a = launch(1,passes=[sample(95),sample(95)])
                    b = launch(2,rt=2,passes=[sample(70),sample(70)])
                    # Within the width nobody would call it better: only one that is further away takes the mark.
                    c = launch(3,rt=3,passes=[sample(120.5 if better else 95.5)]*(1 if cause=="runs" else 2),
                               asides=["x"] if cause=="word" else [],context=4096 if cause=="length" else 1024)
                    self.good(a,b,c)
                    for v in ("newest","fastest","day"):
                        self.assertEqual(RATE in cell(self.view)["best"][v],not better)
                        self.assertIn(RATE,cell(self.view)["best_in"]["ru2~ru1"][v])
                        expected = dict(text="not compared with a better one: Runtime 3 120.5",measure=RATE)
                        self.assertEqual(expected in cell(self.view)["beside"].get(v,[]),better)
                        self.spoil(lambda d:cell(d[0])["best"].update({v:[RATE,TOTAL] if better else [TOTAL]}),
                                   "shows best")
                        if better:
                            self.spoil(lambda d:cell(d[0])["beside"][v].remove(expected),"shows beside")

    def test_best_of_several_and_low_direction(self):
        self.data["runtimes"].append(dict(id="ru4",label="Fourth"))
        self.data["asides"] = [aside("bad","Not comparable",(),False)]
        self.good(launch(1,speed=100,ms=300),launch(2,rt=2,speed=60,ms=600),
                  launch(3,rt=3,speed=110,ms=190,asides=["bad"]),
                  launch(4,rt=4,speed=120,ms=200,asides=["bad"]))
        self.words([dict(text="not compared with a better one: Fourth 120.0",measure=RATE),
                    dict(text="not compared with a better one: Runtime 3 190",measure=TOTAL)])
        self.assertFalse(cell(self.view)["best"])

    def test_estimate_end_without_width(self):
        self.data["asides"] = [aside("bad","Not comparable",(),False)]
        for high,marked in ((101,True),(120,False)):
            p = sample(80)
            p["values"][RATE] = estimate(80,70,high)
            self.good(launch(1,speed=100),launch(2,rt=2,speed=90),
                      launch(3,rt=3,passes=[p],asides=["bad"]))
            self.assertEqual(RATE in cell(self.view)["best"]["newest"],marked)
            self.spoil(lambda d:cell(d[0])["best"]["newest"].remove(RATE) if marked else cell(d[0])["best"]["newest"].append(RATE),"shows best")

    def test_long_answer(self):
        word = "answer at this length not checked"
        self.data["asides"] = [aside(word,word,(),False)]
        why = "The answer to a text of this length failed its check: invalid answer"
        task = "native-benchmark-3072x256"
        self.good(launch(1,task=task,asides=[word],day=2),
                  launch(2,task=task,rt=2,day=2),launch(3,task=task,day=1,ms=1),
                  launch(4,task=task,broken=why))
        self.chose(1,3)
        self.words([word])
        self.decision("open",word)
        self.assertEqual(self.view["left_out"][0]["why"],why)
        self.spoil(lambda d:d[0]["left_out"].clear(),"left out count")

    def test_mix_and_clocks(self):
        x = launch(1,col=4,mark=8,passes=[sample(how="outside")])
        mix = "2 bit 0.36, 4 bit 0.64"
        x["file"].update(public=False,mix=mix)
        self.good(x)
        general = ["file not public","36% 2 bit, 64% 4 bit","answers not checked"]
        self.assertEqual(obj(self.docs)["words"],general+["Decode: another clock"])
        self.words(general+[dict(measure=RATE,text="another clock")])
        self.spoil(lambda d:obj(d)["words"].remove(general[1]),"shows words")
        self.spoil(lambda d:obj(d)["file"].pop("mix"),"file mix")
        self.spoil(lambda d:cell(d[0])["beside"].update(newest=obj(d)["words"]),"shows beside")

    def test_page_explanations_day_and_measure_groups(self):
        self.data["together"] = [dict(id="both",label="Both",measures=[RATE,TOTAL])]
        self.good(launch(1,ms=None),launch(2,rt=2))
        self.assertEqual(self.view["contract"],3)
        self.assertEqual(self.view["together"],self.data["together"])
        self.assertEqual(self.view["rows"][0]["coverage"],{"day":[2,2]})
        self.assertEqual(cell(self.view)["why"],{"*":"Not part of this measurement"})
        self.spoil(lambda d:d[0].update(contract=2),"shows contract")
        self.spoil(lambda d:d[0]["together"][0]["measures"].reverse(),"shows together")
        self.spoil(lambda d:cell(d[0])["why"].clear(),"shows why")
        self.spoil(lambda d:d[0]["rows"][0].update(days={"day":"2026-03-01"}),"shows days")
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(fastest=[2,2]),"coverage")

    def test_per_measure_fallback(self):
        self.good(launch(1),launch(2,rt=2,col=2))
        c = cell(self.view,2)
        sentence = c["why"]["*"]
        c["why"] = {v:{TOTAL:sentence} for v in c["show"]}
        c["why"]["*"] = {RATE:sentence}
        self.assertEqual([],table.faults(self.xs,self.data,*self.docs))
        self.spoil(lambda d:cell(d[0],2)["why"]["*"].update({RATE:"other"}),"shows why")
        self.spoil(lambda d:cell(d[0],2).update(why=dict.fromkeys(c["show"],sentence)),"shared *")

    def test_source_unknown_release_and_history(self):
        self.opt.update(source="records at revision 123")
        xs = [launch(1,day=3,rel=1),launch(2,rel=3),launch(3,rel=2,day=2),launch(4,day=4,rel=None,release="")]
        for x in xs:
            x["file"]["mark"] = "rev:1"
        self.data["answers"].append(dict(mark="rev:1",ok=True,text="checked 1"))
        self.good(*xs)
        self.assertEqual(self.view["made"]["source"],self.opt["source"])
        self.assertEqual(obj(self.docs,4)["release"],"not told")
        self.assertEqual(cell(self.view)["history"],[number(self.view,i) for i in [2,3,1]])
        self.spoil(lambda d:obj(d,4).update(release=""),"shows release")
        self.spoil(lambda d:d[0]["made"].update(source="incorrect"),"made.source")
        self.spoil(lambda d:cell(d[0])["history"].reverse(),"shows history")

    def test_compact_values_and_answer_flags(self):
        self.good(launch(1,known=dict(bits="list",unit="name")),launch(2,rt=2,mark=9))
        n = obj(self.docs)
        self.assertEqual(n["known"],{"unit":"name"})
        self.assertTrue(n["checked"])
        self.assertFalse(obj(self.docs,2)["checked"])
        for v in n["values"].values():
            for k in ("runs","passes"):
                del v[k]
        self.assertFalse(table.faults(self.xs,self.data,*self.docs))
        self.spoil(lambda d:obj(d).pop("order"),"shows order")
        self.spoil(lambda d:obj(d,2).pop("checked"),"shows checked")
        self.spoil(lambda d:obj(d)["values"][RATE].update(runs=2),"shows runs")


if __name__ == "__main__":
    unittest.main()
