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

    def test_an_unchecked_first_token_cannot_hide_a_faster_reply(self):
        self.data["runtimes"][1]["counted_apart"] = ["p","q"]
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",digits=0))
        self.data["asides"] = [aside("trial","Trial",["fastest"])]
        self.opt["fastest_by"] = "reply"
        other = launch(3,program="q",mark=4,speed=40,ms=300)
        other["passes"][0]["values"][FIRST] = reading(70)
        self.good(launch(1,rel=2,mark=4,speed=60,ms=200,asides=["trial"]),
                  launch(2,speed=90,ms=100,asides=["trial"]),other,launch(4,rt=2,speed=70))
        self.chose(3,1,m=FIRST)
        self.chose(2,1,"fastest")
        self.decision("b",a=4,z=2)

    def test_newest_keeps_history_even_when_limited_to_one_day(self):
        self.data["views"] = [dict(id="newest",label="Newest",one_day=True,pick="newest")]
        self.good(launch(1),launch(2,rt=2,rel=None,release=None))
        self.assertEqual(cell(self.view)["history"],[number(self.view)])
        self.spoil(lambda d:cell(d[0])["history"].clear(),"shows history")

    def test_unknown_unit_is_not_another_unit(self):
        self.data["machines"][0]["several"] = True
        self.good(launch(1),launch(2,rt=2),launch(3,unit=None,start="2026-03-01T02:00:00Z"))
        note = dict(text="newer that day on another unit: 100",measure=RATE)
        self.spoil(lambda d:cell(d[0])["beside"].update(day=[note]),"shows beside")

    def test_faster_older_release_must_say_how_few_passes(self):
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        self.data["measures"][0]["digits"] = 0
        other = sample()
        del other["values"][RATE]
        self.good(launch(1,rel=2,passes=[sample(10)]*2),launch(2,passes=[sample(20),other]))
        text = "older version faster: 20"
        self.words([dict(text=text+" (1 of 2 passes)",measure=RATE)])
        self.spoil(lambda d:cell(d[0])["beside"]["newest"][0].update(text=text),"shows beside")


class TimedAlone(Witness):
    def test_two_separate_plans_do_not_replace_a_shared_day(self):
        self.good(launch(1),launch(2,rt=2),launch(3,day=2,set="a",alone=True),
                  launch(4,rt=2,day=2,set="b",alone=True))
        self.assertEqual(self.view["rows"][0]["day"],"2026-03-01")
        self.chose(1,3,"day")
        self.chose(2,4,"day",rt=2)
        self.chose(3,1,"newest")

    def test_a_third_runtime_timed_alone_counts_and_can_win(self):
        self.good(launch(1),launch(2,rt=2),launch(3,rt=3,alone=True,speed=200),
                  launch(4,unit="v",start="2026-03-01T02:00:00Z"),launch(5,rt=2,unit="v"))
        self.chose(1,4,"day")
        self.assertEqual(shown(self.view,"day",rt=3),number(self.view,3))
        self.assertIn(RATE,cell(self.view,3)["best"]["day"])
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[3,3])

    def test_only_distinct_listed_runtimes_can_make_a_group(self):
        self.good(launch(1),launch(2,rt=2),launch(3,unit="v"),launch(4,unit="v",mark=2),
                  launch(5,rt=2,unit="v",alone=True),launch(6,rt=3,unit="v",alone=True),launch(7,rt=4,unit="v"))
        self.chose(1,3,"day")
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[2,3])

    def test_a_shared_day_holds_for_35_days(self):
        for day,want in (("2026-04-05","2026-03-01"),("2026-04-06","2026-04-06")):
            with self.subTest(day=day):
                later = dict(day=day,start=day+"T01:00:00Z",set=day)
                self.good(launch(1),launch(2,rt=2),launch(3) | later,launch(4,rt=2,alone=True) | later)
                self.assertEqual(self.view["rows"][0]["day"],want)

    def test_a_shared_day_with_a_machine_warning_holds_for_35_days(self):
        self.data["asides"] = [dict(aside("heat","Heat"),machine="ma1")]
        shared = [launch(rt,rt=rt,asides=["heat"]) for rt in (1,2,3)]
        for day,want,wrong in (("2026-04-05",1,4),("2026-04-06",4,1)):
            with self.subTest(day=day):
                later = dict(day=day,start=day+"T01:00:00Z")
                self.good(*shared,launch(4,alone=True,set="a") | later,launch(5,rt=2,alone=True,set="b") | later)
                self.assertEqual(self.view["rows"][0]["day"],obj(self.docs,want)["day"])
                self.spoil(lambda d:d[0]["rows"][0].update(day=obj(d,wrong)["day"]),"newest shared day")
                self.chose(want,wrong,"day")

    def test_without_a_shared_day_the_newest_pair_still_counts(self):
        self.good(launch(1),launch(2,rt=2,alone=True),launch(3,day=2,alone=True),
                  launch(4,rt=2,day=2,alone=True))
        self.chose(3,1,"day")

    def test_one_shared_launch_is_enough_for_a_number(self):
        self.good(launch(1,alone=True),launch(2),launch(3,rt=2),launch(4,day=2),
                  launch(5,rt=3,day=2,alone=True))
        self.assertEqual(number(self.view,1),number(self.view,2))
        self.chose(1,4,"day")
        self.assertEqual(cell(self.view,3)["why"]["day"],"Not measured that day")


