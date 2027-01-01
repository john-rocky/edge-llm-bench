"""Use the installed page for the tables and supply just the new paragraphs."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.page import check_drawn as drawn
from next.page.test_drawn import plain_table

HERE = Path(__file__).parent
ENTRY = dict(machine="desk", processor="cpu", runtime="b", release="v1", since="2026-12-27")
WORDS = json.loads((HERE / "words.json").read_bytes())
MEASURED = WORDS["releaseFirst"].format(runtime="Bolt", release="v1", machine="Desk", processor="CPU", since="Dec 27")
FIRST = MEASURED + ". "
ALL = WORDS["releaseAll"].format(runtime="Bolt", total=5)
SOME = WORDS["releaseSome"].format(runtime="Bolt", n=1, total=5)
ONLY = WORDS["releaseOne"].format(runtime="Bolt")
MOVE = WORDS["releaseRegular"].format(regular="Jan 2")
BEFORE = WORDS["releaseBefore"].format(before="v0")
MOVED = MEASURED + MOVE + BEFORE + ". " + ALL


class DrawnReleases(unittest.TestCase):
    def setUp(self):
        self.view = plain_table()
        self.view["made"]["at"] = "2027-01-02T12:00:00Z"
        self.view["new_releases"] = [dict(ENTRY)]
        self.words = WORDS.copy()

    def table(self, **choices):
        cat = drawn.Catalogue(self.view)
        drawn.worker_init(cat, self.words)
        self.state = dict(cat.default, **choices)
        with tempfile.TemporaryFile() as output:
            drawn.run_node(HERE, dict(self.view, new_releases=[]), self.words, [self.state], [], output)
            self.html = json.loads(output.readline())

    def check(self, *lines, bad=False, index=0, above=False):
        notes = "".join(f'<p data-new-release="{index}">{line}</p>' for line in lines)
        html = notes + self.html if above else self.html.replace('<p class="about">', notes + '<p class="about">', 1)
        result = drawn.inspect_state((self.state, json.dumps(html)))
        if not bad:
            self.assertEqual(result.findings, [])
            return
        self.assertEqual(len(result.findings), 1, result.first)
        fault, = result.findings
        self.assertEqual(fault.get("of"), "new_releases", fault)
        entry = self.view["new_releases"][index] if index < len(self.view["new_releases"]) else {}
        self.assertEqual(fault["at"], [entry.get(k) for k in ("machine", "processor", "runtime", "program")])
        self.assertNotIn("row", fault)

    def test_all_rows_before_search_and_fold(self):
        self.table(find="Edge")
        self.check(FIRST + ALL)
        self.check(FIRST + ALL.replace("5", "4"), bad=True)
        self.check(FIRST + ONLY, bad=True)

    def test_all_tasks_even_outside_the_pair(self):
        self.view["tasks"].append(dict(id="chat", label="Chat"))
        self.view["rows"][1]["task"] = "chat"
        self.view["compares"].append(dict(id="ac", label="Arc v Core", runtimes=["a", "c"]))
        self.table(compare="ac", task="text")
        self.check(FIRST + ALL)
        self.check(FIRST + ALL.replace("5", "4"), bad=True)
        self.check(bad=True)

    def test_future_number_does_not_count(self):
        self.view["numbers"]["1"]["day"] = "2027-01-03"
        self.table()
        self.check(FIRST + ALL.replace("5", "4"))
        self.check(FIRST + ALL, bad=True)

    def test_only_one_row(self):
        self.view["new_releases"][0].update(machine="phone", processor="gpu")
        self.table(machine="phone", processor="gpu")
        first = FIRST.replace("Desk", "Phone").replace("CPU", "GPU")
        self.check(first + ONLY)
        self.check(first + ALL, bad=True)

    def test_only_fastest_decode_shows_it(self):
        self.view["new_releases"][0]["release"] = "v2"
        cell = self.view["rows"][1]["cells"]["b"]
        self.view["numbers"]["99"] = dict(self.view["numbers"][str(cell["all"][0])], release="v2")
        cell["all"].append(99)
        cell["show"]["fast"]["decode_tps"] = 99
        first = FIRST.replace("v1", "v2")
        self.table(view="fast", measure="both")
        self.check(first + SOME)
        for n, total in ((2, 5), (1, 4), (5, 1), (11, 5)):
            self.check(first + WORDS["releaseSome"].format(runtime="Bolt", n=n, total=total), bad=True)
        for measure in ("decode_tps", "wait"):
            self.table(view="fast", measure=measure)
            self.check(first + SOME)
            self.check(first + SOME.replace("5", "4"), bad=True)
        self.table(view="latest")
        self.check()
        self.check(first + SOME, bad=True)

    def test_zero_rows_for_this_place(self):
        self.table(machine="phone", processor="gpu")
        self.check()
        self.check(FIRST + ALL, bad=True)

    def test_shared_notice_does_not_count_a_separate_program(self):
        self.view["runtimes"][0]["counted_apart"] = ["other"]
        self.view["numbers"]["1"].update(program="other", label="Other")
        self.table()
        self.check(FIRST + ALL.replace("5", "4"))
        self.check(FIRST + ALL, bad=True)

    def test_two_programs_of_one_runtime(self):
        self.view["runtimes"][0]["label"] = "MLX"
        for n in self.view["numbers"].values():
            if n["runtime"] == "b":
                n["program"] = "b-lm"
        self.view["numbers"]["1"]["program"] = "b-swift"
        self.view["new_releases"][0]["program"] = "b-swift"
        self.table()
        sentence = (FIRST + ONLY).replace("Bolt", "MLX Swift")
        self.check(sentence)
        self.check(sentence.replace("Swift", "LM"), bad=True)
        self.check((FIRST + ALL).replace("Bolt", "MLX Swift"), bad=True)

    def test_program_as_written_below_the_number(self):
        self.view["runtimes"][0]["label"] = "MLX"
        self.view["numbers"]["1"].update(program="mlx-lm", release="0.33.0", label="py 0.33.0")
        self.view["new_releases"][0].update(program="mlx-lm", release="0.33.0")
        self.table()
        sentence = (FIRST + ONLY).replace("Bolt", "MLX py").replace("v1", "0.33.0")
        self.check(sentence)
        self.check(sentence.replace("py", "LM"), bad=True)
        self.check(sentence.replace("py", "Swift"), bad=True)
        self.check(sentence.replace("py ", ""), bad=True)
        self.check(sentence.replace("0.33.0", "0.33.1"), bad=True)
        self.check(sentence.replace("0.33.0", "0.33.0-rc1"), bad=True)

    def test_move_uses_names_from_details(self):
        for raw, label in (("a" * 40, "0.33.0"), ("b13368", "b13368 Win CPU")):
            with self.subTest(label=label):
                self.view["new_releases"][0].update(regular_since="2027-01-02", before=raw)
                self.view["numbers"]["99"] = dict(self.view["numbers"]["1"], release=raw, label=label)
                self.view["rows"][0]["cells"]["b"]["all"] = [1, 99]
                for mode in ("latest", "fast"):
                    self.table(view=mode)
                    self.check(MOVED.replace("v0", label))
                    self.check(MOVED.replace("v0", raw), bad=True)

    def test_build_names_disagree(self):
        self.view["new_releases"][0].update(regular_since="2027-01-02", before="v0")
        for ref, build in ((98, "CUDA"), (99, "Vulkan")):
            self.view["numbers"][str(ref)] = dict(self.view["numbers"]["1"], release="v0", label="v0 " + build)
            self.view["rows"][0]["cells"]["b"]["all"].append(ref)
        self.table()
        self.check(MOVED)
        self.check(MOVED.replace("v0", "v0 CUDA"), bad=True)

    def test_whole_sentence(self):
        self.words.update(releaseFirst="{runtime} {release}: first measured on {machine}, {processor}, on {since}",
                          releaseSome="Across all models and tasks, {n} of {total} rows with {runtime} show it.")
        self.view["numbers"]["1"]["release"] = self.view["new_releases"][0]["release"] = "v2"
        self.table(find="Edge")
        line = "Bolt v2: first measured on Desk, CPU, on Dec 27. Across all models and tasks, 1 of 5 rows with Bolt show it."
        self.check(line)
        for old, new in (("Across all models and tasks", "In this search"), ("first measured", "never measured")):
            with self.subTest(old=old):
                self.check(line.replace(old, new), bad=True)
        self.words["releaseSome"] = "For {runtime}, the total is {total} and the count is {n}."
        self.table(find="Edge")
        self.check(line.split(". ")[0] + ". For Bolt, the total is 5 and the count is 1.")
        self.check(line, bad=True)

    def test_moved(self):
        self.view["new_releases"][0].update(regular_since="2027-01-02", before="v0")
        self.view["machines"][0]["kind"] = "Mac"
        self.table()
        self.check(MOVED)
        for old, new in (("Jan 2", "Jan 3"), ("v0", "v3"), ("Dec 27", "Dec 2"),
                         ("v1", "v10"), ("CPU", "GPU"), ("Desk", "Phone")):
            self.check(MOVED.replace(old, new), bad=True)
        self.check(FIRST + ALL, bad=True)
        self.view["new_releases"][0]["before"] = "a"
        self.check(MOVED.replace("v0", "a"))
        del self.view["new_releases"][0]["before"]
        self.check(MOVED.replace(BEFORE, ""))
        self.check(MOVED, bad=True)

    def test_missing_duplicate_or_misplaced(self):
        self.table()
        self.check(bad=True)
        self.check(FIRST + ALL, FIRST + ALL, bad=True)
        self.check(FIRST + ALL, above=True, bad=True)

    def test_no_entry_for_a_line(self):
        self.view["new_releases"] = []
        self.table()
        self.check(FIRST + ALL, bad=True)


if __name__ == "__main__":
    unittest.main()
