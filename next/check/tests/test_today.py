"""Ask a small independent renderer, without a real checkout or benchmark data."""
import csv
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import stand_in, table, today
from next.check.tests.test_table import catalog, launch

RATE = "decode_tps"


class Board:
    LONG_CONTEXT_TOKENS = 100

    def __init__(self):
        self.front = None
        self.same = False
        self.why = ["phone too warm"]
        self.pooled = []
        self.asked = []
        self.answers = []
        self.lines = []

    def plain_arm(self,runtime):
        return runtime.split("-")[0]

    def _reads_warm(self,*args):
        return True

    def arm_row(self,rows,include_cpu_capped,first=False,later=False):
        assert include_cpu_capped and self._reads_warm()
        way = "first" if first else "later" if later else "usual"
        self.pooled.append((way,[r["runtime"] for r in rows]))
        return dict(value=float(rows[0][way]),open={"original":True})

    def painted(self,platform,task,one,measure):
        return one[1]["value"]

    def long_answers(self,rows):
        self.answers.append(len(rows))
        return len(rows)

    def long_answer(self,rows,answers):
        return {"open":{"long":answers}}

    def settled(self,platform,task,line):
        self.asked.append(self._reads_warm())
        self.lines.append(line)
        return {i:(rt,dict(arm,settled=True)) for i,(rt,arm) in line.items()}

    def order(self,platform,task,a,b,measure):
        assert a[1]["settled"] and b[1]["settled"]
        self.asked.append(self._reads_warm())
        return self.front

    def about_the_same(self,*args):
        self.asked.append(self._reads_warm())
        return self.same

    def not_ranked(self,*args):
        self.asked.append(self._reads_warm())
        return self.why


