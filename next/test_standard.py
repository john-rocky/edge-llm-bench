"""Standards follow the completed comparisons, including the ones the page no longer shows."""
import copy, json
import os
import shutil
import subprocess
import sys
import unittest
from argparse import Namespace
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import add, read_lists, releases, standard, test_watch, test_week, watch, week

HERE = Path(__file__).resolve().parent

class History(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"lists"
        self.root.mkdir()
        self.mine = self.root.parent/"mine"
        self.path = self.root/"standards.jsonl"
        self.start = dict(runtime="rt",machine="kind:Mac",release="v1")
        self.write("runtimes",dict(id="rt",label="Engine",kinds=["fruit"],runner="matrix",releases="github:test/rt"))
        self.write("releases",*(dict(runtime="rt",release=str(n),order=[n]) for n in (1,2,3)))
        self.write("machines",dict(id="desk",label="Desk",kind="Mac"))
        self.write("processors",dict(id="gpu",label="GPU"))

    def write(self,name,*lines):
        (self.root/(name+".jsonl")).write_text("".join(json.dumps(r)+"\n" for r in lines))

    def test_add_from_package(self):
        self.write("standards", self.start)
        check = """
from next import read_lists, standard
from pathlib import Path
import sys
book = read_lists.read(Path(sys.argv[1]))
standard.add(book, dict(runtime="rt",machine="kind:Mac",release="v2",since="2027-01-03"), dry=True)
"""
        subprocess.run([sys.executable, "-c", check, self.root], cwd=HERE.parent, check=True)

    def test_effective_line(self):
        """These are the selections made by the original reader on the same files."""
        base = self.start
        exact = dict(base,machine="desk",release="v2")
        gpu = dict(base,processor="gpu",release="v3")
        move = dict(base,since="2027-01-03",release="v2")
        back = dict(base,since="2027-01-04")
        mine = dict(base,release="v3")
        self.mine.mkdir()
        for shared,personal,day,cpu,want in (
                ([],[],1,"cpu",None),
                ([base],[],1,"cpu",base),
                ([base,exact],[],1,"cpu",exact),
                ([base,move,back],[],2,"cpu",base),
                ([base,move,back],[],3,"cpu",move),
                ([base,move,back],[],4,"cpu",back),
                ([base,gpu],[],1,"cpu",base),
                ([base,gpu],[],1,"gpu",gpu),
                ([base,move,exact],[mine],4,"cpu",mine)):
            with self.subTest(want=want,day=day,cpu=cpu):
                if shared: self.write("standards",*shared)
                if personal: (self.mine/self.path.name).write_text(json.dumps(mine)+"\n")
                book = read_lists.read(self.root,self.mine)
                self.assertEqual(want,standard.for_place(book,"rt","desk",f"2027-01-0{day}",cpu))

    def test_dates_and_places(self):
        start = self.start
        lines = [start,dict(start,release="v3",since="2027-01-04"),
                 dict(start,machine="desk",release="v2"),dict(start,processor="gpu",release="v2"),
                 dict(start,program="fruit",release="v3"),dict(start,since="2027-01-06")]
        for line in lines: standard.add(read_lists.read(self.root),line)
        book = read_lists.read(self.root)
        self.assertEqual(lines,list(book["standards"].values()))
        def get(day="2027-01-04",machine="other",**kw):
            return standard.for_place(book,"rt",machine,day,kind="Mac",**kw)
        self.assertEqual(start,get("2027-01-03"))
        self.assertEqual(lines[1],get())
        self.assertEqual(lines[2],get(machine="desk"))
        self.assertEqual(lines[3],get(processor="gpu"))
        self.assertEqual(lines[4],get(program="fruit"))
        self.assertEqual(lines[5],get("2027-01-06"))
        self.assertIsNone(standard.for_place(book,"rt","phone","2027-01-04",kind="iPhone"))
        for hour,day in ((0,"2027-01-04"),(23,"2027-01-04")):
            self.assertEqual(day,standard.day(datetime(2027,1,4,hour)))

    def test_bad_line(self):
        start = self.start
        self.path.write_bytes(b"# keep me\r\n"+json.dumps(start).encode())
        prefix = self.path.read_bytes()
        new = dict(start,release="v2",since="2027-01-04")
        standard.add(read_lists.read(self.root),new)
        self.assertTrue(self.path.read_bytes().startswith(prefix+b"\n"))
        before = self.path.read_bytes()
        for change in (dict(runtime="other"),dict(machine="mac"),dict(machine="desk"),
                       dict(since="2026-02-29"),dict(since=None),dict(release="v3"),dict(release=None),dict(out=True)):
            with self.subTest(change=change),self.assertRaises(ValueError):
                standard.add(read_lists.read(self.root),dict(new,**change))
        with self.assertRaises(ValueError): standard.add(read_lists.read(self.root),start)
        with self.assertRaises(ValueError): add.remove(Namespace(name="standards",id="rt"),self.root,read_lists.read(self.root))
        self.assertEqual(before,self.path.read_bytes())
        self.write("standards",start,new,dict(new,release="v3"))
        book = read_lists.read(self.root)
        self.assertFalse(book.faults)
        with self.assertRaisesRegex(ValueError,"standards.jsonl:3: two standards"):
            standard.for_place(book,"rt","desk","2027-01-05")

    def test_shared_move_with_a_future_line(self):
        later = dict(self.start,release="v3",since="2027-01-08")
        self.write("standards",self.start,later)
        book = read_lists.read(self.root,self.mine)
        selected = standard.for_place(book,"rt","desk","2027-01-04")
        standard.advance(book,selected,"v2","2027-01-04")
        book = read_lists.read(self.root)
        self.assertEqual([self.start,later,dict(self.start,release="v2",since="2027-01-04")],list(book["standards"].values()))
        self.assertEqual(later,standard.for_place(book,"rt","desk","2027-01-08"))
        self.assertFalse((self.mine/self.path.name).exists())

    def test_publisher(self):
        row = dict(self.start,release="v999")
        with patch.object(releases,"named",return_value=None) as named:
            with self.assertRaisesRegex(ValueError,"unknown release"):
                standard.add(read_lists.read(self.root),row)
            named.return_value = releases.describe("v999")
            standard.add(read_lists.read(self.root),row)
            self.assertEqual([row],list(read_lists.read(self.root)["standards"].values()))
            self.assertEqual(2,named.call_count)

    def test_personal_mac_and_append(self):
        self.write("standards",self.start,dict(self.start,since="2027-01-02",release="v2"))
        before = self.path.read_bytes()
        with patch.dict(os.environ,BENCH_MINE=str(self.mine)),patch.object(read_lists,"_HERE",self.root.parent):
            mine = dict(self.start,release="v3")
            standard.add(read_lists.read(),mine)
            book = read_lists.read()
            chosen = standard.for_place(book,"rt","desk","2027-01-03")
            self.assertEqual(mine,chosen)
            standard.advance(book,chosen,"v2","2027-01-03")
            self.assertEqual(before,self.path.read_bytes())
            self.assertEqual([mine,dict(mine,release="v2",since="2027-01-03")],
                             list(map(json.loads,(self.mine/self.path.name).read_bytes().splitlines())))
            with self.assertRaisesRegex(ValueError,"changed"):
                standard.advance(book,chosen,"v1","2027-01-04")

    def test_scoped_jobs(self):
        gpu = dict(self.start,processor="gpu",program="engine")
        for bad in (False,True):
            self.write("standards",gpu,*([gpu] if bad else []))
            book = read_lists.read(self.root)
            book["runtimes"]["rt"].update(programs={"mac-arm64":dict(program="engine")},processors=dict(cpu=[],gpu=[]))
            args = Namespace(on=None,processor=None,runtime=None)
            errors = []
            with patch("places.Here.facts",return_value=dict(machine="desk")):
                jobs = list(week.work(book,"mac-arm64",args,defaultdict(list),errors))
            self.assertEqual(bad,bool(errors))
            self.assertEqual([(None,["cpu"])] + ([] if bad else [(gpu,["gpu"])]),
                             [(line,cpus) for _,_,line,cpus in jobs])

class Verdict(unittest.TestCase):
    def setUp(self):
        self.rows,self.orders,self.scores = [],[],{}
        self.book = dict(runtimes={"rt":{}},ways={},swings={"here":dict(use="place",measure=test_watch.SPEED,
            task="long",machine="box",processor="gpu",runtime="rt",percent=5)},standards={})
        for host in ("box","other"):
            row = dict(runtime="rt",machine=host,release="v1")
            self.book["standards"][read_lists.key_of("standards",row)] = row

    def night(self,day,speed=100,new=2,host="box",turns=True):
        sid = "set"+str(len(self.rows)//2)
        self.scores[sid] = dict(start=datetime(2026,11,day,14,tzinfo=timezone.utc),recorded=day)
        self.rows.extend([[1,100,dict(day=day,set=sid,guest=True)],[new,speed,dict(day=day,set=sid)]])
        ask = dict(file="fruit",file_mark="X",processor="gpu",model="main",task="task",settings={})
        wanted = dict(machine=host,base=[],rows=[dict(id=str(n),group="g",asked=dict(ask,release=f"v{n}")) for n in (1,new)])
        order = dict(wanted=wanted,cause=dict(runtime="rt",old="v1",new=f"v{new}",rank=[new]),
                     debt=dict(g=dict(state="done",by=sid)))
        if not turns: self.rows[-2][2]["block"] = True
        self.orders.append(order)
        return order

    def decide(self,host="box",again=False,**kw):
        view = test_watch.fixture(self.rows,spread=None)
        view["rows"][0]["machine"] = host
        for n in view["numbers"].values():
            n["values"] = {test_watch.SPEED:dict(v=n["watch"]["launches"][0]["values"][test_watch.SPEED])}
        report = watch.watch(view,self.book)
        if again:
            report["again"].append(dict(new=2,olds={test_watch.SPEED:1},row="main",runtime="rt"))
            for p in report["pairs"]:
                if p["new"]==2 and again!="only from day to day": p["call"] = "open"
        return standard.judge(self.book,standard.for_place(self.book,"rt",host,"2027-01-01"),self.orders,self.scores,view,report,**kw)

    def test_builds_to_choose_from(self):
        """Two builds that one machine can choose from are two programs. Their speeds do not judge a release."""
        original = test_watch.fixture
        for day in (1,2):
            for r in self.night(day)["wanted"]["rows"]: r["asked"]["settings"] = dict(build="vulkan")
        for build,winner in (("vulkan","v2"),("cuda",None)):
            def fixture(rows,**kw):
                view = original(rows,**kw)
                for n in view["numbers"].values(): n["settings"] = dict(build="vulkan" if n["release"]=="v1" else build)
                return view
            with self.subTest(build=build), patch.object(test_watch,"fixture",fixture):
                self.assertEqual(winner,self.decide()[0])

    def test_sitting_times(self):
        self.night(5)
        self.night(6)
        start = datetime(2026,11,6,11,55,tzinfo=timezone.utc)
        six = timedelta(hours=6)
        for gap,winner in ((timedelta(minutes=25),None),(six-timedelta(microseconds=1),None),
                           (six,"v2"),(-six,None)):
            with self.subTest(gap=gap):
                self.scores = dict(set0=dict(start=start),set1=dict(start=start+gap))
                self.assertEqual(winner,self.decide()[0])
        for scores in ({},dict(set1=dict(start=start+six)),dict(set0=dict(start=start))):
            self.scores = scores
            self.assertIsNone(self.decide()[0])

    def test_elapsed_time_across_clock_changes(self):
        from zoneinfo import ZoneInfo
        self.night(5)
        self.night(6)
        for month,day,hour in ((3,8,7),(11,1,5)):
            midnight = datetime(2026,month,day,tzinfo=ZoneInfo("America/Los_Angeles"))
            for minute,winner in ((-1,None),(1,"v2")):
                later = midnight+timedelta(hours=hour,minutes=minute)
                self.scores = dict(set0=dict(start=midnight),set1=dict(start=later))
                self.assertEqual(winner,self.decide()[0])
                self.assertEqual(winner is None,standard.too_soon(self.orders[:1],self.scores,later))

    def test_two_runs_that_agree(self):
        """At 130 and then at 110 against 100 the release waits for a third run. Each run is set beside the last one 6 hours before it."""
        self.night(5,130)
        self.night(6,110)
        winner,why = self.decide()
        self.assertIsNone(winner)
        self.assertIn("two runs that do not agree on",why)
        self.night(7,112)
        self.assertEqual("v2",self.decide()[0])
        self.night(8,140)
        self.assertEqual("v2",self.decide()[0])

    def test_two_runs_each_within_its_width(self):
        """At 104 and then at 96 against 100 both runs stand within 5%. They need no third run."""
        for day,speed in ((5,104),(6,96)): self.night(day,speed)
        self.assertEqual("v2",self.decide()[0])

    def test_four_good_runs_decide(self):
        for day,speed in ((5,130),(6,110),(7,150)): self.night(day,speed)
        self.assertIsNone(self.decide()[0])
        self.night(8,125)
        self.assertEqual("v2",self.decide()[0])
        # A slowdown starts the count again.
        self.night(9,80)
        self.night(10,130)
        self.night(11,110)
        self.assertIsNone(self.decide()[0])

    def test_width_of_this_place(self):
        self.night(5,90)
        self.night(6)
        original = watch.watch
        def open_call(*args):
            report = original(*args)
            for p in report["pairs"]: p["call"] = "open"
            return dict(report,changes=[],again=[])
        with patch.object(watch,"watch",open_call):
            for percent,winner in ((10,None),(12,"v2")):
                self.book["widths"] = {("box","gpu",test_watch.SPEED,"task"):dict(percent=percent)}
                self.assertEqual(winner,self.decide()[0])

    def test_two_nights_in_turns(self):
        self.night(5)
        self.assertIn("one more run",self.decide()[1])
        self.night(5)
        self.assertIsNone(self.decide()[0])
        self.night(6)
        self.assertEqual("v2",self.decide()[0])
        self.assertIn("again",self.decide(again=True)[1])
        self.night(7,turns=False)
        self.assertIn("not in turns",self.decide()[1])

    def test_a_doubt_stays_with_its_run(self):
        """The page asks no longer once the older release was measured again. The doubtful run is still no good run."""
        for day in (5,6): self.night(day)
        for score in self.scores.values(): score["checks"] = {}
        self.assertIsNone(self.decide(again=True)[0])
        self.assertIsNone(self.decide()[0])
        self.night(7)
        self.assertEqual("v2",self.decide()[0])

    def test_faster_with_a_wide_spread(self):
        """The page asks for another run when the launches lie far apart. Only a newer release that was not faster has to wait for it."""
        for first,winner in ((120,"v2"),(97,None)):
            with self.subTest(first=first):
                self.setUp()
                self.night(5,first)
                self.night(6,first)
                self.assertEqual(winner,self.decide(again=True)[0])

    def test_a_slower_day_of_the_machine(self):
        """The older release was faster on another day. In turns with it on the same day the newer one kept up, so the run is good."""
        for day in (5,6): self.night(day)
        self.assertIsNone(self.decide(again=True)[0])
        for score in self.scores.values(): score["checks"] = {}
        self.assertEqual("v2",self.decide(again="only from day to day")[0])

    def test_a_prompt_too_short_for_a_speed(self):
        """Reading 19 tokens takes longer in some runs, with either release. The replies decide there. The same loss on a long prompt counts."""
        words = read_lists.read(HERE/"lists")["asides"][standard.SHORT]
        self.assertEqual((["prefill_tps"],{"below":100}),(words["measures"],words["when"]["passes.prompt_tokens"]))
        for day in (5,6): self.night(day)
        line = standard.for_place(self.book,"rt","box","2027-01-01")
        for short,asked,winner,word in ((True,False,"v2",None),(True,True,"v2",None),(False,False,None,"slower on"),(False,True,None,"one more run")):
            with self.subTest(short=short,asked=asked):
                view = test_watch.fixture(self.rows,spread=None)
                for n in view["numbers"].values():
                    speed = 70 if n["release"]=="v2" and n["session"]=="set0" and (short or not asked) else 100
                    for one in n["watch"]["launches"]: one["values"][test_watch.PROMPT] = speed
                    n["watch"]["complete"][test_watch.PROMPT] = True
                    n.update(values={test_watch.SPEED:dict(v=100),test_watch.PROMPT:dict(v=speed)},asides=[standard.SHORT]*short)
                report = watch.watch(view,self.book)
                self.assertIn(test_watch.PROMPT,{p["measure"] for p in report["pairs"]})
                if asked:
                    report["again"].append(dict(new=2,olds={test_watch.PROMPT:1},row="main",runtime="rt"))
                    for p in report["pairs"]:
                        if p["new"]==2 and p["measure"]==test_watch.PROMPT: p["call"] = "open"
                new,why = standard.judge(self.book,line,self.orders,self.scores,view,report)
                self.assertEqual(winner,new)
                self.assertIn(word or "",why or "")

    def test_another_program_beside_one_release(self):
        """It can hide a loss of the newer release, or look like one. Neither run counts. The opposite results stand, and so does a program beside both."""
        word = "another program used the GPU"
        self.book["asides"] = read_lists.read(HERE/"lists")["asides"]
        self.assertLessEqual(standard.COMPANY,self.book["asides"].keys())
        for day in (5,6): self.night(day)
        line = standard.for_place(self.book,"rt","box","2027-01-01")
        for beside,speed,winner,why in ((("v1",),100,None,"another program ran beside one"),(("v2",),80,None,"another program ran beside one"),
                (("v1",),80,None,"slower on"),(("v2",),100,"v2",""),(("v1","v2"),100,"v2",""),(("v1","v2"),80,None,"slower on")):
            with self.subTest(beside=beside,speed=speed):
                view = test_watch.fixture(self.rows,spread=None)
                for n in view["numbers"].values():
                    last = n["session"]==self.orders[-1]["debt"]["g"]["by"]
                    v = speed if last and n["release"]=="v2" else 100
                    for one in n["watch"]["launches"]: one["values"][test_watch.SPEED] = v
                    n.update(values={test_watch.SPEED:dict(v=v)},asides=[word]*(last and n["release"] in beside))
                for s in self.scores.values(): s.pop("checks",None)
                new,said = standard.judge(self.book,line,self.orders,self.scores,view,watch.watch(view,self.book))
                self.assertEqual(winner,new,said)
                self.assertIn(why,said or "")

    def test_a_good_run_after_a_loss_is_not_called_slow(self):
        self.night(5,80)
        self.assertTrue(self.decide()[1].split(": ",1)[1].startswith("slower on main"),self.decide()[1])
        self.night(6)
        self.assertIn("one more run. An earlier one was slower on main",self.decide()[1])
        self.night(7)
        self.assertEqual("v2",self.decide()[0])

    def test_loss_of_another_processor(self):
        self.night(5,80)
        lost = self.orders.pop()["debt"]["g"]["by"]
        for day in (4,6):
            order = self.night(day)
            self.scores["later"+str(day)] = self.scores.pop(order["debt"]["g"]["by"])
            order["debt"]["g"]["by"] = by = "later"+str(day)
            for r in self.rows[-2:]: r[2]["set"] = by
        processor = self.orders[0]["wanted"]["rows"][0]["asked"]["processor"]
        self.assertIn("slower",self.decide(past={lost},cpus=(processor,))[1])
        self.assertEqual("v2",self.decide(past={lost},cpus=("other",))[0])

    def test_loss_of_a_hidden_program(self):
        class Overlay(dict):
            _optional = {"other":dict(runtime="rt",optional=True)}
        self.book = Overlay(self.book)
        for day in (4,5): self.night(day)
        self.night(6,80)
        lost = self.orders.pop()["debt"]["g"]["by"]
        fixture = test_watch.fixture
        def hidden(*args,**kw):
            view = fixture(*args,**kw)
            for n in view["numbers"].values():
                if n["session"]==lost: n["program"] = "other"
            return view
        self.assertIn("slower",self.decide(past={lost})[1])
        with patch.object(test_watch,"fixture",hidden):
            self.assertEqual("v2",self.decide(past={lost})[0])

    def test_optional_release_order(self):
        self.book["runtimes"]["other"] = dict(id="other",runtime="rt",optional=True)
        self.book["releases"] = {("rt","v2"):dict(order=None)}
        for day in (5,6): self.night(day)["cause"]["runtime"] = "other"
        with patch.object(standard,"comparison",return_value=(1,None)):
            self.assertEqual("v2",self.decide(name="other")[0])
            self.book["releases"]["other","v2"] = dict(order=None)
            self.assertIsNone(self.decide(name="other")[0])

    def test_withdrawn_rank(self):
        for day in (5,6): self.night(day)
        line = dict(label="test build")
        self.book["releases"] = {("rt","v2"):line}
        self.assertEqual("v2",self.decide()[0])
        line["order"] = None
        self.assertIsNone(self.decide()[0])
        self.book["releases"] = {("rt","2"):line}       # the same release, written another way
        self.assertIsNone(self.decide()[0])

    def test_pinned_dates(self):
        self.book["releases"] = {("rt","v1"):dict(order=None)}
        self.book["packages"] = {("rt",tag):dict(state="pinned",day=day)
                                 for tag,day in (("v1","2026-10-07"),("v2","2026-10-08"))}
        new = releases.describe("v2","2026-10-08")._replace(state="pinned")
        rank = week.place(self.book,"rt","v2")
        self.assertEqual(week.release_order(self.book,"rt",new),list(rank))
        old = releases.describe("v1","2026-10-07")._replace(state="pinned")      # no order of its own: its day is its place
        self.assertEqual(week.release_order(self.book,"rt",old),list(week.place(self.book,"rt","v1")))
        for day in (5,6): self.night(day)["cause"]["rank"] = list(rank)
        self.assertEqual("v2",self.decide()[0])
        for order in self.orders: order["cause"]["rank"] = [2]      # as it was written before the dates counted
        self.assertEqual("v2",self.decide()[0])
        self.book["releases"]["rt","v2"] = dict(order=None)          # as the shipped list writes a pinned release
        self.assertEqual("v2",self.decide()[0])

    def test_only_a_compared_speed_counts(self):
        self.night(5)
        self.night(6)
        line = standard.for_place(self.book,"rt","box")
        for m in ("memory_mb","memory_steady_mb","ttft_ms","total_ms","prefill_tps","decode_tps"):
            with self.subTest(measure=m):
                speed = m in ("prefill_tps","decode_tps")
                self.book["watched"] = {"one":dict(next(test_watch.watched()),measures=[m])}
                view = test_watch.fixture(self.rows,measure=m,spread=None)
                view["measures"] = [dict(id=m,better="high" if speed else "low")]
                for n in view["numbers"].values(): n["values"] = {m:dict(v=100)}
                report = watch.watch(view,self.book)
                self.assertEqual({m},{p["measure"] for p in report["pairs"]})
                new,why = standard.judge(self.book,line,self.orders,self.scores,view,report)
                self.assertEqual("v2" if speed else None,new)
                if not speed: self.assertIn("missing numbers",why)

    def test_more_memory(self):
        """A release that needs more memory becomes the standard. Neither its reading, its change nor a request for it holds the release back."""
        self.night(5)
        self.night(6)
        real = watch.watch
        def report(view,book,call="small",changed=False,asked=()):
            found = real(view,book)
            speeds = list(found["pairs"])
            for n in view["numbers"].values():
                n["values"].update({m:dict(v=100 if n["release"]=="v1" else 130) for m in ("memory_mb","memory_steady_mb")})
            for m in ("memory_mb","memory_steady_mb"):
                found["pairs"] += [dict(p,measure=m,in_turns=False,call=call) for p in speeds]
                if changed: found["changes"] = found["changes"]+[dict(measure=m,way="slower",to=p["new"]) for p in speeds]
            if asked:
                found["again"].append(dict(new=2,olds={m:1 for m in asked},row="main",runtime="rt"))
                for p in speeds: p["call"] = "open"
            return found
        for why,said in (("a slower pair",dict(call="slower")),("a change",dict(changed=True)),("both",dict(call="slower",changed=True)),
                         ("asked again",dict(asked=["memory_mb","memory_steady_mb"]))):
            with self.subTest(why), patch.object(watch,"watch",lambda *a: report(*a,**said)): self.assertEqual("v2",self.decide()[0])
        # The same request for a speed still asks for another run.
        with patch.object(watch,"watch",lambda *a: report(*a,asked=["memory_mb",test_watch.SPEED])): self.assertIsNone(self.decide()[0])
        self.assertIn("watch asks again",self.orders[0]["excluded"])

    def test_the_words_for_memory(self):
        change = dict(runtime="rt",percent=3.1,facts=dict(release=["v1","v2"]))
        for way,m,words in (("slower","memory_mb","rt needs 3 percent more memory, memory_mb: v1, v2"),
                            ("faster","memory_steady_mb","rt needs 3 percent less memory, memory_steady_mb: v1, v2"),
                            ("slower","decode_tps","rt slower by 3 percent, decode_tps: v1, v2")):
            self.assertEqual(words,week.sentence(dict(change,way=way,measure=m)))

    def test_a_missing_memory_reading(self):
        self.night(5)
        self.night(6)
        real = watch.watch
        def report(view,book,call="small"):
            found = real(view,book)
            found["pairs"] += [dict(p,measure="memory_mb",in_turns=False,call=call) for p in found["pairs"]]
            for n in view["numbers"].values(): n["values"]["memory_mb"] = dict(v=1)
            return found
        with patch.object(watch,"watch",report): self.assertEqual("v2",self.decide()[0])
        def memory(*a):
            found = report(*a)
            return dict(found,pairs=[p for p in found["pairs"] if p["measure"]=="memory_mb"])
        with patch.object(watch,"watch",memory): self.assertIn("missing numbers on main",self.decide()[1])
        # Every launch has its memory and the older release only estimates its speed: nobody compared a speed.
        def turns(*a):
            found = memory(*a)
            return dict(found,pairs=[dict(p,in_turns=True) for p in found["pairs"]])
        with patch.object(watch,"watch",turns): self.assertIn("missing numbers on main",self.decide()[1] or "")
        # One column of the replies has speeds, the other only estimates: it cannot say "none slower".
        fixture = test_watch.fixture
        def columns(rows,**kw):
            view = fixture(rows,**kw)
            other = copy.deepcopy(view["rows"][0])
            other.update(id="first",cells={"rt":dict(all=[i+50 for i in other["cells"]["rt"]["all"]],show={})})
            view["rows"].append(other)
            for i in list(view["numbers"]): view["numbers"][str(int(i)+50)] = copy.deepcopy(view["numbers"][i])
            return view
        def half(*a):
            found = report(*a)
            speeds = [p for p in found["pairs"] if p["measure"]!="memory_mb" and p["row"]=="main"]
            return dict(found,pairs=speeds+[dict(p,row="first",old=p["old"]+50,new=p["new"]+50,measure="memory_mb",in_turns=False) for p in speeds])
        with patch.object(test_watch,"fixture",columns), patch.object(watch,"watch",half):
            self.assertRegex(self.decide()[1] or "","missing numbers .*first")

    def test_two_nights_for_every_row(self):
        def passed(day,mark):
            o = self.night(day)
            for r in o["wanted"]["rows"]: r["asked"]["file_mark"] = mark
            for r in self.rows[-2:]: r[2]["file"] = mark
        for day in (2,3): passed(day,"chat")
        passed(10,"long")
        self.assertIn("one more run for 1 row",self.decide()[1])
        passed(11,"long")
        self.assertEqual("v2",self.decide()[0])

    def test_one_loss(self):
        self.night(1,80)
        self.night(2)
        self.assertIn("slower on main",self.decide()[1])

    def test_two_small_losses(self):
        self.night(1,96)
        self.night(2,96)
        self.assertIn("slower on main",self.decide()[1])

    def test_loss_against_the_standard_after_a_refusal(self):
        self.night(1,80)
        self.night(2,80)
        self.night(3,96,new=3)
        self.night(4,96,new=3)
        self.assertIn("v3 on box: slower",self.decide()[1])

    def test_no_new_number_on_second_night(self):
        self.night(1)
        self.night(2)
        self.rows.pop()
        self.assertIn("broken on main",self.decide()[1])

    def test_broken_second_and_neither(self):
        first = self.night(1)
        second = self.night(2)
        for o in (first,second):
            row = o["wanted"]["rows"][0]
            o["wanted"]["rows"].append(dict(row,id="other",group="h",asked=dict(row["asked"],model="pear")))
            sid = o["debt"]["g"]["by"]
            o["debt"]["h"] = dict(by=sid,state="given-up")
            self.scores[sid]["rows"] = dict(other=dict(state="short",good=0))
        self.assertIn("broken on pear",self.decide()[1])
        self.scores[sid]["rows"]["other"].update(state="whole",good=3)
        self.assertIn("broken on pear",self.decide()[1])

    def test_newest_proved(self):
        self.night(1)
        self.night(2,new=3)
        self.night(3)
        self.assertEqual("v2",self.decide()[0])
        self.night(4,new=3)
        self.assertEqual("v3",self.decide()[0])
        self.book["standards"]["rt","box","","",""]["release"] = "v4"
        self.assertIsNone(self.decide()[0])

    def test_machines(self):
        for day in (1,2):
            self.night(day)
            self.night(day,80,host="other")
        self.assertEqual("v2",self.decide()[0])
        self.assertIn("slower",self.decide("other")[1])


class Schedule(test_week.Garden):
    def setUp(self):
        super().setUp()
        code = self.home/"next"
        shutil.copy(HERE/"standard.py",code)
        (code/"read_lists.py").rename(code/"garden.py")
        shutil.copy(HERE/"read_lists.py",code)
        shutil.copy(HERE/"fields.py",code)
        (code/"page").mkdir()
        shutil.copy(HERE/"page/contract.py",code/"page")
        (code/"lists").mkdir()
        (code/"lists/runtimes.jsonl").write_text('{"id":"pear","label":"Pear","runner":"matrix","kinds":["test"],"releases":"github:example/pear"}\n')
        (code/"lists/machines.jsonl").write_text('{"id":"bench","label":"Bench"}\n')
        self.history = code/"lists/standards.jsonl"
        self.history.write_text('{"runtime":"pear","machine":"bench","release":"v1"}\n')
        with (code/"read_lists.py").open("a") as f:
            f.write("""
import sys, places
from garden import cfg, trace, read as garden
places.Here.facts = lambda self: dict(machine="bench")
original = read
def read(*args, **kw):
    book = garden()
    if sys.argv[0].endswith("start.py"):
        real = original(*args, **kw)
        real.update(book)
        return real
    return book
""")
        # Give the sample speed its file, as make.py does.
        make = test_week.MAKE.replace('changes=[dict(change, runtime="fig"), change]', 'changes=[]')
        make = make.replace('runtime=name, release=tag.lstrip("v"), values=',
                            'file=dict(mark="sha256:fruit"), runtime=name, release=tag, values=')
        (code/"make.py").write_text(make.replace('model="fruit%d" % n','model="fruit"'))
        self.rules.update(groups=2,tags=["v2","v1"],turns=3,
                          wishes=[["pear","v1","v2","0","bench","first",1,None]])

    def test_no_match_uses_last_finished(self):
        self.history.write_text('{"runtime":"pear","machine":"kind:iPhone","release":"v1"}\n')
        self.go(wishes=[])
        self.go(wishes=[],tags=["v3","v2","v1"])
        self.assertEqual([None,"v2"],[o["cause"]["old"] for o in self.orders()])

    def test_rollback_starts_over(self):
        self.go()
        self.now += 2*86400
        with self.history.open("a") as f:
            for day,tag in (("2026-11-02","v2"),("2026-11-03","v1")):
                print(json.dumps(dict(runtime="pear",machine="bench",release=tag,since=day)),file=f)
        self.go()
        self.assertEqual(2,len(self.orders()))
        self.assertNotIn("again",self.orders()[-1]["cause"])

    def test_bad_standard_stops_one_engine(self):
        with self.history.open("a") as f:
            print(self.history.read_text().strip(),file=f)
        self.go(names=["pear","nut"],code=1)
        self.assertIn("two standards",self.msg)
        self.assertEqual(["nut"],[o["cause"]["runtime"] for o in self.orders()])

    def test_unknown_release(self):
        self.go(names=["pear","nut"],unnamed=["1"],code=1)
        self.assertIn("unknown release",self.msg)
        self.assertEqual(["nut"],[o["cause"]["runtime"] for o in self.orders()])

    def test_again_once_even_when_watch_asks(self):
        self.go()
        self.go()
        self.assertEqual(1,len(self.orders()))
        self.now += 86400
        self.go()
        a,b = self.orders()
        self.assertIn("again",b["cause"])
        self.assertEqual(a["wanted"],b["wanted"])
        self.now += 86400
        self.go()
        self.assertEqual(2,len(self.orders()))

    def test_interrupted_night(self):
        self.go(kill=8,code=1)
        self.now += 86400
        self.go()
        self.assertEqual(1,len(self.orders()))
        self.assertEqual(2,len(test_week.read(self.seats()[-1]/"plan.json")["rows"]))
        self.now += 86400
        self.go()
        self.assertEqual(2,len(self.orders()))
        self.assertEqual(4,len(test_week.read(self.seats()[-1]/"plan.json")["rows"]))

    def test_next_release_after_refusal(self):
        self.rules.update(wishes=[],speeds=[["pear","v1","v2",100,80,"slower","rate"]])
        self.go()
        self.now += 86400
        self.go()
        self.assertIn("slower on fruit",self.msg)
        self.go(tags=["v3","v2","v1"])
        self.assertEqual(("v1","v3"),tuple(self.orders()[-1]["cause"][k] for k in ("old","new")))


class Pipeline(unittest.TestCase):
    def test_second_archive_arrives_late(self):
        import test_nights
        pc = test_nights.Windows()
        self.addCleanup(pc.doCleanups)
        pc.setUp()
        pc.publish("b14001",["vulkan"])
        for _ in range(2):
            self.assertIn(("vulkan","b14001"),pc.night())
            self.assertEqual(0,len(pc.comparisons))
            why, = pc.waiting
            self.assertIn("cuda",str(why))
            self.assertIn("b14001 has no files",why["why"])
        pc.publish("b14001")
        for _ in range(2):
            self.assertEqual({(b,t) for b in ("vulkan","cuda") for t in ("b14000","b14001")},pc.night())
        (_,group,_,_), = pc.comparisons
        self.assertEqual(pc.orders[-2:],group)

    def test_move_and_dry_run(self):
        story = test_week.Story()
        self.addCleanup(story.doCleanups)
        story.setUp()
        history = story.mine/"standards.jsonl"
        story.release("v1")
        story.release("v2")
        kind = read_lists.KINDS[story.platform.split("-")[0]]
        story.python("next/add.py","line","standards",json.dumps(dict(runtime="standin",machine="kind:"+kind,release="v1")))
        before = history.read_bytes()
        story.week()
        self.assertIn("one more run",story.said)
        view = test_week.read(story.tree/"mine/page/view.json")
        book = read_lists.read(story.tree/"next/lists",story.mine)
        self.assertEqual({"v1"},{standard.for_place(book,name,row["machine"],processor=row["processor"],kind=kind)["release"]
                                 for row in view["rows"] for name,cell in row["cells"].items() if cell["all"]})
        story.later(24)
        story.release("v3")
        shared = story.tree/"next/lists/standards.jsonl"
        shared.write_text('{"runtime":"typo","machine":"kind:Mac","release":"v1"}\n')
        story.week(code=1)
        self.assertEqual(1,len(story.answer["errors"]))
        self.assertIn("unknown runtime",story.said)
        self.assertIn("v2 is the standard",story.said)
        shared.write_text("")
        self.assertIn("again",story.last)
        self.assertTrue(history.read_bytes().startswith(before))
        self.assertEqual("v2",json.loads(history.read_bytes().splitlines()[-1])["release"])
        history.write_bytes(before)  # the same two sets before the move
        story.week("--dry-run")
        self.assertIn("v2 is the standard",story.said)
        self.assertEqual(before,history.read_bytes())


if __name__ == "__main__": unittest.main()
