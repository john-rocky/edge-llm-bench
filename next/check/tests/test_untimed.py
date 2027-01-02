"""What a reply speed says of faster runs and of files not timed."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.evidence import Evidence
from next.check.page import Page
from next.check.rules import Replay
from next.check.tests.test_v5 import Witness, RATE, TOTAL, cell, launch, number, shown


class Untimed(Witness):
    def test_incompatible_other_cannot_supply_a_sentence(self):
        self.opt.update(orders=False)
        self.data["files"] = [dict(id="light", mark="name:2", kind="other-kind")]
        self.data["forms"] = [dict(id="extra", runtime="ru1", file="*", measure=RATE, other="name:2",
                                   name="a smaller file", says="faster elsewhere")]
        self.good(launch(1))
        self.words([])

    def test_counts_precede_older_marks(self):
        self.opt.update(orders=False)
        self.data["files"] = [dict(id="light", mark="name:2", also=["name:9", "rev:org/r@v"])]
        self.data["forms"] = [dict(id="extra", runtime="ru1", file="*", measure=RATE, other="name:2",
                                   name="a smaller file", says="faster elsewhere")]
        self.data["answers"][1]["count"] = "results/school-maths/2026-12-31/pass.jsonl"
        self.data["answers"][2]["count"] = "results/school-maths/2026-12-26/fail.jsonl"
        self.good(launch(1))
        self.words([dict(text="another public file may decode faster and was not timed in this task: a smaller file",
                         measure=RATE, ground="faster elsewhere")])
        self.good(launch(1), launch(2, file=dict(name="old", mark="rev:org/r@v")))
        self.words([])

    def test_g_one_missing_one_more_name_ground_and_measure(self):
        self.opt.update(orders=False)
        self.data["forms"] = [dict(id="extra", runtime="ru1", machine="*", processor="*", model="*",
                                   task="*", release="*", file="*", measure=RATE, times=None,
                                   other="name:2", name="a smaller file", says="faster elsewhere")]
        word = dict(text="another public file may decode faster and was not timed in this task: a smaller file",
                    measure=RATE, ground="faster elsewhere")
        self.good(launch(1))

        def words(docs):
            return cell(docs[0])["beside"]["newest"]

        self.assertEqual(cell(self.view)["beside"].get("newest", []), [word])
        self.spoil(lambda d: words(d).pop(), "shows beside")
        self.spoil(lambda d: words(d).append(word), "shows beside")
        for change in (dict(text=word["text"] + "s"), dict(ground="here"), dict(measure=TOTAL)):
            with self.subTest(change=change):
                self.spoil(lambda d: words(d)[0].update(change), "shows beside")


def faster(with_what, speed="20.0", ground="v1 on Mar 2, 2026", number=2):
    """number: here launch 2, the faster one, has the id 2 in the table."""
    return dict(text=f"decoded faster in another set of runs: {speed} t/s with {with_what}", measure=RATE, ground=ground,
                number=number)


class Faster(Witness):
    def setUp(self):
        super().setUp()
        self.opt.update(orders=False, fastest_by="reply")
        self.slow = launch(1, speed=12.7)
        self.fast = launch(2, day=2, speed=20, mark=2)
        self.fast["file"]["name"] = "small"
        self.runs = self.slow, self.fast, launch(3, rt=2)

    def day(self, *words):
        self.good(*self.runs)
        for mode, i in (("day", 1), ("fastest", 2)):
            self.assertEqual(shown(self.view, mode), number(self.view, i))
        self.words(list(words), "day")

    def test_exact_five_percent_and_just_above(self):
        speed = self.fast["passes"][0]["values"][RATE]
        speed["v"] = 13.335
        self.day()
        speed["v"] = 13.3350001
        self.day(faster("small", "13.3"))

    def test_two_marks_and_two_programs(self):
        self.data["files"] = [dict(id="one", mark="name:1", also=["name:2"])]
        self.fast.update(program="q")
        self.day()
        self.data["runtimes"][1]["counted_apart"] = ["p", "q"]
        with self.subTest(file="same"):
            self.day(faster("Runtime 1 v1"))
        del self.data["files"]
        self.data["short_names"] = [dict(runtime="ru1", program="q", release="*", label="other *")]
        self.fast["file"]["link"] = "https://huggingface.co/a%20b/model/tree/main"
        with self.subTest(file="different"):
            self.day(faster("Runtime 1 other v1 and a b/model", ground="other v1 on Mar 2, 2026"))

    def test_digits_and_release_as_shown(self):
        self.slow.update(release="0123456789abcdef0123")
        self.fast.update(release="0123456789abcdef0124")
        self.fast["passes"][0]["values"][RATE]["v"] = 99.949999
        self.day(faster("small", "100", "012345678 on Mar 2, 2026"))

    def test_same_short_name_for_two_releases_or_builds(self):
        self.data["runtimes"][1]["label"] = "Reed"
        self.data["short_names"] = [dict(runtime="ru1", release="r*", label="same")]
        self.fast.update(release="r1")
        self.fast["file"]["name"] = "stem"
        self.slow.update(release="r2", order=[2])
        with self.subTest(releases=True):
            self.day(faster("Reed r1 and stem", ground="r1 on Mar 2, 2026"))
        self.slow.update(release="r1", order=[1], settings=dict(build="B"))
        self.fast["settings"]["build"] = "A"
        with self.subTest(builds=True):
            self.day(faster("Reed r1 A and stem", ground="r1 A on Mar 2, 2026"))

    def test_short_name_across_rows_of_one_machine(self):
        self.data["short_names"] = [dict(runtime="ru1", release="*", label="same")]
        self.runs += (launch(4, rel=2, machine="ma2"),)
        self.day(faster("small", ground="same on Mar 2, 2026"))
        self.runs += (launch(5, rel=2, col=2),)
        self.day(faster("small"))

    def test_link_with_an_empty_part(self):
        for path in ("a/b/blob//other", "a//tree/main", "/a/b/blob/main/other", "a/b/blob/main/other/"):
            with self.subTest(path=path):
                self.fast["file"]["link"] = "https://huggingface.co/" + path
                self.day(faster("small"))

    def test_latest_link_in_the_set(self):
        later = launch(4, day=2, speed=20, mark=2, start="2026-03-02T02:00:00Z")
        later["file"]["link"] = "https://huggingface.co/a/b/blob/main/sub/new"
        self.runs += (later,)
        self.day(faster("new"))

    def test_release_alone_and_with_another_revision(self):
        self.slow.update(release="v2", order=[2])
        self.fast["file"].update(mark="name:1")
        self.day()
        self.data["releases"] = [dict(runtime="ru1", release="v1", label="First")]
        self.fast.update(began="2026-03-03", start="2026-03-03T01:00:00Z")
        self.data["answers"] = [dict(mark=m, ok=True) for m in ("sha256:1", "sha256:2")]
        self.fast["file"].update(mark="sha256:2", link="https://huggingface.co/a/b/blob/old/sub/a%20file")
        self.slow["file"].update(mark="sha256:1", link="https://huggingface.co/a/b/blob/new/a%20file")
        word = faster("Runtime 1 First and another file named a file", ground="First on Mar 3, 2026")
        self.day(word)
        self.words([word])
        self.assertNotIn(word, cell(self.view)["beside"]["fastest"])

    def test_same_name_with_only_a_name_or_revision(self):
        self.slow["file"]["link"] = "https://huggingface.co/a/b/blob/main/small"
        self.fast.update(program="q")
        for slow, fast in (("name:1", "sha256:2"), ("sha256:1", "rev:a/b@old/small")):
            with self.subTest(slow=slow, fast=fast):
                self.data["answers"] = [dict(mark=m, ok=True) for m in (slow, fast)]
                self.slow["file"]["mark"] = slow
                self.fast["file"]["mark"] = fast
                self.data["runtimes"][1]["counted_apart"] = []
                self.day()
                self.data["runtimes"][1]["counted_apart"] = ["p", "q"]
                self.day(faster("Runtime 1 v1"))

    def test_no_link_or_name_and_two_long_hashes(self):
        self.fast.update(release="r0123456789abcdef0123+ABCDEF0123456789ABCDE")
        release = "r012345678+ABCDEF012"
        del self.fast["file"]["name"]
        self.day(faster(f"Runtime 1 {release} and another file", ground=f"{release} on Mar 2, 2026"))

    def test_spoiled_estimated_or_outside(self):
        self.data["asides"] = [dict(id="loop", label="loop", views=[], spoiled=True)]
        self.fast.update(asides=["loop"])
        self.day()
        self.fast.pop("asides")
        speed = self.fast["passes"][0]["values"][RATE]
        for how in ("estimate", "outside"):
            with self.subTest(how=how):
                speed.update(how=how, low=18, high=22)
                self.day()
        speed.update(how="timed")
        self.day(faster("small"))

    def test_missing_speeds_and_failed_or_unchecked_answers(self):
        # A failed file normally drops out before the fastest pick.
        unchecked = faster("small", ground="v1 on Mar 2, 2026; answers not checked")
        for mark, expected in (("name:9", []), ("name:8", [unchecked])):
            self.fast["file"]["mark"] = mark
            book = Evidence(self.runs, self.data, self.opt)
            replay = Replay(book)
            row, rt = book.support["1"].row, "ru1"
            key = row, "day", rt
            picks = replay.places[row, "fastest", rt].picks
            picks[RATE] = book.support["2"]
            self.assertEqual(Page(replay).beside[key], expected)
            del picks[RATE]
            self.assertEqual(Page(replay).beside[key], [])
            picks[RATE] = book.support["2"]
            del replay.places[key].picks[RATE]
            self.assertEqual(Page(replay).beside[key], [])

    def test_ground_gives_the_faster_numbers_warnings_in_order(self):
        self.slow["order"] = self.fast["order"] = None
        self.slow["passes"] *= 2
        self.fast["file"]["mark"] = "name:8"
        self.data["machines"][0]["complete"] = {"*": {"passes": 3}}
        day = "v1 on Mar 2, 2026"
        word = faster("small", ground=day + "; not a release; 1 of 3 passes; answers not checked")
        self.day("not a release", "2 of 3 passes", word)
        for ground in (day, day + "; not a release; 2 of 3 passes; answers not checked",
                       day + "; answers not checked; 1 of 3 passes; not a release"):
            with self.subTest(ground=ground):
                self.spoil(lambda d: cell(d[0])["beside"]["day"][-1].update(ground=ground), "shows beside")

    def test_ground_when_the_faster_answers_are_counted_but_not_compared(self):
        self.data["answers"][1]["uncompared"] = True
        self.data["machines"][0]["complete"] = {"*": {"passes": 2}}
        ground = "v1 on Mar 2, 2026; 1 of 2 passes; answers counted, not compared yet"
        self.day("1 of 2 passes", faster("small", ground=ground))

    def test_ground_when_only_reply_speed_lacks_a_run(self):
        self.data["machines"][0]["complete"] = {"*": {"launches": 2}}
        other = launch(4, day=2, mark=2)
        del other["passes"][0]["values"][RATE]
        self.runs += (other,)
        self.day("1 of 2 runs", faster("small", ground="v1 on Mar 2, 2026; 1 of 2 runs"))

    def test_orders_and_no_fastest_view(self):
        self.opt.update(orders=True)
        self.good(*self.runs)
        self.assertNotIn(faster("small"), cell(self.view)["beside"].get("day", []))
        self.opt.update(orders=False)
        self.day(faster("small"))
        self.data["views"] = [v for v in self.data["views"] if v["id"] != "fastest"]
        self.good(*self.runs)
        self.words([], "day")

    def test_before_untimed_and_each_fault(self):
        self.data["forms"] = [dict(id="extra", runtime="ru1", other="name:3", name="third", says="elsewhere")]
        untimed = dict(text="another public file may decode faster and was not timed in this task: third",
                       measure=RATE, ground="elsewhere")
        word = faster("small")
        self.day(word, untimed)

        def words(docs):
            return cell(docs[0])["beside"]["day"]

        self.spoil(lambda d: words(d).pop(0), "shows beside")
        self.spoil(lambda d: words(d).append(word), "shows beside")
        self.spoil(lambda d: cell(d[0])["beside"]["fastest"].append(word), "view fastest")
        self.assertEqual(number(self.view, 2), word["number"])
        for change in (faster("small", "21.0"), faster("large"), dict(ground="here"), dict(measure=TOTAL),
                       dict(number=number(self.view, 1))):
            with self.subTest(change=change):
                self.spoil(lambda d: words(d)[0].update(change), "shows beside")


if __name__ == "__main__":
    unittest.main()
