"""Use explicit expected numbers, winners and reasons to test the independent checker."""
import copy
import json
import random
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from check import table, plain, stand_in
from check.column import column_of, read
from check.tests.test_table import catalog, launch, number, cell, shown, sample, reading

RATE, TOTAL, FIRST = "decode_tps", "total_ms", "ttft_ms"

def estimate(v,low,high):
    return dict(v=v,how="estimate",low=low,high=high)

def timed(i, delay, rate, tokens, **kwargs):
    return launch(i,passes=[dict(counts=True,reply_tokens=tokens,
                                 values={RATE:reading(rate), FIRST:reading(delay)})], **kwargs)

def pair(docs,m=RATE,v="newest",a=None,z=None):
    return next(p for p in docs[1] if p["measure"]==m and p["view"]==v and
                (a is None or p["a"]==number(docs[0],a)) and (z is None or p["b"]==number(docs[0],z)))

def obj(docs,lid=1):
    return docs[0]["numbers"][str(number(docs[0],lid))]

def limit(rt,slower,faster,**kw):
    return dict(fact="context",runtime=rt,machine="*",processor="*",measure="*",
                slower=slower,faster=faster) | kw

class Witness(unittest.TestCase):
    def setUp(self):
        self.data = catalog()
        self.opt = {}

    def good(self,*xs):
        self.xs = xs
        self.docs = stand_in.produce(xs,self.data,self.opt)
        self.view,self.pairs,self.inputs = self.docs
        self.assertEqual([],plain.faults(xs,self.data,*self.docs,self.opt))
        self.assertEqual([],table.faults(xs[::-1],self.data,*self.docs,self.opt))
        self.assertEqual(json.dumps(self.docs),json.dumps(stand_in.produce(xs[::-1],self.data,self.opt)))
        return self.docs

    def spoil(self,edit,what,local=False):
        bad = copy.deepcopy(self.docs)
        edit(bad)
        self.assertNotEqual(json.dumps(bad),json.dumps(self.docs))
        faults = [e["text"] for e in table.faults(self.xs,self.data,*bad,self.opt)]
        self.assertFalse(any("Expected well-formed" in f for f in faults),faults)
        self.assertIn(what,"\n".join(faults))
        if local:
            self.assertTrue(plain.faults(self.xs,self.data,*bad,self.opt))

    def chose(self,expected,other,v="newest",m=RATE,rt=1):
        self.assertEqual(shown(self.view,v,m,rt),number(self.view,expected))
        self.spoil(lambda d:cell(d[0],rt)["show"][v].update({m:number(d[0],other)}),"selection")

    def words(self,expected,mode="newest",rt=1):
        self.assertEqual(cell(self.view,rt)["beside"].get(mode,[]),expected)
        self.spoil(lambda d:cell(d[0],rt)["beside"].update({mode:expected[::-1] if len(expected)>1
                                                             else [] if expected else ["invented"]}),"beside")

    def decision(self,order,why="",best=None,may=None,**kw):
        """`best`: for whom the pair counts at the marks, where only its order is not said."""
        p = pair(self.docs,**kw)
        if may is None:
            may = order != "open" or bool(best)
        self.assertEqual((p["order"],p["may"],p["why"],p.get("for_best")),(order,may,why,best))
        self.spoil(lambda d:pair(d,**kw).update(order="same" if order!="same" else "a"),"shows order")
        if why:
            self.spoil(lambda d:pair(d,**kw).update(why=""),"shows why")
            self.spoil(lambda d:pair(d,**kw).update(may=not p["may"]),"shows may")
        if best:
            self.spoil(lambda d:pair(d,**kw).pop("for_best"),"shows for_best")

