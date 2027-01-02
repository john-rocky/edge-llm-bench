"""Which graphics card of a Windows computer a program ran on."""
import contextlib, io, itertools, os, subprocess, sys, unittest
from pathlib import Path
from unittest.mock import patch
import engines, llama_bench, places, read_lists, run

RTX, ARC = "0x00000000_0x0000e2a7", "0x00000000_0x00011b3c"
KNOWN = {RTX: ("NVIDIA GeForce RTX 5080 Laptop GPU", 15982), ARC: ("Intel(R) Arc(TM) Graphics", 128)}
GONE = "0x00000000_0x00009999"


def at(pid, card, engine, kind="3D"):
    """The name of a counter, with the card's mark as Windows writes it."""
    return f"pid_{pid}_luid_{card.upper().replace('0X', '0x')}_phys_0_eng_{engine}_engtype_{kind}"


class Registry:
    """What the module winreg says of the graphics cards."""
    HKEY_LOCAL_MACHINE = None

    def __init__(self, *cards): self.cards = cards
    def OpenKey(self, key, name): return contextlib.nullcontext(self if key is None else self.cards[name])
    def EnumKey(self, home, n): return n
    def QueryInfoKey(self, key): return (len(self.cards), 0) if key is self else (0, len(key))
    def EnumValue(self, card, n): return list(card.items())[n]


def line(mark, name, memory=16 << 30, **more):
    high, low = (int(part, 16) for part in mark.split("_"))
    told = {"AdapterLuid": high << 32 | low, "Description": name, "VendorId": 0x10de}
    if memory is not None: told["DedicatedVideoMemory"] = memory
    return dict(told, **more)


