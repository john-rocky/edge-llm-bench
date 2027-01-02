"""Test that current records produce warnings and ranking evidence using the same functions as legacy records."""
import json
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next import read_lists, replies
from next.choose import choose
from next.read import read
from next.read.asides import board as page
from next.read.told import replies as told_replies, rows as told_rows
from next.tests.test_read import modern, record

LISTS = Path(__file__).resolve().parents[1] / "lists"

BY_PLAN = "Not counted by plan: it shows whether the speed still rises."
FALLS = "slowed down during its runs, reply: the counted pass is 12 % slower than the pass before it"


def passes(*speeds, prompt=300, tokens=200, **more):
    """The first reply, the later ones, and a fifth that the plan does not count."""
    out = []
    for n, v in enumerate(speeds, 1):
        p = dict(n=n, role="first" if n == 1 else "later", counts=n < 5, prompt_tokens=prompt, reply_tokens=tokens, values=dict(decode_tps=dict(v=v, how="timed"), prefill_tps=dict(v=1000, how="timed"), ttft_ms=dict(v=300, how="timed")), **more)
        out.append(p if n < 5 else dict(p, wanted=False, why=BY_PLAN))
    return out


def told(*records, reply="later", lists=None):
    """The launches of one set, as they are read, of these replies."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp, "results/raw/example")
        folder.mkdir(parents=True)
        for i, more in enumerate(records, 1):
            d = modern(id=f"example/{i}", set="example", start=f"2026-12-31T10:{i:02d}:00+09:00", **more)
            (folder / f"{i}.json").write_text(json.dumps(d), encoding="utf-8")
        found = [x for x in read(Path(tmp), lists or {})[0] if not x["broken"] and x["conditions"]["reply"] == reply]
    return found


class Passes(unittest.TestCase):
    def test_a_set_that_was_left_out_of_the_count(self):
        """By its name, as an older one, on the processor of a phone."""
        phone = dict(kind="Android", machine="SM-S942Q", processor="cpu", passes=passes(100, 100))
        for name, more, left in (("example", {}, ["decode_tps"]), ("another", {}, None), ("example", dict(processor="gpu"), None), ("example", dict(kind="Mac"), None)):
            lines = lambda path, *fields: {(name, "*", "decode_tps")} if fields == ("campaign", "runtime", "number") else frozenset()
            with patch.object(page, "_lines_of", lines):
                self.assertEqual(told(phone | more)[0]["order_facts"].get("uncounted"), left, (name, more))

    def test_a_record_without_a_list_of_passes_is_read(self):
        for odd in (None, {}, "none"):
            with self.subTest(passes=odd):
                x = told(dict(passes=passes(100, 100)))[0]
                self.assertEqual((told_rows(x, {"passes": odd}), list(told_replies(x, {"passes": odd}))), ([], []))

    def test_how_warm_the_launches_of_a_phone_started(self):
        """On the processor, and where every launch says it. What so many degrees cost on this phone was measured, or nobody knows."""
        at = lambda c, **more: dict(dict(kind="Android", machine="SM-S942Q", processor="cpu", passes=passes(100, 100), state=dict(before=dict(battery_c=c))), **more)
        x = told(at(31.5), at(29.5))[0]
        asked = {e["measures"][0]: e for e in x["for_order"] if e["says"] == "its launches started warmer"}
        self.assertEqual((x["order_facts"]["start_c"], {e["as"] for e in asked.values()}, asked.keys()), ([29.5, 31.5], {"behind"}, {"decode_tps", "prefill_tps", "ttft_ms"}))
        self.assertEqual(x["notes"], ["Battery at the start: 29.5 to 31.5 °C"])
        self.assertEqual(told(at(31), at(31.04))[0]["notes"], ["Battery at the start: 31.0 °C"])
        self.assertEqual([[c, round(times, 3)] for c, times in asked["decode_tps"]["warmer"]], [[3, 1.176], [4, 1.189], [6, 1.264]])
        self.assertEqual([[c, round(times, 3)] for c, times in asked["ttft_ms"]["warmer"]], [[3, 1.209], [4, 1.287], [6, 1.376]])
        self.assertEqual({str(e["warmer"]) for e in told(at(31, machine="another phone"))[0]["for_order"] if "warmer" in e}, {"[[3, None]]"})
        for records in ([at(31), at(None)], [at(31, processor="gpu")], [at(31, kind="iPhone")]):
            x = told(*records)[0]
            self.assertEqual(("start_c" in x["order_facts"], [e for e in x.get("for_order") or () if "warmer" in e]), (False, []), records)
            self.assertFalse(x.get("notes"), records)

    def test_the_cores_that_a_phone_was_given(self):
        """By the words before the command. A program that picks its cores by itself is not asked, and no other machine is."""
        at = lambda before, **more: dict(dict(kind="Android", machine="SM-S942Q", chip="SM8850", processor="cpu", passes=passes(100, 100), settings=dict(before=before) if before else {}), **more)
        for before, cores in (("taskset f0", ["f0"]), ("/system/bin/taskset 0xF0", ["f0"]), ("taskset  f0", ["f0"]), (None, ["none"]), ("nice", ["none"]), ("taskset -a f0", ["taskset -a f0"])):
            self.assertEqual(told(at(before))[0]["order_facts"].get("cores"), cores, before)
        self.assertEqual(told(at("taskset f0", chip="Tensor G3", runtime="llama.cpp"))[0]["order_facts"]["cores"], ["f0"])
        for more in (dict(chip="Tensor G3", runtime="litert-lm"), dict(processor="gpu"), dict(kind="Linux"), dict(kind="iPhone")):
            self.assertNotIn("cores", told(at("taskset f0", **more))[0]["order_facts"], more)

    def test_the_cores_that_a_phone_took_away(self):
        """A program in a group with fewer cores than it was given is slower, and nothing else in its record says why."""
        said = "the cores were limited from outside"
        at = lambda before, cores, every="0-7", **more: dict(dict(kind="Android", machine="SM-S942Q", chip="SM8850", processor="cpu", passes=passes(100, 100),
                                                                  settings=dict(before=before) if before else {}, state=dict(during=dict(cores=cores, all_cores=every))), **more)
        for before, cores, held in ((None, "0-7", False), (None, "0-3", True), ("taskset f0", "4-7", False), ("taskset f0", "4-5", True), ("taskset  f0", "4-5", True), ("taskset f0", "0-7", True),
                                    ("taskset -c 4-7", "4-7", False), ("nice", "0-5,7", True), ("taskset 1f0", "4-7", False), (None, None, False), (None, [1], False)):
            with self.subTest(before=before, cores=cores): self.assertEqual(held, said in told(at(before, cores))[0]["asides"])
        for held, more in ((True, dict(processor="gpu")), (True, dict(chip="Tensor G3", runtime="llama.cpp")), (False, dict(chip="Tensor G3", runtime="litert-lm")), (False, dict(kind="Linux")), (False, dict(every=None))):
            with self.subTest(more): self.assertEqual(held, said in told(at(None, "0-3", **more))[0]["asides"])
        self.assertEqual([True, True], [said in x["asides"] for x in told(at(None, "0-7"), at(None, "0-3"))])

    def test_a_speed_that_still_rises(self):
        x, = told(dict(passes=passes(90, 100, 101, 102, 111)))
        said = "still rising: pass 5 over the middle of passes 2 to 4, reply 10 %"
        self.assertIn(said, x["asides"])
        self.assertIn({"says": said, "as": "behind", "measures": ["decode_tps"]}, x["for_order"])

    def test_the_middle_of_the_launches_counts(self):
        rising, flat = dict(passes=passes(90, 100, 100, 100, 111)), dict(passes=passes(90, 100, 100, 100, 100))
        self.assertEqual([any("rising" in w for w in x["asides"]) for x in told(rising, rising, flat)], [True] * 3)
        self.assertEqual([any("rising" in w for w in x["asides"]) for x in told(rising, flat, flat)], [False] * 3)

    def test_a_fifth_reply_that_failed_shows_no_rise(self):
        broken = passes(90, 100, 100, 100, 130)
        broken[-1]["why"] = "The reply ended early."
        self.assertFalse(any("rising" in w for w in told(dict(passes=broken))[0]["asides"]))

    def test_a_speed_that_falls(self):
        x, = told(dict(passes=passes(120, 112, 105, 92)))
        self.assertIn(FALLS, x["asides"])
        self.assertEqual(x["order_facts"]["clocks"]["fall"], {"decode_tps": 120 / 105})
        self.assertAlmostEqual(x["order_facts"]["clocks"]["slowed"]["decode_tps"], 120 / 105)
        self.assertEqual([(e["as"], round(e["times"], 6), e["measures"]) for e in x["for_order"] if e["says"] == FALLS],
                         [("behind", round(120 / 105, 6), ["decode_tps"]), ("ahead", round(92 / 105, 6), ["decode_tps"])])

    def test_a_rest_is_no_fall(self):
        x, = told(dict(passes=passes(120, 112, 105, 92), settings=dict(rest=10)))
        self.assertNotIn("fall", x["order_facts"]["clocks"])
        self.assertEqual(x["order_facts"]["rest"], 10)
        self.assertEqual(told(dict(passes=passes(120, 112), settings=dict(rest=0)))[0]["order_facts"]["rest"], 0)
        for settings, reply in (({}, "later"), (dict(rest=10), "first")):          # not on record, and no rest before a first reply
            self.assertNotIn("rest", told(dict(passes=passes(120, 112), settings=settings), reply=reply)[0]["order_facts"])

    def test_a_first_reply_has_nothing_before_it(self):
        x, = told(dict(passes=passes(120, 112, 105, 92)), reply="first")
        self.assertFalse(any("slowed" in w for w in x["asides"]))
        self.assertEqual((x["order_facts"]["state"], x["order_facts"].get("clocks")), ("first pass", None))
        self.assertEqual(told(dict(passes=passes(120, 112)))[0]["order_facts"]["state"], "after a full pass")


class Clock(unittest.TestCase):
    def words(self, start, lowest, task="short-chat", **more):
        state = dict(before={} if start is None else dict(clock_limit=start), during={} if lowest is None else dict(clock_limit=lowest))
        x, = told(dict(dict(kind="Android", system="Android 16", processor="cpu", passes=passes(100, 100), state=state, task=task), **more))
        return [w for w in x["asides"] if w in ("clock ceiling fell", "phone held back from the start")]

    def test_the_table(self):
        fell, held = ["clock ceiling fell"], ["phone held back from the start"]
        for start, lowest, said in ((1, 1, []), (None, None, []), (1, .9, []), (.96, .8, fell), (1, .85, []), (1, .84, fell), (.95, .5, fell), (1, None, []), (.95, None, fell),
                                    (.94, .85, []), (None, .85, []), (.94, .84, held), (None, .8, held), (.9, None, held), (.94, .78, held)):
            with self.subTest(start=start, lowest=lowest): self.assertEqual(self.words(start, lowest), said)

    def test_a_long_input_counts_at_any_fall(self):
        self.assertEqual(self.words(.9, .5, "long-context-2048-gen256"), ["clock ceiling fell"])

    def test_no_other_place(self):
        self.assertEqual(self.words(.9, .5, processor="gpu"), [])


def listed(state=None, **more):
    """Return the launch's asides and the distinct messages from its ranking rules."""
    d = modern(id="example/1", start="2026-12-31T10:00:00+09:00", state=state or {}, passes=more.pop("replies", None) or passes(100, 100, prompt=more.pop("prompt", 300)), **more)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp, "results/raw/example")
        folder.mkdir(parents=True)
        (folder / "1.json").write_text(json.dumps(d), encoding="utf-8")
        x = next(x for x in read(Path(tmp), read_lists.read(LISTS))[0] if not x["broken"] and x["conditions"]["reply"] == "later")
    return x["asides"], {e["says"] for e in x.get("for_order") or ()}