class OlderTiming(Witness):
    def setUp(self):
        super().setUp()
        self.old = ["older way of measuring"]

    def test_only_a_number_timed_alone_remains_after_removing_the_older_timing(self):
        self.good(launch(1,rel=2),launch(2,rt=2),launch(3,day=2,asides=self.old),
                  launch(4,day=2,mark=2,alone=True),launch(5,rt=2,day=2))
        self.chose(1,4,"day")
        self.chose(2,5,"day",rt=2)

    def test_newest_keeps_the_older_timing_when_the_newer_unit_is_unknown(self):
        self.data["machines"][0]["several"] = True
        self.data["views"][0]["apart"] = ["unit"]
        self.good(launch(1,asides=self.old),launch(2,rt=2),launch(3,day=2,unit=None))
        self.chose(1,3)
        self.assertEqual(self.view["rows"][0]["day"],"2026-03-01")
        self.chose(1,3,"day")
        self.assertEqual(shown(self.view,"day",rt=2),number(self.view,2))

    def test_newest_minds_the_words_for_its_own_name(self):
        self.data["views"][0].update(id="latest",pick="newest",apart=["unit"])
        for label,day in ((self.old[0],None),("Older","2026-03-02")):
            self.data["asides"] = [aside(self.old[0],label,["latest"])]
            self.good(launch(1),launch(2,day=2,asides=self.old),launch(3,day=2,rt=2))
            self.chose(1,2,"latest")
            self.assertEqual(self.view["rows"][0]["day"],day)

    def test_same_file_and_program_leave_room_for_another_file(self):
        self.opt["orders"] = False
        a,b = ("sha256:" + digit*64 for digit in "12")
        self.data["files"] = [dict(id="file",mark=a,also=[b])]
        old = launch(1,rel=2,asides=self.old)
        current = launch(2,rel=3,program="q",day=2,unit="v")
        old["file"]["mark"],current["file"]["mark"] = a,b
        xs = old,current,launch(3,mark=2),launch(4,rt=2)
        self.good(*xs)
        self.chose(2,1)
        self.chose(3,1,"day")
        self.data["runtimes"][1]["counted_apart"] = ["p","q"]
        self.good(*xs)
        self.chose(2,1)
        self.chose(1,3,"day")

    def test_one_older_measure_in_newest_keeps_the_whole_runtime(self):
        self.data["runtimes"][1]["counted_apart"] = ["p","q"]
        self.data["asides"] = [aside(self.old[0],self.old[0],[])]
        self.good(launch(1,asides=self.old),launch(2,rel=2,day=2,ms=20),
                  launch(3,program="q",day=2,speed=150,asides=self.old),launch(4,rt=2))
        self.chose(2,3,m=TOTAL)
        self.chose(3,2)
        self.chose(1,2,"day")

    def test_one_day_view_alone(self):
        self.data["views"] = [dict(id="shared",label="Shared",pick="newest",one_day=True,apart=["unit","system"])]
        self.good(launch(1,rel=2,asides=self.old),launch(2,day=2),launch(3,rt=2))
        self.assertIsNone(self.view["rows"][0]["day"])
        self.assertFalse(cell(self.view)["history"])

    def test_failed_file_cannot_keep_a_day(self):
        xs = (launch(1,day=2,asides=self.old),launch(2,rel=2),
              launch(3,day=2,mark=9),launch(4,day=2,rt=2))
        self.good(*xs,launch(5,rt=2))
        self.assertEqual(self.view["rows"][0]["day"],"2026-03-01")
        self.chose(2,1,"day")
        self.good(*xs)
        self.assertIsNone(self.view["rows"][0]["day"])
        self.assertEqual(cell(self.view)["why"]["day"],"No day on which two runtimes were measured together")

    def test_only_usable_numbers_break_a_tie_between_units(self):
        xs = (launch(1,rel=2),launch(2,rt=2),launch(3,unit="v",start="2026-03-01T02:00:00Z"),
              launch(4,rt=2,unit="v"),launch(5,mark=9,start="2026-03-01T03:00:00Z"))
        for extra in ([],[launch(6,asides=self.old,start="2026-03-01T04:00:00Z")]):
            self.good(*xs,*extra)
            self.chose(3,1,"day")

    def test_an_older_number_outside_the_group_can_still_be_named(self):
        self.data["views"][-1]["against"] = "group"
        self.data["asides"] = [aside(self.old[0],self.old[0],["newest"])]
        self.data["machines"][0]["complete"] = {"*":{"passes":2}}
        other = sample()
        del other["values"][RATE]
        self.good(launch(1,asides=self.old,passes=[sample(140),other]),
                  launch(2,rel=2,passes=[sample(90)]*2),launch(3,rt=2,passes=[sample(110)]*2))
        self.assertIn(RATE,cell(self.view,2)["best"]["day"])
        self.assertFalse(any(p.get("strongest") and p["view"]=="day" for p in self.pairs))
        self.words([dict(text="older version faster: 140 (1 of 2 passes)",measure=RATE)],"day")

    def test_only_the_chosen_group_explains_the_empty_cell(self):
        elsewhere = "Measured that day on another unit or system build"
        for system,why in (("os","Timed in an older way that day"),("other",elsewhere)):
            with self.subTest(system=system):
                self.good(launch(1,asides=self.old,system=system),launch(2,rel=2,unit="v"),
                          launch(3,rt=2),launch(4,rt=3),launch(5,mark=9,system=system))
                self.assertEqual(cell(self.view)["why"].get("day"),why)
                self.assertFalse(cell(self.view)["show"]["day"])
                self.assertEqual(self.view["rows"][0]["coverage"],{"day":[2,3]})
                self.spoil(lambda d:cell(d[0])["why"].update(day="Not measured that day"),"shows why")


