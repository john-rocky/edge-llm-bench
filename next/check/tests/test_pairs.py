"""Publish scene launches afresh, check specific decisions, then damage the publication."""
import gzip
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next import read_lists

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from check import stand_in, table

RATE, PROMPT, FIRST = "decode_tps", "prefill_tps", "ttft_ms"
A, B, C = "litert-lm", "llama.cpp", "mlx"


def passes(x):
    return [p for p in x["passes"] if p["counts"]]


def set_value(x, measure, v, **extra):
    for p in passes(x):
        p["values"][measure] = dict(v=v, how="timed") | extra


def line(fact, says, **fields):
    return dict(id=says, fact=fact, says=says, **fields)


class Pairs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reader = Path(read_lists.__file__).resolve()
        cls.lists = read_lists.read(reader.parent / "lists")
        path = Path(__file__).with_name("scenes.jsonl.gz")
        cls.scenes = {}
        with gzip.open(path, "rt", encoding="utf-8") as records:
            for record in records:
                scene = json.loads(record)
                cls.scenes[scene["name"]] = scene["launches"], scene["lists"]

    def load(self, name="nothing changed"):
        self.xs, overrides = deepcopy(self.scenes[name])
        for x in self.xs:
            x["known_as"] = x["id"]
        self.data = dict(self.lists)
        for key, items in overrides.items():
            self.data[key] = {tuple(k) if isinstance(k,list) else k:v for k,v in items}
        # These scenes compare runtimes using the time of the whole reply.
        self.data["options"] = dict(self.data.get("options", {}),
                                    orders=dict(id="orders", value=True),
                                    fastest_by=dict(id="fastest_by", value="time"))
        return self.xs

    def good(self, name=None):
        if name:
            self.load(name)
        self.docs = stand_in.produce(self.xs, self.data)
        self.view, self.pairs, self.inputs = self.docs
        self.cells = self.view["rows"][0]["cells"]
        self.assertEqual(table.faults(self.xs, self.data, *self.docs), [])

    def damage(self, obj, key, wrong, clue=None):
        old = obj.get(key)
        exists = key in obj
        self.assertNotEqual(old, wrong)
        obj[key] = wrong
        try:
            faults = table.faults(self.xs, self.data, *self.docs)
            messages = "\n".join(f["text"] for f in faults)
            self.assertNotIn("Expected well-formed", messages)
            self.assertIn(clue or key, messages)
        finally:
            if exists:
                obj[key] = old
            else:
                del obj[key]

    def pair(self, a=2, b=3, m=RATE):
        return next(p for p in self.pairs if p["view"] == "newest" and
                    (p["a"],p["b"],p["measure"]) == (a,b,m))

    def reason(self, text, *args):
        p = self.pair(*args)
        self.assertEqual(p["why"], text)
        self.damage(p, "why", "" if text else "invented")

    def word(self, rt, text, m=RATE):
        beside = self.cells[rt]["beside"]
        word = dict(text=text, measure=m)
        self.assertIn(word, beside["newest"])
        self.damage(beside, "newest", [w for w in beside["newest"] if w != word], "beside")

    def test_strict_limits_and_matching_lines(self):
        a,b,c = self.load("two sets")
        set_value(b, RATE, 110)
        set_value(c, RATE, 100)
        self.data["cautions"] = [
            line("set","general",percent=None),
            line("set","wrong owner",runtime=B,percent=None),
            line("set","too big",bytes=10**10,percent=None),
            line("set","kind",machine="kind:Mac",percent=None),
            line("set","first",machine=b["machine"],percent=10),
            line("set","second",machine=b["machine"],percent=None)]
        self.good()
        self.reason("first, and no more than 10 % apart")
        self.assertEqual(self.pair()["for_best"], "a")
        set_value(b, RATE, 110.001)
        self.good()
        self.reason("")
        set_value(b, RATE, 105)
        self.good()
        self.assertEqual(self.pair()["order"], "same")
        self.damage(self.pair(), "order", "a")

    def test_repairs_and_allowances(self):
        for name,tail in [("from before a repair",", and no more than 33.7 % apart"),
                          ("a repair that moved the number",""), ("a repair, nobody counted",""),
                          ("on top of the factor",", and no more than 10 % apart after the allowances")]:
            with self.subTest(name):
                self.good(name)
                self.reason("another set of runs" + tail)
                self.damage(self.pair(),"for_best","b")

    def test_missing_and_nearly_equal_counts(self):
        for field in ("reply_tokens", "prompt_tokens"):
            a,b,c = self.load()
            self.data["cautions"] = [line(field,"different",unknown="missing",percent=None)]
            for p in passes(b):
                p.pop(field)
            self.good()
            self.reason("missing")
            for p in passes(c):
                p.pop(field)
            self.good()
            self.reason("")
            for count, difference in ([(100,1)] if field == "reply_tokens" else [(100,99),(10000,100)]):
                for extra in (0,1):
                    for x,n in ((b,count),(c,count+difference+extra)):
                        for p in passes(x):
                            p[field] = n
                    self.good()
                    self.reason("different" if extra else "")

    def test_unknown_fact_names_the_line(self):
        self.load()
        self.data["cautions"] = [line("runs","single"),line("invented","bad line")]
        with self.assertRaisesRegex(ValueError, "line 2 .*bad line.*invented"):
            stand_in.produce(self.xs, self.data)

    def test_measure_starts_and_turns(self):
        self.good("single")
        self.word(A,"llama.cpp: one launch, and here one launch a side gave false orders")
        xs = self.load("starts that overlap")
        self.data["cautions"] = [line("turns","not alternating",percent=None)]
        for sequence in ((1,2,5,3,4,6), (1,2,3,5,4,6)):
            for second,i in enumerate(sequence):
                xs[i]["start"] = f"2026-12-28T12:00:0{second}Z"
                set_value(xs[i], RATE, 120 if xs[i]["runtime"] == B else 100)
            self.good()
            self.reason("" if sequence[2] == 5 else "not alternating")

    def test_clock_window_empty_context_and_single_owner(self):
        a,b,c = self.load()
        b["empty_context"] = True
        b["first_token"] = dict(clock="one",window="start")
        c["first_token"] = dict(clock="one",window="later")
        self.data["cautions"] = [line("first token clock","window",percent=None),
                                 line("empty context","missing prompt",runtime=B,percent=None)]
        self.good()
        self.reason("window; llama.cpp: missing prompt")
        self.word(B,"missing prompt")
        self.word(B,"LiteRT-LM: window")

    def test_drawn_and_one_step(self):
        self.good("drawn")
        self.reason("MLX: drew its tokens at random, which takes time")
        a,b,c = self.load()
        c["drawn"] = True
        self.data["cautions"] = [line("drawn","random",percent=50)]
        set_value(c, RATE, 10)
        for x,t in ((b,100), (c,155)):
            set_value(x,FIRST,t)
            set_value(x,PROMPT,155000/t)
            for p in passes(x):
                p["prompt_tokens"] = 155
        self.good()
        self.reason("MLX: random",2,3,FIRST)
        self.reason("MLX: random",2,3,PROMPT)
        set_value(c,FIRST,156)
        self.good()
        self.reason("",2,3,FIRST)

    def test_overlap_and_least(self):
        for name,noun in (("runs that overlap","runs"), ("starts that overlap","starts")):
            self.good(name)
            self.reason(f"the {noun} of the two overlap: 390 to 430 against 370 to 395 tokens/s")
        self.good("an estimate whose runs overlap")
        self.reason("the runs of the two overlap, or they are too few: it takes more of them")
        self.good("least")
        self.word(C,"the first tokens are 10 ms or less apart",FIRST)

    def test_indecisive_estimate_counts_for_marks(self):
        self.good("over an estimate")
        self.reason("an estimate that does not decide it; another set of runs")
        p = self.pair()
        self.assertEqual((p["may"],p["for_best"]),(False,"a"))
        self.assertNotIn("veto",p)
        self.damage(p,"veto",[3])
        self.damage(p,"for_best","open")
        self.word(A,"llama.cpp: estimate")
        self.word(A,"llama.cpp: could be faster, at 430 (the number shown is an estimate)")

    def test_wildcard_asides_and_next_number(self):
        self.good("rising")
        word = "still rising: pass 5 over the middle of passes 2 to 4, reply 6 %"
        self.word(B,word)
        self.word(A,"llama.cpp: "+word)
        self.good("programs")
        self.word(A,"llama.cpp: other programs ran beside it")
        self.good("one repeated token")
        self.word(A,"one repeated token",PROMPT)
        self.reason("one repeated token",1,2,FIRST)
        self.reason("",1,2,RATE)

    def test_wrong_value_neither_competes_nor_blocks(self):
        self.good("wrong")
        self.reason("its clock was wrong",1,2)
        self.assertIn(RATE,self.cells[A]["best"]["newest"])
        self.damage(self.cells[A]["best"],"newest",[],"best")
        self.good("wrong and hidden")
        self.assertFalse(any(p.get("strongest") and p["measure"] == RATE and p["b"] == 2 for p in self.pairs))
        self.damage(self.pair(1,3),"strongest",True)

    def test_best_bounds_open_end_and_hidden_opponent(self):
        for name,text in (("bounds","llama.cpp: could be faster, at 440"),
                          ("open end","llama.cpp: could be faster"),
                          ("bounds of a hidden number","MLX: could be faster, at 480")):
            with self.subTest(name):
                self.good(name)
                self.word(A,text+" (earlier passes were faster)")
                p = self.pair(1,3 if name == "bounds of a hidden number" else 2)
                self.assertEqual((p["may"],p["veto"]),(True,[1]))
                self.damage(p,"veto",[])
                self.assertNotIn(RATE,self.cells[A]["best"].get("newest",[]))

    def test_order_bounds_and_condition_replacement(self):
        self.good("bounds for the order")
        self.reason("MLX: could be faster, at 386 (earlier passes were faster)")
        self.assertNotIn("veto",self.pair())
        self.good("measured together")
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[2])
        lines = list(self.data["bounds"].values())
        lines[0].update(low=300,high=300,because="left")
        lines[1].update(low=450,high=450,because="right")
        self.good()
        self.assertEqual(self.pair(1,2)["veto"],[1])
        words = self.cells[A]["beside"]["newest"]
        self.assertEqual([w["text"] for w in words if isinstance(w,dict) and "could be" in w["text"]],
                         ["llama.cpp: could be faster, at 450 (right)"])
        self.damage(self.pair(1,2),"veto",[2])

    def test_partial_variant_and_competing_complete_set(self):
        self.good("too few runs")
        self.reason("MLX has a faster number that is not shown")
        self.assertTrue(self.pair(1,4)["strongest"])
        self.assertTrue(self.pair(1,4)["may"])
        self.word(A,"MLX: older version faster: 470 (1 of 3 passes)")
        self.word(C,"older version faster: 470 (1 of 3 passes)")
        for name in ("a whole set beside", "too few runs, older way"):
            self.good(name)
            self.assertFalse(any(p.get("strongest") and p["b"] == 4 for p in self.pairs))
            self.reason("")
        self.good("hidden, unchecked")
        self.word(A,"MLX: older version with another file faster: 470 (answers not checked)")

    def test_shown_pair_without_order_after_a_hidden_challenge(self):
        self.good("too few runs")
        row = self.view["rows"][0]
        self.assertIn("LiteRT-LM and MLX, Decode: MLX has a faster number that is not shown",
                      row.get("undecided",{}).get("newest",[]))

    def test_release_counts_and_newest(self):
        self.good("two programs")
        c = self.cells[C]
        self.assertEqual([self.view["numbers"][str(k)]["program"] for k in c["all"]],
                         ["mlx-lm","mlx-swift"])
        self.damage(c,"all",c["all"][::-1])
        python,swift = c["all"]
        self.assertEqual(c["show"]["newest"][RATE],python)
        self.assertEqual(c["show"]["newest"]["total_ms"],swift)
        self.damage(c["show"]["newest"],RATE,swift,"selection")
        for rt in (A,C):
            self.assertNotIn("another program faster",str(self.cells[rt]["beside"]))

    def test_two_clocks_and_rounding(self):
        for name,order,best in (("ordered by another clock","b","same"),
                                ("marked by another clock","same","b")):
            self.good(name)
            pair = self.pair(1,3,PROMPT)
            self.assertEqual((pair["order"],pair["for_best"],pair["why"]),(order,best,""))
            self.damage(pair,"for_best",order)
            value = self.view["numbers"]["3"]["values"][PROMPT]
            self.damage(value,"order",dict(value["order"],low=1))
        a,b,c = self.load()
        for p,v in zip(passes(c),[12345.6789,None,11000]):
            if v is not None:
                p["values"][PROMPT]["order"] = v
        self.good()
        order = self.view["numbers"]["3"]["values"][PROMPT]["order"]
        self.assertEqual(order,dict(v=11740,low=11000,high=12345.68))
        self.damage(order,"v",11200,"order.v")

    def test_recorded_total_and_different_reply_lengths(self):
        self.good("the time on record")
        self.assertEqual(self.cells[C]["show"]["newest"][RATE],3)
        self.damage(self.cells[C]["show"]["newest"],RATE,4,"selection")
        for p in passes(self.xs[2]):
            p["reply_tokens"] = 200
        self.good()
        self.assertEqual(self.cells[C]["show"]["newest"][RATE],4)
        self.damage(self.cells[C]["show"]["newest"],RATE,3,"selection")

    def test_apart_launch_contributes_only_to_inventory(self):
        self.good("kept beside")
        group, = self.view["kept_beside"]
        self.assertEqual((group["launches"],group["numbers"]),(1,1))
        self.assertEqual(group["source"],self.view["numbers"]["4"]["source"])
        self.damage(group,"source","wrong path")
        self.damage(group,"numbers",2)
        self.damage(self.view,"kept_beside",[])
        self.assertEqual(self.view["numbers"]["4"]["words"][0],group["why"])
        receipt = next(r for r in self.inputs if 4 in r["to"])
        self.assertEqual(receipt["went"],"number")
        self.damage(receipt,"to",[],"Record")
        self.xs.pop(2)
        self.good()
        self.assertEqual(self.cells[C]["why"]["*"],group["why"])
        self.assertEqual(self.cells[C]["show"]["newest"],{})
        self.damage(self.cells[C]["show"]["newest"],RATE,3,"selection")

    def test_pass_weighted_memory_and_public_form(self):
        xs = self.load("memory")
        for x in xs[2:]:
            for p in passes(x):
                p["values"]["memory_steady_mb"] = dict(p["values"]["memory_mb"])
        self.good()
        for m in ("memory_mb","memory_steady_mb"):
            value = self.view["numbers"]["3"]["values"][m]
            self.assertEqual((value["low"],value["v"],value["high"]),(1000,1000,1300))
            self.damage(value,"v",1150,"shows v")
        self.word(A,"MLX: another public form was measured here, up to 1.225 times as fast (mlx-swift-lm 3.31.4)")

    def test_across_rows_and_startup_specificity(self):
        a,b,c = self.load("two sets")
        # One launch with a label asks every other launch where its width came from.
        for x, bits in ((a,"4"), (b,"4"), (c,"8")):
            x["file"].update(mark=f"name:{bits}bit", bits=bits)
            x.update(bits_label=bits+"bit", bits_told=True)
            x["conditions"]["bits"] = bits
        self.data["options"] = dict(self.data["options"],across=dict(id="across",value=["bits"]))
        self.good()
        self.assertIn("row_b",self.pair())
        self.reason("another set of runs, and no more than 10 % apart")
        a,b,c = self.load("two sets")
        startup = "after start-up"
        self.data["columns"] = dict(self.data["columns"])
        self.data["columns"]["warm"] = dict(id="warm",label="warm",when=dict(bits="4",reply=startup))
        for x in self.xs:
            x["conditions"]["reply"] = startup
        self.data["cautions"] = [line("set","first reply",reply="first",percent=None)]
        self.good()
        self.reason("first reply")
        self.data["cautions"].append(line("set","warm",reply=startup,percent=None))
        self.good()
        self.reason("warm")

    def test_clock_fields_have_independent_newest_launches(self):
        xs = self.load("starts that overlap")
        for i,x in enumerate(xs):
            x["start"] = f"2026-12-28T12:00:0{i}Z"
            x.pop("first_token",None)
        xs[1]["first_token"] = dict(clock="old",window="one")
        xs[2]["first_token"] = dict(clock="new",window="two")
        xs[4]["first_token"] = dict(clock="new")
        self.data["cautions"] = [line("first token clock","window",percent=None)]
        self.good()
        self.assertTrue(self.pair()["why"].startswith("window; "))
        self.damage(self.pair(),"why","window")
        xs[6]["first_token"] = dict(window="one")
        self.good()
        self.assertNotIn("window",self.pair()["why"])
        self.damage(self.pair(),"why","window")

    def test_order_reasons_in_sequence_and_touching_runs(self):
        a,b,c = self.load("two sets")
        set_value(a,RATE,50)
        for x,values in ((b,(110,120,125)), (c,(85,100,110))):
            for p,v in zip(passes(x),values):
                p["values"][RATE]["v"] = v
        c["drawn"] = True
        self.data["cautions"] = [line("set","sessions",percent=20),line("drawn","random",percent=5)]
        self.data["widths"] = [dict(machine="*",processor="*",measure="*",task="*",percent=5,least=20)]
        self.data["bounds"] = [
            {"id":"left","launch":b["id"],"measure":RATE,"low":102,"high":120,"because":"hot","for":"order"},
            {"id":"right","launch":c["id"],"measure":RATE,"low":100,"high":110,"because":"cold","for":"order"}]
        self.good()
        reasons = ["sessions, and no more than 20 % apart after the allowances",
                   "MLX: could be faster, at 110 (cold)", "llama.cpp: could be slower, at 102 (hot)",
                   "the two are 20 tokens/s or less apart",
                   "the runs of the two overlap: 110 to 125 against 85.0 to 110 tokens/s"]
        self.reason("; ".join(reasons))
        self.assertEqual(self.pair()["factor"],1)
        self.word(B,"sessions")
        for text in reasons[1:]:
            self.word(B,text.removeprefix("llama.cpp: "))

    def test_caution_at_a_tied_mark_below_width(self):
        a,b,c = self.load("two sets")
        set_value(a,RATE,102)
        set_value(b,RATE,100)
        set_value(c,RATE,80)
        self.data["cautions"] = [line("set","small",measure=RATE,percent=2)]
        self.good()
        self.word(A,"small")
        self.word(B,"small")
        self.reason("",1,2)
        set_value(a,RATE,103)
        self.good()
        self.assertNotIn(dict(measure=RATE,text="small"),self.cells[A]["beside"]["newest"])
        p = self.pair(1,2)
        self.assertEqual((p["order"],p["for_best"]),("a","same"))
        self.damage(p,"order","same")

    def test_marks_vetoed_in_both_directions(self):
        a,b,c = self.load()
        set_value(a,RATE,100)
        set_value(b,RATE,100)
        set_value(c,RATE,50)
        self.data["bounds"] = [dict(id=str(i),launch=x["id"],measure=RATE,low=100,
                                    high=105,takes="mark",because="check") for i,x in enumerate((a,b))]
        self.good()
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[2,1])
        for item in self.data["bounds"]:
            item["high"] = 106
        self.good()
        self.assertEqual(self.pair(1,2)["veto"],[2,1])
        self.damage(self.pair(1,2),"veto",[1,2])
        self.word(A,"llama.cpp: could be faster, at 106 (check)")
        self.word(B,"LiteRT-LM: could be faster, at 106 (check)")

    def test_shared_condition_cancels_the_factor(self):
        a,b,c = self.load("on top of the factor")
        self.data["allowances"] = [dict(id="date",fact="day",percent=20)]
        set_value(a,RATE,100)
        set_value(b,RATE,101)
        set_value(c,RATE,70)
        self.data["bounds"] = [dict(id=str(i),launch=x["id"],measure=RATE,low=v,
                                    high=v,because="adjusted", **{"with":"together"})
                               for i,(x,v) in enumerate(((a,100),(b,110)))]
        self.good()
        self.assertEqual(self.pair(1,2)["factor"],1.2)
        self.assertNotIn("veto",self.pair(1,2))
        self.word(A,"llama.cpp: could be faster, at 110 (adjusted)")
        self.word(A,"as shown (adjusted)")
        self.data["bounds"][1]["with"] = "alone"
        self.good()
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[1])

    def test_order_clock_drives_the_draw_and_estimate(self):
        a,b,c = self.load()
        set_value(b,RATE,120,order=100)
        set_value(c,RATE,100,order=110)
        b["drawn"] = True
        self.data["cautions"] = [line("drawn","random",percent=5)]
        self.good()
        self.reason("llama.cpp: random")
        self.assertEqual(self.pair()["for_best"],"a")
        self.data["cautions"] = []
        set_value(c,RATE,100,how="estimate",low=96,high=110)
        self.good()
        self.reason("an estimate that does not decide it")
        self.assertTrue(self.pair()["may"])
        self.assertEqual(self.pair()["for_best"],"a")
        self.damage(self.pair(),"for_best","open")

    def test_timing_falls_back_when_reply_count_is_unknown(self):
        xs = self.load("the time on record")
        for x,t in zip(xs[2:],(200,20)):
            set_value(x,FIRST,t)
            for p in passes(x):
                p.pop("reply_tokens")
        self.good()
        self.assertEqual(self.cells[C]["show"]["newest"][RATE],4)
        self.damage(self.cells[C]["show"]["newest"],RATE,3,"selection")

    def test_order_clock_resolves_a_printed_estimate_to_same(self):
        a,b,c = self.load()
        set_value(b,RATE,100,order=102)
        set_value(c,RATE,102,how="estimate",low=100,high=106)
        self.good()
        self.reason("")
        pair = self.pair()
        self.assertEqual((pair["may"],pair["order"]),(True,"same"))
        self.assertNotIn("for_best",pair)
        self.assertNotIn("veto",pair)
        self.damage(pair,"for_best","b")
        self.damage(pair,"order","open")

    def test_order_bounds_on_strongest_pair(self):
        a,b,c,hidden = self.load("too few runs")
        self.data["bounds"] = [{"id":"hidden","launch":hidden["id"],"measure":RATE,
                                 "for":"order","low":390,"high":470,"because":"warm"}]
        self.good()
        self.reason("",1,4)
        self.assertTrue(self.pair(1,4)["strongest"])
        self.assertEqual(self.pair(1,4)["order"],"b")
        self.word(A,"MLX: older version faster: 470 (1 of 3 passes)")

    def test_timed_passes_join_estimates(self):
        self.good("timed and estimated")
        value = self.view["numbers"]["2"]["values"][RATE]
        self.assertEqual(value,dict(how="estimate",v=410,low=405,high=412,runs=1,passes=3))
        self.damage(value,"how","timed")
        self.damage(value,"low",400)
        self.damage(value,"passes",2)

    def test_unresolved_pair_supplies_both_kinds_of_mark_and_gap(self):
        a,b,c = self.load()
        self.xs.remove(c)
        set_value(a,RATE,440,how="estimate",low=380,high=450)
        self.good()
        pair = self.pair(1,2)
        self.assertEqual((pair["may"],pair["for_best"]),(False,"a"))
        self.damage(pair,"for_best","b")
        self.word(A,"could be slower, at 380 (the number shown is an estimate)")
        for marks in (self.cells[A]["best"], self.cells[A]["best_in"][A+"~"+B]):
            self.assertIn(RATE,marks["newest"])
            self.damage(marks,"newest",[m for m in marks["newest"] if m != RATE],"best")
        gap = self.view["rows"][0]["gap"]["all"]["newest"][RATE]
        self.assertEqual(gap["to"],2)
        self.damage(gap,"to",1,"gap")

    def test_equal_estimates_and_both_end_sentences(self):
        a,b,c = self.load()
        set_value(a,RATE,400,how="estimate",low=390,high=425)
        set_value(b,RATE,400,how="estimate",low=370,high=430)
        self.good()
        pair = self.pair(1,2)
        self.assertEqual((pair["may"],pair["for_best"]),(False,"same"))
        self.assertNotIn("veto",pair)
        self.damage(pair,"veto",[2,1])
        self.damage(pair,"for_best","open")
        for rt in (A,B):
            self.assertIn(RATE,self.cells[rt]["best"]["newest"])
        other = "llama.cpp: could be faster, at 430 (the number shown is an estimate)"
        own = "could be slower, at 390 (the number shown is an estimate)"
        self.word(A,other)
        self.word(A,own)
        words = [w["text"] for w in self.cells[A]["beside"]["newest"] if isinstance(w,dict)]
        self.assertLess(words.index(other),words.index(own))

    def test_estimate_counts_for_answers_and_public_forms(self):
        a,b,c = self.load()
        set_value(c,RATE,440,how="estimate",low=360,high=450)
        self.good()
        self.assertFalse(self.pair()["may"])
        self.word(C,"answers right: 132 of 300; llama.cpp: 151 of 300")
        set_value(c,RATE,380,how="estimate",low=360,high=420)
        self.good()
        self.assertFalse(self.pair(1,3)["may"])
        self.word(A,"MLX: another public form was measured here, up to 1.225 times as fast (mlx-swift-lm 3.31.4)")

    def test_open_worse_ends_and_weak_exception(self):
        for fields in ({},{"low":None},{"low":0}):
            a,b,c = self.load()
            self.data["bounds"] = [dict(id="own",launch=a["id"],measure=RATE,
                                        high=405,because="uncertain",**fields)]
            self.good()
            self.assertEqual(self.pair(1,2)["veto"],[1])
            self.damage(self.pair(1,2),"veto",[])
            self.word(A,"could be slower (uncertain)")
            self.data["bounds"][0]["takes"] = "weak mark"
            self.good()
            self.assertNotIn("veto",self.pair(1,2))
            self.damage(self.pair(1,2),"veto",[1])
        set_value(a,RATE,440,how="estimate",high=450)
        self.good()
        self.assertFalse(self.pair(1,2)["may"])
        self.assertEqual(self.pair(1,2)["veto"],[1])
        self.word(A,"could be slower (the number shown is an estimate)")
        for low in (0,-1):
            set_value(a,RATE,440,how="estimate",low=low,high=450)
            self.good()
            self.assertEqual(self.pair(1,2)["veto"],[1])
            self.damage(self.pair(1,2),"veto",[])
        set_value(a,FIRST,50,how="estimate",low=45,high=None)
        set_value(b,FIRST,90)
        set_value(c,FIRST,100)
        self.good()
        self.assertEqual(self.pair(1,2,FIRST)["veto"],[1])
        self.word(A,"could be slower (the number shown is an estimate)",FIRST)

    def test_only_best_individual_line_counts(self):
        a,b,c = self.load()
        self.data["bounds"] = [dict(id=name,launch=b["id"],measure=RATE,low=400,
                                    high=v,because=name,takes=kind,estimated=True)
                               for name,v,kind in (("near",430,"mark"),("best",450,"mark"),
                                                   ("equal",450,"mark"),("weak",500,"weak mark"))]
        self.good()
        self.assertEqual(self.pair(1,2)["veto"],[1])
        expected = "llama.cpp: could be faster, at an estimated 450 (best)"
        self.word(A,expected)
        self.assertEqual([w["text"] for w in self.cells[A]["beside"]["newest"]
                          if isinstance(w,dict) and "could be" in w["text"]],[expected])
        del self.data["bounds"][0]["high"]
        self.good()
        self.word(A,"llama.cpp: could be faster (near)")

    def test_weak_line_needs_separate_doubt(self):
        self.good("bounds for a doubtful mark that holds")
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[1])
        self.good("bounds for a doubtful mark")
        self.assertEqual(self.pair(1,2)["veto"],[1])
        self.word(A,"llama.cpp: could be faster, at 440 (earlier passes were faster)")
        self.damage(self.pair(1,2),"veto",[])
        self.good("this one could be slower")
        self.assertIn(RATE,self.cells[A]["best"]["newest"])
        self.word(A,"could be slower, at 370 (earlier passes were faster)")
        self.damage(self.pair(1,2),"veto",[1])

    def test_weak_line_uses_later_hidden_estimate(self):
        a,b,c,hidden = self.load("too few runs")
        set_value(hidden,RATE,410,how="estimate",low=380,high=460)
        self.data["bounds"] = [dict(id="weak",launch=b["id"],measure=RATE,low=400,
                                    high=450,because="other file",takes="weak mark")]
        self.good()
        pair = self.pair(1,4)
        self.assertTrue(pair["strongest"])
        self.assertEqual((pair["may"],pair["for_best"]),(False,"same"))
        self.assertEqual(self.pair(1,2)["veto"],[1])
        self.damage(self.pair(1,2),"veto",[])
        self.word(A,"llama.cpp: could be faster, at 450 (other file)")
        gap = self.view["rows"][0]["gap"]["all"]["newest"][RATE]
        self.assertEqual(gap["to"],4)
        self.damage(gap,"to",2,"gap")
        # A plain defeat in a different pair supplies no endpoint for doubt.
        set_value(hidden,RATE,470)
        self.good()
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[1])

    def test_noncomparable_hidden_variant_is_skipped(self):
        self.good("too few runs, the second one")
        ids = {n["values"][RATE]["v"]:int(i) for i,n in self.view["numbers"].items()}
        pair = self.pair(1,ids[460])
        self.assertTrue(pair["strongest"])
        self.damage(pair,"b",ids[470],"pair")

    def test_strongest_still_observes_least(self):
        a,b,c,hidden = self.load("too few runs")
        self.data["widths"] = [dict(machine="*",processor="*",measure="*",task="*",percent=5,least=70)]
        self.data["cautions"] = [line("runs","single",percent=None)]
        self.good()
        self.reason("the two are 70 tokens/s or less apart",1,4)
        self.assertEqual(self.pair(1,4)["for_best"],"b")

    def test_all_records_follow_first_and_later_launches(self):
        a,b,c = self.load()
        first = deepcopy(a)
        first["id"] += "#first"
        first["conditions"]["reply"] = "first"
        for i,p in enumerate(first["passes"]):
            p["counts"] = i == 0
        self.xs.append(first)
        self.good()
        ids = sorted(int(i) for i,n in self.view["numbers"].items() if n["runtime"] == A)
        self.assertEqual(len(ids),2)
        receipts = [item for item in self.inputs if item["source"] == a["source"][0]]
        self.assertEqual(len(receipts),len(a["records"]))
        for item in receipts:
            self.assertEqual(sorted(item["to"]),ids)
        self.damage(receipts[-1],"to",ids[:1],"destination")

    def test_turns_include_launch_without_this_measure(self):
        xs = self.load("starts that overlap")
        self.data["cautions"] = [line("turns","not alternating",percent=None)]
        for second,i in enumerate((1,2,5,3,4,6)):
            xs[i]["start"] = f"2026-12-28T12:00:0{second}Z"
            set_value(xs[i],RATE,120 if xs[i]["runtime"] == B else 100)
        passes(xs[1])[0]["values"].pop(RATE)
        xs[3]["passes"].append(deepcopy(passes(xs[3])[0]))
        self.good()
        self.reason("")
        self.damage(self.pair(),"why","not alternating")

    def test_only_a_row_mark_inherits_cautions(self):
        a,b,c = self.load()
        for x,v in ((a,200),(b,100),(c,300)):
            set_value(x,RATE,v)
        self.data["cautions"] = [line("runs","single")]
        self.good()
        self.assertIn(RATE,self.cells[A]["best_in"][A+"~"+B]["newest"])
        self.assertNotIn(RATE,self.cells[A]["best"].get("newest",[]))
        self.word(C,"single")
        beside = self.cells[A]["beside"]
        word = dict(text="single",measure=RATE)
        self.assertNotIn(word,beside["newest"])
        self.damage(beside,"newest",beside["newest"]+[word],"beside")

    def test_individual_bound_needs_its_own_directional_factor(self):
        a,b,c = self.load()
        a["context"], b["context"] = 1024,2048
        set_value(a,RATE,100)
        set_value(b,RATE,80)
        set_value(c,RATE,60)
        rule = dict(id="length",fact="context",slower=0)
        self.data["allowances"] = [rule]
        bound = dict(id="possible",launch=b["id"],measure=RATE,low=80,high=200,
                     takes="mark",because="changed length")
        self.data["bounds"] = [bound]
        self.good()
        self.assertEqual(self.pair(1,2)["order"],"a")
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[1])
        rule["faster"] = 20
        bound["high"] = 126
        self.good()
        self.assertNotIn("veto",self.pair(1,2))
        self.damage(self.pair(1,2),"veto",[1])
        bound["high"] = 126.001
        self.good()
        self.assertEqual(self.pair(1,2)["veto"],[1])
        self.damage(self.pair(1,2),"veto",[])

    def test_gap_requires_a_shown_rival_and_no_better_excluded_value(self):
        a,b,c,hidden = self.load("too few runs")
        set_value(b,RATE,500)
        b["asides"] = ["unusable"]
        self.data["asides"] = [dict(id="unusable",label="unusable",compare=False,measures=[RATE])]
        self.good()
        gaps = self.view["rows"][0]["gap"]["all"]["newest"]
        self.assertNotIn(RATE,gaps)
        self.damage(gaps,RATE,dict(pct=0,to=4),"gap")
        set_value(b,RATE,400)
        self.good()
        gaps = self.view["rows"][0]["gap"]["all"]["newest"]
        self.assertEqual(gaps[RATE]["to"],4)
        self.damage(gaps[RATE],"to",3,"gap")
        c["asides"] = ["unusable"]
        self.good()
        self.assertTrue(self.pair(1,4)["strongest"])
        gaps = self.view["rows"][0]["gap"]["all"]["newest"]
        self.assertNotIn(RATE,gaps)
        self.damage(gaps,RATE,dict(pct=0,to=4),"gap")

    def close_race(self, x=120, y=100, m=RATE, least=0):
        a,b,c = self.load("two sets")
        set_value(a,m,50 if m == RATE else 500)
        set_value(b,m,x)
        set_value(c,m,y)
        self.data["cautions"] = []
        self.data["widths"] = [dict(machine="*",processor="*",measure="*",task="*",
                                    percent=5,least=least)]
        self.data["bounds"] = []
        return b,c

    def move(self, x, times, because, m=RATE, **fields):
        value = passes(x)[0]["values"][m]
        v = value.get("order",value["v"])
        item = {"id":because,"launch":x["id"],"for":"order","measure":m,
                "because":because,"low":v,"high":v,"times":times}
        item.update(fields)
        self.data["bounds"].append(item)
        return item

    def test_second_width_and_farthest_line(self):
        x,y = self.close_race()
        self.move(x,0.98,"near")
        far = self.move(x,0.875,"far")
        self.move(x,0.875,"tie")
        self.move(y,0.5,"wrong way")
        self.move(x,0.5,"conditional",**{"with":"other clock"})
        self.good()
        self.reason("llama.cpp: could be slower, at 105 (far)")
        self.word(B,"could be slower, at 105 (far)")
        self.assertEqual(self.pair()["for_best"],"a")
        far["times"] = 0.87500001
        self.data["bounds"][2]["times"] = None
        self.good()
        self.reason("")
        self.assertEqual(self.pair()["order"],"a")

    def test_second_caution_and_least_move_both_sides(self):
        x,y = self.close_race(125,80,least=10)
        self.data["cautions"] = [line("set","sessions",percent=10)]
        self.move(x,0.88,"charge")
        other = self.move(y,1.25,"loss")
        self.good()
        self.reason("sessions, and no more than 10 % apart after the allowances; "
                    "MLX: could be faster, at 100 (loss); llama.cpp: could be slower, at 110 (charge); "
                    "the two are 10 tokens/s or less apart after the allowances")
        self.word(B,"sessions")
        self.word(B,"MLX: could be faster, at 100 (loss)")
        self.word(B,"could be slower, at 110 (charge)")
        other["times"] = 1.2499999
        self.good()
        self.reason("")

    def test_second_draw_and_factor_at_equality(self):
        x,y = self.close_race(150,100)
        x["context"] = 1024
        y["drawn"] = True
        self.data["allowances"] = [dict(id="length",fact="context",slower=20,faster=20)]
        self.data["cautions"] = [line("drawn","draw",percent=10)]
        # 150 * .924 = 100 * 1.05 * 1.2 * 1.1 exactly.
        move = self.move(x,0.924,"late")
        self.good()
        self.reason("MLX: draw; llama.cpp: could be slower, at 139 (late)")
        self.word(B,"MLX: draw")
        move["times"] = 0.924001
        self.good()
        self.reason("")

    def test_second_runs_charge_time_to_a_speed(self):
        x,y = self.close_race(180,100)
        # 1/120 + (1/.75 - 1)/180 = 11/1080, a little over 1/100.
        passes(x)[0]["values"][RATE]["v"] = 120
        move = self.move(x,0.75,"charge",low=180,high=180)
        self.good()
        self.reason("llama.cpp: could be slower, at 135 (charge); "
                    "the runs of the two overlap, or they are too few: it takes more of them")
        # At .8 the worst run is 720/7, while scaling it would give only 96.
        move["times"] = 0.8
        self.good()
        self.reason("")

    def test_second_runs_touch_as_times(self):
        x,y = self.close_race(50,90,FIRST)
        passes(x)[2]["values"][FIRST]["v"] = 70
        passes(y)[0]["values"][FIRST]["v"] = 80
        move = self.move(x,1.2,"late",FIRST)
        self.good()
        self.reason("llama.cpp: could be slower, at 60 (late); "
                    "the runs of the two overlap, or they are too few: it takes more of them",
                    2,3,FIRST)
        move["times"] = 1.1999999
        self.good()
        self.reason("",2,3,FIRST)

    def test_second_estimate_moves_end_but_says_centre(self):
        x,y = self.close_race()
        set_value(x,RATE,125,how="estimate",low=120,high=130)
        self.move(x,0.875,"late")
        self.good()
        self.reason("llama.cpp: could be slower, at 109 (late)")
        set_value(x,RATE,125,how="estimate",low=105,high=130)
        self.good()
        self.reason("an estimate that does not decide it")
        self.assertFalse(self.pair()["may"])

    def test_second_uses_the_order_clock_and_waits_for_first(self):
        x,y = self.close_race()
        set_value(x,RATE,150,order=120)
        self.move(x,0.875,"charge")
        self.good()
        self.reason("llama.cpp: could be slower, at 105 (charge)")
        self.data["cautions"] = [line("set","different",percent=None)]
        self.good()
        self.reason("different")
        self.data["cautions"] = []
        set_value(x,RATE,150,order=105)
        self.good()
        self.reason("")
        self.assertEqual(self.pair()["order"],"same")

    def test_word_only_one_owner_and_one_rule_per_text(self):
        x,y = self.close_race()
        self.data["asides"] = [dict(id=k,label=text,measures=[PROMPT])
                               for k,text in [("a","first word"),("b","second word")]]
        self.data["cautions"] = [
            dict(line("word","first word",percent=7),id="general"),
            line("word","second word",percent=None),
            line("word","first word",runtime=B,percent=None)]
        self.good()
        self.reason("")
        x["asides"] = ["a","b"]
        self.good()
        self.reason("llama.cpp: second word; llama.cpp: first word")
        self.word(B,"first word")
        y["asides"] = ["a","b"]
        self.good()
        self.reason("")
        x["asides"] = []
        self.good()
        self.reason("MLX: second word")
        self.word(B,"MLX: second word")

    def test_slower_hidden_value_can_take_a_mark(self):
        a,b,c,hidden = self.load("too few runs")
        for x,v in ((a,100),(b,80),(c,120),(hidden,110)):
            set_value(x,RATE,v)
        c["context"] = 1024
        self.data["allowances"] = [dict(id="length",fact="context",slower=20,faster=20)]
        self.good()
        self.assertEqual(self.pair(1,3)["order"],"same")
        self.assertEqual(self.pair(1,4)["order"],"b")
        self.assertTrue(self.pair(1,4)["strongest"])
        self.word(A,"MLX: older version faster: 110 (1 of 3 passes)")
        self.assertFalse(any("faster: 110" in str(w) for w in self.cells[C]["beside"]["newest"]))
        self.damage(self.pair(1,4),"b",3,"pair")

    def test_two_hidden_winners_choose_best_then_newest_measured(self):
        a,b,c,one,two = self.load("too few runs, the second one")
        one["asides"] = []
        one["day"],two["day"] = two["day"],one["day"]
        for v,release in [(480,"0.31.0"),(470,"0.31.0"),(460,"0.32.0")]:        # 470 is a tie: the later day goes first
            set_value(two,RATE,v)
            self.good()
            pair, = [p for p in self.pairs if p["a"] == 1 and p["view"] == "newest"
                     and p["measure"] == RATE and p.get("strongest")]
            self.assertEqual(self.view["numbers"][str(pair["b"])]["release"],release)
            self.assertEqual(pair["order"],"b")

    def test_second_draw_comes_after_moving_the_loser(self):
        x,y = self.close_race(50,100,FIRST)
        y["drawn"] = True
        set_value(y,RATE,20)
        self.data["cautions"] = [line("drawn","one draw",percent=50)]
        # First scale 100 to 77.5 ms, then take off half a 50 ms reply step.
        move = self.move(y,0.775,"loss",FIRST)
        self.good()
        self.reason("MLX: one draw; MLX: could be faster, at 78 (loss)",2,3,FIRST)
        move["times"] = 0.775001
        self.good()
        self.reason("",2,3,FIRST)

    def test_second_limit_with_repeating_context_ratio(self):
        x,y = self.close_race(200,100)
        x["context"],y["context"] = 3000,4000
        self.data["allowances"] = [dict(id="length",fact="context",slower=80,faster=20),
                                   dict(id="cap",fact="context",slower="ratio")]
        self.move(x,0.7,"charge")
        self.good()
        self.reason("llama.cpp: could be slower, at 140 (charge)")

    def test_wall_clock_factor_and_caution_limit(self):
        x,y = self.close_race(150,100)
        x["context"] = 1024
        self.data["allowances"] = [dict(id="length",fact="context",slower=20,faster=20)]
        caution = line("set","sessions",percent=10)
        self.data["cautions"] = [caution]
        left = self.move(x,None,"by the wall clock",low=132,high=132,**{"with":"wall clock"})
        self.good()
        self.reason("")
        right = self.move(y,None,"second",**{"with":"wall clock"})
        right["because"] = "by the wall clock"
        self.good()
        both = "MLX: as shown (by the wall clock); llama.cpp: could be slower, at 132 (by the wall clock)"
        self.reason(both)
        self.word(B,"could be slower, at 132 (by the wall clock)")
        caution["percent"] = 30
        held = "sessions, and no more than 30 % apart after the allowances"
        self.good()
        self.reason(held)
        left.update(low=126,high=126)
        self.good()
        self.reason(held+"; "+both.replace("132","126"))

    def test_end_digits_compare_with_the_printed_value(self):
        x,y = self.close_race(30,33,FIRST)
        move = self.move(x,None,"clock",FIRST,low=30.04,high=30.04)
        self.data["widths"][0]["percent"] = 9.99
        self.good()
        self.reason("llama.cpp: could be a little slower than shown (clock)",2,3,FIRST)
        move.update(low=30.0001,high=30.0001)
        self.data["widths"][0]["percent"] = 9.9999
        self.good()
        self.reason("llama.cpp: could be a little slower than shown (clock)",2,3,FIRST)

    def test_two_runtime_mark_does_not_name_answers_of_faster_rival(self):
        a,b,c = self.load()
        for x,v in ((a,80),(b,120),(c,100)):
            set_value(x,RATE,v)
        self.good()
        self.assertIn(RATE,self.cells[C]["best_in"][A+"~"+C]["newest"])
        self.assertEqual(self.pair()["order"],"a")
        rates = [w["text"] for w in self.cells[C]["beside"]["newest"] if w["measure"] == RATE]
        self.assertFalse([text for text in rates if text.startswith("answers right")])

    def test_lexical_kept_source_includes_every_record(self):
        *_,kept = self.load("kept beside")
        kept["source"] = ["z.json","a.json"]
        kept.pop("records",None)
        self.data["options"] = dict(self.data["options"],
                                    source_base=dict(id="source_base",value="records/"))
        self.good()
        group, = self.view["kept_beside"]
        self.assertEqual(group["source"],"records/a.json")
        self.damage(group,"source","records/z.json")

    def test_own_name_as_subject_when_order_clock_reverses_the_mark(self):
        a,b,c,hidden = self.load("too few runs")
        set_value(a,RATE,100)
        set_value(b,RATE,80)
        set_value(c,RATE,120,order=90)
        set_value(hidden,RATE,150)
        self.good()
        text = "MLX has a faster number that is not shown"
        self.reason(text,1,3)
        self.word(C,text)
        for words in self.cells[C]["beside"].values():
            subject = next(w for w in words if w == dict(text=text,measure=RATE))
            for prefix in ("MLX ", "MLX has "):
                self.damage(subject,"text",text.removeprefix(prefix),"beside")

    def test_hidden_line_before_best_value_but_after_printed_winner(self):
        a,b,c,one,two = self.load("too few runs, the second one")
        one["asides"] = []
        for x,v in zip(self.xs,(100,75,95,90,85)):
            set_value(x,RATE,v)
        self.data["bounds"] = [dict(id=name,launch=x["id"],measure=RATE,low=80,
                                    high=v,because=name,takes="mark")
                               for x,name,v in [(one,"first",106),(two,"second",120)]]
        self.good()
        self.assertTrue(self.pair(1,4)["strongest"])
        self.assertEqual(self.pair(1,4)["veto"],[1])
        self.word(A,"MLX: could be faster, at 106 (first)")
        self.damage(self.pair(1,4),"b",5,"pair")
        # Equality at the width cannot take the mark.
        self.data["bounds"][0]["high"] = 105
        self.good()
        self.assertEqual(self.pair(1,5)["veto"],[1])
        set_value(one,RATE,106)
        self.good()
        self.assertEqual(self.pair(1,4)["order"],"b")
        self.assertNotIn("veto",self.pair(1,4))

    def test_weak_hidden_line_uses_unselected_candidate_for_doubt(self):
        a,b,c,one,two = self.load("too few runs, the second one")
        one["asides"] = []
        for x,v in zip(self.xs,(100,75,95,90,85)):
            set_value(x,RATE,v)
        self.data["bounds"] = [dict(id="weak",launch=one["id"],measure=RATE,low=90,
                                    high=110,because="other file",takes="weak mark")]
        self.good()
        self.assertFalse(any(p.get("strongest") and p["a"] == 1 and p["measure"] == RATE
                             for p in self.pairs))
        self.data["bounds"].append(dict(id="doubt",launch=two["id"],measure=RATE,
                                        low=85,high=115,because="unselected"))
        self.good()
        self.assertTrue(self.pair(1,4)["strongest"])
        self.assertEqual(self.pair(1,4)["veto"],[1])
        self.word(A,"MLX: could be faster, at 110 (other file)")
        self.assertNotIn("unselected",str(self.cells[A]["beside"]))
        self.damage(self.pair(1,4),"veto",[])

    def test_open_end_of_target_does_not_choose_slower_challenger(self):
        a,b,c,hidden = self.load("too few runs")
        for x,v in zip(self.xs,(100,75,95,90)):
            set_value(x,RATE,v)
        self.data["bounds"] = [dict(id="open",launch=a["id"],measure=RATE,
                                    high=100,because="unknown")]
        self.good()
        self.assertEqual(self.pair(1,3)["veto"],[1])
        self.assertFalse(any(p.get("strongest") and p["a"] == 1 and p["measure"] == RATE
                             for p in self.pairs))

    def test_form_for_each_slower_runtime(self):
        a,b,c = self.load()
        for x,v in zip(self.xs,(120,110,100)):
            set_value(x,RATE,v)
        self.data["forms"] = [dict(id=rt,runtime=rt,measure=RATE,says=text,times=1.2)
                              for rt,text in [(C,"second"),(B,"next")]]
        self.good()
        self.word(A,"llama.cpp: another public form next")
        self.word(A,"MLX: another public form second")
        self.assertEqual(self.pair(1,3)["order"],"a")

    def test_nonpositive_speed_at_upper_end_is_unknown(self):
        a,b,c = self.load()
        set_value(c,RATE,380,how="estimate",low=360,high=0)
        self.good()
        self.assertIsNone(self.view["numbers"]["3"]["values"][RATE]["high"])
        self.assertFalse(self.pair(1,3)["may"])

    def test_same_public_form_from_a_move_and_a_list_is_said_once(self):
        a,b,c = self.load()
        for x,v in zip(self.xs,(120,110,100)):
            set_value(x,RATE,v)
        text = "another public form might be faster"
        self.data["forms"] = [dict(id="form",runtime=B,measure=RATE,says="might be faster",times=1.1)]
        self.data["cautions"] = [line("own","*",percent=None)]
        b["for_order"] = [dict(says=text,measures=[RATE],times=1.1,**{"as":"behind"})]
        self.good()
        self.assertIn("llama.cpp: "+text,self.pair(1,2)["why"])
        word = dict(text="llama.cpp: "+text,measure=RATE)
        self.assertEqual(self.cells[A]["beside"]["newest"].count(word),1)
        self.damage(self.cells[A]["beside"],"newest",self.cells[A]["beside"]["newest"]+[word],"beside")


if __name__ == "__main__":
    unittest.main()
