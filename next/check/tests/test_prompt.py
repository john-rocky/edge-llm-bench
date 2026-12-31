"""The watch and the printed table can read different clocks."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.tests.test_table import launch, sample
from next.check.tests.test_v5 import Witness, obj

PROMPT = "prefill_tps"


def reply(engine, estimated=False, counts=True):
    p = sample(25, None, counts=counts)
    if engine is not None:
        v = dict(how="estimate", v=80, low=60, high=91) if estimated else dict(how="timed", v=90)
        p["values"][PROMPT] = dict(v, engine=engine)
    return p


class Prompt(Witness):
    def setUp(self):
        super().setUp()
        self.data["measures"].append(dict(id=PROMPT, label="Prompt", better="high", unit="t/s", digits=0))

    def test_one_clock_for_all_starts(self):
        self.good(launch(1, passes=[reply(170), reply(120, True), reply(900), reply(10, counts=False)]),
                  launch(2, passes=[reply(111), reply(123)]),
                  launch(3, passes=[reply(150), reply(None)]),
                  launch(4, passes=[reply(180, True), reply(0)]))
        n = obj(self.docs)
        self.assertNotIn("engine", n["values"][PROMPT])
        self.assertEqual(n["values"][PROMPT]["high"], 90)
        w = n["watch"]
        self.assertEqual(w["own"], [PROMPT])
        self.assertEqual([x["values"] for x in w["launches"]],
                         [dict(decode_tps=25, prefill_tps=170), dict(decode_tps=25, prefill_tps=117),
                          dict(decode_tps=25), dict(decode_tps=25)])
        self.spoil(lambda d: obj(d)["watch"].pop("own"), "watch.own")
        self.spoil(lambda d: obj(d)["watch"]["launches"][1]["values"].update(prefill_tps=90), "watch.launches")

    def test_no_complete_engine_clock(self):
        missing = reply(125, True)
        del missing["values"][PROMPT]["engine"]
        self.good(launch(1, passes=[reply(170), missing]), launch(2, passes=[reply(None)]))
        w = obj(self.docs)["watch"]
        self.assertNotIn("own", w)
        self.assertEqual([x["values"] for x in w["launches"]], [dict(decode_tps=25)] * 2)

    def test_timed_only(self):
        self.good(launch(1, passes=[reply(170), reply(150, True, counts=False)]))
        w = obj(self.docs)["watch"]
        self.assertNotIn("own", w)
        self.assertEqual(w["launches"][0]["values"][PROMPT], 90)


if __name__ == "__main__":
    import unittest
    unittest.main()
