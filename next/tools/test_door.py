"""Evening after evening on a small page made here: which sets wait, for what, and what lets them go."""
from contextlib import redirect_stdout
from datetime import date, timedelta
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import door
import first_of_kind
import waits

FIRST = date(2027, 3, 1)
GARBLED = "The number on on the box in in room 9 is is 806."
OTHER_WORDS = "The box box stands in the room room and is written on with chalk chalk."
GOOD = "A program that runs on the phone itself needs no network, keeps what you type there, and answers at once."


def day(at):
    return (FIRST + timedelta(days=at)).isoformat()


def row(speed, **more):
    return dict(dict(machine="M1", model="qwen", task="short", processor="gpu", runtime="llama.cpp", release="b1", mark="sha256:aa", reply=GOOD, rest=0, prefill=500), speed=speed, **more)


class Flow(unittest.TestCase):
    """build() is one build of the page: the sets that go are on the next page."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.raw = Path(self.temp.name) / "raw"
        self.raw.mkdir()
        self.numbers, self.rows, self.inputs, self.was, self.held, self.first = {}, {}, [], None, {}, False
        self.publish("old", 0, row(100))

    def publish(self, name, at, *rows, words=()):
        for x in rows:
            key = str(len(self.numbers) + 1)
            self.numbers[key] = dict(runtime=x["runtime"], release=x["release"], file=dict(mark=x["mark"]), day=day(at), session=name, words=list(words),
                                     conditions=dict(bits="4", reply="later"), paused=bool(x["rest"]), settings=dict(build=x.get("build")),
                                     values=dict(decode_tps=dict(v=x["speed"]), prefill_tps=dict(v=x["prefill"])))
            place = x["machine"], x["model"], x["task"], x["processor"]
            line = self.rows.setdefault(place, dict(zip(("machine", "model", "task", "processor"), place), condition="4bit", cells={}))
            line["cells"].setdefault(x["runtime"], dict(all=[]))["all"].append(int(key))
        self.inputs.append(dict(source=f"{name}/0001.json", to=[], went="number"))

    def arrives(self, name, at, *rows):
        """A set of that evening in results/raw: a launch for each row"""
        folder = self.raw / name
        folder.mkdir()
        plan, events = [], []
        for i, x in enumerate(rows, 1):
            asked = dict(runtime=x["runtime"], release=x["release"], model=x["model"], processor=x["processor"], task=x["task"], file_mark=x["mark"],
                         conditions=dict(bits="4"), settings=dict(build=x.get("build")))
            plan.append(dict(asked=asked, launches=[dict(id=f"r{i}.1")]))
            events.append(dict(what="ended", launch=f"r{i}.1", how="ok", records=[f"000{i}.json"]))
            one = dict(role="later", counts=True, values=dict(decode_tps=dict(v=x["speed"]), prefill_tps=dict(v=x["prefill"])), reply=x["reply"])
            record = dict(machine=x["machine"], model=x["model"], task=x["task"], processor=x["processor"], runtime=x["runtime"], release=x["release"],
                          file=dict(mark=x["mark"]), conditions=dict(bits="4"), passes=[one], reply=x["reply"], exit=0, start=f"{day(at)}T22:00:00+09:00",
                          command=["program", "--rest", str(x["rest"])], set=name)
            (folder / f"000{i}.json").write_text(json.dumps(record), encoding="utf-8")
        (folder / "plan.json").write_text(json.dumps(dict(sitting=f"plan-{name}", rows=plan)), encoding="utf-8")
        (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        self.came = {**getattr(self, "came", {}), name: (at, rows)}

    def build(self, at, page=True):
        """{set: what it needs} of those that wait"""
        view = dict(numbers=self.numbers, rows=list(self.rows.values())) if page is True else page
        was = door.before(json.dumps(self.was).encode()) if self.was else dict(waits=[], went=[])
        self.door = door.Door(self.raw, (view, self.inputs) if view else None, was, self.held, FIRST + timedelta(days=at), self.first)
        self.was = self.door.run()
        self.why = {entry["set"]: entry["why"] for entry in self.was["waits"]}
        out = {line["source"].split("/")[0] for line in self.inputs}
        for name, (evening, rows) in getattr(self, "came", {}).items():
            if name not in self.why and name not in out and (self.raw / name).is_dir():
                self.publish(name, evening, *rows, words=[door.GARBLED] if rows[0]["reply"] == GARBLED else ())
        return {entry["set"]: entry["needs"] for entry in self.was["waits"]}

    def evening(self, at, name, *rows):
        self.arrives(name, at, *rows)
        return self.build(at)

    def line(self, name, goes, why="words of a person"):
        found, wrong = door.lines(json.dumps(dict(set=name, goes=goes, why=why)))
        self.assertFalse(wrong)
        self.held.update(found)


class TheDoor(Flow):
    def asked(self):
        return patch.object(waits, "ask", wraps=waits.ask)

    def test_a_set_on_the_page_is_not_asked(self):
        self.arrives("A", 1, row(50))
        self.inputs.append(dict(source="A/0001.json", to=[], went="left-out"))       # also when all its records count for nothing
        with self.asked() as ask:
            self.assertEqual(self.build(1), {})
        ask.assert_not_called()

    def test_a_folder_without_a_plan_is_not_asked(self):
        (self.raw / "older").mkdir()
        (self.raw / "older/plan").write_text("x")
        self.assertEqual(self.build(1), {})

    def test_first_true_and_a_page_that_cannot_be_read(self):
        """The way out of a broken page: what waited waits, and nothing else is asked."""
        self.evening(1, "A", row(150))
        self.arrives("B", 1, row(40))
        with self.asked() as ask:
            self.assertEqual(self.build(1, page=None), {"A": "second evening"})
        ask.assert_not_called()

    def test_a_page_of_another_form(self):
        self.publish("old 2", 0, row(100, model="gemma"))
        self.evening(1, "A", row(150))
        self.arrives("B", 2, row(100))
        self.arrives("C", 2, row(150, model="gemma"))
        for _ in range(2):
            self.assertEqual(self.build(2, page=dict(numbers={"1": {}}, rows=[])), dict(A="second evening", B="nothing", C="nothing"))
            self.assertIn("the next build asks again", self.why["B"])
        self.assertEqual(self.build(2), dict(A="nothing", C="second evening"))

    def test_after_an_older_page_was_put_back(self):
        self.arrives("A", 1, row(150))
        self.line("A", True)
        self.assertEqual(self.build(1), {})

    def test_since_is_of_the_reason_it_waits_for(self):
        """Five days as the first of its kind are no five days without a second evening."""
        self.first = True
        self.assertEqual(self.evening(1, "A", row(150), row(50, task="long")), dict(A="person"))
        self.first = False
        for at, since in ((7, 7), (8, 7), (12, 7)):
            needs = self.build(at)["A"]
            self.assertEqual([needs, self.was["waits"][0]["since"]], ["second evening" if at < 12 else "person", day(since)])

    def test_its_own_number_is_no_number_to_lie_beside(self):
        """A set that went and then left the page again is asked as it was the first time."""
        self.arrives("A", 1, row(150))
        self.publish("A", 1, row(150))
        self.inputs.pop()
        self.assertEqual(self.build(1), dict(A="second evening"))

    def test_a_set_that_nobody_can_read(self):
        self.arrives("A", 1, row(100))
        (self.raw / "A/0001.json").write_text('{"half', encoding="utf-8")
        self.arrives("B", 1, row(100))
        (self.raw / "B/plan.json").write_text("[]", encoding="utf-8")
        self.arrives("C", 1, row(100))
        (self.raw / "C/events.jsonl").unlink()
        self.assertEqual(self.build(1), dict(A="person", B="person", C="person"))
        self.assertEqual(self.why["C"], "nothing in it says what was measured")


class FarFromThePage(Flow):
    def test_near_and_far(self):
        for speed, needs in ((119, {}), (121, {"A": "second evening"}), (79, {"A": "second evening"}), (81, {})):
            with self.subTest(speed=speed):
                self.setUp()
                self.assertEqual(self.evening(1, "A", row(speed)), needs)

    def test_a_second_evening_agrees(self):
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(2, "B", row(160)), {"A": "second evening"})
        self.assertEqual(self.build(2), {})         # the page has B now, and A is near it
        self.assertEqual(self.was["went"], [dict(set="A", since=day(1))])

    def test_the_second_sides_with_the_page(self):
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(2, "B", row(103)), {"A": "nothing"})
        self.assertIn("a later set did not agree with it", self.why["A"])
        why = self.why["A"]
        for at in (2, 3, 20):       # what needs nothing stays so
            self.assertEqual(self.build(at), {"A": "nothing"})
            self.assertEqual(self.why["A"], why)

    def test_the_two_differ(self):
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(2, "B", row(60)), dict(A="person", B="person"))
        self.assertEqual(self.build(3), dict(A="person", B="person"))
        self.assertEqual(self.evening(3, "C", row(148)), dict(A="person", B="person"))        # it agrees with A, and goes
        self.assertEqual(self.build(3), dict(B="person"))

    def test_near_the_first_is_ten_percent(self):
        for speed, needs in ((164, {"A": "second evening"}), (166, dict(A="person", B="person"))):
            self.setUp()
            self.evening(1, "A", row(150))
            self.assertEqual(self.evening(2, "B", row(speed)), needs)

    def test_a_person_and_a_later_evening_of_the_page(self):
        """Sets that wait for a person, and then one build that gets a number of the page's speed and one as far as the first."""
        self.evening(1, "A", row(150))
        self.evening(2, "B", row(60))
        self.arrives("C", 3, row(100))
        self.arrives("D", 4, row(150))
        self.assertEqual(self.build(4), dict(A="person", B="person", D="second evening"))

    def test_two_of_one_evening(self):
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(1, "B", row(152)), dict(A="second evening", B="second evening"))
        self.assertEqual(self.evening(1, "C", row(60)), dict.fromkeys("ABC", "second evening"))
        self.assertEqual(self.evening(2, "D", row(151)), dict(A="second evening", B="second evening", C="nothing"))
        self.setUp()
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(1, "B", row(100)), dict(A="second evening"))      # one of the same evening decides nothing

    def test_both_new_in_one_build(self):
        self.arrives("a-later-name", 1, row(150))
        self.arrives("B", 2, row(152))
        self.assertEqual(self.build(2), {"a-later-name": "second evening"})
        self.setUp()
        self.arrives("B", 1, row(150))
        self.arrives("A", 2, row(152))
        self.assertEqual(self.build(2), {"B": "second evening"})

    def test_four_evenings_in_one_build(self):
        """The page has none of them yet, and the answers are those of one build an evening."""
        for at, speed in enumerate((150, 100, 150, 152), 1):
            self.arrives(f"S{at}", at, row(speed))
        self.assertEqual(self.build(4), dict(S1="nothing", S3="second evening"))

    def test_the_page_got_a_number_in_between(self):
        self.evening(1, "A", row(150))
        self.publish("by hand", 2, row(100))
        self.assertEqual(self.evening(3, "B", row(150)), dict(A="nothing", B="second evening"))

    def test_two_speeds_by_turns(self):
        said = [self.evening(at, f"S{at}", row(150 if at % 2 else 100)) for at in range(1, 7)]
        self.assertEqual(said, [dict(S1="second evening"), dict(S1="nothing"), dict(S1="nothing", S3="second evening"), dict(S1="nothing", S3="nothing"),
                                dict(S1="nothing", S3="nothing", S5="person"), dict(S1="nothing", S3="nothing", S5="person")])
        self.assertIn("for the third time in 30 days", self.why["S5"])

    def test_another_row_is_no_third_time(self):
        self.publish("old 2", 0, row(100, model="gemma"))
        for at in (1, 3):
            self.evening(at, f"S{at}", row(150))
            self.evening(at + 1, f"S{at + 1}", row(100))
        self.assertEqual(self.evening(5, "S5", row(100), row(150, model="gemma"))["S5"], "second evening")
        self.publish("old 3", 0, row(100, machine="M2"))
        self.assertEqual(self.evening(5, "M2", row(150, machine="M2"))["M2"], "second evening")
        self.assertEqual(self.evening(40, "S40", row(150))["S40"], "second evening")       # after 30 days it is a new story

    def test_again_the_evening_after(self):
        for at, speed in enumerate((150, 100, 150, 152), 1):
            needs = self.evening(at, f"S{at}", row(speed))
        self.assertEqual(needs, dict(S1="nothing", S3="second evening"))

    def test_four_days_later(self):
        self.evening(1, "A", row(150))
        self.assertEqual([self.build(at)["A"] for at in (5, 6, 7)], ["second evening", "person", "person"])
        self.assertIn("no second evening came", self.why["A"])
        self.assertEqual(self.was["waits"][0]["since"], day(1))
        self.assertEqual(self.evening(8, "B", row(152)), dict(A="person"))      # a machine that measures once a week: its second evening
        self.assertEqual(self.build(8), {})
        self.setUp()
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(31, "B", row(60))["B"], "person")
        self.setUp()
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(32, "B", row(152)), dict(A="person", B="second evening"))     # too late for that

    def test_the_seventh_of_a_machine(self):
        models = [f"m{i}" for i in range(9)]
        self.publish("old 2", 0, *(row(100, model=m) for m in models), *(row(100, model=m, machine="M2") for m in models))
        for i in range(6):
            self.assertEqual(self.evening(1 + i // 3, f"S{i}", row(150, model=models[i]))[f"S{i}"], "second evening")
        self.assertEqual(self.build(2), {f"S{i}": "second evening" for i in range(6)})
        self.evening(3, "again", row(151, model=models[0]))      # the first one goes, and counts still
        self.assertNotIn("S0", self.build(3))
        self.assertEqual(self.evening(3, "S6", row(150, model=models[6]))["S6"], "person")
        self.assertEqual(self.evening(3, "other", row(150, model=models[6], machine="M2"))["other"], "second evening")
        self.assertEqual(self.evening(9, "S7", row(150, model=models[7]))["S7"], "second evening")

    def test_eight_of_one_night_and_the_next_build(self):
        """The six that came first wait for their second evening as before, whatever came after them."""
        models = [f"m{i}" for i in range(8)]
        self.publish("old 2", 0, *(row(100, model=m) for m in models))
        for i, model in enumerate(models):
            self.arrives(f"S{i}", 1, row(150, model=model))
        needs = {f"S{i}": "second evening" if i < 6 else "person" for i in range(8)}
        for _ in range(3):
            self.assertEqual(self.build(1), needs)

    def test_another_row_of_the_second_evening_is_far(self):
        """The first one was near the page in that row, so the two do not disagree about it: it is far for the first time."""
        self.publish("old 2", 0, row(100, model="gemma"))
        self.evening(1, "A", row(150), row(100, model="gemma"))
        self.assertEqual(self.evening(2, "B", row(150), row(150, model="gemma")), dict(A="second evening", B="second evening"))
        self.assertEqual(self.evening(3, "C", row(150), row(152, model="gemma")), dict(A="second evening", B="second evening"))
        self.assertEqual(self.build(3), dict(A="nothing"))       # its gemma is as the page was, and two evenings say otherwise

    def test_two_builds_of_one_release(self):
        """A Windows set has llama.cpp for Vulkan and for CUDA, and each is laid beside its own."""
        def builds(vulkan, cuda):
            return row(vulkan, model="gemma", build="vulkan"), row(cuda, model="gemma", build="cuda")
        self.publish("old 2", 0, *builds(100, 200))
        self.evening(1, "A", *builds(150, 300))
        self.assertEqual(self.evening(2, "B", *builds(152, 304)), dict(A="second evening"))
        self.assertEqual(self.build(2), {})
        self.setUp()
        self.publish("old 2", 0, *builds(100, 200))
        self.evening(1, "A", *builds(100, 130))
        self.assertEqual(self.evening(2, "B", *builds(130, 200)), dict(A="second evening", B="second evening"))     # the speed of the other build is no second evening

    def test_a_row_of_one_evening_and_another_that_was_near(self):
        """The page got a number of the first evening in one row, and in the other row the first set was as the page: nothing disagrees."""
        self.publish("old 2", 0, row(100, model="gemma"))
        self.evening(1, "A", row(150), row(100, model="gemma"))
        self.evening(1, "C", row(100))
        self.assertEqual(self.evening(2, "B", row(150), row(150, model="gemma")), dict(A="second evening", B="second evening"))

    def test_a_week_later_as_the_page(self):
        """Nobody has to look at it any more, whether the page was built in between or not."""
        for builds in ((), (6,)):
            self.setUp()
            self.evening(1, "A", row(150))
            self.assertEqual([self.build(at) for at in builds], [dict(A="person")] * len(builds))
            self.assertEqual(self.evening(8, "B", row(103)), dict(A="nothing"))
            self.assertTrue(self.why["A"].endswith("(+50 %), a later set did not agree with it"))

    def test_what_is_not_far(self):
        for name, x in dict(only_reading=row(100, prefill=300), another_release=row(300, release="b2"), faster_without_a_rest=row(130)).items():
            with self.subTest(name):
                self.setUp()
                if name == "faster_without_a_rest":
                    self.numbers["1"]["paused"] = True
                self.assertEqual(self.evening(1, "A", x), {})
        self.setUp()
        self.numbers["1"]["paused"] = True
        self.assertEqual(self.evening(1, "A", row(70)), {"A": "second evening"})

    def test_one_runtime_of_three_is_far(self):
        others = [row(100, runtime=r) for r in ("mlx", "litert-lm")]
        self.publish("old 2", 0, *others)
        self.assertEqual(self.evening(1, "A", others[1], row(100), dict(others[0], speed=150)), {"A": "second evening"})
        self.assertEqual(self.evening(2, "B", others[1], row(100), dict(others[0], speed=100)), {"A": "nothing"})

    def test_another_machine_is_no_second_evening(self):
        self.publish("old 2", 0, row(100, machine="M2"))
        self.evening(1, "A", row(150))
        self.assertEqual(self.evening(2, "B", row(150, machine="M2")), dict(A="second evening", B="second evening"))


class TheFirstOfAKind(Flow):
    def test_without_the_variable(self):
        for x in (row(50, runtime="mlx"), row(50, task="long"), row(50, machine="M9")):
            with self.subTest(x=x):
                self.setUp()
                self.assertEqual(self.evening(1, "A", x), {})

    def test_with_the_variable(self):
        self.first = True
        self.assertEqual(self.evening(1, "A", row(50, runtime="mlx")), {"A": "person"})
        self.assertIn("the first of its kind on this machine (mlx-lm)", self.why["A"])
        self.assertIn("nothing on the page to judge its speed by", self.why["A"])        # of first_of_kind.py
        with patch.object(first_of_kind, "look", return_value=[]):
            self.assertEqual(self.evening(1, "B", row(100, task="long"))["B"], "person")
        self.assertIn("nothing else is wrong with it", self.why["B"])
        self.assertEqual(self.evening(1, "C", row(100), row(50, task="maths"), row(150))["C"], "person")       # far and first
        self.first = False
        self.assertEqual(set(self.build(1)), {"C"})        # the variable is off again: C waits for its speed alone


class OneProgram(Flow):
    """With READ_FIRST, a set of one program needs a number of its own to stand beside."""
    def setUp(self):
        super().setUp()
        self.first = True
        self.publish("old 2", 0, row(90, runtime="mlx", mark="sha256:mlx"))

    def test_beside_the_number_of_the_page(self):
        self.assertEqual(self.evening(1, "A", row(101)), {})

    def test_far_from_it(self):
        self.assertEqual(self.evening(1, "A", row(150)), {"A": "person"})
        self.assertIn("llama.cpp alone, decode 100.0 (b1) -> 150.0 (+50 %)", self.why["A"])

    def test_faster_by_itself(self):
        """The other program of the row was not measured beside it: a change up or down is read, here a slower llama.cpp."""
        self.assertEqual(self.evening(1, "A", row(90)), {"A": "person"})

    def test_it_goes_when_the_page_has_its_number(self):
        other = dict(mark="sha256:other")
        self.assertEqual(self.evening(1, "A", row(100, **other)), {"A": "person"})
        self.assertIn("no number of this row, program and file", self.why["A"])
        self.assertEqual(self.build(2), {"A": "person"})
        self.assertEqual(self.evening(3, "B", row(101, **other), row(91, runtime="mlx", mark="sha256:mlx")), {"A": "person"})
        self.assertEqual(self.build(4), {})
        self.assertIn("A", {n["session"] for n in self.numbers.values()})

    def test_one_was_left(self):
        """Two programs were planned, and one failed: also near the page a person looks, at every build."""
        self.arrives("A", 1, row(100), row(90, runtime="mlx", mark="sha256:mlx"))
        log = self.raw / "A/events.jsonl"
        log.write_text(log.read_text().splitlines()[0] + "\n" + json.dumps(dict(what="ended", launch="r2.1", how="broken", records=["0002.json"])) + "\n")
        for at in (1, 2):
            self.assertEqual(self.build(at), {"A": "person"})
            self.assertIn("at most one was measured", self.why["A"])
        self.first = False
        self.assertEqual(self.build(3), {})

    def test_two_releases_of_one_program(self):
        self.assertEqual(self.evening(1, "A", row(100), row(104, release="b2")), {})
        self.assertEqual(self.evening(2, "B", row(150), row(150, release="b3")), {"B": "second evening"})

    def test_without_the_variable(self):
        self.first = False
        self.assertEqual(self.evening(1, "A", row(150)), {"A": "second evening"})
        self.assertEqual(self.evening(1, "B", row(100, mark="sha256:other")), {"A": "second evening"})

    def test_it_is_none_of_six_in_seven_days(self):
        for i in range(7):
            self.arrives(f"A{i}", 1, row(150))
        self.assertEqual(set(self.build(1).values()), {"person"})
        pair = row(150), row(91, runtime="mlx", mark="sha256:mlx")
        self.assertEqual(self.evening(1, "B", *pair)["B"], "second evening")


class AGarbledReply(Flow):
    def test_where_the_page_has_a_good_number(self):
        self.assertEqual(self.evening(1, "A", row(100, reply=GARBLED)), {"A": "person"})
        self.assertIn("a garbled reply in 1 starts", self.why["A"])

    def test_for_the_first_time(self):
        """It can be a fault of the measuring. Once a person let it go, the next ones of this row and file go by themselves."""
        bad = row(100, reply=GARBLED, mark="sha256:bb")
        self.assertEqual(self.evening(1, "A", bad), {"A": "person"})
        self.assertTrue(self.why["A"].endswith("garbled for the first time"), self.why["A"])
        self.assertEqual(self.evening(2, "B", bad), {"A": "person", "B": "person"})      # nobody has read one yet
        self.line("A", True)
        self.assertEqual(self.build(2), {"B": "person"})       # asked beside the page that is out
        self.assertEqual(self.build(3), {})
        self.assertEqual(self.evening(4, "C", bad), {})
        self.assertEqual(self.evening(5, "D", dict(bad, task="long")), {"D": "person"})     # another row of the same file

    def test_a_file_that_always_was(self):
        self.numbers["1"]["words"] = [door.GARBLED]
        self.assertEqual(self.evening(1, "A", row(100, reply=GARBLED)), {})
        self.assertEqual(self.evening(2, "B", row(150, reply=GARBLED)), {"B": "second evening"})      # and its speed is asked about as any other
        self.assertNotIn("garbled", self.why["B"])
        self.publish("good", 2, row(100))      # one number without the word is enough
        self.assertEqual(self.evening(3, "C", row(100, reply=GARBLED))["C"], "person")
        self.assertNotIn("first time", self.why["C"])

    def test_words_that_the_mark_does_not_know(self):
        self.assertEqual(self.evening(1, "A", row(100, reply=OTHER_WORDS, mark="sha256:bb")), {"A": "person"})
        self.numbers["1"]["words"] = [door.GARBLED]
        self.assertEqual(self.evening(1, "B", row(100, reply=OTHER_WORDS))["B"], "person")
        self.assertNotIn("first time", self.why["B"])

    def test_the_old_file_beside_the_mended_one(self):
        both = row(100, reply=GARBLED, mark="sha256:bb"), row(100)
        self.assertEqual(self.evening(1, "A", *both), {"A": "person"})
        self.setUp()
        self.publish("old file", 0, both[0], words=[door.GARBLED])
        self.assertEqual(self.evening(1, "A", *both), {})

    def test_the_first_reply_is_good(self):
        """The first reply and the later ones are two numbers, and the word stands beside the garbled one alone."""
        self.numbers["1"]["words"] = [door.GARBLED]
        self.publish("first reply", 0, row(100))
        self.numbers["2"]["conditions"]["reply"] = "first"
        self.assertEqual(self.evening(1, "A", row(100, reply=GARBLED)), {})
        self.numbers["2"]["conditions"]["reply"] = "later"
        self.assertEqual(self.evening(2, "B", row(100, reply=GARBLED)), {"B": "person"})

    def test_which_reply_of_a_launch_is_garbled(self):
        """A record holds the replies of both kinds. Where its passes hold none, the reply of the record is the first one, as next/read/told.py has it."""
        self.numbers["1"]["words"] = [door.GARBLED]
        self.publish("first reply", 0, row(100))
        self.numbers["2"]["conditions"]["reply"] = "first"
        for name, first, later, needs in (("A", GOOD, GARBLED, {}), ("B", GARBLED, GOOD, {"B": "person"}), ("C", None, None, {"C": "person"})):
            with self.subTest(name):
                self.arrives(name, 1, row(100, reply=GARBLED))
                path, = (self.raw / name).glob("0*.json")
                record = json.loads(path.read_text("utf-8"))
                one, = record["passes"]
                record["passes"] = [dict(one, role="first", reply=first), dict(one, reply=later)]
                path.write_text(json.dumps(record), encoding="utf-8")
                self.assertEqual(self.build(1), needs)
                shutil.rmtree(self.raw / name)

    def test_a_launch_of_one_reply(self):
        """Such a record of ExecuTorch holds the reply beside its pass. Once the page has its number with the word, nobody is asked again."""
        self.numbers["1"]["conditions"]["reply"] = "first"
        self.numbers["1"]["words"] = [door.GARBLED]
        self.arrives("A", 1, row(100, reply=GARBLED))
        path, = (self.raw / "A").glob("0*.json")
        record = json.loads(path.read_text("utf-8"))
        record["passes"] = [{k: v for k, v in dict(one, role="first").items() if k != "reply"} for one in record["passes"]]
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.build(1), {})

    def test_a_launch_that_failed(self):
        """It gives no number, so no page could ever say that this one was read."""
        self.arrives("A", 1, row(100, reply=GARBLED, mark="sha256:bb"))
        path, = (self.raw / "A").glob("0*.json")
        path.write_text(json.dumps(dict(json.loads(path.read_text("utf-8")), broken="The reply has 128 tokens and only 8 different words.")), encoding="utf-8")
        self.assertEqual(self.build(1), {})

    def test_a_page_that_is_not_there_yet(self):
        self.arrives("A", 1, row(100, reply=GARBLED, mark="sha256:bb"))
        self.assertEqual(self.build(1, page=None), {})

    def test_twice_on_purpose(self):
        for i, text in enumerate(("He knew that that was all he had had.", "long long a = 1; long long b = 2; they rely on on-device models")):
            self.assertEqual(self.evening(1, f"S{i}", row(100, reply=text)), {})


class ThePersonsLine(Flow):
    def test_goes_true(self):
        for x in (row(150), row(100, reply=GARBLED), row(50, runtime="mlx")):
            self.setUp()
            self.first = True
            self.assertEqual(set(self.evening(1, "A", x)), {"A"})
            self.line("A", True)
            self.assertEqual(self.build(1), {})

    def test_goes_false(self):
        self.arrives("A", 1, row(100))
        self.line("A", False)
        self.line("old", False)
        self.line("nowhere", False)
        (self.raw / "old").mkdir()
        (self.raw / "old/plan.json").write_text("{}")
        self.assertEqual(self.build(1), {"A": "nothing"})
        self.assertEqual(self.why["A"], "words of a person")
        self.assertEqual(len(self.door.said), 2)
        self.assertIn("nowhere has a line in held.jsonl and is not there", self.door.said)

    def test_the_file(self):
        good = json.dumps(dict(set="A", goes=False, why="x")), json.dumps(dict(set="A", goes=True, why="y"))
        found, wrong = door.lines("\n".join(("# words", *good, "{half", '{"goes": true}', '{"set": "B", "goes": "no"}', "")))
        self.assertEqual([found["A"]["goes"], set(found), len(wrong)], [True, {"A"}, 3])      # the last line counts
        self.assertIn("line 4", wrong[0])
        found, wrong = door.lines(door.LINES.read_text(encoding="utf-8"))
        self.assertFalse(wrong)


class TheList(Flow):
    def test_damaged(self):
        for data in (b"", b'{"waits": [', b"[]", b'{"waits": [{}], "went": []}', b'{"waits": []}', b'{"waits": [], "went": [{"set": "A", "since": "soon"}]}'):
            self.assertIsNone(door.before(data))

    def test_what_it_says(self):
        self.evening(1, "A", row(150))
        self.build(2)
        self.build(3)
        self.assertEqual(self.was, dict(went=[], waits=[dict(set="A", sitting="plan-A", kind="far", why="llama.cpp b1 decode 100.0 -> 150.0 (+50 %)", since=day(1), needs="second evening")]))
        shutil.rmtree(self.raw / "A")       # taken back from the records
        self.assertEqual(self.build(3), {})

    def test_it_names_no_folder_of_a_computer(self):
        self.arrives("A", 1, row(150))
        (self.raw / "A/0001.json").unlink()
        self.build(1)
        self.assertNotIn(self.temp.name, json.dumps(self.was))


class ByItself(Flow):
    """waits.py and first_of_kind.py are also run alone, with a file of the page and a folder."""
    def run_it(self, *args):
        said = io.StringIO()
        with redirect_stdout(said):
            code = waits.main([str(x) for x in (self.view, *args)])
        return code, said.getvalue().strip()

    def test_ends(self):
        self.view = Path(self.temp.name) / "view.json"
        self.view.write_text(json.dumps(dict(numbers=self.numbers, rows=list(self.rows.values()))), encoding="utf-8")
        for name, at, x in (("near", 1, row(100)), ("far", 1, row(150)), ("too", 2, row(155)), ("other", 2, row(60)), ("first", 1, row(9, task="long")),
                            ("bad", 1, row(100, reply=GARBLED))):
            self.arrives(name, at, x)
        self.arrives("both", 1, row(150), row(9, task="long"))
        raw = self.raw
        self.assertEqual([self.run_it(raw / name, "--why")[0] for name in ("near", "far", "first", "both", "bad")], [7, 6, 5, 0, 0])
        self.assertEqual([self.run_it(raw / name)[0] for name in ("near", "far", "first", "both", "bad")], [7, 0, 0, 0, 0])
        self.assertEqual([self.run_it(raw / name, "--why", raw / "far")[0] for name in ("too", "other", "far")], [7, 4, 6])
        self.assertIn("another day 150.0", self.run_it(raw / "other", "--why", raw / "far")[1])
        self.assertEqual(self.run_it(raw / "near", "--alone")[0], 7)
        self.publish("in between", 1, row(100))
        self.view.write_text(json.dumps(dict(numbers=self.numbers, rows=list(self.rows.values()))), encoding="utf-8")
        self.assertEqual(self.run_it(raw / "too", "--why", raw / "far")[0], 6)
        code, said = self.run_it(raw / "both", "--why", "--json")
        self.assertEqual((code, json.loads(said)["waits"]), (0, ["first", "far"]))
        self.view.write_text('{"numbers": {"1": {}}, "rows": []}', encoding="utf-8")
        self.assertEqual(self.run_it(raw / "near")[0], 3)

    def test_one_program_beside_others(self):
        """Planned with one program in a row that others have too, a set waits for a change up or down, whichever program it is."""
        names = "litert-lm", "llama.cpp", "mlx"
        for name in names:
            for others, speeds in ((True, {100: 7, 101: 7, 105: 0, 95: 0, 130: 0}), (False, {105: 7, 95: 7, 130: 0, 75: 0})):
                for speed, end in speeds.items():
                    with self.subTest(name, others=others, speed=speed):
                        self.setUp()
                        self.inputs, self.numbers, self.rows, self.view = [], {}, {}, Path(self.temp.name) / "view.json"
                        self.publish("old", 0, *(row(100, runtime=x) for x in (names if others else [name])))
                        self.publish("kind", 0, row(100, runtime=name, model="another"))
                        self.arrives("S", 1, row(speed, runtime=name))
                        self.view.write_text(json.dumps(dict(numbers=self.numbers, rows=list(self.rows.values()))), encoding="utf-8")
                        self.assertEqual(self.run_it(self.raw / "S", "--alone")[0], end)

    def test_the_swing_of_its_own_launches(self):
        """Beside other programs a change within that swing is none, and more than 20 % is always one."""
        self.view = Path(self.temp.name) / "view.json"
        self.publish("others", 0, row(100, runtime="mlx"))
        self.view.write_text(json.dumps(dict(numbers=self.numbers, rows=list(self.rows.values()))), encoding="utf-8")
        for name, launches, stays in (("quiet", (103, 103, 103), True), ("within", (101, 104, 107), False), ("beyond", (107, 109, 112), True), ("wild", (108, 124, 140), True)):
            folder = self.raw / name
            self.arrives(name, 1, row(launches[0]))
            record = json.loads((folder / "0001.json").read_text("utf-8"))
            plan = json.loads((folder / "plan.json").read_text("utf-8"))
            plan["rows"][0]["launches"] = [dict(id=f"r1.{i}") for i in range(1, 4)]
            (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            (folder / "events.jsonl").write_text("".join(json.dumps(dict(what="ended", launch=f"r1.{i}", how="ok", records=[f"000{i}.json"])) + "\n" for i in range(1, 4)), encoding="utf-8")
            for i, speed in enumerate(launches, 1):
                record["passes"][0]["values"]["decode_tps"]["v"] = speed
                (folder / f"000{i}.json").write_text(json.dumps(record), encoding="utf-8")
            with self.subTest(name):
                self.assertEqual("llama.cpp alone, " in self.run_it(folder, "--alone")[1], stays)

    def test_alone_in_the_repository(self):
        """They are taken out of it and run as they are, so they ask for no other file of it."""
        for module in (waits, first_of_kind):
            words = Path(module.__file__).read_text(encoding="utf-8").split('"""')[2]
            asked = {word.split(".")[0] for line in words.splitlines() if line.startswith(("import ", "from "))
                     for word in line.replace(" as st", "").split("import" if line.startswith("import") else "from")[1].split(" import ")[0].replace(" ", "").split(",")}
            self.assertLessEqual(asked, {"json", "re", "statistics", "sys", "datetime", "pathlib", "collections"})


if __name__ == "__main__":
    unittest.main()