class Lines(unittest.TestCase):
    """The lines of `asides` that speak of what the runner saw beside a launch, with the values between which each one begins to hold."""

    def ask(self, word, *cases):
        for said, order, d in cases:
            with self.subTest(d):
                words, held = listed(**d)
                self.assertEqual((word in words, word in held), (said, order))

    def test_another_program_on_the_gpu_of_a_mac(self):
        """The share of the time in percent: it is told and holds back no order. On Windows it is a fact that no line reads."""
        mac = lambda share, **more: dict(dict(kind="Mac", processor="gpu", state=dict(gpu_others=share)), **more)
        self.ask("another program used the GPU", (True, False, mac(1)), (False, False, mac(.99)), (False, False, mac(None)), (False, False, mac(40, processor="cpu")), (False, False, mac(5, kind="Windows")))

    def test_a_machine_that_others_kept_busy(self):
        self.ask("other programs kept the machine busy", (True, False, dict(state=dict(before=dict(others=True)))), (True, False, dict(state=dict(after=dict(others=True)))), (False, False, dict(state=dict(before=dict(others=False)))), (False, False, {}))

    def test_a_warm_phone(self):
        warm = lambda text: dict(kind="Android", state=dict(before=dict(warm=text)))
        self.ask("the phone was warm when it started", (True, True, warm("light")), (False, False, warm("")), (False, False, warm(None)), (True, True, dict(warm("fair"), kind="iPhone")))
        for kind in ("Mac", "Windows", "Linux"):         # The bundled warm-phone rule matches only Android and iPhone records.
            self.assertFalse([w for w in listed(**dict(warm("hot"), kind=kind))[0] if "phone" in w or "warm" in w])

    def test_a_clock_that_was_held_down(self):
        at = lambda processor, limit, kind="Android": dict(kind=kind, processor=processor, state=dict(before=dict(clock_limit=limit)))
        self.ask("the clock of the processor was held down when it started", (True, True, at("cpu", .94)), (False, False, at("cpu", .95)), (True, True, at("gpu", .99)), (False, False, at("gpu", 1)), (False, False, at("cpu", .5, "Mac")))

    def test_a_clock_that_moved(self):
        """The word stands beside the number. It takes no colour and no order away."""
        word = "the clock of the processor moved during the launch"
        at = lambda steady, processor="cpu", kind="Linux": dict(kind=kind, processor=processor, state=dict(during=dict(clock_mhz=dict(low=1200, middle=1200, high=2769, steady=steady))))
        self.ask(word, (True, False, at(.433)), (True, False, at(.899)), (False, False, at(.9)), (False, False, at(1)), (False, False, at(.433, "gpu")), (False, False, dict(kind="Linux", processor="cpu", state=dict(during=dict(busy=0)))))

    def test_the_word_of_a_clock_keeps_nothing_back(self):
        line = read_lists.read(Path(read_lists.__file__).parent / "lists")["asides"]["the clock of the processor moved during the launch"]
        self.assertEqual(([], True, None, None, None), (line["views"], line["compare"], *map(line.get, ("wrong", "spoiled", "order"))))

    def test_a_clock_that_is_no_number_is_told(self):
        from next.read import wrong
        for name in ("low", "middle", "high", "steady"):
            record, said, _ = wrong.mended(dict(form=1, processor="cpu", passes=[], state=dict(during=dict(clock_mhz=dict(dict(low=1, middle=1, high=1, steady=1), **{name: "odd"})))))
            self.assertEqual(([f"state.during.clock_mhz.{name}"], None), (list(said), record["state"]["during"]["clock_mhz"][name]))

    def test_a_prompt_too_short_for_a_speed(self):
        self.ask("too few prompt tokens for a speed", (True, True, dict(prompt=99)), (False, False, dict(prompt=100)))
        replies = passes(100, 100, prompt=20)
        for p in replies:
            del p["values"]["prefill_tps"]
        self.assertEqual(listed(replies=replies), listed(prompt=300))          # it has no prompt speed that the word could speak of


