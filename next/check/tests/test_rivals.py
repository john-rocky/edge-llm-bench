"""Only an actual appearance can restore a demoted challenger."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from check.tests.test_table import cell, launch, number, reading
from check.tests.test_v5 import Witness, RATE, TOTAL, pair
from check.tests.test_v10 import aside


class Rivals(Witness):
    def setUp(self):
        super().setUp()
        self.data["asides"] = [aside("old","old method")]

    def test_all_demoted_only_shown_numbers_can_challenge(self):
        newest = launch(1,rel=3,speed=100,ms=40,asides=["old"])
        fastest = launch(2,rel=2,speed=110,ms=30,asides=["old"])
        hidden = launch(3,rel=1,speed=500,ms=35,asides=["old"])
        other = launch(4,rt=2,speed=180,ms=20)
        self.good(newest,fastest,hidden,other)
        self.chose(1,3)
        self.chose(2,3,"fastest")
        self.assertFalse(any(p["b"] == number(self.view,3) for p in self.pairs))
        for mode in ("newest","day","fastest"):
            self.assertIn(RATE,cell(self.view,2)["best"][mode])
        for mode in ("newest","day"):
            self.assertTrue(pair(self.docs,RATE,mode,4,2)["strongest"])
            self.spoil(lambda d:pair(d,RATE,mode,4,2).update(b=number(d[0],3)),"missing from pairs")

    def test_day_alone_reveals_a_demoted_representative(self):
        a = launch(1,day=2,rel=2,speed=100,asides=["old"])
        b = launch(2,day=1,speed=300,ms=80,asides=["old"])
        other = launch(3,rt=2,day=1,speed=200)
        self.good(a,b,other)
        self.chose(2,1,"day")
        for mode in ("newest","fastest"):
            self.chose(1,2,mode)
            self.assertTrue(pair(self.docs,RATE,mode,3,2)["strongest"])
            self.assertEqual(pair(self.docs,RATE,mode,3,1)["order"],"open")
            self.assertNotIn(RATE,cell(self.view,2)["best"].get(mode,[]))
        self.data["views"] = self.data["views"][:2]
        self.good(a,b,other)
        self.assertFalse(any(p.get("strongest") for p in self.pairs))
        self.assertIn(RATE,cell(self.view,2)["best"]["newest"])

    def test_day_does_not_replace_the_rows_variant_representative(self):
        a = launch(1,day=2,speed=100)
        b = launch(2,day=1,speed=300,asides=["old"])
        other = launch(3,rt=2,day=1,speed=200)
        self.good(a,b,other)
        self.chose(2,1,"day")
        for mode in ("newest","fastest"):
            self.chose(1,2,mode)
            self.assertIn(RATE,cell(self.view,2)["best"][mode])
            self.assertFalse(any(p["view"] == mode and p.get("strongest") for p in self.pairs))

    def test_newest_challenges_only_for_its_printed_measure(self):
        self.data["runtimes"][1]["counted_apart"] = ["p","q"]
        prompt = "prefill_tps"
        self.data["measures"].append(dict(id=prompt,label="Prompt",better="high",digits=0))
        a = launch(1,speed=100,ms=50)
        b = launch(2,program="q",speed=300,ms=60,asides=["old"])
        other = launch(3,rt=2,speed=200,ms=40)
        for x,v in ((b,300),(other,200)):
            x["passes"][0]["values"][prompt] = reading(v)
        self.good(a,b,other)
        for mode in ("newest","fastest","day"):
            self.chose(2,1,mode,prompt)
            self.chose(1,2,mode,RATE)
            self.chose(1,2,mode,TOTAL)
            self.assertIn(RATE,cell(self.view,2)["best"][mode])
            self.assertFalse(any(p["measure"] != prompt and p["b"] == number(self.view,2)
                                 for p in self.pairs))


if __name__ == "__main__":
    import unittest
    unittest.main()