class Numbers(Witness):
    def test_counted_launch_medians_and_details(self):
        a,b = launch(1),launch(2)
        a.update(known={"f":"record","g":"list"},notes=["late","same"],command="second",purpose="trial")
        b.update(known={"f":"list","g":"name"},notes=["same","early"],command="first",
                 start="2026-03-01T03:00:00+03:00",source=["b","c"])
        a["passes"] = [sample(v)|dict(reply_tokens=t) for v,t in [(20,1),(30,4),(60,5)]]
        b["passes"] = [sample(100)|dict(reply_tokens=6),sample(800,counts=False)]
        b["file"]["name"] = "another name"
        self.good(a,b)
        n = obj(self.docs)
        self.assertEqual(n["values"][RATE],dict(v=65,low=30,high=100,how="timed",runs=2,passes=4))
        for k,v in dict(runs=2, passes=4, reply_tokens=4.5, known={"g":"name"},
                        command="first", purpose="run", source="b", records=3,
                        notes=["same","early","late"],session=a["set"]).items():
            with self.subTest(field=k):
                self.assertEqual(n[k],v)
                self.spoil(lambda d:obj(d).update({k:"wrong"}),"shows "+k)
        self.spoil(lambda d:d[2][0].update(went="left-out",why="ignored",to=[]),"destination")

    def test_estimate_extremes_and_timed_pass(self):
        a,b = launch(1),launch(2)
        a["passes"] = [dict(counts=True,values={RATE:estimate(*vs)}) for vs in [(3,1,9),(7,2,80)]]
        b["passes"] = [dict(counts=True,values={RATE:estimate(11,10,12)})]
        self.good(a,b)
        self.assertEqual(obj(self.docs)["values"][RATE],estimate(8,5.75,28.25)|dict(runs=2,passes=3))    # low (1.5 + 10) / 2, high (44.5 + 12) / 2
        self.spoil(lambda d:obj(d)["values"][RATE].update(high=12),"shows high")
        b["passes"].append(sample(19))
        self.good(a,b)
        self.assertEqual(obj(self.docs)["values"][RATE],estimate(10,8,30)|dict(runs=2,passes=4))
        self.spoil(lambda d:obj(d)["values"][RATE].update(low=19),"shows low")

    def test_total_estimate_propagates_both_ends(self):
        a = timed(1,4,10,3)
        a["passes"][0]["values"] = {FIRST:estimate(4,3,6), RATE:estimate(10,5,20)}
        self.good(a)
        self.assertEqual(obj(self.docs)["values"][TOTAL],estimate(204,103,406)|dict(runs=1,passes=1,made=True))
        self.spoil(lambda d:obj(d)["values"][TOTAL].update(high=206),"shows high")
        a["passes"][0].update(reply_tokens=1,values={FIRST:reading(17)})
        self.good(a)
        self.assertEqual(obj(self.docs)["values"][TOTAL]["v"],17)
        self.spoil(lambda d:obj(d)["values"].pop(TOTAL),"shows measures")

    def test_invalid_and_ignored_values(self):
        for invalid in (None,-1,0,True,float("inf"),float("nan")):
            a = launch(1,passes=[sample(invalid,None)|dict(why="bad reading")])
            self.good(a)
            self.assertEqual(self.inputs[0]["why"],"No pass of it has a usable value")
            self.spoil(lambda d:d[0]["left_out"].clear(),"left out count")

    def test_group_boundaries(self):
        for kwargs in (dict(context=1280),dict(draft={"name":"tiny","mark":"d","most":2}),
                       dict(conditions={"bits":"1","flag":False}),dict(conditions={"bits":"1","tone":"blue"}),
                       dict(set="other"),dict(settings={"a":1})):
            with self.subTest(kwargs=kwargs):
                self.good(launch(1),launch(2,**kwargs))
                self.assertEqual(len(self.view["numbers"]),2)
                self.assertEqual(len(self.view["rows"]),1)
                self.spoil(lambda d:d[2][1].update(to=[number(d[0],1)]),"mixes different",True)

    def test_reply_is_a_condition(self):
        self.data["facts"].append(dict(id="reply",apart=True,usual="later",label="Reply"))
        self.data["columns"].append(dict(id="first",label="First",when={"bits":"1","reply":"first"}))
        a,b = launch(1),launch(2,rt=2)
        a["conditions"]["reply"],b["conditions"]["reply"]="first","later"
        self.good(a,b)
        self.assertEqual([r["condition"] for r in self.view["rows"]],["co1","first"])
        self.decision("open","Reply: later beside first")

    def test_machine_requirements_override_and_both_shortfalls(self):
        self.data["machines"][0].update(launches=5,passes=9,complete={"*":{"launches":1},"pr1":{"launches":2,"passes":3}})
        self.good(launch(1),launch(2,rt=2),launch(3,rt=2,passes=[sample(),sample()]))
        self.words(["1 of 2 runs"])
        self.assertTrue(obj(self.docs,2)["complete"])
        self.decision("open","too few runs")
        self.spoil(lambda d:obj(d,2).update(complete=False),"shows complete")