class Today(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        summary = self.root/today.SUMMARY
        summary.parent.mkdir(parents=True)
        self.board = Board()
        self.inputs = []
        numbers,cells = {},{}
        with summary.open("w",newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow("source source_record platform task runtime usual first later".split())
            for i,rt in enumerate(["alpha-gpu","beta","gamma"],1):
                key = None if i == 1 else str(i)
                source = "one" if i == 1 else "many"
                self.inputs.append(dict(source=source,record=key,went="number",to=[i]))
                numbers[str(i)] = dict(runtime=rt,file={"mark":rt},values={RATE:{"v":100/i}})
                cells[rt] = dict(show={"newest":{RATE:i}})
                for name in ([rt,"alpha-cuda","foreign"] if i == 1 else [rt]):
                    writer.writerow(["results/raw/"+source,key,"mac","native-benchmark-100x20",
                                     name,100/i,100/i,10/i])
        self.row = dict(id="r1",condition="usual",cells=cells)
        self.view = dict(numbers=numbers,rows=[self.row],views=[dict(id="newest")])
        self.pair = dict(a=1,b=2,row="r1",view="newest",measure=RATE,order="a",may=True)

    def ask(self,**kwargs):
        self.counts = {}
        self.log = StringIO()
        with redirect_stderr(self.log):
            return today.faults(self.root,self.view,[self.pair],self.inputs,
                                program=(self.board,self.board),counts=self.counts,**kwargs)

    def test_orders_and_coordinates(self):
        message, = self.ask()
        self.assertIn("beta number 2",message)
        self.assertIn("number 1 ahead",message)
        self.assertIn("phone too warm",message)
        self.assertIn("[today-withheld",message)
        finding = table.finding(message)
        self.assertEqual((finding["row"],finding["view"],finding["runtime"],finding["measure"]),
                         ("r1","newest","alpha-gpu",RATE))
        self.board.same = True
        self.assertIn("[today-same",self.ask()[0])
        self.board.same = False
        self.board.front = (1,"other")
        self.assertIn("[today-reversed",self.ask()[0])
        self.pair["order"] = "b"
        self.assertEqual(self.ask(),[])

    def test_first_replies_entire_line_and_long_answers(self):
        self.row["condition"] = "4bit+first"
        self.ask()
        self.assertEqual(self.board.answers,[5])
        self.assertEqual(self.board.pooled,[("first",["alpha-gpu","alpha-cuda"]),
                                           ("first",["beta"]),("first",["gamma"])])
        self.assertEqual(self.board.asked,[False]*4)
        self.assertTrue(self.board._reads_warm())
        line, = self.board.lines
        self.assertEqual(set(line),{1,2,3})
        self.assertEqual(line[1][1]["open"],{"original":True,"long":5})
        with patch.object(self.board,"order",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.ask()
        self.assertTrue(self.board._reads_warm())

    def test_match_paints_first_cold_and_restores_warm_reads(self):
        numbers = today.Numbers(self.root,(self.board,self.board),self.view,self.inputs)
        def painted(platform,task,one,measure):
            return 0 if self.board._reads_warm() else one[1]["value"]
        with patch.object(self.board,"painted",side_effect=painted):
            self.assertIsNotNone(numbers.match(1,RATE,True))
        self.assertTrue(self.board._reads_warm())
        with patch.object(self.board,"painted",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                numbers.match(2,RATE,True)
        self.assertTrue(self.board._reads_warm())

    def test_first_and_later_values_cannot_substitute_for_each_other(self):
        numbers = today.Numbers(self.root,(self.board,self.board),self.view,self.inputs)
        numbers.groups[1][0].update(first="90",usual="100",later="100")
        self.assertIsNone(numbers.match(1,RATE,True))
        self.assertEqual([way for way,_ in self.board.pooled],["first"])
        numbers.groups[2][0].update(first="50",usual="40",later="30")
        self.assertIsNone(numbers.match(2,RATE,False))
        self.assertEqual([way for way,_ in self.board.pooled],["first","usual","later"])
        self.assertIsNotNone(numbers.match(2,RATE,True))

    def test_after_startup_uses_only_first_replies(self):
        self.view["numbers"]["1"]["conditions"] = {"reply":"after start-up"}
        self.ask()
        self.assertEqual([way for way,_ in self.board.pooled], ["first"] * 3)
        self.assertEqual(self.board.asked, [False] * 4)
        self.view["numbers"]["1"]["values"][RATE]["v"] = 10
        self.board.pooled.clear()
        self.assertEqual(self.ask(), [])
        self.assertEqual(self.counts["newest"]["unasked"], 1)
        self.assertEqual([way for way,_ in self.board.pooled], ["first"] * 3)
        self.view["numbers"]["1"]["conditions"]["reply"] = "later"
        self.board.pooled.clear()
        self.assertTrue(self.ask())
        self.assertEqual([way for way,_ in self.board.pooled], ["usual","later","usual","usual"])

    def test_match_reads_each_numbers_reply_condition(self):
        numbers = today.Numbers(self.root,(self.board,self.board),self.view,self.inputs)
        for i,reply in enumerate(("first","after start-up","later"),1):
            numbers.numbers[str(i)]["conditions"] = {"reply":reply}
            numbers.groups[i][0]["first"] = "0"
            self.assertEqual(numbers.match(i,RATE,False) is None, i != 3)
        self.assertEqual([way for way,_ in self.board.pooled], ["first","first","usual"])

    def test_only_access_reasons_on_two_public_files(self):
        self.board.why = sorted(today.ACCESS)
        lists = {"files":[{"mark":"original","also":["alpha-gpu"],"from":"hf:example"},
                          {"mark":"beta","public":True}]}
        self.assertEqual(self.ask(lists=lists),[])
        self.assertEqual(self.counts["newest"]["public"],1)
        lists["files"].pop()
        self.assertTrue(self.ask(lists=lists))
        launches = [{"file":{"mark":"beta","public":True}}]
        self.assertEqual(self.ask(lists=lists,launches=launches),[])
        self.board.why.append("its own page calls it a test file")
        self.assertTrue(self.ask(lists=lists,launches=launches))

    def test_missing_and_differently_printed_values(self):
        self.view["numbers"]["1"]["values"][RATE]["v"] = 100.06
        self.assertEqual(self.ask(),[])
        self.assertEqual(self.log.getvalue().count("\n"),1)
        self.assertIn("newest 1 of 1",self.log.getvalue())
        self.assertFalse(self.board.asked)
        self.view["numbers"]["1"]["values"][RATE]["v"] = 10
        self.assertTrue(self.ask())
        self.assertIn("newest 0 of 1",self.log.getvalue())
        self.assertTrue(all(self.board.asked))
        self.inputs[1]["record"] = "not in summary"
        self.assertEqual(self.ask(),[])
        self.assertIn("newest 1 of 1",self.log.getvalue())

    def test_auto_checkout_needs_real_records_and_matching_raw_source(self):
        scripts = self.root/"scripts"
        scripts.mkdir()
        for name in ("render_leaderboard.py","row_colours.py"):
            (scripts/name).touch()
        xs = [launch(1,rt=2),launch(2,speed=70)]
        data = catalog()
        docs = stand_in.produce(xs,data)
        records = [e["source"] for e in docs[2]]
        with patch.object(today,"__file__",str(self.root/"next/check/today.py")), \
                patch.object(today,"faults",return_value=["last"]) as ask:
            with patch.object(Path,"open",side_effect=AssertionError):
                self.assertEqual(table.faults(xs,data,*docs,records=records),[])
            path = self.root/"results/raw"/records[0]
            path.parent.mkdir()
            path.touch()
            self.assertEqual(table.faults(xs,data,*docs),[])
            self.assertEqual(table.faults(xs,data,*docs,records=records,today=False),[])
            ask.assert_not_called()
            self.assertEqual(table.faults(xs,data,*docs,records=records)[-1]["text"],"last")
            self.assertEqual(ask.call_args.args[0],self.root)
            docs[0]["contract"] = 0
            found = table.faults(xs,data,*docs,today=self.root)
            self.assertGreater(len(found),1)
            self.assertEqual(found[-1]["text"],"last")

    def test_no_candidate_needs_a_summary(self):
        for change in (dict(may=False),dict(strongest=True),dict(order="same"),
                       dict(order="open"),dict(measure="total_ms")):
            with patch.object(Path,"open",side_effect=AssertionError):
                self.assertEqual(today.faults(self.root,self.view,[dict(self.pair,**change)],self.inputs),[])

    def test_explicit_checkout_imports_its_scripts_and_restores_search_path(self):
        import sys
        scripts = self.root/"scripts"
        scripts.mkdir()
        (scripts/"render_leaderboard.py").write_text("""
from next.check.tests.test_today import Board
board = Board()
plain_arm = board.plain_arm
arm_row = board.arm_row
long_answers = board.long_answers
long_answer = board.long_answer
LONG_CONTEXT_TOKENS = board.LONG_CONTEXT_TOKENS
settled = board.settled
order = board.order
about_the_same = board.about_the_same
not_ranked = board.not_ranked
""")
        (scripts/"row_colours.py").write_text("from render_leaderboard import board\npainted = board.painted\n")
        xs = [launch(1,rt=2,source=["one"],ms=None),
              launch(2,source=["many"],records=[dict(source="many",record="2")],speed=50,ms=None)]
        data = catalog()
        docs = stand_in.produce(xs,data)
        original = sys.path[:]
        previous = sys.modules.get("render_leaderboard")
        with redirect_stderr(StringIO()):
            found = table.faults(xs,data,*docs,today=self.root)
        self.assertEqual(sys.path,original)
        self.assertIs(sys.modules.get("render_leaderboard"),previous)
        self.assertEqual([f["view"] for f in found],["newest","fastest","day"])
        self.assertTrue(all("[today-withheld" in f["text"] for f in found))


if __name__ == "__main__":
    unittest.main()
