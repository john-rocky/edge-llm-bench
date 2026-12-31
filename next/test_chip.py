"""A processor of an engine that exists on one family of chips only."""
import json
import unittest
from unittest.mock import patch

import engines
import places
import read_lists
import test_run

NEEDS = r"^SM\d"
FITS, OTHER = "SM8850", "Tensor G3"


class Chip(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    call, folder, records, events = test_run.Runner.call, test_run.Runner.folder, test_run.Runner.records, test_run.Runner.events

    def setUp(self):
        test_run.Runner.setUp(self)
        self.engine["processors"]["gpu"]["chip"] = NEEDS

    def on(self, chip):
        """The machine answers this when it is asked for its chip."""
        return patch.object(places.Here, "facts", return_value=dict(test_run.FACTS, chip=chip))

    def planned(self, chip, *args, code=0):
        with self.on(chip):
            said = self.call("--file", "4", "--launches", "1", "--plan-only", *args, code=code)
        return ([(row["asked"]["processor"], row["asked"]["settings"].get("build")) for row in json.loads(self.out)["rows"]] if not code else None), said

    def about_chips(self, said):
        return [line for line in said.splitlines() if NEEDS in line]

    def test_the_chip_of_this_machine(self):
        """Rows for a chip that fits. For another one there is no row, and one line says why."""
        rows, said = self.planned(FITS)
        self.assertEqual([("cpu", None), ("gpu", None)], sorted(rows))
        self.assertEqual([], self.about_chips(said))
        rows, said = self.planned(OTHER)
        self.assertEqual([("cpu", None)], rows)
        line, = self.about_chips(said)
        for word in (test_run.RID, "gpu", OTHER):
            self.assertIn(word, line)

    def test_the_list_speaks_first(self):
        """The line of the machine says its chip: the machine's own answer is not needed, and does not change it."""
        line = self.book["machines"] = {"desk": {"id": "desk", "chip": FITS}}
        for answer in (None, OTHER):
            self.assertEqual([("cpu", None), ("gpu", None)], sorted(self.planned(answer)[0]))
        line["desk"]["chip"] = OTHER
        self.assertEqual([("cpu", None)], self.planned(FITS)[0])

    def test_nobody_says_the_chip(self):
        """Nothing is left out on a guess. One line says that it is tried."""
        rows, said = self.planned(None)
        self.assertEqual([("cpu", None), ("gpu", None)], sorted(rows))
        line, = self.about_chips(said)
        self.assertIn("Nobody says which chip", line)

    def test_only_that_processor_is_asked_for(self):
        said = self.planned(OTHER, "--processor", "gpu", code=2)[1]
        line, = self.about_chips(said)
        self.assertIn("Try --processor cpu", line)

    def test_the_reason_is_not_lost(self):
        """Another engine that cannot read the file does not take the place of what this chip lacks, and both processors are named."""
        self.engine["processors"]["npu"] = dict(add=["--npu"], chip=NEEDS)
        self.book["runtimes"]["zother"] = dict(self.engine, id="zother", kinds=["other"])
        said = self.planned(OTHER, "--processor", "gpu", "npu", code=2)[1]
        self.assertEqual(["gpu", "npu"], sorted(word for line in self.about_chips(said) for word in ("gpu", "npu") if f" {word}" in line.partition(" Try ")[0]))
        self.assertIn("Try --processor cpu", said)
        self.assertNotIn("zother", said)
        self.book["runtimes"]["another"] = dict(self.engine, id="another", processors=dict(cpu=[]))
        self.assertIn("another does not use npu. Try --processor cpu", self.planned(OTHER, "--processor", "npu", code=2)[1])

    def test_one_build_of_a_release(self):
        """The builds of one release differ in it: only the build that needs the chip is left out."""
        program = self.engine["programs"][self.platform]
        gpu = self.engine["processors"]["gpu"]
        program.update(build="plain", processors=dict(cpu=[], gpu={k: v for k, v in gpu.items() if k != "chip"}), builds=dict(one=dict(program=program["program"], processors=dict(cpu=[], gpu=gpu))))
        self.assertEqual([("cpu", "one"), ("cpu", "plain"), ("gpu", "plain")], sorted(self.planned(OTHER)[0]))
        self.assertEqual([("cpu", "one"), ("cpu", "plain"), ("gpu", "one"), ("gpu", "plain")], sorted(self.planned(FITS)[0]))

    def test_a_plan_made_without_the_chip(self):
        """A supplied plan requests an unsupported GPU. Skip that row permanently and finish the CPU measurements successfully."""
        self.planned(None)
        path = self.root / "wanted.json"
        path.write_text(self.out, encoding="utf-8")
        with self.on(OTHER), patch.object(places.Here, "start", return_value=test_run.output()) as start:
            said = self.call("--plan", str(path), "--name", "week", code=0)
        self.assertEqual(["cpu"], [record["processor"] for record in self.records()])
        self.assertFalse([1 for call in start.call_args_list if "--gpu" in call.args[0]])
        rows = {launch["id"]: row["asked"]["processor"] for row in json.loads(path.read_text(encoding="utf-8"))["rows"] for launch in row["launches"]}
        told, = [e for e in self.events() if e["what"] == "left-out"]
        self.assertEqual(("gpu", "chip", True), (rows[told["launch"]], told["code"], told["never"]))
        self.assertIn(OTHER, told["why"])
        self.assertNotIn("--again", said)
        self.assertIn(told["why"], said)

    def test_the_record_names_the_chip(self):
        for chip in (FITS, None):
            with self.subTest(chip), self.on(chip), patch.object(places.Here, "start", return_value=test_run.output()):
                self.call("--file", "4", "--launches", "1", "--processor", "cpu", "--name", f"set {chip}")
                record, = self.records()
                self.assertIn("chip", record)
                self.assertEqual(chip, record["chip"])

    def test_the_fields(self):
        self.assertEqual([], engines.faults_of(self.engine, "entry"))
        for wrong in ("(", 5, ""):
            with self.subTest(wrong=wrong):
                self.engine["processors"]["gpu"]["chip"] = wrong
                fault, = engines.faults_of(self.engine, "entry")
                self.assertIn("processors.gpu.chip", fault)
        folder = self.root / "lists"
        folder.mkdir()
        for chip, stays in ((FITS, True), (OTHER, True), (5, False), ("", False)):
            with self.subTest(chip=chip):
                (folder / "machines.jsonl").write_text(json.dumps(dict(id="desk", label="Desk", kind="Android", chip=chip)) + "\n", encoding="utf-8")
                lists = self.read_folder(folder, broken="keep")
                self.assertEqual(stays, not lists.faults and not lists.notes, lists.faults + lists.notes)
                if stays:
                    self.assertEqual(chip, lists["machines"]["desk"]["chip"])


if __name__ == "__main__":
    unittest.main()
