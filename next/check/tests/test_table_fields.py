"""Small publications with independently specified links, reasons and answers."""
from copy import deepcopy
import unittest

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import stand_in, table
from next.check.tests.test_table import catalog, launch


class Fields(unittest.TestCase):
    def setUp(self):
        self.data = catalog()

    def publish(self,*xs):
        self.xs = xs
        self.docs = stand_in.produce(xs,self.data)
        self.view = self.docs[0]
        return self.view

    def audit(self):
        return table.faults(self.xs,self.data,*self.docs)

    def test_latest_available_link_and_private_file(self):
        xs = [launch(i,start=f"2026-03-01T0{i}:00:00Z") for i in (3,1,2)]
        for x in xs:
            x["file"]["public"] = False
        xs[1]["file"]["link"] = "old"
        xs[2]["file"]["link"] = "new"
        file = self.publish(*xs)["numbers"]["1"]["file"]
        file["link"] = "new"
        self.assertEqual(self.audit(),[])
        file["link"] = "old"
        self.assertIn("file link 'old'",str(self.audit()))
        del file["link"],file["public"]
        file["unknown"] = "wrong"
        self.assertEqual([f["text"].split("shows file ")[1].split()[0] for f in self.audit()],
                         ["link","public","unknown"])

    def test_first_source_across_all_launches(self):
        view = self.publish(launch(1,broken="Stopped",source=["z","b"]),
                            launch(2,broken="Stopped",source=["y","a"]))
        entry = view["left_out"][0]
        entry["source"] = "a"
        self.assertEqual(self.audit(),[])
        entry["source"] = "b"
        self.assertIn("shows source 'b' but the launches give 'a'",str(self.audit()))

    def test_refused_each_scope_and_no_empty_keys(self):
        self.data["views"][0]["apart"] = ["day"]
        self.data["measures"][1]["between"] = False
        row = self.publish(launch(1,rt=2),launch(2,day=2))["rows"][0]
        row["refused"] = {scope:{"newest":{"decode_tps":["Runtime 2 and Runtime 1: another day"]}}
                          for scope in ("all","ru2~ru1")}
        self.assertEqual(self.audit(),[])
        row["refused"]["all"]["newest"]["decode_tps"].clear()
        row["refused"]["extra"] = {}
        self.assertEqual(len(self.audit()),2)
        del row["refused"]
        self.assertEqual([f["measure"] for f in self.audit()],["decode_tps"]*2)

    def test_shown_barrier_must_beat_hidden_comparison(self):
        from types import SimpleNamespace
        def rival(value,compared,hidden=False):
            a,z = SimpleNamespace(rt="a"),SimpleNamespace(rt="b",values={"time":{"v":value}})
            return SimpleNamespace(a=a,b=z,compared=compared,strongest=hidden,why="apart"),z
        b = SimpleNamespace(measures={"time":{"better":"low"}},
                            catalog={"runtimes":{rt:{"label":rt.upper()} for rt in "ab"}})
        rivals = [rival(50,False),rival(50,False),rival(30,True,True)]
        self.assertEqual(table.refusals(b,"time",rivals),["A and B: apart"])
        rivals.append(rival(80,True))
        self.assertEqual(table.refusals(b,"time",rivals),[])
        rivals.append(rival(20,False))
        self.assertEqual(table.refusals(b,"time",rivals),["A and B: apart"])

    def test_answers_only_for_the_other_runtime_and_strict_threshold(self):
        self.data["answers"] = [dict(mark=f"name:{i}",ok=True,text=f"{k} of 100 right")
                                for i,k in [(1,50),(2,56),(3,80)]]
        xs = [launch(1,rt=2,mark=1,ms=None,speed=200),launch(2,mark=2,ms=None),
              launch(3,rt=3,mark=3,ms=None)]
        c = self.publish(*xs)["rows"][0]["cells"]["ru2"]
        word = dict(text="answers right: 50 of 100; Runtime 1: 56 of 100",measure="decode_tps")
        c["beside_in"] = {"ru2~ru1":{v:[deepcopy(word)] for v in ("day","newest","fastest")}}
        self.assertEqual(self.audit(),[])
        c["beside_in"]["ru2~ru1"]["newest"][0]["text"] += "0"
        self.assertEqual([f["view"] for f in self.audit()],["newest"])
        del c["beside_in"]
        self.assertEqual(len(self.audit()),3)
        self.data["answers"][1]["text"] = "55 of 100 right"
        self.publish(*xs)
        self.assertEqual(self.audit(),[])

    def test_hash_seed_does_not_change_finding_order(self):
        import os
        from pathlib import Path
        import subprocess
        import sys
        script = """
from next.check import stand_in, table
from next.check.tests.test_table import catalog, launch
xs = [launch(1,rt=2),launch(2)]
data = catalog()
view,pairs,inputs = stand_in.produce(xs,data)
row = view["rows"][0]
row.pop("gap")
row["open"] = {v:["wrong"] for v in ("day","newest","fastest")}
for cell in row["cells"].values():
    cell["best_in"] = {"x":{},"y":{}}
    cell["show"] = {}
for n in view["numbers"].values():
    n["file"] = {"other":1}
print(table.faults(xs,data,view,pairs,[],records={"x","y","z"},today=False))
"""
        results = [subprocess.check_output([sys.executable,"-B","-c",script],
                       cwd=Path(__file__).resolve().parents[3],env=dict(os.environ,PYTHONHASHSEED=seed))
                   for seed in ("1","2")]
        self.assertIn(b"shows gap",results[0])
        self.assertNotIn(b"well-formed",results[0])
        self.assertEqual(*results)


if __name__ == "__main__":
    unittest.main()