class Cards(unittest.TestCase):
    def rows(self, known=KNOWN, **seconds):
        return places.by_card({at(7, dict(rtx=RTX, arc=ARC)[card], n): s for n, (card, s) in enumerate(seconds.items())}, known)

    def known(self, *cards, there=(RTX, ARC)):
        names = {f"luid_{mark.upper().replace('0X', '0x')}_phys_0": 1 for mark in there}
        with patch.dict(sys.modules, winreg=Registry(*cards)), patch.object(places, "counters", return_value=(0, names)):
            return places.cards()

    def test_engines_of_one_card_are_added(self):
        rows = places.by_card({at(7, RTX, 0): 2, at(8, RTX, 3, "Copy"): .25, at(7, ARC, 0): .01}, KNOWN)
        self.assertEqual([dict(mark=RTX, name=KNOWN[RTX][0], memory_mb=15982, seconds=2.25), dict(mark=ARC, name=KNOWN[ARC][0], memory_mb=128, seconds=.01)], rows)
        self.assertIsNone(places.not_one_card(rows))

    def test_what_does_not_count(self):
        for seconds, words in ((dict(), "did not show"), (dict(rtx=.05), "did not show"),
                               (dict(rtx=3, arc=1), "more than one graphics card: NVIDIA GeForce RTX 5080 Laptop GPU 3 s, Intel(R) Arc(TM) Graphics 1 s."),
                               (dict(arc=4), "used Intel(R) Arc(TM) Graphics, not NVIDIA GeForce RTX 5080 Laptop GPU.")):
            with self.subTest(seconds=seconds): self.assertIn(words, places.not_one_card(self.rows(**seconds)))
        for known, words in (({}, "did not show"), ({ARC: KNOWN[ARC]}, "did not show"), (dict(KNOWN, **{RTX: ("", None)}), "did not show"),
                             (dict(KNOWN, **{ARC: ("Arc", None)}), "did not say how much memory Arc has")):
            with self.subTest(known=known): self.assertIn(words, places.not_one_card(self.rows(known, rtx=3)))
        for nothing in ((), []): self.assertIn("did not show", places.not_one_card(nothing))

    def test_a_computer_with_one_card(self):
        self.assertIsNone(places.not_one_card(self.rows({ARC: KNOWN[ARC]}, arc=3)))

    def test_the_renderer_in_software(self):
        """A program may look at it on its way to a card. Work that it does itself is no work of a card."""
        known = dict(KNOWN, **{ARC: ("Renderer", 0)})
        self.assertIsNone(places.not_one_card(self.rows(known, rtx=3, arc=.01)))
        self.assertEqual("The program used Renderer, which has no memory of its own.", places.not_one_card(self.rows(known, arc=3)))

    def test_two_programs_of_one_launch(self):
        """Two cards of the same name stay two."""
        twins = {RTX: ("Twin", 100), ARC: ("Twin", 100)}
        done = [places.Done(0, b"", b"", n, (), n + 1, False, None, cards=rows) for n, rows in enumerate((self.rows(twins, rtx=2), self.rows(twins, arc=1.5)))]
        both = llama_bench.together(*done).cards
        self.assertEqual([(RTX, 2), (ARC, 1.5)], [(row["mark"], row["seconds"]) for row in both])
        self.assertIn("more than one", places.not_one_card(both))
        self.assertEqual([], places.add_cards((), ()))

    def test_the_cards_of_the_registry(self):
        big, small = line(RTX, "Big"), line(ARC, "Small", 128 << 20)
        self.assertEqual({RTX: ("Big", 16384), ARC: ("Small", 128)}, self.known(big, small))
        self.assertEqual({RTX: ("Big", 16384)}, self.known(big, line(GONE, "Gone", 32 << 30)))         # a card that is no longer there
        self.assertEqual(("", None), self.known(big, line(RTX, "Gone"))[RTX])                          # its mark was given to another card
        self.assertEqual(("Big", 16384), self.known(big, big)[RTX])
        self.assertEqual(("Big", None), self.known(line(RTX, "Big", None))[RTX])
        self.assertEqual(("Big", None), self.known(line(RTX, "Big", "much"))[RTX])
        self.assertEqual({RTX: ("Renderer", 0)}, self.known(line(RTX, "Renderer", None, VendorId=0x1414), {"Description": "no mark"}))
        self.assertEqual({}, self.known(big, there=()))

    def launch(self, looks, seconds=1.2, own=True):
        """A launch as on Windows: the counters are made up, the program and the thread beside it are real."""
        place = places.Here()
        place.platform, place.processor = "windows-x64", "gpu"
        with patch.object(places, "card_engines", side_effect=looks), patch.object(places.Used, "programs", lambda used: {7} if own else set()), \
                patch.object(places, "cards", return_value=KNOWN), patch.object(places, "gpu_users", return_value=(0, {})), contextlib.redirect_stderr(io.StringIO()) as said:
            return place.start([sys.executable, "-c", f"import time; time.sleep({seconds})"], {}, None, 60), said.getvalue()

    def test_looks_beside_a_launch(self):
        """The last look counts, a program that is not ours never does, and a look that fails leaves nothing."""
        count = iter(range(1, 1000))
        done, _ = self.launch(lambda: (0, {at(7, RTX, 0): next(count), at(9, ARC, 0): 50}))
        self.assertEqual([(RTX, True), (ARC, False)], [(row["mark"], row["seconds"] > 1) for row in done.cards])
        self.assertIsNone(places.not_one_card(done.cards))
        done, _ = self.launch(lambda: (0, {at(7, RTX, 0): 4}), own=False)
        self.assertIn("did not show", places.not_one_card(done.cards))
        for failed, words in (([ValueError("no answer")], "no answer"), ([(0, {})] * 2, "Windows did not answer twice.")):
            with self.subTest(words=words):
                done, said = self.launch([(0, {at(7, RTX, 0): 4}), *failed])
                self.assertEqual((), done.cards)            # not a row that says 0 seconds
                self.assertIn("did not show", places.not_one_card(done.cards))
                self.assertIn("Could not look at the graphics cards. " + words, said)

    def test_one_look_without_an_answer(self):
        """The next one counts."""
        looks = itertools.chain([(0, {at(7, RTX, 0): 4}), (0, {})], itertools.repeat((0, {at(7, RTX, 0): 5})))
        done, said = self.launch(looks)
        self.assertEqual([(RTX, 5), (ARC, 0)], [(row["mark"], row["seconds"]) for row in done.cards])
        self.assertNotIn("Could not look", said)

    def test_no_look_elsewhere(self):
        place = places.Here()
        for platform, processor in (("windows-x64", "cpu"), ("linux-x64", "gpu")):
            place.platform, place.processor = platform, processor
            with self.subTest(platform=platform), patch.object(places, "card_engines", side_effect=AssertionError), patch.object(places, "gpu_users", return_value=(0, {})):
                self.assertEqual((), place.start([sys.executable, "-c", ""], {}, None, 60).cards)

    def test_the_lists(self):
        book = read_lists.read(Path(engines.__file__).with_name("lists"))["runtimes"]
        for name in ("litert-lm", "onnxruntime-genai-ep-webgpu", "onnxruntime-genai-directml"):
            self.assertEqual([True, False], [engines.card_seen(book[name], p) for p in ("windows-x64", "linux-x64")], name)
        self.assertFalse(engines.card_seen({"processors": {"gpu": ["--gpu"]}}, "windows-x64"))
        self.assertFalse(engines.card_seen({}, "windows-x64"))
        entry = book["litert-lm"]
        for processor, seen, wrong in (("gpu", ["windows-x64"], False), ("gpu", ["windows"], True), ("gpu", ["linux-x64"], True), ("gpu", "windows-x64", True),
                                       ("gpu", [7], True), ("cpu", ["windows-x64"], True)):
            changed = dict(entry, processors=dict(entry["processors"], **{processor: dict(entry["processors"][processor], seen=seen)}))
            with self.subTest(processor=processor, seen=seen):
                self.assertEqual(wrong, any("processors." + processor + ".seen: only a GPU has it" in fault for fault in engines.faults_of(changed, "litert-lm.json")))

    def test_a_processor_that_is_held(self):
        entry = dict(id="example", programs={"windows-x64": {"program": "example.exe"}},
                     processors={"gpu": {"add": [], "held": {"windows-x64": "its driver stops the computer"}}})
        self.assertEqual((False, "example: its gpu is not measured here, its driver stops the computer."), run.on_this_chip(entry, "windows-x64", None, "gpu", None))

    @unittest.skipUnless(os.name == "nt", "Windows counters")
    def test_this_computer(self):
        self.assertTrue(places.cards())
        self.assertTrue(all(name and memory is not None for name, memory in places.cards().values()))
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
        used = places.Used(process)
        with places.cards_at_work(used):
            self.assertIn(process.pid, used.programs())
            process.wait(20)
        used.close()


if __name__ == "__main__":
    unittest.main()