class Picks(Witness):
    def test_complete_representative_before_newer_faster(self):
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        self.good(launch(1,passes=[sample(ms=200)]*2),launch(2,day=2,ms=5))
        for v in ("newest","fastest"):
            self.chose(1,2,v)

    def test_numbered_release_goes_before_a_public_build(self):
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        x = launch(1,ms=300)
        x["file"]["public"]=False
        self.good(x,launch(2,rel=None,passes=[sample(ms=2)]*2))
        self.chose(1,2)
        self.chose(1,2,"fastest")
        self.words(["1 of 2 passes","file not public"])

    def test_newer_incomplete_and_private_tiers(self):
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        a,b = launch(1,passes=[sample()]*2),launch(2,rel=2,ms=1)
        self.good(a,b)
        self.chose(1,2)
        self.words(["older release","a newer release has no complete set yet",
                    dict(measure=TOTAL,text="newer version faster: 1.00 (1 of 2 passes)")])
        b["passes"] *= 2
        b["file"]["public"]=False
        self.good(a,b)
        self.chose(1,2,"fastest")
        self.words(["older release","a newer one is not shown: file not public"])

    def test_build_dates_ready_on_launch_then_set(self):
        self.data["releases"] = [dict(runtime="ru1",release="build",day="2026-03-08")]
        self.good(launch(1,rel=None,release="build",release_day="2026-03-08"),launch(2,rel=None,day=5,release="other"),
                  launch(3,rel=None,day=6,release="third",release_day="2026-03-02"))
        self.chose(1,2)
        self.assertEqual(cell(self.view)["all"],[number(self.view,i) for i in (1,2,3)])
        self.spoil(lambda d:cell(d[0])["all"].reverse(),"after older",True)

    def test_approval_order_and_fastest_safety_net(self):
        a,b,c = launch(1,mark=1,ms=100),launch(2,mark=6,ms=50),launch(3,mark=9,ms=5)
        for pool in ((a,b,c),(b,c),(c,)):
            self.good(*pool)
            for v in ("newest","fastest"):
                if v=="fastest" and pool == (c,):
                    self.assertIsNone(shown(self.view,v))
                    self.spoil(lambda d:cell(d[0])["show"][v].update({RATE:1}),"selection")
                    continue
                self.assertEqual(shown(self.view,v),number(self.view,pool[0]["id"]))
                self.spoil(lambda d:cell(d[0])["show"][v].clear(),"selection")
        self.words(["answers failed the check"])

    def test_unchecked_older_speed_and_checked_alternative(self):
        self.good(launch(1,rel=3,ms=90,mark=5),launch(2,rel=1,ms=10,mark=6),launch(3,rel=2,ms=50,mark=1))
        self.chose(1,3)
        self.chose(3,2,"fastest")
        faster = dict(text="older version with another file faster: 10.0 (answers not checked)",measure=TOTAL)
        self.words(["answers not checked",faster])
        self.words(["older release","a faster one is not shown: answers not checked",faster],"fastest")

    def test_faster_versions_use_the_joined_marks(self):
        checksum, alias = "sha256:" + "a"*64, "sha1:" + "b"*40
        self.data["files"] = [dict(mark=checksum,also=[alias])]
        for mark in (checksum,"rev:leaf"):
            self.data["answers"].append(dict(mark=mark,ok=True,text="checked"))
        for mark, name, extra in ((alias,"other",""), ("rev:leaf","leaf"," with another file")):
            with self.subTest(mark=mark):
                a,b = launch(1,ms=10),launch(2,rel=2,speed=140)
                a["file"].update(mark=checksum,name="leaf")
                b["file"].update(mark=mark,name=name)
                self.good(a,b)
                self.words([dict(text=f"older version{extra} faster: 10.0",measure=TOTAL)])
                self.words(["older release",dict(text=f"newer version{extra} faster: 140",measure=RATE)],"fastest")

    def test_faster_build_with_another_file(self):
        self.good(launch(1,rel=None,release="test",ms=10,mark=2),launch(2))
        self.words([dict(text="another build with another file faster: 10.0 (not a release)",measure=TOTAL)])

    def test_variant_includes_draft_excludes_usual_context(self):
        self.good(launch(1,ms=1),launch(2,day=2,ms=100,context=1280,unit="v",system="new"),
                  launch(3,ms=50,draft={"name":"D","most":2,"mark":"draft"}))
        self.chose(3,1,"fastest")
        self.words(["draft model D"])
        self.spoil(lambda d:obj(d,3)["draft"].update(most=1),"shows draft")

    def test_fixed_length_time_and_lower_median(self):
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",unit="ms",digits=0))
        # At n=2 A takes 110ms vs 210, at n=50 A takes 4910ms vs 690.
        a,b = timed(1,10,10,2),timed(2,200,100,50,mark=2)
        self.good(a,b)
        self.chose(1,2)
        self.data["tasks"][0]["tokens"]=50
        self.good(a,b)
        self.chose(2,1)
        self.chose(2,1,"fastest")

    def test_fallback_to_measure_order_and_missing_time(self):
        self.good(launch(1,speed=80,ms=None),launch(2,speed=90,ms=None,mark=2))
        self.chose(2,1)
        self.good(launch(1,ms=999),launch(2,speed=1000,ms=None,mark=2))
        self.chose(1,2)

    def test_deterministic_ties(self):
        for kw in (dict(set="z"), dict(mark=2), dict(release="v1-z"), dict(program="z"),
                   dict(settings={"z":1}),dict(unit="z")):
            with self.subTest(kw=kw):
                a = launch(1,settings={"a":2}) if "settings" in kw else launch(1)
                self.good(a,launch(2,**kw))
                self.chose(1,2)

    def test_last_launch_breaks_date_tie(self):
        self.good(launch(1,set="z"),launch(2,set="a",start="2026-03-01T02:00:00Z"),
                  launch(3,set="z",start="2026-03-01T03:00:00Z"))
        self.chose(1,2)

    def test_measure_mode_and_options_override(self):
        self.data["options"]=[dict(id="fastest_by",value="measure")]
        xs = (launch(1,rel=1,speed=500,ms=400),launch(2,rel=2,speed=50,ms=30))
        self.good(*xs)
        self.chose(1,2,"fastest")
        self.chose(2,1,"fastest",TOTAL)
        self.words([dict(text="older release",measure=RATE)],"fastest")
        self.opt["fastest_by"]="time"
        self.good(*xs)
        self.chose(2,1,"fastest")

    def test_day_before_representatives_and_apart(self):
        self.good(launch(1),launch(2,rt=2),launch(3,day=2),launch(4,rt=2,day=2,unit="other"))
        self.chose(1,3,"day")
        self.chose(2,4,"day",rt=2)
        self.assertEqual(self.view["rows"][0]["day"],"2026-03-01")
        self.spoil(lambda d:d[0]["rows"][0].update(day=None),"newest shared day")

    def test_largest_group_and_other_runtime(self):
        self.good(launch(1,ms=300),launch(2,rt=2),launch(3,rt=3,unit="v"),
                  launch(4,unit="v",ms=1,rel=8),launch(5,rt=4))
        self.chose(1,4,"day")
        self.assertEqual(self.view["rows"][0]["coverage"],dict(day=[2,3]))
        self.assertIsNone(shown(self.view,"day",rt=3))
        self.spoil(lambda d:cell(d[0],3)["show"]["day"].update({RATE:number(d[0],3)}),"selection")

    def test_equal_group_size_break_by_newer(self):
        self.good(launch(1,ms=300,start="2026-03-01T02:00:00Z"),launch(2,rt=2),
                  launch(3,rt=3,unit="v"),launch(4,unit="v",ms=1,rel=8))
        self.chose(1,4,"day")
        self.chose(4,1,"newest")

    def test_another_day_unit_system_context_notes(self):
        a,b = launch(1,context=1280,notes=["last"]),launch(2,rt=2,day=2,context=None,unit="v",system="os2")
        self.good(a,b)
        self.words(["another day","another unit","another system build","context 1,280"])
        self.words(["context not recorded"],rt=2)
        self.decision("same")
        self.assertEqual(cell(self.view)["why"]["day"],"No day on which two runtimes were measured together")
        self.spoil(lambda d:cell(d[0])["why"].update(day="Not measured that day"),"shows why")

    def test_a_day_whose_records_do_not_say_the_unit(self):
        never, unsaid = "No day on which two runtimes were measured together", "Measured on one day, but the records do not say whether on one device"
        next(m for m in self.data["machines"] if m["id"] == "ma1")["several"] = True
        for a, b, said in ((dict(unit=None), {}, unsaid), (dict(unit=None), dict(unit=None), unsaid), ({}, dict(unit="v"), never),
                           (dict(unit=None), dict(day=2), never), (dict(unit=None), dict(system="os2"), never)):
            with self.subTest(a=a, b=b):
                self.good(launch(1, **a), launch(2, rt=2, **b))
                self.assertEqual(cell(self.view)["why"]["day"], said)
                self.spoil(lambda d: cell(d[0])["why"].update(day=never if said == unsaid else unsaid), "shows why")

    def test_reason_priority_broken_and_other_column(self):
        xs = (launch(1),launch(2,rt=2,col=2),launch(3,rt=2,broken="Stopped"),launch(4,rt=2,day=2,broken="Heat"))
        self.data["reasons"]=[dict(machine="*",model="*",processor="*",runtime="ru2",text="Offline")]
        for size,expected in [(4,"Offline"),(4,"Heat"),(2,"Measured only with: Condition 2")]:
            self.good(*xs[:size])
            self.assertEqual(cell(self.view,2)["why"]["*"],expected)
            self.spoil(lambda d:cell(d[0],2)["why"].update(newest="Not measured yet"),"shows why")
            self.data.pop("reasons",None)

    def test_missing_measure_and_runtime_outside_day(self):
        self.good(launch(1,ms=None),launch(2,rt=2),launch(3,rt=3,day=2))
        self.assertEqual(cell(self.view,3)["why"]["day"],"Not measured that day")
        self.assertEqual(cell(self.view)["why"]["*"],"Not part of this measurement")
        self.spoil(lambda d:cell(d[0])["why"].pop("*"),"lacks a sentence",True)
        self.spoil(lambda d:cell(d[0],3)["why"].update(day="anything"),"shows why")

