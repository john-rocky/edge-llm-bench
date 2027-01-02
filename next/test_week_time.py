"""What the night reserves for a row before there are measured launch times."""
import unittest
from pathlib import Path

import read_lists
import week


class Estimates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = read_lists.read(Path(__file__).with_name("lists"))

    def order(self, platform="mac-arm64", kind="Mac", task="short-chat", processor="cpu"):
        rt = "litert-lm"
        q = dict(runtime=rt, release="0.21.0", model="model", processor=processor, file="file",
                 task=task, settings={}, replies=3, tokens=256)
        row = dict(asked=q, wants=dict(numbers=[], answer=True),
                   launches=[dict(id=str(i), at=i, passes=3) for i in range(1,4)])
        lines = dict(machine={}, runtimes={rt:self.book["runtimes"][rt]}, files={"file":dict(bytes=4e9)},
                     tasks={task:self.book["tasks"][task]})
        doc = dict(machine="desk", platform=platform, lines=lines, rest=7, limit=40,
                   **read_lists.platform_settings(self.book, "desk", kind))
        return doc, row

    def test_window_after_a_discarded_attempt(self):
        from collections import defaultdict
        from tempfile import TemporaryDirectory
        doc, row = self.order()
        doc["start_before"] = "same"
        row.update(id="a", group="g")
        row["asked"].update(file_mark="file", prompt_mark="prompt")
        doc.update(form=2, made="2026-01-01T10:00:00Z", sitting="s", why="measure", rows=[row], base=[])
        times = defaultdict(list)
        with TemporaryDirectory() as folder:
            f = Path(folder)
            week.checked(week.plan.make(f, doc))
            for second, what, fields in [
                (0, "began", {}), (5, "prepared", dict(how="ok", exit=0, began=doc["made"], why="left out")),
                (15, "prepared", dict(how="ok", exit=0, began=doc["made"], purpose="start_before")),
                (22, "began", {}), (30, "ended", dict(how="ok", exit=0, records=[]))]:
                week.checked(week.plan.append(f, dict(what=what, launch="1", at=f"2026-01-01T10:00:{second:02}Z", **fields)))
            week.durations(f, doc, times)
        self.assertEqual(times[next(week.neighbours(doc,row))], [8])
        total = 3*(5+40+7+8)        # a brief rest, the start that does not count, the whole rest and the launch
        for window in (total-1, total):
            blocked = {}
            week.fit(doc, [], blocked, times, window, window)
            self.assertEqual("a" in blocked, window < total)

    def test_short_start_every_time(self):
        doc, row = self.order()
        doc.update(start_before="same", keep_litert=False)
        doc.pop("limit")
        key = next(week.neighbours(doc, row))
        q = row["asked"]
        short = week.guess(doc, dict(q, tokens=1, replies=1))
        for times, measured, least in (({}, week.guess(doc,q), 0), ({key:[8,4,7]}, 7, 7)):
            self.assertAlmostEqual(week.cost(doc,row,times), 3*(measured+short+5+7))
            self.assertAlmostEqual(week.cost(doc,row,times,minimum=True), 3*(least+5+7))
        doc["limit"] = 40
        self.assertEqual(week.cost(doc,row,{key:[7]}), 3*(7+40+5+7))

    def test_waits_and_one_start_for_three_launches(self):
        doc, row = self.order()
        row["asked"]["settings"]["rest"] = 2
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2+7)+40+7)
        doc["reply_wait"] = .2
        # The preparation gets the same time limit, one reply and a rest before measurement.
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2.2+7)+40+7)
        self.assertAlmostEqual(week.cost(doc,row,{},minimum=True), 3*(2*2.2+7)+7)
        doc["start_before"] = "same"
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2.2+7)+4*(40+5))
        self.assertAlmostEqual(week.cost(doc,row,{},minimum=True), 3*(2*2.2+7)+4*5)
        doc["rest"] = 3
        self.assertAlmostEqual(week.cost(doc,row,{},minimum=True), 3*(2*2.2+3)+4*3)
        doc["rest"] = 7
        del doc["start_before"]
        doc["keep_litert"] = False
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2.2+7))

    def test_only_programs_that_wait_and_only_text(self):
        doc, row = self.order()
        doc["reply_wait"] = .2
        entry = doc["lines"]["runtimes"]["litert-lm"]
        doc["lines"]["runtimes"]["litert-lm"] = dict(entry, run=["{program}"], settings={})
        self.assertEqual(week.cost(doc,row,{}), 3*(40+7))
        doc, row = self.order(task="native-benchmark-1024x256")
        doc["reply_wait"] = .2
        self.assertEqual(week.cost(doc,row,{}), 4*(40+7))
        doc, row = self.order()
        doc["reply_wait"] = .2
        row["asked"]["replies"] = 1
        self.assertEqual(week.cost(doc,row,{}), 4*(40+7))

    def test_one_token_without_an_explicit_limit(self):
        for host, kind in (("windows-x64","Windows"), ("linux-x64","Linux")):
            doc, row = self.order(host,kind,processor="gpu")
            doc.pop("limit")
            q = row["asked"]
            one = week.guess(doc,dict(q,tokens=1,replies=1))
            self.assertAlmostEqual(week.cost(doc,row,{}), 3*(week.guess(doc,q)+7)+one+7)

    def test_android_native_pauses(self):
        for name, pauses in (("litert-lm",120), ("llama.cpp",240)):
            doc, row = self.order("android-arm64","Android",task="native-benchmark-1024x256")
            doc["lines"]["runtimes"][name] = self.book["runtimes"][name]
            q = row["asked"]
            q.update(runtime=name, replies=2)
            old = {key:[40] for key in week.neighbours(doc,row)}
            q["settings"]["rest"] = 120
            for times in ({}, old):
                with self.subTest(runtime=name, history=bool(times)):
                    self.assertEqual(week.cost(doc,row,times), 3*(40+pauses+7))
                    self.assertEqual(week.cost(doc,row,times,minimum=True), 3*(pauses+7))
            measured = {key:[35+pauses] for key in week.neighbours(doc,row)}
            self.assertEqual(week.cost(doc,row,measured), 3*(35+pauses+7))

    def test_use_history_without_adding_the_wait_again(self):
        doc, row = self.order()
        doc["reply_wait"] = .2
        key = next(week.neighbours(doc,row))
        for minimum in (False,True):
            self.assertEqual(week.cost(doc,row,{key:[4,8,7]},minimum), 3*(7+7))


if __name__ == "__main__":
    unittest.main()
