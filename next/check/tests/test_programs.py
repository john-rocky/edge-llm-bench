"""Publish from launches, check the selected ids, then corrupt one field at a time."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from check.tests.test_table import cell, launch, number, reading, shown
from check.tests.test_v5 import Witness, RATE, TOTAL, FIRST, pair
from check.tests.test_v10 import aside

PROMPT = "prefill_tps"
PEAK, STEADY = "memory_mb", "memory_steady_mb"


def program(i, name, rate, prompt, first, ms, **kwargs):
    x = launch(i, program=name, speed=rate, ms=ms, **kwargs)
    values = x["passes"][0]["values"]
    for m,v in ((PROMPT,prompt), (FIRST,first), (PEAK,500+i), (STEADY,400+i)):
        if v is not None:
            values[m] = reading(v)
    return x


class Programs(Witness):
    def setUp(self):
        super().setUp()
        self.runtime = next(r for r in self.data["runtimes"] if r["id"] == "ru1")
        self.runtime["counted_apart"] = ["one", "two"]
        for m in (PROMPT,FIRST,PEAK,STEADY):
            self.data["measures"].append(dict(id=m, label=m, better="high" if m == PROMPT else "low",
                                               between=m in (PROMPT,FIRST), digits=0))
        self.data["asides"] = [aside("note","a note",[]), aside("trial","trial",["newest","day"]),
                               dict(aside("wrong","wrong prompt",[],False), wrong=True, measures=[PROMPT])]
        self.a = program(1,"one",200,100,20,50)
        self.b = program(2,"two",100,300,10,60)
        self.rival = program(3,"other",150,200,15,55,rt=2)

    def test_missing_release_groups(self):
        self.good(self.a, self.b)
        self.spoil(lambda d: d[0]["runtimes"][1].pop("counted_apart"), "counted_apart")

    def test_picks_marks_and_pairs(self):
        self.good(self.a,self.b,self.rival)
        for mode in ("newest","fastest","day"):
            for m in (RATE,TOTAL,PEAK,STEADY):
                self.chose(1,2,mode,m)
            for m in (PROMPT,FIRST):
                self.chose(2,1,mode,m)
            for m,lid in ((RATE,1),(PROMPT,2),(FIRST,2)):
                self.assertIn(m,cell(self.view)["best"][mode])
                self.assertIn(m,cell(self.view)["best_in"]["ru2~ru1"][mode])
                self.assertEqual(pair(self.docs,m,mode,3,lid)["order"],"b")
            self.assertNotIn("another program faster",str(cell(self.view)["beside"]))
        self.spoil(lambda d:pair(d,PROMPT,a=3,z=2).update(b=number(d[0],1)),"missing from pairs")
        self.spoil(lambda d:cell(d[0])["best"]["newest"].remove(PROMPT),"shows best")
        self.spoil(lambda d:cell(d[0])["best_in"]["ru2~ru1"]["newest"].remove(FIRST),"best_in")

    def test_absent_values_and_words(self):
        values = self.a["passes"][0]["values"]
        for m in (PEAK,STEADY,PROMPT):
            del values[m]
        self.b["asides"] = ["note"]
        self.good(self.a,self.b)
        self.chose(2,1,m=PROMPT)
        for m in (PEAK,STEADY):
            self.assertNotIn(m,cell(self.view)["show"]["newest"])
            self.spoil(lambda d:cell(d[0])["show"]["newest"].update({m:number(d[0],2)}),"selection")
        self.words([dict(text="a note",measure=m) for m in (PROMPT,FIRST)])
        self.spoil(lambda d:cell(d[0])["beside"]["newest"][0].update(measure=RATE),"beside")

    def test_context_words_follow_the_numbers_in_measure_order(self):
        self.b["context"] = 2048
        self.data["allowances"] = []
        self.good(self.a,self.b,self.rival)
        words = cell(self.view)["beside"]["newest"]
        contexts = [w for w in words if isinstance(w,dict) and w["text"].startswith("context ")]
        self.assertEqual(contexts, [dict(measure=m,text="context 2,048" if m in (PROMPT,FIRST)
                                        else "context 1,024") for m in (RATE,TOTAL,PROMPT,FIRST,PEAK,STEADY)])
        text = "whether a longer context helps has not been measured"
        self.assertEqual([w for w in words if isinstance(w,dict) and w["text"] == text],
                         [dict(text=text,measure=m) for m in (PROMPT,FIRST)])
        self.spoil(lambda d:cell(d[0])["beside"]["newest"].append(dict(text=text,measure=RATE)),"beside")

    def test_unchecked_guest_only_for_its_newest_measure(self):
        # Both are unchecked. The trial warning disappears in fastest, but
        # the second program was admitted only to supply a missing prompt.
        a = program(1,"one",100,None,20,60,mark=4)
        b = program(2,"two",200,300,10,50,mark=5,asides=["trial"])
        self.good(a,b)
        for mode in ("newest","fastest"):
            self.chose(2,1,mode,PROMPT)
            for m in (RATE,FIRST,TOTAL,PEAK,STEADY):
                self.chose(1,2,mode,m)

    def test_competing_files_settings_releases_and_sets(self):
        # Each third number has the best prompt but loses the program pick.
        for change in (dict(mark=2),dict(settings={"threads":8}),dict(rel=0),dict(day=1)):
            with self.subTest(change=change):
                a = program(1,"one",200,100,20,50,day=2,settings={"threads":4})
                other = program(4,"one",150,900,5,80,**(dict(day=2,settings={"threads":4}) | change))
                self.good(a,self.b,other)
                self.chose(2,4,m=PROMPT)
                self.chose(2,4,"fastest",PROMPT)

    def test_fastest_picks_a_different_release_before_comparing_programs(self):
        old = program(4,"one",80,400,15,30,rel=0)
        self.good(self.a,self.b,old)
        self.chose(1,4,m=RATE)
        self.chose(2,4,m=PROMPT)
        self.chose(4,1,"fastest",TOTAL)
        self.chose(4,2,"fastest",PROMPT)
        self.chose(2,1,"fastest",RATE)
        self.chose(2,4,"fastest",FIRST)

    def test_three_numbers_one_program_and_shared_release_count(self):
        b = program(2,"one",100,300,10,60,mark=2)
        c = program(3,"one",120,400,5,80,rel=0)
        self.good(self.a,b,c)
        self.chose(1,2,m=PROMPT)
        self.chose(1,3,"fastest",FIRST)
        del self.runtime["counted_apart"]
        self.good(self.a,self.b)
        self.chose(1,2,m=PROMPT)
        self.chose(1,2,"fastest",FIRST)

    def test_day_groups_before_program_picks(self):
        later = program(4,"two",300,400,5,30,day=2,rel=2)
        self.good(self.a,self.b,self.rival,later)
        self.chose(4,2,m=PROMPT)
        self.chose(2,4,"day",PROMPT)
        self.chose(1,4,"day",RATE)
        words = cell(self.view)["beside"]["day"]
        self.assertNotIn(dict(text="another program faster: 300",measure=RATE), words)
        self.assertIn(dict(text="newer version faster: 400",measure=PROMPT), words)

    def test_class_and_failed_files_precede_program_picks(self):
        for b in (program(2,"two",300,400,5,20,mark=9),program(2,"two",300,400,5,20,rel=None)):
            self.good(self.a,b)
            self.chose(1,2,m=PROMPT)
            self.chose(1,2,"fastest",FIRST)

    def test_checked_then_warning_then_correctness_then_value(self):
        self.b["asides"] = ["wrong"]
        self.good(self.a,self.b)
        self.chose(1,2,m=PROMPT)
        self.chose(2,1,m=FIRST)
        self.a["asides"] = ["trial"]
        self.good(self.a,self.b)
        self.chose(2,1,m=PROMPT)
        self.a["file"]["mark"] = "name:4"
        self.a["asides"] = []
        self.b["asides"].append("trial")
        self.good(self.a,self.b)
        self.chose(2,1,m=RATE)
        self.chose(2,1,m=PROMPT)


if __name__ == "__main__":
    import unittest
    unittest.main()