class Comparisons(Witness):
    def test_machine_kind_processor_measure_priority(self):
        self.data["machines"][0]["kind"]="portable"
        self.data["widths"] = [
            dict(machine="*",processor="pr1",measure=RATE,percent=50),
            dict(machine="kind:portable",processor="*",measure="*",percent=10),
            dict(machine="ma1",processor="*",measure=RATE,percent=3),
            dict(machine="ma1",processor="pr1",measure="*",percent=1)]
        xs = (launch(1,speed=102),launch(2,rt=2,speed=100))
        for order in ("b","same","same","same"):
            self.good(*xs)
            self.decision(order)
            self.words([] if len(self.data["widths"])>1 else [dict(text="width of this machine not measured",measure=RATE)])
            self.data["widths"].pop()
        self.good(*xs)
        self.decision("open","no width is known")

    def test_low_and_high_strict_boundary(self):
        for delta,order in ((0,"same"),(.00000001,"a")):
            self.good(launch(1,speed=100,ms=105+delta),launch(2,rt=2,speed=105+delta,ms=100))
            self.decision(order)
            self.decision(order,m=TOTAL)

    def test_shorter_winner_multiplier(self):
        self.data["allowances"]=[limit("ru1",15,7),limit("ru2",10,3),limit("*","ratio",0)]
        for speed,order in ((110,"same"),(115.5,"same"),(115.51,"b")):
            self.good(launch(1,speed=speed),launch(2,rt=2,context=2048))
            self.decision(order)
            self.assertEqual(RATE in cell(self.view,2)["best"]["newest"],order=="same")

    def test_longer_winner_multiplier_and_up_to(self):
        self.data["allowances"]=[limit("ru1",1,1,machine="ma1",up_to=1.99),
                                 limit("ru1",20,15,up_to=2),limit("ru2",5,10)]
        for speed,order in ((115.5,"same"),(116,"a")):
            self.good(launch(1),launch(2,rt=2,context=2048,speed=speed))
            self.decision(order)
        self.data["allowances"][0]["up_to"]=2
        self.good(launch(1),launch(2,rt=2,context=2048,speed=110))
        self.decision("a")

    def test_ratio_cap_and_unmeasured_longer(self):
        self.data["allowances"]=[limit("ru1",90,None),limit("*","ratio",0,ratio_times=.75)]
        for speed,order in ((157.5,"same"),(158,"b")):
            self.good(launch(1,speed=speed),launch(2,rt=2,context=2048))
            self.decision(order)
        self.good(launch(1,speed=90),launch(2,rt=2,context=2048))
        self.decision("open","whether a longer context helps has not been measured")

    def test_zero_and_missing_context(self):
        self.data["allowances"]=[limit("ru1",0,0),limit("ru2",90,90)]
        self.good(launch(1,speed=110),launch(2,rt=2,context=2048))
        self.decision("b")
        del self.data["allowances"]
        self.good(launch(1,speed=110),launch(2,rt=2,context=None))
        self.decision("b")
        self.words(["context not recorded"],rt=2)

    def test_both_ends_and_timed_spread(self):
        for low,high,order in [(110,130,"b"),(70,90,"a"),(96,104,"same"),(100,106,"open")]:
            x = launch(1)
            x["passes"][0]["values"][RATE]=estimate((low+high)/2,low,high)
            self.good(x,launch(2,rt=2,speed=1),launch(3,rt=2,speed=199))
            words = [dict(text="estimate",measure=RATE)]
            if order in ("a","b"):
                middle = (low+high)//2
                value = str(middle) if middle >= 100 else f"{middle:.1f}"
                overlap = f"the starts of the two overlap: 1.00 to 199 against {value} to {value} t/s"
                self.decision("open",overlap,best=order)
                if order == "b":
                    words.append(dict(text=overlap,measure=RATE))
            else:
                if order == "open":
                    self.decision(order,"an estimate that does not decide it",best="same",may=False)
                else:
                    self.decision(order)
            self.words(words)

    def test_two_estimates_extremes_and_veto(self):
        x,y = launch(1),launch(2,rt=2)
        x["passes"][0]["values"][RATE] = estimate(110,106,150)
        y["passes"][0]["values"][RATE] = estimate(90,40,100)
        self.good(x,y)
        self.decision("b")
        x["passes"][0]["values"][RATE] = estimate(110,80,150)
        self.good(x,y)
        self.decision("open","an estimate that does not decide it",best="b",may=False)
        self.good(x,launch(2,rt=2),launch(3,rt=3,speed=50))
        self.assertNotIn(RATE,cell(self.view,2)["best"]["newest"])
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].insert(0,RATE),"shows best")
        self.decision("open","an estimate that does not decide it",best="b",may=False,a=2,z=1)
        self.decision("a",a=2,z=3)

    def test_comparable_loss_even_if_other_pair_won(self):
        self.good(launch(1,speed=100),launch(2,rt=2,speed=110),launch(3,rt=3,speed=90))
        self.spoil(lambda d:cell(d[0])["best"]["newest"].insert(0,RATE),"marked best but loses",True)
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].remove(RATE),"shows best")

    def test_build_and_unchecked_can_compare(self):
        self.good(launch(1,rel=None,mark=6,speed=120),launch(2,rt=2))
        self.decision("b")
        self.words(["not a release","answers not checked"])
        self.spoil(lambda d:cell(d[0])["best"].clear(),"shows best")

    def test_all_barriers_in_order(self):
        self.data["views"]=[dict(id="custom",label="Strict",pick="newest",apart=["unit","day","unknown"])]
        self.data["machines"][0]["complete"]={"pr1":{"launches":3}}
        self.data["widths"]=[]
        self.good(timed(1,5,20,9,rt=9,mark=9,unit=None,day=3,col=7),
                  timed(2,3,5,2,rt=2,col=2))
        self.decision("open","bit: 2 beside 7; this column is not in the list; ru9 is not in the list; "
                      "too few runs; answers failed the check; another unit; another day; "
                      "replies of different length; no width is known",v="custom",m=TOTAL)
        self.spoil(lambda d:d[1][0].update(why="; ".join(reversed(d[1][0]["why"].split("; ")))),"shows why")

    def test_apart_missing_and_condition_fields(self):
        self.data["views"]=[dict(id="v",label="V",pick="fastest",apart=["system","tone","unit"])]
        a,b = launch(1),launch(2,rt=2,unit=None)
        del a["unit"]
        b["conditions"]["tone"]="warm"
        self.good(a,b)
        self.decision("open","another tone",v="v")
        a["conditions"]["tone"]="warm"
        self.good(a,b)
        self.decision("same",v="v")

    def test_across_scope_and_orientation(self):
        self.data["options"]=[dict(id="across",value=["bits"])]
        xs = [launch(1,col=1,speed=100),launch(2,rt=2,col=2,speed=200),launch(3,rt=2,col=1,speed=70)]
        self.good(*xs)
        self.assertEqual(len([p for p in self.pairs if p["view"]=="newest"]),4)
        self.decision("a",a=2,z=1)
        self.decision("b",a=3,z=1)
        self.assertNotIn(RATE,cell(self.view)["best"]["newest"])
        self.spoil(lambda d:cell(d[0])["best"]["newest"].insert(0,RATE),"shows best")
        self.opt["across"]=[]
        self.good(*xs)
        self.decision("open","bit: 2 beside 1",a=2,z=1)
        self.assertIn(RATE,cell(self.view)["best"]["newest"])

    def test_across_cannot_cover_other_facts(self):
        self.data["columns"][1]["when"]["flag"]=True
        self.opt["across"]=["bits"]
        b = launch(2,rt=2,col=2)
        b["conditions"]["flag"]=True
        self.good(launch(1),b)
        self.decision("open","Flag: true beside not told")

    def test_missing_lists_individually(self):
        for k in ("machines","runtimes","facts","columns","measures","widths","allowances"):
            with self.subTest(k=k):
                self.data = catalog()
                self.data.pop(k,None)
                xs = launch(1), launch(2,rt=2,context=2048 if k=="allowances" else 1024)
                if k == "measures":
                    with self.assertRaisesRegex(ValueError, "decode_tps.*digits"):
                        stand_in.produce(xs,self.data)
                else:
                    self.good(*xs)
                    self.decision("open","The list "+k+" is missing")

    def test_missing_optional_lists(self):
        del self.data["views"],self.data["answers"]
        self.good(launch(1),launch(2,rt=2))
        self.words(["answers not checked"])
        self.assertEqual(list(cell(self.view)["show"]),["newest","fastest","day"])
        self.decision("same",v="fastest")

