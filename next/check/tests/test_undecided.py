"""Replay and audit both row fields for pairs without an order."""
import unittest

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_v5 import FIRST, RATE, TOTAL, catalog, estimate, launch, pair, reading, stand_in, table

RUNTIMES = "Runtime 2 and Runtime 1"
ESTIMATE = "an estimate that does not decide it"


class RowReasons(unittest.TestCase):
    def setUp(self):
        self.data = catalog()

    def estimate_launches(self):
        a = launch(1)
        a["passes"][0]["values"][RATE] = estimate(110,80,150)
        return a, launch(2,rt=2)

    def test_estimate_with_mark(self):
        docs = stand_in.produce(self.estimate_launches(),self.data)
        match = pair(docs)
        self.assertEqual((match["order"],match["may"],match["for_best"]),("open",False,"b"))
        row = docs[0]["rows"][0]
        self.assertEqual(row.get("undecided",{}).get("newest"),[f"{RUNTIMES}, {RATE}: {ESTIMATE}"])
        self.assertNotIn("open",row)

    def test_same_estimate_without_mark(self):
        self.data["machines"][0]["complete"] = {"*":{"launches":2}}
        xs = self.estimate_launches()
        docs = stand_in.produce(xs,self.data)
        match = pair(docs)
        self.assertEqual((match["order"],match["may"],match.get("for_best")),("open",False,None))
        row = docs[0]["rows"][0]
        self.assertEqual(row["open"]["newest"],[f"{RUNTIMES}: too few runs",f"{RUNTIMES}, {RATE}: {ESTIMATE}"])
        self.assertNotIn("undecided",row)
        row["undecided"] = {"newest":[row["open"]["newest"][1]]}
        self.assert_difference(xs,docs,"undecided")

    def test_compared_without_an_order(self):
        self.data["cautions"] = [dict(id="launch",fact="own",says="*",percent=None)]
        a, b = launch(1,rt=2,speed=110), launch(2)
        a["for_order"] = [dict(says="warm",measures=[RATE])]
        docs = stand_in.produce([a,b],self.data)
        match = pair(docs)
        self.assertEqual((match["order"],match["may"]),("open",True))
        row = docs[0]["rows"][0]
        self.assertEqual(row.get("undecided",{}).get("newest"),[f"{RUNTIMES}, {RATE}: Runtime 2: warm"])
        self.assertNotIn("open",row)

    def test_group_reasons_by_measure(self):
        self.data["cautions"] = [dict(id="launch",fact="own",says="*",percent=None)]
        self.data["measures"].append(dict(id=FIRST,label="First token",better="low",unit="ms",digits=0))
        a, b = launch(1,rt=2,speed=110,ms=50), launch(2,ms=120)
        a["passes"][0]["values"][FIRST] = reading(2)
        b["passes"][0]["values"][FIRST] = reading(3)
        a["for_order"] = [dict(says="warm; still running",measures=[FIRST,RATE]),
                          dict(says="after load",measures=[TOTAL])]
        row = stand_in.produce([a,b],self.data)[0]["rows"][0]
        self.assertEqual(row.get("undecided",{}).get("newest"),[
            f"{RUNTIMES}, {RATE}, First token: Runtime 2: warm; still running",
            f"{RUNTIMES}, {TOTAL}: Runtime 2: after load",
        ])

    def test_report_wrong_missing_and_surplus_sentences(self):
        self.data["asides"] = [dict(id="barrier",label="different reply",compare=False,measures=[TOTAL])]
        a, b = self.estimate_launches()
        a["asides"] = ["barrier"]
        xs = a, b
        sentences = {"open":f"{RUNTIMES}, {TOTAL}: different reply",
                     "undecided":f"{RUNTIMES}, {RATE}: {ESTIMATE}"}
        for field in sentences:
            for change in ("wrong","missing","surplus"):
                with self.subTest(field=field,change=change):
                    docs = stand_in.produce(xs,self.data)
                    row = docs[0]["rows"][0]
                    for k, sentence in sentences.items():
                        row[k] = {view:[sentence] for view in ("newest","fastest","day")}
                    if change == "missing":
                        del row[field]["newest"]
                    else:
                        row[field]["newest"] = (["invented"] if change == "wrong"
                                                else [sentences[field],"invented"])
                    self.assert_difference(xs,docs,field)

    def test_empty_view_has_to_be_omitted(self):
        xs = self.estimate_launches()
        docs = stand_in.produce(xs,self.data)
        row = docs[0]["rows"][0]
        row.pop("open",None)
        row["undecided"] = {view:[f"{RUNTIMES}, {RATE}: {ESTIMATE}"]
                            for view in ("newest","fastest","day")}
        row["open"] = {"newest":[]}
        self.assert_difference(xs,docs,"open")

    def assert_difference(self, xs, docs, field):
        errors = table.faults(xs,self.data,*docs)
        self.assertEqual(len(errors),1,errors)
        error = errors[0]
        self.assertEqual((error.get("row"),error.get("view")),(docs[0]["rows"][0]["id"],"newest"))
        self.assertIn(f"shows {field} ",error["text"])
        self.assertIn(f"[{field} | rule ",error["text"])


if __name__ == "__main__":
    unittest.main()
