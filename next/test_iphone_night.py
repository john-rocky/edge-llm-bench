"""Several apps share a sitting even when one of them cannot be built."""
import io, json, os, unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import timedelta
from unittest.mock import patch
import engines, iphone, nights, releases, run, test_iphone, week
from test_nights import rule

LITE = "litert-lm", "v0.21.0"
LLAMA = "llama.cpp", "b123"
SWIFT = "mlx-swift", "0.33.1"


class Night(unittest.TestCase):
    def setUp(self):
        phone = self.phone = test_iphone.Phone()
        self.addCleanup(phone.doCleanups)
        phone.setUp()
        room = patch.dict(os.environ,BENCH_KEEP_FREE="0")      # a full disk of the computer that tests is none of these nights
        room.start()
        self.addCleanup(room.stop)
        self.root = phone.home/"results"
        self.orders = self.root/"orders"
        self.book = phone.book
        self.book["machines"]["iPhone18,1"].update(launches=1,rest=0,replies=4)
        self.book["nights"] = dict(test=rule("kind:iPhone",runtime=["litert-lm","llama.cpp","mlx-swift"]))
        phone.tags = ["b122","b123"]
        self.tags = ["v0.20.1"]
        # Fail only the project Xcode was asked to build.
        (phone.home/"xcodebuild").write_text(test_iphone.PHONE.replace('broken == "build"', 'broken == name'))
        phone.phone(broken="litert-lm")

    def request(self,url,*args,**kw):
        if "ml-explore/" in url: return []      # use the settled pair
        page = self.phone.request(url,*args,**kw)
        if "LiteRT-LM/" in url:
            page.extend(dict(tag_name=t,published_at="2026-12-02") for t in self.tags)
        return page

    def night(self, day=0, until="18:00"):
        self.now = week.now().replace(hour=8,minute=0,second=0,microsecond=0)+timedelta(days=day)
        with patch.object(week,"now",lambda:self.now), patch.object(run,"now",lambda:self.now.isoformat()), \
                patch.object(week,"call",self.phone.weekly_call), patch.object(releases,"request",self.request), \
                patch.object(releases,"NOT_BUILT",{}), releases.one_run(), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.code = week.main(["--results",str(self.root),"--page",str(self.phone.home/"page"),"--on","Core-1","--until",until])
        self.report = out.getvalue()
        self.answer = json.loads(self.report.splitlines()[-1])
        return [(r["program"] if r["runtime"]=="mlx" else r["runtime"],r["release"]) for sid in self.answer["measured"]
                for r in map(week.read,(self.root/sid).glob("[0-9]*.json"))]

    def stopped(self, program):
        name,tag = program
        self.book["standards"] = dict(a=dict(runtime=name,machine="kind:iPhone",release=tag.lstrip("v")))
        self.book._locations["standards","a"] = f"{self.book._folders[0]}/standards.jsonl:1"
        entry = engines.on(self.book["runtimes"][name],iphone.PLATFORM)
        tries = releases.slot(entry,tag,iphone.PLATFORM)/"tries"
        tries.parent.mkdir(parents=True,exist_ok=True)
        tries.write_bytes(b"...")
        return tries

    def installed(self,*programs):
        with releases.one_run(), redirect_stderr(io.StringIO()):
            for name,tag in programs:
                releases.fetch(engines.on(self.book["runtimes"][name],iphone.PLATFORM),tag,iphone.PLATFORM)

    def test_first_failure(self):
        self.assertCountEqual([LLAMA,SWIFT],self.night(),self.report)
        self.assertEqual(1,self.code)
        error, = self.answer["errors"]
        self.assertIn("Cannot build litert-lm v0.21.0",error)
        self.assertFalse(self.answer["waiting"])

    def test_saved_order(self):
        with patch.object(nights,"build_here"):      # the old order was saved before any build
            self.assertEqual([],self.night(),self.report)
        saved, = self.orders.glob("*.json")
        self.assertCountEqual([LLAMA,SWIFT],self.night(1),self.report)
        self.assertTrue(week.read(saved)["retired"])
        self.assertIn("Cannot build litert-lm",self.answer["errors"][0])

    def test_recovery(self):
        self.night()
        self.phone.phone(broken="")
        self.assertEqual([LITE],self.night(1),self.report)

    def test_stopped_standard(self):
        self.installed(LLAMA,SWIFT)
        self.stopped(LITE)
        self.assertCountEqual([LLAMA,SWIFT],self.night(until="08:30"),self.report)
        for night in range(2):      # said again in each night that goes without it
            self.assertEqual(1,self.code)
            error, = self.answer["errors"]
            self.assertIn("v0.21.0 --again",error)
            self.assertFalse(self.answer["given_up"])
            self.assertEqual([],self.night(1+night),self.report)

    def test_too_late_to_build(self):
        self.installed(LLAMA,SWIFT)
        self.phone.phone(broken="")
        self.assertCountEqual([LLAMA,SWIFT],self.night(until="08:30"),self.report)
        self.assertEqual([],self.answer["errors"])
        late, = self.answer["waiting"]
        self.assertIn("45 minutes",late["why"])
        self.assertEqual([LITE],self.night(1),self.report)

    def test_comparison(self):
        self.night()
        self.phone.tags.append("b124")
        self.assertCountEqual([LLAMA,("llama.cpp","b124")],self.night(1),self.report)

    def test_shorter_row_is_not_timed(self):
        self.book["nights"]["test"] = rule("kind:iPhone",runtime=["llama.cpp","litert-lm"])
        self.installed(LLAMA)
        tries = self.stopped(LITE)
        def late(file,*args,timeout,**kw):
            self.now += timedelta(seconds=timeout)
            raise week.TimeLimit("run.py stopped at the time limit")
        with patch.object(week,"guess",return_value=500), patch.object(self.phone,"runner",late,create=True):
            self.night(until="08:15")
        self.assertIn("time limit",self.report)
        tries.unlink()
        self.phone.phone(broken="")
        self.assertCountEqual([LLAMA,LITE],self.night(1),self.report)

    def test_held_comparison(self):
        self.book["nights"]["test"] = rule("kind:iPhone",runtime=["llama.cpp","litert-lm"])
        self.phone.phone(broken="")
        self.night()
        order, = self.orders.glob("*.json")
        k = week.read(order)["cause"]["row"]
        saved, = self.orders.glob("next-*")
        saved.write_text(json.dumps(dict(queue=[[k,None],[k,"litert-lm"]])))
        tries = self.stopped(LLAMA)
        (tries.parent/"program").rename(self.phone.home/"old")
        self.tags.append("v0.22.0")
        self.assertEqual({LITE,("litert-lm","v0.22.0")},set(self.night(9)),self.report)

    def test_two_rows(self):
        self.book["nights"]["test"] = rule("kind:iPhone",runtime=["llama.cpp","litert-lm"],
                                            task=["short-chat","native-benchmark-20x128"])
        self.assertEqual([LLAMA,LLAMA],self.night(),self.report)
        self.assertEqual(1,self.phone.now()["built"].count("v0.21.0"))
        error, = self.answer["errors"]
        self.assertIn("Cannot build litert-lm",error)
        self.assertFalse(self.answer["waiting"])


if __name__ == "__main__":
    unittest.main()