class Publication(Witness):
    def test_left_out_grouping_and_order(self):
        self.good(launch(1,broken="Failed"),launch(2,broken="Failed"),launch(3,rt=2,broken="Failed"),
                  launch(4,broken="Other"),launch(5,broken="Failed",rel=2))
        left=self.view["left_out"]
        self.assertEqual((len(left),left[0]["source"]),(4,"3.json"))
        self.assertEqual([e["launches"] for e in left],[1,2,1,1])
        self.spoil(lambda d:d[0]["left_out"][1].update(launches=1),"shows launches")
        self.spoil(lambda d:d[0]["left_out"].reverse(),"shows source")
        self.spoil(lambda d:d[0]["left_out"][1].update(why="other"),"shows why")
        self.spoil(lambda d:d[0]["left_out"][1].update(what=""),"shows what")

    def test_privacy_inside_precedence(self):
        self.data["options"]=[dict(id="inside",value=True)]
        self.data["machines"][0]["public"]=False
        self.good(launch(1),launch(2,broken="Bad"))
        self.assertEqual((len(self.view["numbers"]),len(self.view["left_out"])),(1,1))
        self.spoil(lambda d:d[2].pop(),"expected once in inputs",True)
        self.opt.update(inside=False)
        self.good(launch(1),launch(2,broken="Bad"))
        self.assertEqual((self.view["numbers"],self.view["left_out"]),({},[]))
        self.assertEqual([e["went"] for e in self.inputs],["left-out"]*2)
        self.spoil(lambda d:d[0]["left_out"].append(dict(why="Bad")),"left out count")
        self.spoil(lambda d:d[2][0].update(went="number",to=[1]),"destination")

    def test_unknown_runtime_active_everywhere(self):
        self.good(launch(1),launch(2,rt=4),launch(3,model="else"),launch(4,rt=5,machine="else"))
        self.assertEqual(list(self.view["rows"][1]["cells"]),["ru1","ru4"])
        self.assertEqual(cell(self.view,4,1)["why"]["*"],"Not measured yet")
        self.decision("open","ru4 is not in the list")
        self.spoil(lambda d:cell(d[0],4,1)["why"].clear(),"lacks a sentence",True)
        self.spoil(lambda d:d[0]["rows"][1]["cells"].pop("ru4"),"shows runtimes")
        self.spoil(lambda d:d[0]["runtimes"][-1].update(label="Unknown"),"shows label")

    def test_orphans_and_duplicates(self):
        self.good(launch(1))
        self.inputs.append(dict(source="bad",record=None,went="unreadable",why="empty",to=[]))
        self.inputs.append(dict(source="copy",record=None,went="duplicate",why="Duplicate of bad",to=[]))
        self.assertEqual(table.faults(self.xs,self.data,*self.docs,{}),[])
        self.spoil(lambda d:d[2][-1].update(why=""),"reasoned exclusion",True)
        self.spoil(lambda d:d[2][-2].update(went="left-out"),"reasoned exclusion",True)

    def test_listed_wildcards_usuals_and_untold(self):
        self.data["columns"].insert(0,dict(id="any",label="Any",when={"bits":"*"}))
        self.data["usuals"]=[dict(fact="flag",runtime="*",machine="*",usual=True),
                             dict(fact="flag",runtime="ru1",machine="ma1",usual=["ok","also"])]
        for conditions,expected in [({"bits":"1","flag":"also","tone":8},"co1"),({"bits":"3"},"any|bits=3")]:
            self.assertEqual(column_of(self.data,conditions,"ru1","ma1").id,expected)
            self.good(launch(1,conditions=conditions))
            self.spoil(lambda d:d[0]["rows"][0].update(condition="co2"),"rows in list order")
        self.data["facts"][0]["words"]="{value} bit"
        self.good(launch(1,conditions={}),launch(2,rt=2,conditions={}))
        self.assertEqual(self.view["conditions"][-1]["label"],"bits not told")
        self.decision("open","this column is not in the list")
        self.spoil(lambda d:d[0]["conditions"][-1].update(listed=True),"shows listed")

    def test_determinism_and_dictionary_input(self):
        xs = [launch(i,rt=i%3+1,day=i%5+1,rel=i%4,mark=i%2+1,settings={"threads":i%2}) for i in range(1,25)]
        self.good(*xs)
        rng = random.Random(8)
        for _ in range(5):
            rng.shuffle(xs)
            self.assertEqual(json.dumps(self.docs),json.dumps(stand_in.produce(xs,read(self.data))))
        self.spoil(lambda d:d[0]["rows"][0]["cells"]["ru2"]["all"].reverse(),"newest first")

class CommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.one,self.two = self.root/"first",self.root/"second"
        self.one.mkdir()
        self.two.mkdir()
        self.data = catalog()
        self.xs = [launch(1),launch(2,rt=2,speed=98)]
        for name,rows in self.data.items():
            self.write(self.one/(name+".jsonl"),rows)
        self.write(self.root/"launches.json",self.xs)
        self.command = [sys.executable,"-B","next/check/table.py","--launches",str(self.root/"launches.json")]
        for name in ("view","pairs","inputs"):
            self.command.extend(["--"+name,str(self.root/name)])

    def write(self,path,rows):
        path.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf8")

    def run_cli(self,expected=0,opts=None,repeat=False):
        docs = stand_in.produce(self.xs,self.data,opts)
        for name,d in zip(("view","pairs","inputs"),docs):
            (self.root/name).write_text(json.dumps(d),encoding="utf8")
        args = self.command+["--lists",str(self.one)]+(["--lists"] if repeat else [])+[str(self.two)]
        if opts:
            args.extend(["--fastest-by",opts["fastest_by"]])
        result = subprocess.run(args,cwd=ROOT.parent,text=True,capture_output=True)
        self.assertEqual((result.returncode,result.stderr),(expected,""),result.stdout)
        if not expected:
            self.assertEqual(result.stdout,"")
        return result.stdout

    def test_optional_records_and_where(self):
        records = self.root/"records"
        records.mkdir()
        for x in self.xs:
            (records/x["source"][0]).touch()
        where = self.root/"where.json"
        where.write_text(json.dumps({"1":[2],"2":[1]}))
        self.command.extend(["--where",str(where),"--records",str(records)])
        self.run_cli()
        (records/"lost").touch()
        where.write_text(json.dumps({"1":[2]}))
        errors = self.run_cli(1)
        self.assertIn("missing from inputs",errors)
        self.assertIn("shows where",errors)

    def test_line_override_preserves_rank_and_out_removes(self):
        file = self.two/"runtimes.jsonl"
        self.write(file,[dict(id="ru2",label="changed",kinds=["binary"],runner="matrix"),dict(id="ru3",out=True)])
        self.data["runtimes"][0]["label"]="changed"
        self.data["runtimes"].pop()
        self.run_cli()
        self.run_cli(repeat=True)
        self.write(file,[dict(id="ru2",label="another",kinds=["binary"],runner="matrix"),dict(id="ru3",out=True)])
        self.assertIn("shows label",self.run_cli(1))

    def test_multikey_override_and_new_engine(self):
        directory = self.two/"runtimes"
        directory.mkdir()
        entry = dict(id="ru7",label="New",kinds=["binary"],runner="matrix")
        (directory/"ru7.json").write_text(json.dumps(entry,indent=2))
        self.data["runtimes"].append(entry)
        self.xs.append(launch(3,rt=7))
        self.write(self.root/"launches.json",self.xs)
        self.data["widths"][0]["percent"]=0
        self.write(self.two/"widths.jsonl",self.data["widths"])
        self.run_cli()
        self.data["widths"][0]["percent"]=5
        self.assertIn("shows order",self.run_cli(1))

    def test_command_option_precedes_list(self):
        self.xs.append(launch(3,mark=2,speed=500,ms=90))
        self.write(self.root/"launches.json",self.xs)
        self.write(self.two/"options.jsonl",[{"id":"fastest_by","value":"measure"}])
        self.run_cli(opts={"fastest_by":"time"})
        self.assertIn("selection",self.run_cli(1))

    def test_duplicate_composite_and_json_error_have_location(self):
        file = self.two/"widths.jsonl"
        for body in (json.dumps(self.data["widths"][0]),"{", '{"id":1,"id":2}',"NaN"):
            file.write_text(json.dumps(self.data["widths"][0])+"\n\n"+body+"\n")
            with self.subTest(body=body):
                output = self.run_cli(1)
                self.assertIn("widths.jsonl",output)
                self.assertIn("line 3",output)
                self.assertEqual(len(output.splitlines()),2)
                self.assertIn("1 discrepancies",output)

    def test_duplicate_engine_across_files_same_folder(self):
        directory = self.one/"runtimes"
        directory.mkdir()
        self.write(directory/"same.json",self.data["runtimes"][:1])
        self.assertIn("same.json, line 1",self.run_cli(1))

