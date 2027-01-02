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

    def test_waits_and_one_start_for_three_launches(self):
        doc, row = self.order()
        row["asked"]["settings"]["rest"] = 2
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2+7)+40+7)
        doc["reply_wait"] = .2
        # The preparation gets the same time limit, one reply and a rest before measurement.
        self.assertAlmostEqual(week.cost(doc,row,{}), 3*(40+2*2.2+7)+40+7)
        self.assertAlmostEqual(week.cost(doc,row,{},minimum=True), 3*(2*2.2+7)+7)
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

    def test_use_history_without_adding_the_wait_again(self):
        doc, row = self.order()
        doc["reply_wait"] = .2
        key = next(week.neighbours(doc,row))
        for minimum in (False,True):
            self.assertEqual(week.cost(doc,row,{key:[4,8,7]},minimum), 3*(7+7))


if __name__ == "__main__":
    unittest.main()