class MadeFor(unittest.TestCase):
    def test_a_file_made_for_another_processor(self):
        """Its own page says so. The number says it and keeps its order."""
        line = next(f for f in read_lists.read(LISTS)["files"].values() if f.get("made_for") == [{"processor": "gpu"}] and f["mark"].startswith("sha256:"))
        for processor, said in (("cpu", ["ran with the file made for the GPU"]), ("gpu", []), ("igpu", [])):
            with self.subTest(processor):
                words, held = listed(kind="Android", processor=processor, file=dict(mark=line["mark"], name="weights"))
                self.assertEqual(([w for w in words if "made for" in w], [w for w in held if "made for" in w]), (said, []))


class Cores(unittest.TestCase):
    """What other programs used beside a launch, in cores: the share of the whole computer times the processors it has.
    On the GPU of a Mac fewer than two cost a reply at most 4.1 %, so there the word has its number and stands in Details."""
    WORD = "other programs ran beside it"
    COUNTED = re.compile(r"other programs used up to 1\.[0-9]{1,2} processor cores beside it")

    def ask(self, before, after=0, threads=16, launches=1, **more):
        state = dict(before=dict(busy=before), after=dict(busy=after), machine_threads=threads)
        quiet = dict(state, before=dict(busy=0), after=dict(busy=0))
        x, *_ = told(*(dict(dict(kind="Mac", machine="Mac16,9", system="macOS 27.0 (26A428)", processor="gpu", task="long-context-1024-gen256", passes=passes(100, 100, 100, 100, prompt=1746), state=state if i == 0 else quiet), **more)
                       for i in range(launches)))
        word = next((w for w in x["asides"] if w == self.WORD or self.COUNTED.fullmatch(w)), None)
        return word, [e for e in x.get("for_order") or () if e["says"] == self.WORD], x["order_facts"]

    def test_from_which_share_on(self):
        counted = "other programs used up to 1.0 processor cores beside it"
        for processor, share, said in (("gpu", 1 / 16, counted), ("gpu", .99 / 16, None), ("gpu", 1.9 / 16, counted.replace("1.0", "1.9")), ("gpu", 1.99 / 16, counted.replace("1.0", "1.99")), ("gpu", 1.94 / 16, counted.replace("1.0", "1.9")), ("gpu", 1.95 / 16, counted.replace("1.0", "1.95")), ("gpu", 1.999 / 16, counted.replace("1.0", "1.99")), ("gpu", 2 / 16, self.WORD), ("npu", 1 / 16, self.WORD), ("cpu", .5 / 16, self.WORD), ("cpu", .49 / 16, None)):
            with self.subTest(processor=processor, share=share):
                word, entries, _ = self.ask(share, processor=processor)
                self.assertEqual((word, bool(entries)), (said, said is not None))

    def test_the_gpu_of_another_computer(self):
        """The list has 9.8 % for a reply there, so the word stays at the head of the table."""
        self.assertEqual(self.ask(1 / 16, kind="Windows", machine="new")[0], self.WORD)

    def test_what_an_order_asks_then(self):
        _, entries, facts = self.ask(2 / 16)
        self.assertEqual([(e["as"], e["percent"]) for e in entries], [("ahead", [[1.0, 10]]), ("behind", [[1.0, 10], [2.0, 16]])])
        self.assertEqual((facts["load"], facts["load_read"]), (2, "programs"))
        self.assertIn(("behind", None), [(e["as"], e.get("percent")) for e in self.ask(4.1 / 16)[1]])      # so many that no lead is enough

    def test_the_look_after_a_launch_counts_on_windows(self):
        for kind, said in (("Windows", True), ("Mac", False), ("Linux", False)):
            with self.subTest(kind): self.assertEqual(self.ask(0, 2 / 16, kind=kind, machine="new")[0] is not None, said)

    def test_what_ran_just_before_a_launch(self):
        """From as many cores on as devices/other-programs.tsv minds there. A launch that speaks of other programs already says no more."""
        said = lambda x: [w for w in x["asides"] if "other program" in w]
        before = "other programs ran just before it"
        for kind, processor, cores, marked in (("Mac", "gpu", 1, True), ("Mac", "gpu", .9, False), ("Mac", "cpu", .5, True), ("Linux", "cpu", .4, False), ("Windows", "gpu", 1.1, True)):
            launch = lambda state: told(dict(kind=kind, machine="new", processor=processor, passes=passes(100, 100), state=dict(machine_threads=16, **state)))[0]
            with self.subTest(kind=kind, processor=processor, cores=cores):
                self.assertEqual(any("just before" in w or "beside" in w for w in said(launch(dict(before=dict(busy=cores / 16), during=dict(busy=0))))), marked)
                self.assertNotIn(before, said(launch(dict(before=dict(busy=0), after=dict(busy=.5)))))
        self.assertNotIn("look_before", launch({}))
        # An older record names the programs, or the cores.
        for conditions, marked in ((dict(busyOthers=["a:60%", "b:40%"]), True), (dict(busyOthers=["a:60%"]), False), (dict(busyCoresBeforeLaunch=1.2), True), ({}, False)):
            with self.subTest(conditions), tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp, "results/raw/example/one.json")
                file.parent.mkdir(parents=True)
                file.write_text(json.dumps(record(runtime="mlx-swift", device=dict(systemName="macOS", modelIdentifier="Mac16,9", systemBuild="a"), conditions=dict(contextTokens=2048, **conditions))), encoding="utf-8")
                self.assertEqual([len(said(x)) for x in read(Path(tmp), {})[0]], [int(marked)])

    def test_a_set_that_runs_over_midnight(self):
        """Both launches are of one number, so both are asked."""
        launch = lambda start, busy: modern(id=start, set="night", start=start, kind="Mac", machine="Mac16,9", system="macOS 27.0 (26A428)", processor="gpu", task="long-context-1024-gen256",
                                            passes=passes(100, 100, 100, 100, prompt=1746), state=dict(before=dict(busy=busy), machine_threads=16))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "results/raw/night")
            folder.mkdir(parents=True)
            for i, d in enumerate((launch("2026-12-30T23:50:00+09:00", 3 / 16), launch("2026-12-31T00:10:00+09:00", 0))):
                (folder / f"{i}.json").write_text(json.dumps(d), encoding="utf-8")
            found = [x for x in read(Path(tmp), {})[0] if not x["broken"]]
        self.assertEqual({(self.WORD in x["asides"], x["order_facts"]["load"]) for x in found}, {(True, 3)})
        self.assertIn(16, [e["percent"][-1][1] for x in found for e in x["for_order"] if e.get("percent")])

    def test_a_launch_with_a_reply_that_failed_is_asked_too(self):
        """Four replies in one launch, three in the one beside which others ran."""
        state = lambda busy: dict(before=dict(busy=busy), machine_threads=16)
        short = [dict(p, counts=p["n"] != 3, **({"why": "It ended early"} if p["n"] == 3 else {})) for p in passes(100, 100, 100, 100, prompt=1746)]
        for replies in (short, [dict(p, counts=p["n"] < 3, **({"why": "It ended early"} if p["n"] > 2 else {})) for p in short]):
            x, *_ = told(*(dict(kind="Mac", machine="Mac16,9", processor="gpu", passes=p, state=state(busy)) for p, busy in ((replies, 3 / 16), (passes(100, 100, 100, 100, prompt=1746), 0))))
            self.assertIn(self.WORD, x["asides"])

    def test_the_processor_of_a_mac(self):
        """These December 31 Mac CPU runs need a whole-machine load reading during the launch. A pre-launch sample is insufficient."""
        said = "how busy the computer was is not known"
        held = lambda **state: told(dict(kind="Mac", machine="Mac16,9", system="macOS 27.0 (26A428)", processor=state.pop("processor", "cpu"), passes=passes(100, 100, 100, 100), state=dict(machine_threads=16, **state)))[0]
        for state, silent in ((dict(before=dict(busy=0)), True), ({}, True), (dict(during=dict(busy=0)), False), (dict(before=dict(busy=0), processor="gpu"), False)):
            with self.subTest(state):
                self.assertEqual([e for e in held(**state).get("for_order") or () if e["says"] == said and "against" not in e], [{"says": said, "measures": ["prefill_tps", "decode_tps", "ttft_ms"]}] * silent)
        # A process list and a whole-machine reading cannot establish which system was busier.
        self.assertIn({"says": said, "measures": ["prefill_tps", "decode_tps", "ttft_ms"], "against": {"load_read": "programs"}}, held(during=dict(busy=0))["for_order"])
        x = held(during=dict(busy=8 / 16), before=dict(busy=0))
        self.assertIn({"says": self.WORD, "as": "behind", "against": {"load_read": "whole machine"}, "measures": ["prefill_tps", "decode_tps", "ttft_ms"]}, x["for_order"])
        self.assertEqual((x["order_facts"]["load_read"], self.WORD in x["asides"]), ("whole machine", True))
        self.assertNotIn(self.WORD, held(during=dict(busy=.1 / 16), before=dict(busy=.9))["asides"])

    def test_what_the_fastest_launch_may_have_lost(self):
        """Use each Mac CPU launch's own background load to estimate its lost speed. A launch without contention keeps its measured value.
        Prompt timing already includes the first token. With process lists, apply the result's estimated loss to the fastest run."""
        def fastest(*launches, look="during", **more):
            x, *_ = told(*(dict(dict(kind="Mac", machine="Mac16,9", system="macOS 27.0 (26A428)", processor="cpu", runtime="litert-lm", settings=dict(threads=4), passes=passes(v, v, v, v, prompt=1746),
                                     state=dict(machine_threads=16, **{look: dict(busy=cores / 16)})), **more) for v, cores in launches))
            return {m: round(e["fastest"], 4) for e in x["for_order"] if "fastest" in e for m in e["measures"]}
        self.assertEqual(fastest((95, 3), (100, 3), (108, 3)), {"decode_tps": 1.03, "ttft_ms": 1.025, "prefill_tps": 1.025})
        self.assertNotIn("decode_tps", fastest((95, 3), (100, 3), (108, 0)))
        self.assertEqual(fastest((95, 3), (107, 3), (108, 0))["decode_tps"], round(107 * 1.03 / 108, 4))
        linux = dict(look="before", kind="Linux", machine="AMD Ryzen 7 5800X 8-Core Processor", system="Ubuntu 24.04")
        self.assertEqual(fastest((95, 1), (100, 1), (108, 1), **linux), {"decode_tps": 1.213, "ttft_ms": 1.032, "prefill_tps": 1.032})
        self.assertEqual(fastest((95, 5), (100, 5), (108, 5), **linux), {})         # nobody counted so many: no lead is enough

    def test_a_share_that_nobody_read_is_not_zero(self):
        for more in (dict(threads=None), dict(before=None)):
            with self.subTest(more):
                word, entries, facts = self.ask(**{**dict(before=.9), **more})
                self.assertEqual((word, entries, facts.get("load")), (None, [], None))
        self.assertEqual(self.ask(.9, kind="Android", system="Android 16", machine="new")[:2], (None, []))

    def test_one_launch_of_several(self):
        """Fewer than half of them had other programs beside them: the order can hold by the others alone."""
        self.assertTrue(all("unless" in e for e in self.ask(2 / 16, launches=3)[1] if "decode_tps" in e["measures"]))
        self.assertFalse(any("unless" in e for e in self.ask(2 / 16)[1]))
        # On Windows too it is the later replies that are asked, not the first ones.
        state = lambda busy: dict(before=dict(busy=busy), after=dict(busy=0), machine_threads=16)
        x, *_ = told(*(dict(kind="Windows", machine="new", processor="gpu", task="long-context-1024-gen256", passes=passes(first, later, later, later, prompt=1746), state=state(busy))
                       for first, later, busy in ((100, 100, 0), (99, 98, 2 / 16), (100, 104, 0))))
        self.assertEqual({round(e["unless"], 3) for e in x["for_order"] if e["says"] == self.WORD and "decode_tps" in e["measures"] and e["as"] == "behind"}, {1.04})


