"""Short nights with the local publishers, clocks and engines of test_source."""
import io, json, sys, unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import add, fetch, find_files, nights, read_lists, releases, run, test_source, week
from test_source import MAC, CHAT, SWIFT

LONG = "long-context-1024-gen256"
MODEL = "qwen3-0.6b"

def rule(machine="kind:Mac", **when):
    return dict(id="test", machine=machine, days=7, trial=True,
                when=dict(dict(model=MODEL, processor="gpu", task=CHAT, bits=["4"]), **when))


class Night(unittest.TestCase):
    def setUp(self):
        lab = self.lab = test_source.Weeks()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.book, self.root = lab.book, lab.root / "results"
        self.book._folders = (*self.book._folders,lab.root)
        self.book["nights"] = {"test":rule()}
        self.tags = lambda plan: [(r["asked"]["runtime"],r["asked"]["release"]) for r in plan["rows"]]
        self.tick = 0
        def stamp():
            self.tick += 1
            return (lab.clock()+timedelta(seconds=self.tick)).isoformat()
        lab.stack.enter_context(patch.object(run, "now", stamp))

    def night(self, day, *args, error=False):
        self.lab.now = "2026-12-%02dT12:00:00Z" % day
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = week.main(["--results",str(self.root),"--page",str(self.lab.root/"page"),*args])
        self.said = out.getvalue()
        self.answer = json.loads(self.said.splitlines()[-1])
        self.assertIn(code,(1,2) if error else (0,10),self.said)
        return [week.read(self.root / sid / "plan.json") for sid in self.answer["measured"]]

    def standards(self, *lines):
        (self.lab.root/"standards.jsonl").write_text("".join(json.dumps(line)+"\n" for line in lines))
        self.reload()

    def reload(self):
        book = self.lab.read(self.lab.root)
        self.book["standards"] = book["standards"]
        self.book.bad_standards = book.bad_standards
        self.book._locations.update(book._locations)

    def publish(self):
        tags = []
        def request(url, **kw):
            page = self.lab.request(url, **kw)
            if url.endswith("/mlx/json"):
                for tag in tags: page["releases"][tag] = page["releases"]["0.32.5"]
            return page
        self.lab.stack.enter_context(patch.object(releases,"request",request))
        return tags

    def test_age_of_both_programs(self):
        tags = self.publish()
        del self.lab.pages[SWIFT]["0.33.1"]
        refresh = []
        for day in range(1,12):
            if day%2==0: tags.append(f"0.32.{5+day//2}")
            plans = self.night(day)
            if day>=3: self.reload()
            if any((SWIFT,"0.33.0") in self.tags(w) for w in plans): refresh.append(day)
        self.assertEqual([1,6,11],refresh)

    def one_per_window(self,file,*args,**kw):
        result = self.lab.call(file,*args,**kw)
        if "--plan" in args: self.lab.now = (self.lab.clock()+timedelta(minutes=66)).isoformat()
        return result

    def test_trial_before_a_held_refresh(self):
        tags = self.publish()
        self.night(1,"--until","13:06")
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window):
            trial, = self.night(6,"--until","13:06")
        self.assertIn(("mlx","0.32.5"),self.tags(trial))
        refresh, = self.night(6,"--until","13:06")
        self.assertIn("1 held",self.said)
        self.assertEqual([(SWIFT,"0.33.0")],self.tags(refresh))

    def broken(self, release, task):
        launch = run.launch
        def fail(place,doc,q,*args):
            if (q["release"],q["task"])!=(release,task): return launch(place,doc,q,*args)
            def bad(*cmd): return self.lab.launch(*cmd)._replace(exit=1)
            with patch.object(place,"start",bad):
                return launch(place,doc,q,*args)
        return patch.object(run,"launch",fail)

    def test_failed_trial_leaves_refresh_due(self):
        self.night(6)
        with self.broken("0.33.1",CHAT):
            for day in (10,11,12,18,19,26,27):
                plans = self.night(day,error=True)
                tags = [t for w in plans for t in self.tags(w)]
                self.assertEqual(day!=12,(SWIFT,"0.33.1") in tags)
                shared = any({t for t,_ in self.tags(w)}=={"mlx",SWIFT} for w in plans)
                self.assertEqual(day in (11,18,26),shared)

    def test_daily_releases(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        for day in range(2,13):
            tags.append(f"0.32.{day+4}")
            doc, = self.night(day)
            self.assertEqual(tags[-1-day%2],self.tags(doc)[1][1])
            if day%2:
                self.assertIn(tags[-2]+" is the standard",self.said)
                self.reload()

    def test_trial_split_over_two_dates(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with patch.object(week,"call",self.one_per_window):
            first, = self.night(2,"--until","13:06")
            second, = self.night(3,"--until","13:06")
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])
        tags.append("0.32.8")
        self.assertEqual(["0.32.6"]*2,[self.tags(w)[1][1] for w in self.night(4)])

    def test_given_up_releases_the_next_trial(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        with self.broken("0.32.6",CHAT):
            for day in (3,4): self.night(day,error=True)
        tags.append("0.32.7")
        doc, = self.night(5)
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def estimates(self):
        measure = run.measure
        def estimate(*args,**kw):
            result = measure(*args,**kw)
            for p in result["passes"]:
                p["values"]["memory_mb"] = dict(v=100,how="timed")
                for m in ("decode_tps","prefill_tps"): p["values"][m]["how"] = "estimate"
            return result
        return patch.object(run,"measure",estimate)

    def test_trial_replaces_a_night_without_speeds(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        first, = self.night(2)
        with self.estimates(): self.night(3)
        self.assertIn("missing numbers",self.said)
        tags.append("0.32.7")
        again, = self.night(4)
        self.assertEqual(self.tags(first),self.tags(again))
        self.assertIn("0.32.6 is the standard",self.said)

    def test_trial_gives_up_after_two_nights_without_speeds(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        with self.estimates():
            self.night(2)
            self.assertFalse(self.night(2))
            self.night(3,error=True)
        self.assertIn("missing numbers",self.answer["given_up"][0]["why"])
        self.assertFalse(self.night(4,error=True))
        tags.append("0.32.7")
        doc, = self.night(5)
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def test_trial_gives_up_before_every_row_had_its_turn(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        cost = week.cost
        with patch.object(week,"cost",lambda w,r,*args: 9999 if r["asked"]["task"]==LONG else cost(w,r,*args)):
            with self.estimates():
                for day in (2,3):
                    doc, = self.night(day,"--until","13:06",error=True)
                    self.assertEqual({CHAT},{r["asked"]["task"] for r in doc["rows"]})
                    self.assertIn("fits no night",self.said)
        self.night(4,error=True)
        why, = (x["why"] for x in self.answer["given_up"])
        self.assertIn("missing numbers",why)
        self.assertIn(LONG,why)

    def test_a_cut_page_stops_no_night(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        for name in ("watch.json","view.json"):
            file = self.lab.root/"page"/name
            file.write_text(file.read_text()[:40])
        self.assertTrue(self.night(3))
        self.assertIn("0.32.6 is the standard",self.said)

    def test_a_slow_night_whose_page_failed(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        self.night(1)
        tags.append("0.32.6")
        self.night(2)
        launch = run.launch
        def slow(place,doc,q,*args):
            def start(*cmd):
                result = self.lab.launch(*cmd)
                return result._replace(out=result.out.replace(b'"decode_tps": 100',b'"decode_tps": 27'))
            if q["release"]!="0.32.6": return launch(place,doc,q,*args)
            with patch.object(place,"start",start): return launch(place,doc,q,*args)
        def no_page(file,*args,**kw):
            if file.name=="make.py": raise ValueError("the page failed")
            return self.lab.call(file,*args,**kw)
        with patch.object(run,"launch",slow), patch.object(week,"call",no_page): self.assertTrue(self.night(3,error=True))
        self.night(4)
        self.assertNotIn("is the standard",self.said)
        self.assertIn("slower on",self.said)

    def test_two_whole_trial_nights(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.night(1)
        with self.broken("0.32.5",LONG):
            for day in (2,3): self.night(day,error=True)
        for day in (10,11):
            plans = self.night(day)
            self.assertEqual({CHAT,LONG},{w["rows"][0]["asked"]["task"] for w in plans if len(w["rows"])==2})
            self.assertEqual(day==11,"0.32.5 is the standard" in self.said)

    def test_files_beside_the_notes_of_a_night(self):
        store, order, others = self.root/"orders", week.order, []
        self.night(1)
        queue, = store.glob("next-*")
        def reserve(*args):
            o = order(*args)
            others.append(store/(o["made"].replace(":","")+"-"+o["id"]+".part"))
            others[-1].write_text("keep")
            return o
        others.append(queue.with_suffix(".part"))
        others[0].write_text("keep")
        with patch.object(week,"order",reserve): self.assertTrue(self.night(30))
        self.assertLess(1,len(others))
        self.assertEqual(["keep"]*len(others),[p.read_text() for p in others])

    def test_notes_that_somebody_else_wrote(self):
        self.night(1)
        theirs = self.lab.root/"theirs"
        queue, = (self.root/"orders").glob("next-*")
        for file,text in ((self.root/"orders/lock","keep"),(self.root/"orders/lock",None),(queue,None)):
            with self.subTest(file=file.name,link=text is None):
                before = file.read_bytes()
                file.unlink()
                theirs.write_text(text or '{"queue": []}')
                if text: file.write_text(text)
                else: file.symlink_to(theirs)
                self.assertFalse(self.night(30,error=True))
                self.assertIn("Move it away",self.said)
                self.assertEqual(text or '{"queue": []}',file.read_text())
                self.assertEqual(text is None,file.is_symlink())
                file.unlink()
                file.write_bytes(before)
        self.assertTrue(self.night(30))

    def test_rules_and_two_machines(self):
        self.book["nights"] = dict(a=rule(runtime="mlx"), b=dict(rule("Mac16,9",runtime=SWIFT),days=3))
        for machine, days, count in (("Mac16,9",3,2),("Mac17,14",7,1)):
            facts = dict(machine=machine)
            _, rules = nights.here(self.book,facts,MAC)
            tags = {name:{"v1":None} for name in nights.programs(self.book,rules,MAC)}
            row, = nights.table(self.book,facts,MAC,rules,tags,[]).values()
            self.assertEqual((days,count),(row.days,len(row.cells)))
        self.book["nights"]["b"]["trial"] = False
        self.night(4,"--dry-run",error=True)
        self.assertIn("no trial row",self.said)

    def test_a_program_that_cannot_be_built_here(self):
        with patch.object(releases,"cannot_build",return_value="Xcode 27 is not here"):
            doc, = self.night(6,error=True)
            self.assertEqual([("mlx","0.32.5")],self.tags(doc))
            self.assertIn("Xcode 27 is not here",self.said)

    def test_first_trial_and_age(self):
        self.book["nights"]["old"] = dict(rule(task=LONG),trial=False)
        self.assertFalse(self.night(6,"--dry-run"))
        self.assertFalse(self.root.exists())
        self.assertIn("2 new",self.said)
        for doc in self.night(6):
            self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.0")],self.tags(doc))
            self.assertEqual(1,len({r["group"] for r in doc["rows"]}))
        self.assertEqual(2,len(self.answer["measured"]))
        self.assertFalse(self.night(7))
        self.assertIn("70%",self.said)
        trial, = self.night(10)
        self.assertEqual([(SWIFT,"0.33.0"),(SWIFT,"0.33.1")],self.tags(trial))
        self.assertEqual(CHAT,trial["rows"][0]["asked"]["task"])
        again, chat, old = self.night(11)
        self.assertEqual(self.tags(trial),self.tags(again))
        self.assertIn(("mlx","0.32.5"),self.tags(chat))
        self.assertEqual(LONG,old["rows"][0]["asked"]["task"])
        self.assertEqual(2,len(old["rows"]))
        self.assertIn("0.33.1 is the standard",self.said)
        self.standards(week.read(self.lab.root/"standards.jsonl"))
        long, = [w for w in self.night(16) if w["rows"][0]["asked"]["task"]==LONG]
        self.assertIn((SWIFT,"0.33.1"),self.tags(long))

    def test_standard_per_place(self):
        self.book["runtimes"]["mlx"]["processors"]["cpu"] = []
        self.book["nights"]["test"] = rule(processor=["cpu","gpu"])
        gpu = dict(runtime="mlx",machine="kind:Mac",processor="gpu",program="mlx-lm",release="0.32.4")
        swift = dict(runtime="mlx",machine="Mac16,9",program=SWIFT,release="0.33.0")
        self.standards(gpu,swift)
        plans = self.night(10)
        tags = {w["rows"][0]["asked"]["processor"]:self.tags(w) for w in plans}
        self.assertEqual({"cpu":[("mlx","0.32.5")],"gpu":[("mlx","0.32.4"),(SWIFT,"0.33.0")]},tags)

    def test_bad_standard_leaves_other_places(self):
        self.book["runtimes"]["mlx"]["processors"]["cpu"] = []
        self.book["nights"]["cpu"] = dict(rule(processor="cpu"),trial=False)
        gpu = dict(runtime="mlx",machine="kind:Mac",processor="gpu",program="mlx-lm",release="0.32.5")
        self.standards(gpu,gpu)
        plans = self.night(6,error=True)
        self.assertIn("standards.jsonl:2: two standards",self.said)
        self.assertEqual({("cpu","mlx"),("gpu",SWIFT)},
                         {(q["processor"],q["runtime"]) for doc in plans for q in (r["asked"] for r in doc["rows"])})

    def test_missing_standard_release(self):
        self.standards(dict(runtime="mlx",machine="kind:Mac",program=SWIFT))
        plan, = self.night(6,error=True)
        self.assertIn("standards.jsonl:1: missing release",self.said)
        self.assertEqual([("mlx","0.32.5")],self.tags(plan))

    def test_incomplete_release_list(self):
        published = week.published
        def ask(entry,*args):
            if entry["id"]==SWIFT: raise ValueError("publisher unavailable")
            return published(entry,*args)
        with patch.object(week,"published",side_effect=ask), patch.object(fetch,"fetch",side_effect=AssertionError):
            self.assertFalse(self.night(6,error=True))
            self.assertIn("publisher unavailable",self.said)
        doc, = self.night(7)
        self.assertEqual(2,len(self.tags(doc)))

    def test_time_and_disk(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        with patch.object(fetch,"fetch",side_effect=AssertionError("too soon")):
            self.assertFalse(self.night(3,"--until","12:01",error=True))
            self.assertIn("fits no night",self.said)
            self.assertIn("list is long",self.said)
            with patch.object(fetch,"_room",side_effect=ValueError("disk is full")), patch.object(fetch,"needed",return_value={Path("f"):("url",5)}):
                self.assertFalse(self.night(4,error=True))
                self.assertIn("disk is full",self.said)
        measure = run.measure
        def slow(*args,**kw):
            self.lab.now = (self.lab.clock()+timedelta(seconds=300)).isoformat()
            return measure(*args,**kw)
        with patch.object(week,"seconds",return_value=300), patch.object(run,"measure",slow):
            first, = self.night(5,"--until","12:24")
        self.assertIn("1 wait",self.said)
        second, = self.night(6,"--until","12:24")
        self.assertIn("1 held",self.said)
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])

    def test_chat_after_long_context(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        measure = run.measure
        def slow(*args,**kw):
            self.lab.now = (self.lab.clock()+timedelta(minutes=66)).isoformat()
            return measure(*args,**kw)
        with patch.object(run,"measure",slow): self.night(1)
        self.book["nights"]["test"] = rule()
        chat, = self.night(2,"--until","13:06")
        self.assertEqual(6,sum(len(r["launches"]) for r in chat["rows"]))
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        self.assertFalse(self.night(6,"--until","13:06",error=True))
        self.assertIn("fits no night",self.said)

    def test_first_launcher_fails(self):
        self.book["nights"]["test"] = rule(runtime="mlx",task=[CHAT,LONG])
        def fail(file,*args,**kw):
            if "--plan" in args and self.lab.clock().second==0:
                self.lab.now = (self.lab.clock()+timedelta(seconds=1)).isoformat()
                raise ValueError("could not start")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"guess",return_value=1500), patch.object(week,"call",fail):
            doc, = self.night(1,"--until","13:06",error=True)
        self.assertIn("could not start",self.said)
        self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])

    def test_a_row_that_fits_goes_first(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        # Three launches of the long text may take 63 of the 66 minutes, and the release check took five.
        with patch.object(week,"published",slow), patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
            self.book["nights"]["chat"] = rule(runtime="mlx")
            doc = self.night(1,"--until","13:06")[0]
            self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])
            del self.book["nights"]["chat"]
            doc, = self.night(12,"--until","13:06")
            self.assertEqual(LONG,doc["rows"][0]["asked"]["task"])
            self.assertNotIn("wait for more time",self.said)

    def test_a_download_takes_the_time_of_a_row(self):
        fetched, slow = fetch.fetch, [5]
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            def late(file,*args,**kw):
                if "--plan" not in args: return self.lab.call(file,*args,**kw)
                raise ValueError("could not start")
            with patch.object(week,"call",late): self.night(1,"--until","13:06",error=True)
            # The open row is the first one: 63 of the 66 minutes by its guess. Its files take five.
            self.book["nights"]["chat"] = rule(runtime="mlx")
            with patch.object(fetch,"fetch",fetching): plans = self.night(2,"--until","13:06",error=True)
            self.assertFalse(slow)
            self.assertEqual([CHAT],[w["rows"][0]["asked"]["task"] for w in plans])
            self.assertIn("too late today",self.said)
            # It is tried again on the next night, not after seven.
            self.assertEqual(LONG,self.night(3,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_a_third_start_has_to_fit_as_well(self):
        fetched, slow = fetch.fetch, []
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        def stopped(*args): raise KeyboardInterrupt
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",lambda w,q:1260 if q["task"]==LONG else 20):
            with patch.object(test_source.places.Here,"start",stopped):
                for _ in range(2): self.night(1,"--until","13:06",error=True)       # two starts in one night are one try
            self.book["nights"]["chat"] = rule(runtime="mlx")
            slow.append(5)
            with patch.object(fetch,"fetch",fetching): plans = self.night(2,"--until","13:06",error=True)
            self.assertFalse(slow)
            self.assertEqual([CHAT],[w["rows"][0]["asked"]["task"] for w in plans])
            self.assertIn("too late today",self.said)

    def test_a_download_as_long_as_the_window_is_no_try(self):
        fetched, slow = fetch.fetch, [66]
        def fetching(*args,**kw):
            if slow: self.lab.now = (self.lab.clock()+timedelta(minutes=slow.pop())).isoformat()
            return fetched(*args,**kw)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        with patch.object(week,"guess",return_value=1530):      # more than the window by its guess: the row has a turn to be timed
            with patch.object(fetch,"fetch",fetching): self.assertFalse(self.night(1,"--until","13:06",error=True))
            self.assertFalse(slow)
            self.assertEqual(LONG,self.night(2,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_short_rows_before_a_try_over_the_window(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        minutes = {LONG:75,CHAT:1}
        with patch.object(week,"published",slow), patch.object(week,"guess",lambda w,q:20*minutes[q["task"]]):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            self.assertEqual(CHAT,self.night(1,"--until","13:06")[0]["rows"][0]["asked"]["task"])

    def test_a_row_over_half_of_the_night_comes_back(self, chat=35):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        self.book["nights"]["test"] = rule(runtime="mlx",task=LONG)
        self.assertEqual(1,len(self.night(1,"--until","13:06")))
        # A refresh of 63 minutes, 62 at least, and a new row of more than half of the night, with 61 minutes left.
        def cost(w,r,times,minimum=False):
            return 60*{LONG:62 if minimum else 63,CHAT:1 if minimum else chat}[r["asked"]["task"]]
        with patch.object(week,"published",slow), patch.object(week,"cost",cost):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            doc, = self.night(12,"--until","13:06")
            self.assertEqual(CHAT,doc["rows"][0]["asked"]["task"])
            self.assertIn("1 wait",self.said)

    def test_neither_row_fits_by_its_guess(self):
        self.test_a_row_over_half_of_the_night_comes_back(62)

    def test_the_second_long_row_is_held(self):
        published = week.published
        def slow(*args):
            self.lab.now = (self.lab.clock()+timedelta(minutes=5)).isoformat()
            return published(*args)
        with patch.object(week,"published",slow), patch.object(week,"guess",return_value=1260):
            self.book["nights"]["test"] = rule(runtime="mlx",task=[LONG,CHAT])
            first, = self.night(1,"--until","13:06")
            self.assertIn("1 wait",self.said)
            second, = self.night(2,"--until","13:06")
            self.assertIn("1 held",self.said)
        self.assertNotEqual(first["rows"][0]["asked"]["task"],second["rows"][0]["asked"]["task"])

    def test_first_timing_in_longest_window(self):
        self.book["nights"] = {}
        self.night(1,"--until","13:06")
        self.book["nights"]["test"] = rule(runtime="mlx")
        attempts = []
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            attempts.append(self.lab.clock().day)
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise ValueError("run.py stopped at the time limit")
        with patch.object(week,"guess",return_value=1500):
            with patch.object(week,"call",late):
                self.night(2,"--until","12:45",error=True)
                for day in (3,3,4,9): self.night(day,"--until","13:06",error=True)
            self.assertEqual([3],attempts)
            self.assertEqual(1,len(self.night(10,"--until","13:06")))

    def test_each_run_removes_only_its_own_plan(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        other = self.root/"orders/run.part"
        other.parent.mkdir(parents=True)
        other.write_text("keep")
        paths = []
        def start(file,*args,**kw):
            if "--plan" in args:
                paths.append(args[args.index("--plan")+1])
                if len(paths)==1: raise ValueError("cannot start")
            return self.lab.call(file,*args,**kw)
        with patch.object(week,"call",start):
            self.night(1,error=True)
            self.assertTrue(self.night(2))
        self.assertTrue(other.exists())
        self.assertEqual("keep",other.read_text())
        self.assertEqual(2,len(set(paths)))
        for path in paths:
            self.assertEqual(other.parent,path.parent)
            self.assertFalse(path.exists())

    def test_timeout_of_one_plan(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        tags = self.publish()
        def late(file,*args,**kw):
            if "--plan" not in args: return self.lab.call(file,*args,**kw)
            self.lab.now = (self.lab.clock()+timedelta(seconds=kw["timeout"])).isoformat()
            raise ValueError("run.py stopped at the time limit")
        with patch.object(week,"call",late): self.night(1,"--until","13:06",error=True)
        self.assertEqual(1,len(self.night(2,"--until","13:06")))
        tags.append("0.32.6")
        with patch.object(week,"seconds",lambda *a,minimum=False:30 if minimum else 1500):
            with patch.object(week,"call",late): self.night(3,"--until","13:06",error=True)
            tags.append("0.32.7")
            doc, = self.night(4,"--until","13:06")
        self.assertIn(("mlx","0.32.7"),self.tags(doc))

    def test_late_start(self):
        self.book["nights"] = {}
        self.night(1,"--until","13:06")
        self.book["nights"]["test"] = rule(runtime="mlx")
        for delay in (1,60):
            with patch.object(week,"now",lambda:self.lab.clock()+timedelta(seconds=delay)), \
                    patch.object(week,"guess",return_value=1500):
                self.night(2,"--until","13:06","--dry-run")
                self.assertIn("First: "+MODEL,self.said)

    def test_exactly_one_window(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with patch.object(week,"seconds",return_value=1320):
            self.night(1,"--until","13:06","--dry-run")
            self.assertIn("First: "+MODEL,self.said)
            self.assertEqual(1,len(self.night(1,"--until","13:06")))
            self.assertFalse(self.night(2,"--until","13:06"))

    def test_open_row_follows_both_standards(self):
        self.book["nights"]["long"] = dict(rule(task=LONG),trial=False)
        self.night(6)
        self.night(10)
        with self.broken("0.33.0",LONG):
            plans = self.night(11,error=True)
        old, = [w for w in plans if w["rows"][0]["asked"]["task"]==LONG]
        self.assertIn("0.33.1 is the standard",self.said)
        self.reload()
        new, = self.night(12)
        self.assertEqual([("mlx","0.32.5"),(SWIFT,"0.33.1")],self.tags(new))
        self.assertNotEqual(old["week"],new["week"])
        self.assertEqual(old,week.read(self.root/old["sitting"]/"plan.json"))
        self.assertFalse(self.night(13))

    def test_last_completed_with_selectors(self):
        self.lab.week("12-05","mlx")
        self.lab.week("12-24","mlx")
        self.assertEqual("0.33.0",self.lab.orders[0]["new"])
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.publish().append("0.34.0")
        trial, = self.night(25)
        self.assertEqual([("mlx","0.33.0"),("mlx","0.34.0")],self.tags(trial))

    def test_failed(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        with patch.object(run,"measure",side_effect=ValueError("no reply")):
            self.night(4,error=True)
            self.night(5,error=True)
            self.assertIn("1 open",self.said)
        self.assertFalse(self.night(11,error=True))
        self.assertIn("failed",self.said)
        self.assertEqual(1,len(self.night(12)))

    def test_failed_until_standard_changes(self):
        self.book["nights"]["test"] = rule(runtime=SWIFT)
        self.standards(dict(runtime=SWIFT,machine="kind:Mac",release="0.33.0"))
        with patch.object(run,"measure",side_effect=ValueError("no reply")):
            for day in (6,7): self.night(day,error=True)
        self.assertFalse(self.night(8,error=True))
        self.standards(dict(runtime=SWIFT,machine="kind:Mac",release="0.33.1"))
        doc, = self.night(10)
        self.assertEqual([(SWIFT,"0.33.1")],self.tags(doc))

    def test_added_between_nights(self):
        self.book["nights"]["test"] = rule(runtime="mlx")
        self.night(4)
        lab = self.lab
        found = SimpleNamespace(model_entry=dict(id="new",label="New",base="example/New"),others=[],left_out=[],
            taken=[dict(kind="mlx",facts=dict(bits="4"),mark=self.lab.file["mark"],bytes=7,**{"from":"hf:example/New-4bit/"})])
        with patch.object(read_lists,"read",lab.read), patch.object(find_files,"find",return_value=found), \
                patch.object(sys,"argv",["add.py","model","example/New","--only","mlx"]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            add.main(add.arguments())
            book = lab.read()
        for table in ("models","files","nights"):
            for line in (lab.root/(table+".jsonl")).read_text().splitlines():
                entry = json.loads(line)
                self.book[table][entry["id"]] = entry
                self.book._locations[table,entry["id"]] = book.where(table,entry["id"])
        self.assertEqual(28,self.book["nights"]["new-new-mac"]["days"])
        self.book["runtimes"].pop(SWIFT)
        docs = self.night(5)
        self.assertEqual({("new",CHAT),("new",LONG)}, {(q["model"],q["task"]) for doc in docs for q in (r["asked"] for r in doc["rows"])})

    def test_trial_spacing(self):
        import releases
        self.book["runtimes"]["mlx"]["every"] = 7
        old = dict(made="2026-12-01T14:00:00Z",cause=dict(old="v1",new="v2"))
        def offered(day):
            return list(nights.versions(self.book, MAC, "mlx", {None}, "v1", [old],
                        date(2026,12,day), True, [], [], {}))
        live = [releases.describe(v)._replace(there=True) for v in ("v1","v2","v3")]
        with patch.object(week,"published",return_value=live):
            self.assertEqual(["v1","v2"],offered(7))
            self.assertEqual(["v1","v3"],offered(8))

    def test_trial_needs_the_same_settings(self):
        self.standards(dict(runtime="mlx",machine="kind:Mac",program="mlx-lm",release="0.32.4"))
        self.book["nights"] = dict(old=dict(rule(runtime="mlx",through="0.32.4"),
                                            set=dict(environment=dict(MLX_SDPA_D512_MIN_KL="1000000"))),
                                   new=rule(runtime="mlx",**{"from":"0.32.5"}))
        doc, = self.night(5)
        self.assertEqual([("mlx","0.32.4")],self.tags(doc))
        self.assertFalse(self.night(6,error=True))
        self.assertIn("settings",self.said)
        self.assertFalse(self.lab.watch["pairs"])
        self.book["nights"]["new"]["set"] = self.book["nights"]["old"]["set"]
        pair, = self.night(7)
        self.assertEqual([("mlx","0.32.4"),("mlx","0.32.5")],self.tags(pair))

    def test_local_versions(self):
        engine = self.book["runtimes"]["mlx"]
        del engine["releases"]
        self.book["nights"]["test"] = rule(runtime="mlx")
        def program(version):
            path = self.lab.root / version
            path.write_text(f"print('{version}')")
            return str(path)
        engine.update(version=dict(run=[sys.executable,"{program}"],read="([0-9.]+)"),
                      programs={MAC:dict(program=program("1.0"),build="a",builds=dict(b=dict(program=program("2.0"))))})
        def launch(command,*args):
            done = self.lab.launch(command,*args)
            if command[0].endswith("2.0"):
                return done._replace(out=done.out.replace(b'"decode_tps": 100',b'"decode_tps": 200'))
            return done
        with patch.object(releases,"word",wraps=releases.word) as ask, patch.object(run.Here,"start",side_effect=launch):
            self.night(5)
        self.assertEqual({("1.0",100),("2.0",200)}, {(n["release"],n["values"]["decode_tps"]["v"])
                         for n in self.lab.view["numbers"].values()})
        self.assertEqual(2,ask.call_count)
        self.assertFalse(self.night(6))


class Plans(unittest.TestCase):
    def setUp(self):
        self.book = read_lists.read(Path(__file__).with_name("lists"))

    def test_shipped_commands(self):
        def commands(doc, row):
            with redirect_stdout(io.StringIO()) as out:
                run.launch(SimpleNamespace(), doc, row["asked"], None, Path("question.txt"), a, None, None)
            return out.getvalue()
        for machine in self.book["machines"].values():
            system = next(s for s,kind in run.KINDS.items() if kind == machine["kind"])
            host = system + ("-x64" if system in ("windows","linux") else "-arm64")
            facts = dict(machine=machine["id"], cores=8)
            _, rules = nights.here(self.book,facts,host)
            if not rules: continue
            a = run.preview(on="phone" if system in ("ios","android") else None)
            tags = {name:dict.fromkeys(("b14000","b14001") if name=="llama.cpp" else ("v1.0","v1.1"))
                    for name,e in self.book["runtimes"].items() if host in e.get("programs",{}) and not e.get("runner")}
            rows = nights.table(self.book,facts,host,rules,tags,[])
            self.assertTrue(rows)
            for key,row in rows.items():
                for trial,items in [(None,row.cells),*row.trials.items()]:
                    with self.subTest(machine=machine["id"], row=key, trial=trial):
                        before = [commands(doc,r) for doc,r in items.values()]
                        joined = row.plan(trial)
                        self.assertEqual(before,[commands(joined,r) for r in joined["rows"]])

    def test_native_text_and_engine_tokens(self):
        host, facts = "linux-x64", dict(machine="linux-x64",cores=8)
        self.book["facts"]["prompt"]["usual"] = "text"
        tags = {name:{"v1":None} for name in ("llama.cpp","litert-lm")}
        rules = [rule("kind:Linux",processor="cpu",task=test_source.NATIVE,runtime=name) for name in tags]
        row, = nights.table(self.book,facts,host,rules,tags,[]).values()
        for _ in range(2):
            doc = row.plan()
            self.assertEqual(run.native_text(1024),doc["lines"]["tasks"][test_source.NATIVE]["text"])
            row.cells = dict(reversed(list(row.cells.items())))

    def test_conflicting_lines(self):
        for table in ("models","runtimes","files","tasks"):
            row = nights.Row(7)
            for tag in ("v1","v2"):
                q = dict(model="m",file="m",runtime="m",task="m",release=tag)
                lines = dict(machine={},facts={},**{table:{"m":dict(label=tag)}})
                row.cells[tag] = dict(lines=lines,days={"m":{tag:None}}), dict(asked=q,launches=[{}])
            with self.subTest(table=table), self.assertRaisesRegex(ValueError,table):
                row.plan()

    def test_windows_archives(self):
        host, facts = "windows-x64", dict(machine="Windows laptop")
        _, rules = nights.here(self.book,facts,host)
        catalog = {tag:(releases.describe(tag),[(f"llama-{tag}-bin-win-{build}-x64.zip",)])
                   for tag,build in (("b14000","cpu"),("b14001","vulkan"))}
        def offered(line):
            jobs = [("llama.cpp",[],line,None)]
            with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule:
                nights.follow(run.preview(start=week.now()),self.book,facts,host,rules,jobs,{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            rows = schedule.call_args.args[3]
            return {(b,r["asked"]["release"]) for row in rows.values() for (_,b,_),(_,r) in row.cells.items()}
        self.assertEqual({("cpu","b14000"),("vulkan","b14001")},offered(None))
        self.assertEqual({("cpu","b14000")},offered(dict(release="b14000")))

    def test_an_installed_release_without_its_archive(self):
        host, facts = "linux-x64", dict(machine="PowerEdge R720")
        _, rules = nights.here(self.book,facts,host)
        catalog = {"b14001":(releases.describe("b14001"),[("llama-b14001-bin-ubuntu-x64.tar.gz",)]),"b14000":(releases.describe("b14000"),[])}
        for held,tags in ((True,{"b14000","b14001"}),(False,set())):
            with patch.object(releases,"catalog",return_value=catalog), patch.object(releases,"is_here",return_value=held), \
                    patch.object(nights,"schedule") as schedule:
                nights.follow(run.preview(start=week.now()),self.book,facts,host,rules,[("llama.cpp",[],dict(release="b14000"),None)],{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            found = {tag for row in schedule.call_args.args[3].values() for tag in row.tags.get("llama.cpp",())}
            self.assertEqual(tags,found)

    def test_one_build_is_installed(self):
        host, facts = "windows-x64", dict(machine="Windows laptop")
        _, rules = nights.here(self.book,facts,host)
        new = [(f"llama-b14001-bin-win-{build}-x64.zip",) for build in ("cpu","vulkan")]
        catalog = {"b14001":(releases.describe("b14001"),new),"b14000":(releases.describe("b14000"),[])}
        for held in ("cpu","vulkan"):
            with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule, \
                    patch.object(releases,"is_here",lambda entry,name,host:entry["programs"][host].get("build")==held):
                nights.follow(run.preview(start=week.now()),self.book,facts,host,rules,[("llama.cpp",[],dict(release="b14000"),None)],{"llama.cpp":[]},
                              None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
            found = {(b,r["asked"]["release"]) for row in schedule.call_args.args[3].values() for (_,b,_),(_,r) in row.cells.items()}
            self.assertEqual({(held,"b14000")},found)

    def test_one_answer_for_every_build(self):
        entry = self.book["runtimes"]["llama.cpp"]
        page = [dict(tag_name="b14000",published_at="2027-01-01T00:00:00Z",assets=[])]
        with patch.object(releases,"request",return_value=page) as asked, releases.one_run():
            for build in ("cpu","vulkan"): week.published(run.engines.on(entry,"windows-x64",build),"windows-x64",{build},self.book,True,print)
        self.assertEqual(1,asked.call_count)

    def test_phone_archives(self):
        host, facts = "android-arm64", dict(machine="Pixel 8a")
        _, rules = nights.here(self.book,facts,host)
        catalog = {tag:(releases.describe(tag),[(f"llama-{tag}-bin-android-arm64{suffix}.tar.gz",) for suffix in files])
                   for tag,files in (("b14000",["","-snapdragon"]),("b14001",["-snapdragon"]))}
        jobs = [("llama.cpp",[],dict(release="b14000"),None)]
        with patch.object(releases,"catalog",return_value=catalog), patch.object(nights,"schedule") as schedule:
            nights.follow(run.preview(start=week.now()),self.book,facts,host,rules,jobs,{"llama.cpp":[]},
                          None,{},{},{},Path("no_saved_row"),None,dict(waiting=[],given_up=[]),[])
        rows = schedule.call_args.args[3]
        self.assertTrue(rows)
        for row in rows.values():
            self.assertEqual(["b14000","b14001"],list(row.tags["llama.cpp"]))

    def test_added_phone_files(self):
        host, facts = "android-arm64", dict(machine="Pixel 8a")
        for _,line in add.new_nights(self.book,[], "gemma-4-e4b-it"):
            self.book["nights"][line["id"]] = line
        _, rules = nights.here(self.book,facts,host)
        tags = {name:{"v1":None} for name in ("llama.cpp","litert-lm")}
        say = []
        rows = nights.table(self.book,facts,host,rules,tags,say)
        files = [self.book["files"][f] for row in rows.values() for _,_,f in row.cells
                 if self.book["files"][f]["model"]=="gemma-4-e4b-it"]
        self.assertEqual({"4"}, {f["facts"]["bits"] for f in files})
        self.assertLessEqual(max(f["bytes"] for f in files),4_535_463_776)
        self.assertEqual(1," ".join(say).count("4535463776"))


class Clock(unittest.TestCase):
    def test_phone_sizes(self):
        book = read_lists.read()
        def rules(size):
            files = [("files",dict(model="new",kind="gguf",facts=dict(bits=b),bytes=n)) for b,n in (("4",size),("8",2*size))]
            return {r["machine"]:r["when"]["bits"] for _,r in add.new_nights(book,files)}
        small = rules(2_000_000_000)
        self.assertEqual(["4"],small["kind:iPhone"])
        self.assertEqual(["4","8"],small["kind:Android"])
        for size in (0,5_000_000_000):
            self.assertEqual({"kind:Mac","kind:Windows","kind:Linux"},set(rules(size)))

    def test_nearest_measurement(self):
        q = dict(runtime="one",file="a",processor="cpu",task=CHAT,settings={})
        make = lambda q: dict(asked=q,wants=dict(numbers=[],answer=False),launches=[])
        doc = dict(machine="desk",unit="first",lines=dict(files={"a":dict(bytes=55),"b":dict(bytes=55)}))
        times = {key:[1,5,45] for key in week.neighbours(doc,make(q))}
        self.assertEqual(5,week.seconds(doc,make(dict(q,task=LONG)),times))
        self.assertEqual(5,week.seconds(doc,make(dict(q,file="b",runtime="two")),times))
        self.assertAlmostEqual(30,week.seconds(dict(doc,unit="second"),make(q),times),places=3)

    def test_time_of_this_build(self):
        q = dict(runtime="one",file="a",processor="gpu",task=CHAT,settings=dict(build="cuda"))
        row = dict(asked=q,wants=dict(numbers=[],answer=False),launches=[])
        doc = dict(machine="desk",rest=30,lines=dict(files={"a":dict(bytes=55)}))
        times = {key:[1500] for key in week.neighbours(doc,row)}
        times[week.pace_of(doc,q)] = [.01]
        self.assertEqual(1530,week.seconds(doc,row,times,minimum=True))
        for change in (dict(runtime="two"),dict(processor="cpu"),dict(settings=dict(build="vulkan"))):
            other = dict(row,asked=dict(q,**change))
            self.assertEqual(30,week.seconds(doc,other,times,minimum=True))
            self.assertEqual(30+week.guess(doc,q),week.seconds(doc,other,times))

    def test_guess_follows_this_computer(self):
        q = dict(file="a",task="t",tokens=256,replies=5,processor="gpu",runtime="rt",settings={})
        doc = dict(machine="box",lines=dict(files={"a":dict(bytes=1.6e10),"b":dict(bytes=4e8)},tasks={"t":dict(prompt_tokens=1024)}),rows=[])
        row,slow = (dict(asked=dict(q,processor=p),wants=dict(numbers=[],answer=None),launches=[]) for p in ("gpu","cpu"))
        full,times = week.guess(doc,q),{}
        self.assertEqual(full,week.seconds(doc,row,times))
        times[week.pace_of(doc,q)] = [.05,.1]
        self.assertAlmostEqual(full*.2,week.seconds(doc,row,times))
        self.assertEqual(full,week.seconds(doc,slow,times))
        times[week.pace_of(doc,q)].append(3)
        self.assertEqual(full,week.seconds(doc,row,times))

    def test_first_guess(self):
        task = dict(prompt_tokens=1024)
        def guess(size,**q): return week.guess(dict(lines=dict(files={"a":dict(bytes=size)},tasks={"t":task})),dict(dict(file="a",task="t",tokens=256),**q))
        self.assertEqual(300,guess(None))
        small,large = guess(4e8),guess(1.6e10)
        self.assertTrue(30<small<45,small)
        self.assertTrue(250<large<400,large)
        self.assertLess(small,guess(4e8,replies=3))

    def test_first_night(self):
        rows = {k:nights.Row(7) for k in range(120)}
        jobs,_,_ = nights.due(rows,[],None,{},{},date.today(),None,[],[])
        for launches, count in ((1,105),(3,35)):
            window, measured = nights.Window(210), []
            for reason,k,name,_ in window.order(jobs):
                if window.fits(reason,k,name,2*launches):
                    window.take(reason,2*launches)
                    measured.append(k)
            self.assertEqual(list(range(count)),measured)
            self.assertEqual((0,120-count,[count,None]),(window.left,window.later,window.held))

    def test_age_before_the_rest(self):
        jobs = [(why,k,None,None) for k,why in enumerate(("new","new","trial","trial","age"))]
        window, measured = nights.Window(8), []
        for job in window.order(jobs):
            if window.fits(*job[:3],2):
                window.take(job[0],2)
                measured.append(job[1])
        self.assertEqual([0,1,4,2],measured)
        self.assertEqual([3,None],window.held)

    def test_long_row_keeps_its_place(self):
        first = date(2026,1,1)
        rows = {k:nights.Row(7,trials={"one":{}}) for k in range(7)}
        rows[LONG] = nights.Row(7)
        last, held, ran = dict.fromkeys(rows,first-timedelta(days=10)), None, []
        for day in range(60):
            today = first+timedelta(days=day)
            for row in rows.values(): row.tags = {"one":["a",str(day)]}
            for _ in range(3):
                jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
                window = nights.Window(66)
                for reason,k,name,_ in window.order(jobs):
                    if last[k]==today: continue
                    cost = 28 if name else 55
                    if window.fits(reason,k,name,cost):
                        window.take(reason,cost)
                        last[k] = today
                        if k==LONG: ran.append(day)
                held = dict(queue=window.queue)
        self.assertTrue(all(any(day<=n<day+7 for n in ran) for day in range(54)),ran)

    def test_long_new_row_among_overdue_rows(self):
        today = date(2026,1,1)
        rows = {k:nights.Row(7) for k in range(10)}
        last = dict.fromkeys(rows,today-timedelta(days=10))
        rows[LONG] = nights.Row(7)
        held = None
        for _ in range(3):
            jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
            window = nights.Window(66)
            for reason,k,name,_ in window.order(jobs):
                cost = 55 if k==LONG else 28
                if window.fits(reason,k,name,cost):
                    window.take(reason,cost)
                    last[k] = today
            held = dict(queue=window.queue)
        self.assertIn(LONG,last)

    def test_ninety_nights(self):
        # Each engine or release in a row costs 2.1 minutes. Offer a batch of twelve pairs each week.
        rows, first = {}, date(2026,1,1)
        def add(count,days):
            for _ in range(count):
                row = rows[len(rows)] = nights.Row(days)
                row.cells["one",None,"f"] = None
                if len(rows)<=12: row.trials["one"] = {}
        add(110,7)
        add(60,28)
        last = dict.fromkeys(rows,first-timedelta(days=1))
        worst = {7:0,28:0}
        held = None
        for n in range(90):
            today = first+timedelta(days=n)
            if n in (20,27,34): add(6,28)
            tags = {"one":["a","b"] if n%7==0 else ["a"]}
            for row in rows.values(): row.tags = tags
            jobs,_,_ = nights.due(rows,[],None,{},last,today,held,[],[])
            window = nights.Window(270)
            for job in window.order(jobs):
                reason,k,name,_ = job
                if last.get(k)==today: continue
                cost = 2.1*(2 if name else 3)
                if window.fits(reason,k,name,cost):
                    window.take(reason,cost)
                    last[k] = today
            held = window.held
            if n>=14:
                for k,row in rows.items():
                    worst[row.days] = max(worst[row.days], (today-last[k]).days)
        self.assertEqual({7:6,28:23},worst)


if __name__ == "__main__": unittest.main()
