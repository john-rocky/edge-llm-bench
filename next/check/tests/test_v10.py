"""Audit clean and modified tables against explicit expectations for selection and comparison."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from check.tests.test_table import launch, sample, cell, shown, number, reading
from check.tests.test_v5 import Witness, estimate, timed, obj, RATE, FIRST, TOTAL


def aside(key, label, views=("*",), compare=True):
    return dict(id=key,label=label,views=list(views),compare=compare)


class SelectionAndPrecision(Witness):
    def test_only_retained_compatible_representatives(self):
        # A accepts B. B would accept C, but A and C disagree.
        a = launch(1,day=3,ms=100,settings={"threads":4})
        b = launch(2,day=2,ms=5,settings={"seedMode":"fixed"})
        c = launch(3,day=1,ms=50,settings={"threads":8})
        self.good(a,b,c)
        self.chose(3,2)
        self.chose(3,1,"fastest")
        self.good(a,b)
        self.chose(1,2)
        self.chose(1,2,"fastest")

    def test_failure_has_no_fastest_or_best(self):
        for by in ("time","measure"):
            self.opt["fastest_by"] = by
            self.good(launch(1,mark=9,speed=300),launch(2,rt=2))
            c = cell(self.view)
            self.assertEqual(c["why"]["fastest"],"The only file failed the check of its answers")
            self.assertFalse(c["show"]["fastest"])
            self.assertFalse(c["best"])
            self.spoil(lambda d:cell(d[0])["why"].update(fastest="Not measured yet"),"shows why")
            self.spoil(lambda d:cell(d[0])["show"]["fastest"].update({RATE:number(d[0])}),"selection")
            self.spoil(lambda d:cell(d[0])["best"].update(newest=[RATE]),"shows best")
            self.decision("open","answers failed the check")

    def test_open_ends_and_reversed_rate(self):
        a = timed(1,10,20,3)
        a["passes"][0]["values"][RATE] = estimate(20,None,25)
        self.good(a,launch(2,rt=2,passes=[sample(30,80)|dict(reply_tokens=3)]))
        self.assertEqual(obj(self.docs)["values"][TOTAL],dict(v=110,low=90,high=None,how="estimate",
                                                             runs=1,passes=1,made=True))
        self.decision("a",m=TOTAL)
        self.decision("a")
        self.spoil(lambda d:obj(d)["values"][TOTAL].update(high=110),"shows high")
        b = timed(3,10,20,3)
        b["passes"][0]["values"][RATE] = estimate(20,15,None)
        self.good(a,b,launch(2,rt=2,passes=[sample(30,100)|dict(reply_tokens=3)]))
        for measure in (RATE,TOTAL):
            fields = {"v", "how", "runs", "passes", "low", "high"}
            self.assertEqual(set(obj(self.docs)["values"][measure]), fields | {"made"} if measure == TOTAL else fields)
            self.decision("open","an estimate that does not decide it",best="a",may=False,m=measure)
            self.spoil(lambda d:obj(d)["values"][measure].update(low=1),"shows low")
        self.good(b,launch(2,rt=2,passes=[sample(10,180)|dict(reply_tokens=3)]))
        self.decision("b")
        self.decision("b",m=TOTAL)

    def test_publication_precision_does_not_decide_pair(self):
        a = launch(1,speed=105.0000001,context=None,details={"build":"hidden"},source=["x","y"])
        a["passes"][0]["values"]["unlisted"] = reading(42)
        self.good(a,launch(2,rt=2,context=None))
        self.assertEqual(obj(self.docs)["values"][RATE]["v"],105)
        self.decision("b")
        self.assertEqual((obj(self.docs)["source"],obj(self.docs)["records"]),("x",2))
        self.spoil(lambda d:obj(d)["values"][RATE].update(v=105.0000001),"seven significant",True)
        self.spoil(lambda d:obj(d)["values"].update(unlisted=reading(42)),"shows measures")
        for k,v in dict(details={"build":"hidden"},sources=["x","y"],context=None,settings={},
                        notes=[],draft=None,known={},prompt="").items():
            self.assertNotIn(k,obj(self.docs))
            self.spoil(lambda d:obj(d).update({k:v}),"must omit",True)
        self.spoil(lambda d:obj(d).update(records=1),"shows records")
        self.spoil(lambda d:obj(d).update(source="y"),"shows source")

    def test_seven_digits_at_both_scales(self):
        self.good(launch(1,speed=0.0000123456789,ms=12345678.9))
        for m,want in ((RATE,.00001234568),(TOTAL,12345680)):
            for k in ("low","v","high"):
                self.assertEqual(obj(self.docs)["values"][m][k],want)
                self.spoil(lambda d:obj(d)["values"][m].update({k:round(want,6)} if m==RATE else {k:12345700}),
                           "shows "+k)

    def test_release_override_and_label(self):
        self.data["releases"] = [dict(runtime="ru1",release="abc",label="Bundle",day="2099-01-01",order=[90])]
        self.good(launch(1,rel=None,release="abc"), launch(2,rel=None,release="def",day=2))
        self.chose(1,2)
        self.assertEqual(obj(self.docs)["label"],"Bundle")
        self.assertEqual(obj(self.docs)["release"],"abc")
        self.spoil(lambda d:obj(d).update(release="Bundle"),"shows release")
        self.good(launch(1,rel=2,release="abc"),launch(2,rel=5))
        self.chose(1,2)

    def test_whole_draft_and_descriptive_fields(self):
        draft = dict(name="D",mark="d",mode="on",most=3)
        a = launch(1,day=2,draft=draft,ms=80,prompt="new",details={"code":"a"})
        for change in (dict(mode="adaptive"),dict(most=4),dict(mark="e")):
            self.good(a,launch(2,draft=draft|change,ms=10))
            self.chose(2,1)
            self.spoil(lambda d:obj(d)["draft"].update(change),"shows draft")
        self.good(a,launch(2,day=2,draft=draft,prompt="other",details={"code":"b"}))
        self.assertEqual(len(self.view["numbers"]),1)
        self.spoil(lambda d:obj(d).update(prompt="other"),"shows prompt")
        self.spoil(lambda d:obj(d).update(runs=1),"shows runs")
        self.good(a,launch(2,draft=draft,ms=10,prompt="different"))
        self.chose(1,2)

    def test_failed_latest_with_other_release(self):
        self.good(launch(1,rel=2,mark=9,ms=1),launch(2,rel=1,ms=80))
        self.chose(2,1)
        self.chose(2,1,"fastest")
        self.words(["older release","a newer release is not shown: its file failed the check of its answers"])

    def test_task_is_last_and_least_is_strict(self):
        common = dict(machine="ma1",processor="pr1",measure=FIRST,task="*",percent=5)
        self.data["measures"].append(dict(id=FIRST,label="Delay",unit="ms",better="low",digits=0))
        self.data["widths"] = [common, common|dict(task="ta1",least=10),
                               common|dict(measure="*",task="ta1",least=100)]
        near = "open","the first tokens are 10 ms or less apart","a"       # the mark goes by the percent alone
        for x,y,order in ((110,100,near),(110.0000001,100,("a",)),(315,300,("same",)),(316,300,("a",))):
            self.good(timed(1,x,30,10),timed(2,y,30,10,rt=2))
            self.decision(*order,m=FIRST)
        self.good(timed(1,110,30,10,task="other"),timed(2,100,30,10,rt=2,task="other"))
        self.decision("a",m=FIRST)

    def test_three_reply_conditions(self):
        self.data["facts"].append(dict(id="reply",label="Reply",apart=True,usual="later"))
        replies = ("first","after start-up","later")
        for r in replies[:2]:
            self.data["columns"].append(dict(id=r,label=r,when={"bits":"1","reply":r}))
        self.good(*(launch(i,conditions={"bits":"1","reply":r}) for i,r in enumerate(replies,1)))
        self.assertEqual([r["condition"] for r in self.view["rows"]],["co1","first","after start-up"])
        self.spoil(lambda d:d[0]["rows"].pop(),"rows in list order")
        self.spoil(lambda d:obj(d,2)["conditions"].update(reply="first"),"shows conditions")

    def test_union_labels_barrier_and_order(self):
        self.data["asides"] = [aside("z","Z",(),False),aside("x","X",("day",),False)]
        self.good(launch(1,asides=["x","unknown"],mark=9),launch(2,asides=["z","x"],mark=9),
                  launch(3,rt=2,asides=["x"]))
        self.words(["answers failed the check","Z","X","unknown"])
        self.decision("open","answers failed the check; Z; X")
        self.decision("open","answers failed the check; Z; X",v="day")
        self.good(launch(1,asides=["unknown"]),launch(2,rt=2))
        self.decision("same")
        self.words(["unknown"])

    def test_inactive_word_allows_newer_representative(self):
        self.data["asides"] = [aside("x","Trial",())]
        a = launch(1,day=2,ms=10,asides=["x"])
        self.good(a,launch(2,ms=90))
        self.chose(1,2)
        self.chose(1,2,"fastest")
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        a["passes"] *= 2
        self.good(a,launch(2,ms=90))
        self.chose(1,2)
        self.words(["Trial"])

    def test_unknown_without_list_and_view_specific(self):
        a,b = launch(1,ms=5,asides=["x"]),launch(2,ms=100,mark=2)
        self.good(a,b)
        self.chose(2,1)
        self.chose(2,1,"fastest")
        self.data["asides"] = [aside("x","Trial",("newest",))]
        self.good(a,b,launch(3,rt=2))
        self.chose(2,1)
        self.chose(1,2,"fastest")
        self.chose(1,2,"day")
        self.words(["Trial"],"fastest")
        self.decision("same",v="day")

    def test_one_group_and_distinct_absence_reasons(self):
        self.good(launch(1),launch(2,rt=2),launch(3,rt=3,system="other"),launch(4,rt=4,day=2))
        self.assertEqual(self.view["rows"][0]["coverage"],{"day":[2,3]})
        for rt,reason in [(3,"Measured that day on another unit or system build"),(4,"Not measured that day")]:
            self.assertFalse(cell(self.view,rt)["show"]["day"])
            self.assertEqual(cell(self.view,rt)["why"]["day"],reason)
            self.spoil(lambda d:cell(d[0],rt)["why"].update(day="Not measured yet"),"shows why")
            self.spoil(lambda d:cell(d[0],rt)["show"]["day"].update({RATE:number(d[0],rt)}),"selection")
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(day=[3,4]),"coverage")

    def test_pool_includes_unchecked_newest_before_demotion(self):
        self.data["asides"] = [aside("trial","Trial",("fastest",))]
        latest = launch(1,rel=3,ms=1,mark=4,asides=["trial"])
        checked = launch(2,rel=1,ms=50)
        self.good(latest,checked,launch(3,rel=2,mark=2,ms=2,asides=["trial"]))
        self.chose(1,2)
        # The newest pick takes part whatever its words are. An older number with such a word does not.
        self.chose(1,2,"fastest")
        self.chose(1,3,"fastest")
        latest["passes"] = [sample(100,60)]
        self.good(latest,checked,launch(3,rel=2,mark=2,ms=2,asides=["trial"]))
        self.chose(2,1,"fastest")
        self.chose(2,3,"fastest")
        latest["passes"] = [sample(100,1)]
        checked["asides"] = ["trial"]
        self.good(latest,checked)
        self.chose(1,2,"fastest")
        self.words(["answers not checked","Trial"],"fastest")

    def test_highest_only_and_single_shortfall(self):
        self.data["machines"][0]["complete"] = {"*":{"launches":2,"passes":3}}
        def full(i,rel,ms):
            return [launch(i,rel=rel,passes=[sample(ms=ms)]*2),launch(i+1,rel=rel,ms=ms)]
        self.good(*full(1,1,5),*full(3,2,50),launch(5,rel=3))
        self.chose(1,3,"fastest")
        self.words(["older release","a newer release has no complete set yet"],"fastest")
        self.good(launch(1,asides=["x"]),launch(2,rel=2))
        self.words(["1 of 2 runs"])
        self.good(launch(1),launch(2))
        self.words(["2 of 3 passes"])

    def test_day_across_columns(self):
        self.opt["across"]=["bits"]
        self.good(launch(1),launch(2,rt=2),launch(3,col=2,day=2),launch(4,col=2,rt=2,day=2))
        self.decision("open","another day",a=2,z=3,v="day")
        self.decision("open","another day",a=4,z=1,v="day")
        self.decision("same",a=2,z=3)


if __name__ == "__main__":
    unittest.main()