class OlderReply(Witness):
    def setUp(self):
        super().setUp()
        self.opt["fastest_by"] = "reply"
        self.old = "older way of measuring"
        self.reply = self.old + " the reply"
        self.why = "Timed in an older way that day"
        self.data["asides"] = [dict(aside(self.reply,self.old),alters=[RATE,TOTAL])]
        for m,better in (("prefill_tps","high"),(FIRST,"low"),("memory_mb","low")):
            self.data["measures"].append(dict(id=m,label=m,better=better,digits=0))
        p = sample()
        p["values"].update(prefill_tps=reading(500),ttft_ms=reading(20),memory_mb=reading(200))
        self.early = launch(1,asides=[self.reply],passes=[p])
        self.later = launch(2,day=2)
        self.peers = launch(3,rt=2),launch(4,rt=3)

    def test_same_day_keeps_the_prompt_first_token_and_memory(self):
        self.good(self.early,self.later,*self.peers)
        i = number(self.view)
        c = cell(self.view)
        self.assertEqual(c["show"]["day"],dict(prefill_tps=i,ttft_ms=i,memory_mb=i))
        self.assertEqual(c["why"]["day"],self.why)
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[3,3])
        self.assertEqual(set(obj(self.docs)["values"]),set(c["show"]["day"])|{RATE,TOTAL})
        self.words([self.old],"day")
        for v in ("newest","fastest"):
            self.chose(2,1,v)
        self.spoil(lambda d:cell(d[0])["show"]["day"].update({RATE:i}),"selection")
        self.spoil(lambda d:cell(d[0])["show"]["day"].pop("prefill_tps"),"selection")
        self.spoil(lambda d:cell(d[0])["why"].update(day="Not part of this measurement"),"shows why")
        self.spoil(lambda d:d[0]["rows"][0]["coverage"].update(day=[2,3]),"shows coverage")

    def test_both_words_in_one_number_leave_nothing(self):
        other = launch(5,asides=[self.old])
        self.good(self.early,other,*self.peers)
        self.words([self.old],"day")
        self.good(self.early,other,self.later,*self.peers)
        self.assertEqual(number(self.view,5),number(self.view))
        self.assertFalse(cell(self.view)["show"]["day"])
        self.assertEqual(cell(self.view)["why"]["day"],self.why)
        self.assertEqual(self.view["rows"][0]["coverage"]["day"],[2,3])

    def test_only_the_kept_values_decide_between_two_files(self):
        p = sample(200,10)
        p["values"]["prefill_tps"] = reading(300)
        other = launch(5,mark=2,asides=[self.reply],passes=[p])
        self.good(self.early,self.later,*self.peers,other,launch(6,mark=2,day=2))
        self.chose(1,5,"day","prefill_tps")

    def test_another_file_that_day_takes_the_whole_cell(self):
        self.good(self.early,self.later,*self.peers,launch(5,mark=2))
        self.assertEqual(cell(self.view)["show"]["day"],dict.fromkeys([RATE,TOTAL],number(self.view,5)))

    def test_a_slower_reply_is_not_called_faster_beside_the_prompt(self):
        self.good(self.early,launch(2,day=2,speed=80),launch(3,rt=2,speed=40),launch(4,rt=3,speed=40))
        self.words([self.old],"day")

    def test_kept_measures_do_not_make_a_day(self):
        self.good(self.early,self.later,self.peers[0])
        self.assertIsNone(self.view["rows"][0]["day"])
        self.assertFalse(cell(self.view)["show"]["day"])

    def test_only_a_total_that_was_measured_can_be_set_aside(self):
        p = self.early["passes"][0]
        del p["values"][TOTAL]
        for running,text in ((False,"Not part of this measurement"),
                             (True,"The app did not stop the engine, so there is no time to the end of the reply")):
            p["ran_on"] = running
            self.good(self.early,self.later,*self.peers)
            self.assertEqual(cell(self.view)["why"]["day"],{RATE:self.why,TOTAL:text})
            self.spoil(lambda d:cell(d[0])["why"]["day"].update({TOTAL:self.why}),"shows why")
        self.good(self.early,self.later,*self.peers,launch(5,rel=0,asides=[self.reply]))
        self.assertEqual(cell(self.view)["why"]["day"],self.why)


if __name__ == "__main__":
    unittest.main()