def prompt_run(runtime, rate, ms, prompt=300, wait=.2):
    replies = passes(100, 100, 100, 100, prompt=prompt, outside=dict(first_text_ms=ms))
    for p in replies:
        p["values"]["prefill_tps"]["v"] = rate
        del p["values"]["ttft_ms"]
    return dict(runtime=runtime, settings={}, file=dict(mark="leaf", public=True), release="v1",
                task="short-chat", asked_replies=4, reply_wait=wait, passes=replies)


def prompt_pair(kind, starts, **lists):
    """Compare the later replies with three starts at 400 prompt tokens per second."""
    book = read_lists.read(LISTS)
    book.update(lists)
    records = starts + [prompt_run("executorch", 400, 750)] * 3
    launches = told(*(dict(d, kind=kind, processor="gpu" if kind == "Mac" else "cpu") for d in records), lists=book)
    view, pairs, _ = choose(launches, book, options=dict(orders=True))
    pair, = [p for p in pairs if p["measure"] == "prefill_tps" and p["view"] == "newest"]
    return launches, view["numbers"], pair


# A rule like those of `withheld.jsonl`: these launches give no prompt speed.
WAITED = dict(id="wait", machine="kind:Mac", tasks=["short-chat"], measures=["prefill_tps", "ttft_ms"], unless=dict(reply_wait=.2), says="It did not wait.")


