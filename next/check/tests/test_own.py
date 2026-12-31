"""Orders with launch cautions, leaving the printed comparisons intact."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_table import launch, reading, sample, cell
from next.check.tests.test_v5 import Witness, FIRST, RATE, TOTAL, pair, estimate

OVERLAP = "the runs of the two overlap, or they are too few: it takes more of them"


def request(text="warm", m=RATE, **options):
    return dict(says=text, measures=[m], **options)


class Own(Witness):
    def setUp(self):
        super().setUp()
        self.data["cautions"] = [dict(id="launch",fact="own",says="*",percent=None)]
        self.a = launch(1,rt=2,speed=110,ms=50,known_as="1")
        self.b = launch(2,speed=100,ms=120,known_as="2")

    def test_strict_percent_and_list_position(self):
        self.a["for_order"] = [request(percent=10)]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm, and no more than 10 % apart","a")
        self.assertIn(RATE,cell(self.view,2)["best"]["newest"])
        self.assertFalse(any("warm" in str(w) for w in cell(self.view,2)["beside"].get("newest",[])))
        self.a["passes"] = [sample(110.001)]
        self.good(self.a,self.b)
        self.decision("a")
        self.a["for_order"] = [request("one"),request("two")]
        self.b["for_order"] = [request("three")]
        self.data["cautions"].insert(0,dict(id="early",fact="runs",says="single",percent=None))
        self.b["set"] = "elsewhere"
        self.data["cautions"].append(dict(id="late",fact="set",says="apart",percent=None))
        self.good(self.a,self.b)
        self.decision("open","single; Runtime 2: one; Runtime 2: two; Runtime 1: three; apart","a")
        self.data["cautions"] = []
        self.good(self.a,self.b)
        self.decision("a")

    def test_order_clock_and_estimate(self):
        self.a["passes"][0]["values"][RATE]["order"] = 80
        self.a["for_order"] = [request("leading",**{"as":"ahead"}),request(**{"as":"behind"})]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm","a")
        self.a["passes"][0]["values"][RATE] = estimate(110,90,120)
        self.a["for_order"] = [request("small",percent=5),request(percent=6)]
        self.good(self.a,self.b)
        self.decision("open","an estimate that does not decide it; Runtime 2: warm, "
                      "and no more than 6 % apart","a",may=False)

    def test_first_fact_and_all_launches(self):
        self.a["order_facts"] = {"named":True}
        other = launch(3,rt=2,speed=110,order_facts={"named":False,"state":"later"},
                       for_order=[request("older",against={"named":False})])
        self.b["for_order"] = [request(against={"named":True,"state":"later"})]
        self.good(other,self.b,self.a)
        self.decision("open","Runtime 2: older; Runtime 1: warm","a")
        self.b["order_facts"] = {"named":True}
        self.good(other,self.b,self.a)
        self.decision("open","Runtime 1: warm","a")

    def test_steps_and_duplicate_sentences(self):
        # The most of one pass (4) says nothing between two numbers of one set of runs.
        self.a["order_facts"] = {"steady_load":2.3,"load":4}
        self.b["order_facts"] = {"steady_load":1.3,"load":3}
        self.a["for_order"] = [request(percent=[[1,10],[2,16]])]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm, and no more than 10 % apart","a")
        self.b["order_facts"]["steady_load"] = 1.301
        self.good(self.a,self.b)
        self.decision("a")
        self.b["set"] = "another"
        self.a["for_order"].append(request(percent=12))
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm, and no more than 16 % apart","a")
        self.a["for_order"].append(request())
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm","a")

    def test_unless_both_at_the_limit(self):
        self.a["passes"] = [sample(125)]
        self.a["for_order"] = [request(unless=0.945)]
        self.b["for_order"] = [request(unless=1.125)]
        # 125 * .945 equals 100 * 1.125 * 1.05.
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm; Runtime 1: warm","a")
        self.a["for_order"][0]["unless"] = 0.945001
        self.good(self.a,self.b)
        self.decision("a")

    def test_unless_counts_once_for_a_number(self):
        def entry(text, unless=1.04, **options):
            return request(text,unless=unless,**{"as":"behind"},**options)
        both = "Runtime 1: one; Runtime 1: two"
        # The width asks for more than 109.2 over 104, and for more than 113.568 over 108.16.
        for speed,entries,why in (
                (110,[entry("one"),entry("two")],""),
                (109.2,[entry("one"),entry("two")],both),
                (110,[entry("one",1.03),entry("two",1.05)],both),
                (110,[entry("one",1.05),entry("two",1.03)],both),
                (110,[entry("one",percent=30),entry("two"),entry("three",fastest=1.5)],"")):
            with self.subTest(speed=speed,entries=entries):
                self.a["passes"] = [sample(speed)]
                self.b["for_order"] = entries
                self.good(self.a,self.b)
                if why:
                    self.decision("open",why,"a")
                else:
                    self.decision("a")

    def test_times_reverse_the_order_only_on_second_asking(self):
        self.b["for_order"] = [request("boost",times=1.2)]
        self.good(self.a,self.b)
        self.decision("open","Runtime 1: boost; the runs of the two overlap, "
                      "or they are too few: it takes more of them","a")
        self.a["for_order"] = [request("barrier")]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: barrier","a")

    def test_sooner_after_factors_can_leave_no_time(self):
        self.b["for_order"] = [request("twice",TOTAL,times=2),request("tag",TOTAL,sooner=60)]
        self.good(self.a,self.b)
        self.decision("open","Runtime 1: twice; Runtime 1: tag; the runs of the two overlap, "
                      "or they are too few: it takes more of them","a",m=TOTAL)
        self.b["for_order"][1]["sooner"] = 7
        self.good(self.a,self.b)
        self.decision("a",m=TOTAL)

    def test_second_percent_before_bounds_before_launch_moves(self):
        self.a["passes"] = [sample(150)]
        self.a["for_order"] = [request(percent=15)]
        self.b["for_order"] = [request("boost",times=1.2)]
        self.data["bounds"] = [{"id":"clock","launch":"1","measure":RATE,"for":"order",
                                "times":0.9,"low":150,"high":150,"because":"charge"}]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm, and no more than 15 % apart after the allowances; "
                      "Runtime 2: could be worse, at 135 (charge); Runtime 1: boost","a")

    def test_scale_every_leader_run_and_deduplicate_launch_entries(self):
        self.a["passes"] = [sample(120),sample(180),sample(180)]
        self.a["for_order"] = [request(times=0.8)]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm; the runs of the two overlap, "
                      "or they are too few: it takes more of them","a")
        other = launch(3,rt=2,speed=180,for_order=[request(times=0.8)])
        self.a["passes"] = [sample(180)]
        self.b["passes"] = [sample(130)]
        self.good(self.a,self.b,other)
        self.decision("a")

    def check_fastest(self, behind=(), ahead=(), why="", m=RATE):
        """Runtime 2 leads. `why` holds the sentences before the one on the overlap, none = the order is stated."""
        self.a["for_order"], self.b["for_order"] = list(ahead), list(behind)
        self.good(self.a,self.b)
        if why:
            self.decision("open",f"{why}; {OVERLAP}","a",m=m)
        else:
            self.decision("a",m=m)

    def three_runs(self):
        self.a["passes"] = [sample(v) for v in (118,121,125)]
        self.b["passes"] = [sample(v) for v in (95,100,108)]

    def test_fastest_raises_only_the_best_run_of_the_number_behind(self):
        self.three_runs()
        self.check_fastest()
        self.check_fastest([request(fastest=1.05)])
        self.check_fastest([request(fastest=1.1)],why="Runtime 1: warm")
        self.check_fastest(ahead=[request(fastest=1.1)])
        # The middle would no longer lie beyond the width with this one. Only the runs are asked.
        self.b["passes"] = [sample(v) for v in (60,110,111)]
        self.check_fastest([request(fastest=1.06)])
        # 100 times 1.18 touches the worst run of the other, and touching counts.
        self.b["passes"] = [sample(v) for v in (95,98,100)]
        self.check_fastest([request(fastest=1.18)],why="Runtime 1: warm")
        self.check_fastest([request(fastest=1.1799999)])

    def test_the_larger_fastest_counts_alone(self):
        self.three_runs()
        self.check_fastest([request("one",fastest=1.06),request("two",fastest=1.05)])
        entries = [request("little",fastest=1.05),request("much",fastest=1.1)]
        for behind in (entries,entries[::-1]):
            self.check_fastest(behind,why="Runtime 1: much")
        self.check_fastest([request(fastest=1.05),request(fastest=1.1)],why="Runtime 1: warm")

    def test_fastest_is_asked_after_a_percent_and_together_with_times(self):
        self.three_runs()
        for percent in (22,20):
            entries = [request(percent=percent),request(fastest=1.1)]
            for behind in (entries,entries[::-1]):
                with self.subTest(behind=behind):
                    self.b["for_order"] = behind
                    self.good(self.a,self.b)
                    self.decision("open","Runtime 1: warm, and no more than 22 % apart" if percent == 22
                                  else "Runtime 1: warm; "+OVERLAP,"a")
        times, fastest = request("boost",times=1.05),request("best",fastest=1.05)
        self.check_fastest([times])
        self.check_fastest([times,fastest],why="Runtime 1: boost; Runtime 1: best")
        self.check_fastest([request(times=1.05),request(fastest=1.05)],why="Runtime 1: warm")

    def test_fastest_divides_the_lowest_time(self):
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",unit="ms",digits=0))
        for n,times in ((self.a,(80,84,88)), (self.b,(100,110,130))):
            n["passes"] = [dict(counts=True,values={FIRST:reading(v)}) for v in times]
        def first(**options):
            return request(m=FIRST,**options)
        self.check_fastest([first(fastest=1.1)],m=FIRST)
        self.check_fastest([first(fastest=1.2)],why="Runtime 1: warm",m=FIRST)
        self.check_fastest(ahead=[first(fastest=1.2)],m=FIRST)
        # 100 / 1.1 - 3 lies below 88, and (100 - 3) / 1.1 would not.
        self.check_fastest([first(sooner=3)],m=FIRST)
        self.check_fastest([first(fastest=1.1),first(text="tag",sooner=3)],
                           why="Runtime 1: warm; Runtime 1: tag",m=FIRST)

    def check_warmer(self, lead, behind, ahead, why="", steps=((3,1.2),(6,1.5))):
        """Runtime 2 is `lead` percent better, and `behind` and `ahead` are the starts of the two in degrees.
        A speed and a time have to give the same answer, and so has an entry that does not say `as`."""
        for m in (RATE,FIRST):
            for role in ({"as":"behind"},{}):
                with self.subTest(lead=lead,behind=behind,ahead=ahead,m=m,role=role):
                    values = (100+lead,100) if m == RATE else (100,100+lead)
                    for n,v,starts in zip((self.a,self.b),values,(ahead,behind)):
                        n["passes"] = [dict(counts=True,values={m:reading(v)})]
                        n["order_facts"] = {} if starts is None else {"start_c":starts}
                        n["for_order"] = [request("started warmer",m,warmer=steps,**role)]
                    self.good(self.a,self.b)
                    if why:
                        self.decision("open",why,"a",m=m)
                    else:
                        self.decision("a",m=m)

    def test_warmer_start(self):
        self.data["measures"].append(dict(id=FIRST,label="First",better="low",unit="ms",digits=0))
        warm = "Runtime 1: started warmer"
        over = f"{warm}; {OVERLAP}"
        for lead,behind,ahead,why in (
                (30,[33],[30],""), (25,[33],[30],warm), (20,[33],[30],over),
                (20,[32.9],[30],""), (20,[33.3],[30.3],over),       # the second is 3 degrees, less in rounded floats
                (20,[30],[33],""), (20,None,[30],""), (20,[33],None,""),
                (30,[35.9],[30],""), (30,[36],[30],over), (60,[36],[30],"")):
            self.check_warmer(lead,behind,ahead,why)
        # The middles are 3.5 degrees apart: within one spread, as much as one, more than both.
        for behind,why in (([30,33.5,34],""), ([33.5,33.5,37],""), ([33.5,33.5,36.9],over)):
            self.check_warmer(20,behind,[30,30,33],why)
        self.check_warmer(900,[33],[30],warm,steps=[[3,None]])
        self.check_warmer(20,[32.9],[30],steps=[[3,None]])

    def test_one_day_entries_follow_the_view(self):
        self.a["passes"] = [sample(120)]
        self.a["order_facts"] = {"start_c":[30]}
        self.b["order_facts"] = {"start_c":[33]}
        warmer = request("its launches started warmer",warmer=[[3,1.2],[6,1.5]],**{"as":"behind"})
        for entry,why in ((warmer,"Runtime 1: its launches started warmer; "+OVERLAP),
                          (request("warning"),"Runtime 1: warning")):
            for options in ({"one_day":True},{}):
                self.b["for_order"] = [dict(entry,**options)]
                self.good(self.a,self.b)
                for view in ("day","newest","fastest"):
                    with self.subTest(entry=entry,options=options,view=view):
                        if view == "day" or not options:
                            self.decision("open",why,"a",v=view)
                        else:
                            self.decision("a",v=view)

    def test_one_day_shared_entries_follow_the_view_flag(self):
        self.data["views"].append(dict(id="daily",label="Daily",one_day=True,pick="newest"))
        self.a["for_order"] = [request(shared=True),request("extra",shared=True,one_day=True)]
        self.b["for_order"] = [request(shared=True)]
        self.good(self.a,self.b)
        self.decision("a",v="newest")
        self.decision("open","Runtime 2: warm; Runtime 2: extra; Runtime 1: warm","a",v="daily")

    def test_wall_percent(self):
        self.a["passes"] = [sample(125)]
        self.a["for_order"] = [request(percent=10)]
        self.data["bounds"] = [{"id":x,"launch":x,"measure":RATE,"for":"order",
                                "with":"wall clock","because":"outside","low":v,"high":v}
                               for x,v in (("1",110),("2",100))]
        self.good(self.a,self.b)
        self.decision("open","Runtime 1: as shown (outside); Runtime 2: could be worse, at 110 (outside)","a")

    def test_shared_requires_the_whole_row_and_two_runtimes(self):
        self.a["for_order"] = self.b["for_order"] = [request(shared=True)]
        self.good(self.a,self.b)
        self.decision("a")
        third = launch(3,rt=3,for_order=[request(shared=True),request("more",shared=True)])
        self.good(self.a,self.b,third)
        self.decision("open","Runtime 2: warm; Runtime 1: warm","a",a=1,z=2)
        self.opt["across"] = ["bits"]
        self.b["conditions"]["bits"] = "2"
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: warm; Runtime 1: warm","a")

    def test_public_file_does_not_clear_a_test_file(self):
        self.a["for_order"] = [request("file not public"),
                               request("whether anybody can download the model file is not known"),
                               request("its own page calls it a test file")]
        self.good(self.a,self.b)
        self.decision("open","Runtime 2: its own page calls it a test file","a")

    def test_thought_requires_two_known_beginnings_and_different_prompts(self):
        self.data["cautions"] = [dict(id="thought",fact="thinks first",says="thought",
                                     measure=TOTAL,percent=None)]
        self.a["order_facts"] = {"begins":"answer"}
        self.b["order_facts"] = {"begins":"thought"}
        for n,delta,reason in [(20,0,""),(20,2,""),(20,3,"thought"),(200,2,""),(200,3,"thought"),
                               (10000,100,""),(10000,101,"thought")]:
            self.a["passes"][0]["prompt_tokens"] = n
            self.b["passes"][0]["prompt_tokens"] = n+delta
            self.good(self.a,self.b)
            self.assertEqual(pair(self.docs,m=TOTAL)["why"],reason)
            self.assertEqual(pair(self.docs)["why"],"")
        self.a.pop("order_facts")
        self.good(self.a,self.b)
        self.decision("a",m=TOTAL)


if __name__ == "__main__":
    import unittest
    unittest.main()