class IndependentChecks(Witness):
    def test_tied_all_order(self):
        for kw in (dict(set="z"),dict(mark=2),dict(unit="b")):
            self.good(launch(1),launch(2,**kw))
            self.assertEqual(cell(self.view)["all"],[number(self.view,1),number(self.view,2)])
            self.spoil(lambda d:cell(d[0])["all"].reverse(),"after older",True)

    def test_field_deletions(self):
        self.good(timed(1,10,20,50,draft=dict(name="A",mode="on",most=2),known={"bits":"name"},
                        prompt="v2",notes=["one"]))
        for key in ("session","program","unit","system","context","draft","conditions","known",
                    "purpose","passes","records","source","command","notes","prompt"):
            with self.subTest(field=key):
                self.spoil(lambda d:obj(d).pop(key),"shows "+key)
        for key in ("view","measure","id"):
            if key=="id":
                self.spoil(lambda d:d[0]["rows"][0].pop("id"),"unique text id",True)
            else:
                self.spoil(lambda d:d[0][key+"s"].pop(),"in list order",True)

    def test_bad_catalog_and_reference_types(self):
        self.good(launch(1),launch(2,rt=2))
        self.spoil(lambda d:d[0]["views"][2].update(one_day=False),"one_day")
        self.spoil(lambda d:d[0]["measures"][0].update(better="low"),"shows better")
        self.spoil(lambda d:d[0]["measures"][0].update(unit="grams"),"shows unit")
        self.spoil(lambda d:d[0]["rows"][0].update(model="missing"),"catalogued model",True)
        self.spoil(lambda d:cell(d[0])["show"].update(fake={}),"known view",True)
        self.spoil(lambda d:d[1][0].update(a=True),"two displayed",True)
        self.spoil(lambda d:d[2][0].update(to=["1"]),"exactly one",True)

    def test_reader_column_order_cannot_be_replaced(self):
        self.good(launch(1,conditions={"bits":"8"}),launch(2,conditions={"bits":"9"}))
        # A second producer assigns generated ids in the opposite order.
        # Reissue every id in that order, including all back references.
        rows,cols = self.view["rows"],self.view["conditions"]
        rows.reverse()
        cols[-2:] = cols[-2:][::-1]
        ns = self.view["numbers"]
        ns["1"],ns["2"]=ns["2"],ns["1"]
        for i,(r,c) in enumerate(zip(rows,cols[-2:]),1):
            r["condition"] = c["id"] = "own-"+str(i)
            r["cells"]["ru1"]["all"]=[i]
            r["cells"]["ru1"]["history"]=[i]
            for show in r["cells"]["ru1"]["show"].values():
                show.update(dict.fromkeys(show,i))
        for entry in self.inputs:
            entry["to"] = [3-entry["to"][0]]
        self.assertIn("conditions in list order",str(table.faults(self.xs,self.data,*self.docs,{})))
        self.spoil(lambda d:d[0]["conditions"].reverse(),"conditions in list order")

    def test_omitted_unused_catalog_entries(self):
        self.good(launch(1))
        self.view["runtimes"]=self.view["runtimes"][1:2]
        self.view["conditions"]=self.view["conditions"][:1]
        self.assertEqual(table.faults(self.xs,self.data,*self.docs,{}),[])
        self.spoil(lambda d:d[0]["runtimes"].clear(),"known runtime",True)

    def test_median_of_many_unequal_batches(self):
        # Deliberately different sizes with symmetric integer pairs and a known centre.
        rng = random.Random(811)
        for runs in range(1,12):
            xs = []
            for i in range(runs):
                centre = 1000+10*i
                passes = [sample(centre+offset) for delta in range(1,i+3) for offset in (delta,-delta)]
                if i%2:
                    passes.append(sample(centre))
                extra = sample(4000,how="estimate")
                extra["values"][RATE].update(low=3900,high=4100)
                passes.extend([sample(1,counts=False),extra])
                rng.shuffle(passes)
                xs.append(launch(i+1,passes=passes))
            self.good(*xs)
            # One extra high pass moves each middle to the next value or halfway there.
            votes = [1000+10*i+(0.5 if i%2 else 1) for i in range(runs)]
            centre = (votes[runs//2]+votes[(runs-1)//2])/2      # of the ends too: the one estimate of a start is far above its middle
            expected = dict(low=centre, high=centre, v=centre,
                            how="estimate", runs=runs, passes=sum(2*(i+2)+i%2+1 for i in range(runs)))
            self.assertEqual(obj(self.docs)["values"][RATE],expected)
            self.spoil(lambda d:obj(d)["values"][RATE].update(v=1000),"shows v")

    def test_unequal_reply_lengths_only_block_total(self):
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",unit="ms",digits=0))
        self.good(timed(1,20,30,8),timed(2,50,50,100,rt=2))
        self.decision("open","replies of different length",m=TOTAL)
        self.decision("a")
        self.decision("b",m=FIRST)
        self.assertEqual(cell(self.view)["best"]["newest"],[FIRST])
        self.spoil(lambda d:cell(d[0])["best"]["newest"].append(TOTAL),"shows best")

    def test_unknown_names_with_only_measures(self):
        self.data={"measures": catalog()["measures"]}
        self.good(launch(1),launch(2,rt=2))
        self.assertEqual(set(obj(self.docs)["values"]),{RATE,TOTAL})
        self.decision("open","; ".join("The list "+k+" is missing" for k in
                                       ["machines","runtimes","facts","columns","widths"]))

    def test_forbidden_pair_does_not_veto(self):
        x = launch(1,col=2)
        x["passes"][0]["values"][RATE]=estimate(130,90,150)
        self.good(x,launch(2,rt=2),launch(3,rt=3,speed=70))
        self.decision("open","bit: 1 beside 2; an estimate that does not decide it",a=2,z=1)
        self.assertIn(RATE,cell(self.view,2)["best"]["newest"])
        self.spoil(lambda d:cell(d[0],2)["best"]["newest"].remove(RATE),"shows best")

    def test_width_allowance_on_low_measure(self):
        self.data["allowances"] = [limit("ru2",20,10,measure=TOTAL)]
        self.good(launch(1,ms=100),launch(2,rt=2,context=2048,ms=126))
        self.decision("same",m=TOTAL)
        self.good(launch(1,ms=116),launch(2,rt=2,context=2048,ms=100))
        self.decision("a",m=TOTAL)

    def test_complete_split_notes_and_same_day_warnings(self):
        self.opt["fastest_by"]="measure"
        self.good(launch(1,rel=2,ms=10,speed=2,notes=["shared","A"]),
                  launch(2,ms=50,speed=100,notes=["B","shared"]))
        self.chose(2,1,"fastest")
        self.words([dict(text="older release",measure=RATE)],"fastest")

    def test_representative_then_horizon(self):
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",unit="ms",digits=0))
        # A failed file cannot raise the lower median of the two remaining variants.
        self.good(timed(1,10,10,2),timed(2,200,100,50,mark=2),timed(3,500,5,60,mark=9),
                  *(timed(i,200,100,2,mark=2,set=str(i),start="2026-03-01T00:00:00Z") for i in range(4,7)))
        self.chose(1,2)
        self.chose(1,2,"fastest")

    def test_sparse_first_runtime_keeps_best_in_list_order(self):
        p = dict(counts=True,values={TOTAL:reading(50)})
        self.good(launch(1),launch(2,rt=2,passes=[p]),launch(3,rt=3))
        self.assertEqual(cell(self.view)["best"]["newest"],[RATE,TOTAL])
        self.spoil(lambda d:cell(d[0])["best"]["newest"].reverse(),"shows best")

    def test_reproducible_ragged_rows(self):
        rng = random.Random(11)
        for i in range(18):
            xs = []
            for j in range(12):
                p = sample(rng.randint(50,150),rng.randint(20,80))
                if rng.randrange(2):
                    p["values"].pop(rng.choice([RATE,TOTAL]))
                x = launch(j,rt=rng.randrange(1,5),day=rng.randrange(1,4),col=rng.randrange(1,4),
                           mark=rng.choice([1,2,5,9]),unit=rng.choice(["t","u",None]),passes=[p],
                           rel=rng.choice([None,1,2]),context=rng.choice([1024,2048,None]))
                xs.append(x)
            self.opt={"fastest_by":rng.choice(["time","measure"]),"across":rng.choice([[],["bits"]])}
            self.good(*xs)
            self.spoil(lambda d:d[2].pop(),"expected once in inputs",True)

    def test_left_out_set_text_order(self):
        self.data["sets"]=[dict(set="z"),dict(set="a")]
        self.good(launch(1,set="a",broken="Failed"),launch(2,set="z",broken="Failed"))
        self.assertEqual([x["source"] for x in self.view["left_out"]],["1.json","2.json"])
        self.spoil(lambda d:d[0]["left_out"].reverse(),"shows source")

    def test_ordered_mapping_keys(self):
        self.data["machines"]={"ma1":dict(label="Test",complete={"*":{"passes":3}})}
        self.data["widths"]={("ma1","pr1",RATE):dict(percent=10)}
        self.good(launch(1),launch(2,rt=2))
        self.words(["1 of 3 passes"])
        self.decision("open","too few runs")
        self.decision("open","too few runs; no width is known",m=TOTAL)

if __name__ == "__main__":
    unittest.main()