class Says(unittest.TestCase):
    def test_withheld_prompt_speed_cannot_block_a_win(self):
        starts = [prompt_run("llama.cpp", 1000, 300)] * 3
        short = prompt_run("llama.cpp", 1000, 19, prompt=19, wait=0)
        launches, numbers, pair = prompt_pair("Mac", starts + [short], withheld=[WAITED])
        self.assertIn(pair["order"], ("a", "b"), pair["why"])
        self.assertEqual(numbers[str(pair[pair["order"]])]["runtime"], "llama.cpp")
        self.assertNotIn("too few prompt tokens for a speed", launches[3]["asides"])

    def test_late_first_text_without_a_first_token_time(self):
        launches, _, pair = prompt_pair("Linux", [prompt_run("llama.cpp", 1000, 7700)] * 3)
        self.assertEqual(pair["order"], "open")
        self.assertIn("the speeds do not fit the time its runs took", pair["why"])
        self.assertEqual(launches[0]["order_facts"]["first_text"], {"tokens": 300, "ms": 7700})

    def test_only_eligible_clocks_contribute_to_the_comparison(self):
        book = read_lists.read(LISTS)
        book["withheld"] = [WAITED]

        def mac(ms, wait):
            outside = dict(first_text_ms=ms, last_text_ms=ms + 4000, texts=201)
            return dict(kind="Mac", task="short-chat", reply_wait=wait, passes=passes(100, 100, outside=outside))

        for ms in (600, 7700):
            x, *_ = told(mac(400, .2), mac(ms, 0), mac(ms, 0), lists=book)
            self.assertEqual(x["order_facts"]["first_text"], {"tokens": 300, "ms": 400})
            self.assertNotIn("the speeds do not fit the time its runs took", [e["says"] for e in x["for_order"]])
        x, = told(mac(7700, 0), lists=book)
        self.assertNotIn("first_text", x["order_facts"])
        self.assertNotIn("tag_ms", x["order_facts"])
        self.assertEqual(x["order_facts"]["clocks"]["wall_reply_tps"], 50)
        self.assertIn("two clocks disagree", x["asides"])
        outside_only = mac(7700, .2)
        for p in outside_only["passes"]:
            del p["values"]["prefill_tps"]
        x, = told(outside_only, lists=book)
        self.assertNotIn("first_text", x["order_facts"])

    def test_a_short_reply_cannot_supply_a_missing_reply_speed(self):
        outside = dict(first_text_ms=400, last_text_ms=4400, texts=201)
        x, = told(dict(passes=passes(100, 100, tokens=10, outside=outside)))
        self.assertNotIn("clocks", x["order_facts"])
        self.assertNotIn("two clocks disagree", x["asides"])

    def test_a_tag_that_is_kept_back(self):
        """Four tokens of the reply, on a Mac: the first text of such an engine came so much later than its first token."""
        outside = dict(first_text_ms=400, last_text_ms=2400, texts=201, end_ms=2500)
        def ms(text, kind="Mac"):
            made = [dict(p, **({"reply": text} if text else {})) for p in passes(80, 100, 100, outside=outside)]
            return [told(dict(kind=kind, passes=made), reply=reply)[0]["order_facts"].get("tag_ms") for reply in ("later", "first")]
        self.assertEqual(ms("Okay, the user wants"), [40, 50])
        self.assertEqual(ms(None), [40, 50])         # nobody knows how it began
        self.assertEqual(ms("Okay, the user wants", "iPhone"), [40, 50])
        self.assertIsNone(told(dict(kind="Mac", task="native-benchmark-1024x256", passes=passes(100, 100, outside=outside)))[0]["order_facts"].get("tag_ms"))         # a task without a text
        for text, kind in (("It is a plant.", "Mac"), ("<think>\nWell", "Mac"), ("Okay, the user wants", "Linux")):
            with self.subTest(text=text, kind=kind): self.assertEqual(ms(text, kind), [None, None])

    def test_a_first_text_too_late_for_the_prompt_speed(self):
        """300 tokens at 1,000 a second, and a reply of 100: twice the prompt, a few steps and the room for a clock."""
        said = "the speeds do not fit the time its runs took"
        for ms, late in ((600, False), (1500, True)):
            x, = told(dict(passes=passes(100, 100, 100, outside=dict(first_text_ms=ms, last_text_ms=ms + 2000, texts=201, end_ms=ms + 2100))))
            self.assertEqual([e for e in x.get("for_order") or () if e["says"] == said], [{"says": said, "measures": ["prefill_tps"]}] * late)
        late = lambda *times, **more: said in [e["says"] for e in told(dict(dict(passes=[dict(p, outside=dict(first_text_ms=ms, last_text_ms=ms + 2000, texts=201, end_ms=ms + 2100)) for p, ms in zip(passes(100, 100, 100, 100, 100), (600, *times))]), **more))[0].get("for_order") or ()]
        self.assertEqual([late(1500, 1500, 600, 600), late(1500, 600, 600, 600), late(1500, 1500, 600, 600, task="native-benchmark-1024x256")], [True, False, False])        # half of the replies that count
        for v in ("1000", -5, 0):               # a speed that is none gives no time to hold the first text against
            slow = passes(100, 100, outside=dict(first_text_ms=1500, last_text_ms=3500, texts=201, end_ms=3600))
            for p in slow:
                p["values"]["prefill_tps"]["v"] = v
            x, = told(dict(passes=slow))
            self.assertEqual((x["order_facts"].get("first_text"), said in [e["says"] for e in x.get("for_order") or ()]), (None, False))

    def test_a_garbled_reply(self):
        """One reply of one launch is enough. The launch keeps its numbers and nothing is written into its record."""
        good = "The reef is home to many fish, and it lives in the warm sea near the coast of the island. " * 2
        bad = "The number on on the box in in room 9 98 is is 806. " + good
        launch = lambda *texts: dict(passes=[dict(p, reply=text) for p, text in zip(passes(100, 100, 100), texts)])
        fine, one, last = launch(good, good, good), launch(good, bad, good), launch(good, good, bad)
        for records, garbled in (([fine] * 3, False), ([fine, one, fine], True), ([fine, fine, last], True), ([launch(bad, bad, bad)] * 3, True)):
            with self.subTest(garbled=garbled, launches=len(records)):
                found = told(*records)
                self.assertEqual([x["passes"][1]["values"]["decode_tps"]["v"] for x in found], [100] * 3)
                held = [e for x in found for e in x.get("for_order") or () if e["says"] == "the reply is garbled"]
                self.assertEqual(held[:1], [{"says": "the reply is garbled", "against": {"garbled": False}, "measures": ["prefill_tps", "decode_tps", "ttft_ms"]}] * garbled)
                self.assertEqual({bool(x["order_facts"].get("garbled")) for x in found}, {garbled})
                self.assertFalse(any(x["order_facts"].get("circles") for x in found))
        # The first reply is a number of its own.
        x, = told(launch(bad, good, good), reply="first")
        self.assertTrue(x["order_facts"]["garbled"])
        x, = told(launch(bad, good, good))
        self.assertNotIn("garbled", x["order_facts"])

    def test_small_words_said_twice(self):
        """Three of them mean that a reply is garbled. Other languages, code and plain English say a word twice and mean it."""
        for text, wanted in (
                ("The number on on the box in in room 9 is is 806.", True), ("THE THE THE THE key is is there.", True), ("It is is on\ton the the box.", True),
                ("The number on on the box in in room 9 is 806.", False),                                               # two can be a slip
                ("AND and OR, AND and OR, AND and OR.", False), ("on on-device, on on\u2011device, in in-app, to to-do", False),
                ("He is isolated. We had to tolerate it. As assumed, a apple.", False), ("This is his island. A banana a day; Hannah had a soda a day.", False),
                ("very very very very good, that that that that, ha ha ha ha", False), ("long long a; long long b; long long c; long long d;", False),
                ("아주 아주 깊은 깊은 산속에 작은 작은 집", False), ("Yavaş yavaş, güzel güzel, sık sık, tek tek", False), ("काम में में मैं मैं घर घर", False),
                ("It is\nis on\non the\nthe box", False)):
            with self.subTest(text):
                self.assertEqual(replies.garbled(text), wanted)

    def test_what_holds_every_order_back(self):
        held = lambda **more: {e["says"]: e for e in told(dict(dict(passes=passes(100, 100)), **more))[0].get("for_order") or ()}
        round_and_round = held(passes=[dict(p, reply="one two three four five. " * 60) for p in passes(100, 100)])
        self.assertEqual(round_and_round["the reply went round in circles"]["against"], {"circles": False})
        self.assertNotIn("the reply is garbled", round_and_round)
        self.assertIn("file not public", held(file=dict(mark="name:one", public=False), release="v1"))
        self.assertIn("whether anybody can download the model file is not known", held(release="v1"))
        self.assertIn("not a release", held())
        self.assertNotIn("not a release", held(release="v1"))
        slow = dict(first_text_ms=400, last_text_ms=4400, texts=201, end_ms=4500)
        self.assertEqual(held(passes=passes(100, 100, outside=slow))["two clocks disagree"]["measures"], ["decode_tps"])

    def test_who_drew(self):
        asks = lambda **more: told(dict(passes=passes(100, 100), **more))[0].get("drawn")
        left = "as the file or the engine sets it"
        for runtime, sampler, processor, drew in (("litert-lm", left, "gpu", True), ("litert-lm", "greedy", "gpu", None), ("litert-lm", left, "npu", None), ("litert-lm", None, "gpu", None), ("mlx", left, "gpu", None),
                                                  ("mlx", "model file: temperature 0.7", "gpu", True), ("mlx", "model file: temperature 0.7, top-k 1", "gpu", None), ("mlx", "model file: greedy", "gpu", None)):
            with self.subTest(runtime=runtime, sampler=sampler, processor=processor):
                self.assertEqual(asks(runtime=runtime, processor=processor, settings=dict(sampler=sampler) if sampler else {}), drew)

    def test_how_it_begins(self):
        for text, begins, hidden in (("It is a plant.", "answer", None), ("<think>\nWell", "thought", None), ("Okay, the user wants", "thought", True)):
            with self.subTest(text=text):
                facts = told(dict(passes=[dict(p, reply=text) for p in passes(100, 100)]))[0]["order_facts"]
                self.assertEqual((facts["begins"], facts.get("hidden_tag")), (begins, hidden))
        mixed = [dict(p, reply=t) for p, t in zip(passes(100, 100, 100), ("It is", "<think>", "It is"))]
        self.assertNotIn("begins", told(dict(passes=mixed))[0]["order_facts"])

    def test_the_clock_of_the_runner(self):
        outside = dict(first_text_ms=400, last_text_ms=2400, texts=201, end_ms=2500)
        x, = told(dict(passes=passes(100, 100, outside=outside)))
        self.assertEqual((x["order_facts"]["first_text"], x["order_facts"]["clocks"]["wall_reply_tps"]), ({"tokens": 300, "ms": 400}, 100))
        self.assertNotIn("two clocks disagree", x["asides"])
        x, = told(dict(passes=passes(100, 100, prompt=100, outside=dict(outside, last_text_ms=4400))))
        self.assertNotIn("first_text", x["order_facts"])        # LiteRT-LM reads a prompt in steps of 128 tokens
        self.assertIn("two clocks disagree", x["asides"])
        self.assertNotIn("clocks", told(dict(passes=passes(100, 100)))[0]["order_facts"])
        self.assertNotIn("clocks", told(dict(passes=passes(100, 100, outside=outside), task="native-benchmark-1024x256"))[0]["order_facts"])


if __name__ == "__main__":
    unittest.main()
