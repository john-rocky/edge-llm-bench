#!/usr/bin/env python3
"""validate_cells.py --check-builds and --check-forms: no list that runs keeps an old engine build, or another form of a runtime than its
fastest public one, without a reason. No device, no network."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fastest_forms  # noqa: E402
import validate_cells  # noqa: E402

PINS = {"android_pins": {"llama.cpp": "b200", "litert-lm": "v0.3.0"}, "llama.cpp": {"b200": {}, "b200-snapdragon": {}, "b100-snapdragon": {}},
        "litert-lm": {"v0.3.0": {}, "v0.3.0-pregpu": {}, "v0.2.0-pregpu": {}}}
GPU = "android llama.cpp org/g short-chat backend=gpu engine-build={} file=x.gguf\n"
LITERT = "android litert-lm org/l short-chat backend=gpu engine-build={} file=x.litertlm\n"


class ListBuilds(unittest.TestCase):
    def tree(self, text: str) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name in ("android", "matrices"):
            (root / name).mkdir()
        (root / "android/engine-pins.json").write_text(json.dumps(PINS))
        (root / "schedule.json").write_text(json.dumps({"devices": {"p": {"extra_cells": [{"cells": "matrices/a.cells"}]}}}))
        (root / "matrices/a.cells").write_text(text)
        (root / "matrices/by-hand.cells").write_text(GPU.format("b100-snapdragon"))   # no schedule names it
        return root

    def check(self, root: Path, write: bool = False) -> list:
        return validate_cells.check_builds(root, root / "schedule.json", write)

    def test_every_list_that_runs_here_is_at_the_pin(self):
        self.assertEqual(validate_cells.check_builds(), [])
        names = validate_cells.lists_that_run()
        for name in ("matrices/dashboard-npu-v1-android-s26-short.cells", "matrices/ddp-weekly-v1.cells", *validate_cells.PLAN_LISTS):
            self.assertIn(name, names)

    def test_the_pinned_builds_pass(self):
        rows = GPU.format("b200-snapdragon") + LITERT.format("v0.3.0") + LITERT.format("v0.3.0-pregpu") + "android llama.cpp org/g short-chat file=x\n"
        self.assertEqual(self.check(self.tree(rows)), [])

    def test_an_old_build_is_named_with_its_list_and_the_way_out(self):
        errors = self.check(self.tree(GPU.format("b100-snapdragon") * 2 + LITERT.format("v0.2.0-pregpu")))
        self.assertEqual(len(errors), 2)
        self.assertIn("matrices/a.cells: 1 litert-lm rows name the build v0.2.0-pregpu, and the pin is v0.3.0-pregpu", errors[0])
        self.assertIn("matrices/a.cells: 2 llama.cpp rows name the build b100-snapdragon, and the pin is b200-snapdragon", errors[1])
        self.assertIn("--check-builds --write", errors[1])

    def test_a_reason_keeps_its_own_build_only(self):
        reason = "# engine-build b100-snapdragon stays: the newer one does not start on this phone\n"
        self.assertEqual(self.check(self.tree(reason + GPU.format("b100-snapdragon"))), [])
        self.assertEqual(len(self.check(self.tree(reason + GPU.format("b90-snapdragon")))), 1)
        self.assertEqual(len(self.check(self.tree("# engine-build b100-snapdragon stays:\n" + GPU.format("b100-snapdragon")))), 1)

    def test_a_release_beside_the_pin_is_no_old_build(self):
        self.assertEqual(self.check(self.tree(GPU.format("b300-snapdragon beside=b300-snapdragon"))), [])

    def test_write_moves_the_rows_and_nothing_else(self):
        text = "# head: b100-snapdragon\n\n" + GPU.format("b100-snapdragon") + LITERT.format("v0.2.0-pregpu") + GPU.format("b1-snapdragon-own")
        root = self.tree(text)
        errors = self.check(root, write=True)
        self.assertEqual((root / "matrices/a.cells").read_text(), "# head: b100-snapdragon\n\n" + GPU.format("b200-snapdragon")
                         + LITERT.format("v0.3.0-pregpu") + GPU.format("b1-snapdragon-own"))
        self.assertEqual(len(errors), 1, "a build that is no release's is left to a person")
        self.assertIn("b100", (root / "matrices/by-hand.cells").read_text())


CPU = "android llama.cpp org/g short-chat file={}.gguf{}\n"
LOCK = {"arms": {"llama.cpp": {}, "litert-lm": {}, "mlx-swift-lm": {"mac": {"tag": "3.33.0", "revision": "0a1b2c"}}, "coreai-models": {}}}
WHY = "# runs the pinned build instead of cpu: the phone lists move together\n"


def form(id, platform, devices, processor, runtime, release, shows="-", status="fastest", since="always"):
    names = [c for c in fastest_forms.COLUMNS if c not in ("joins", "watch", "trial")] + ["joins", "watch", "trial"]
    return dict(zip(names, (id, platform, devices, processor, runtime, status, f"the form of {id}", "measured in turns", "x", "x", "-", shows, release, since,
                                            "2026-12-01", "replaces" if status == "fastest" else "-", "github:maker/engine", "-")))


FORMS = [form("cpu", "android", "Phone S", "CPU", "llama.cpp", "b200", "engine_version~snapdragon"),
         form("cpu-t", "android", "Phone T", "CPU", "llama.cpp", "b200", "engine_command~-ub 60"),
         form("gpu", "android", "all", "GPU", "litert-lm", "v0.3.0", "model_file!~mixed"),
         form("mlx", "mac", "all", "GPU", "mlx-swift", "3.33.0", "model_id!~gemma or harness_stamp~variable")]


class ListForms(unittest.TestCase):
    def check(self, text, forms=FORMS, phones=("s",)):
        """-> (errors, warnings, count) of one list that these phones run."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("android", "windows", "matrices", "methodology"):
                (root / name).mkdir()
            (root / "android/engine-pins.json").write_text(json.dumps({**PINS, "android_pins": {**PINS["android_pins"], "onnxruntime-genai": "0.17.0"},
                                                                       "onnxruntime-genai": {"0.17.0": {"engine_version": "onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android 1.30.0"}}}))
            (root / "windows/engine-pins.json").write_text(json.dumps({"llama.cpp": {"b200-win-cpu-x64": {}}}))
            (root / "environment.lock.json").write_text(json.dumps(LOCK))
            runs = {"extra_cells": [{"cells": "matrices/a.cells"}]}
            devices = {key: {"display": f"Phone {key.upper()}", **(runs if key in phones else {})} for key in ("s", "t")}
            (root / "schedule.json").write_text(json.dumps({"devices": devices, "page_only": [] if phones else ["matrices/a.cells"]}))
            (root / "matrices/a.cells").write_text(text)
            if forms:
                (root / fastest_forms.TABLE).write_text("\n".join("\t".join(x[c] for c in fastest_forms.COLUMNS) for x in (dict(zip(fastest_forms.COLUMNS, fastest_forms.COLUMNS)),
                                                                                                                 *forms)) + "\n")
            return validate_cells.check_forms(root, root / "schedule.json")

    def test_running_lists_use_the_form_selected_by_the_runner(self):
        errors, warnings, counts = validate_cells.check_forms()
        self.assertTrue(counts)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_a_row_in_another_form_is_named_with_the_line_that_would_keep_it(self):
        errors, warnings, count = self.check(CPU.format("a", "") + CPU.format("b", "") + CPU.format("a", " engine-build=b200-snapdragon"))
        self.assertEqual((len(errors), warnings, count), (1, [], Counter({("llama.cpp", "CPU"): 2, None: 1})))
        self.assertTrue(errors[0].startswith("matrices/a.cells: 2 llama.cpp rows run the pinned build, and the fastest public form is the form of cpu (cpu in "), errors)
        self.assertTrue(errors[0].endswith("write into the list why not: # runs the pinned build instead of cpu: ..."), errors)

    def test_a_reason_keeps_its_own_build_and_form_only(self):
        self.assertEqual(self.check(WHY + CPU.format("a", ""))[:2], ([], []))
        self.assertEqual(self.check(WHY + CPU.format("a", ""))[2], Counter({("llama.cpp", "CPU"): 1}), "a reason does not make it the fastest form")
        for line, row in ((WHY, CPU.format("a", " engine-build=b100-snapdragon")), (WHY.replace("cpu:", "gpu:"), CPU.format("a", "")),
                          (WHY.split("cpu:")[0] + "cpu:\n", CPU.format("a", ""))):
            self.assertEqual(len(self.check(line + row)[0]), 1, (line, row))
        errors, warnings, _ = self.check(WHY + CPU.format("a", " engine-build=b200-snapdragon"))
        self.assertEqual((errors, warnings), ([], ["matrices/a.cells: no row needs this line any more: # runs the pinned build instead of cpu: ..."]))

    def test_an_older_version_on_purpose_and_a_pair_of_versions(self):
        old = LITERT.format("v0.2.0-pregpu")
        self.assertIn("1 litert-lm row runs v0.2.0-pregpu, ", self.check(old)[0][0])
        self.assertEqual(self.check("# runs v0.2.0-pregpu instead of gpu: this list lays the two versions side by side\n" + old + LITERT.format("v0.3.0-pregpu"))[0], [])
        for option in ("beside=v0.2.0", "pair=x", "anchor=1", "exclude=no-start"):
            self.assertEqual(self.check(old.replace("\n", f" {option}\n")), ([], [], Counter()), option)

    def test_an_old_file_is_named_by_its_name(self):
        row = LITERT.format("v0.3.0-pregpu").replace("x.litertlm", "m_mixed_int4.litertlm")
        self.assertIn("1 litert-lm row runs m_mixed_int4.litertlm, ", self.check(row)[0][0])
        kept = form("gpu-kept", "android", "all", "GPU", "litert-lm", "v0.3.0", "model_file~mixed", "kept", "-")
        self.assertEqual(self.check(row, [*FORMS, kept]), ([], [], Counter({("litert-lm", "GPU"): 1})), "the table gives the reason")

    def test_only_the_phones_that_run_the_list_count(self):
        row = CPU.format("a", "")
        self.assertEqual(self.check(row, phones=("t",))[0], [], "what a list cannot tell is no error: a record has the command")
        self.assertEqual(len(self.check(row, phones=("s", "t"))[0]), 1)
        self.assertEqual(self.check(CPU.format("a", " exclude-on=s:no-room"), phones=("s", "t"))[0], [])
        self.assertEqual(len(self.check(row, phones=())[0]), 1, "a list without a phone of its own may run on every one")

    def test_the_second_package_of_a_pin_counts(self):
        row = "android onnxruntime-genai org/q short-chat\n"
        for asked, wrong in (("1.32", 1), ("1.30", 0)):
            errors, _, count = self.check(row, [form("ort", "android", "all", "CPU", "onnxruntime-genai", "0.17.0", f"engine_version~onnxruntime-android {asked}")])
            self.assertEqual((len(errors), count[("onnxruntime-genai", "CPU")]), (wrong, wrong), asked)

    def test_a_generated_list_gets_the_reasons_that_its_rows_need(self):
        import model_list
        d = {"runs_instead": [{"runtime": "llama.cpp", "runs": "the pinned build", "instead_of": f"{id}", "why": "it has not moved"} for id in ("android-cpu", "mac-cpu")]}
        text = "# head\n# GENERATED\n\n# --- a\n" + CPU.format("a", "")
        self.assertEqual(model_list.with_reasons(d, text), text.replace("GENERATED\n", "GENERATED\n# runs the pinned build instead of android-cpu: it has not moved\n"))
        for other in (text.replace("file=", "engine-build=b200-snapdragon file="), text.replace("llama.cpp", "executorch"), text.replace("file=", "anchor=1 file="), "# head\n"):
            self.assertEqual(model_list.with_reasons(d, other), other)
        self.assertEqual(model_list.with_reasons({}, text), text)

    def test_a_reason_for_a_phone_that_does_not_run_the_list_is_no_warning(self):
        both = [dict(FORMS[1], shows="engine_version~snapdragon"), FORMS[0]]
        lines = WHY + WHY.replace("cpu:", "cpu-t:")
        self.assertEqual(self.check(lines + CPU.format("a", ""), both)[:2], ([], []))
        self.assertEqual(len(self.check(lines + CPU.format("a", " engine-build=b200-snapdragon"), both)[1]), 2, "both go once the rows run the form")

    def test_a_row_counts_once_however_often_it_is_listed(self):
        self.assertEqual(self.check(CPU.format("a", "") * 2 + CPU.format("b", ""))[2], Counter({("llama.cpp", "CPU"): 2}))
        self.assertIn("3 llama.cpp rows run", self.check(CPU.format("a", "") * 2 + CPU.format("b", ""))[0][0])

    def test_the_pinned_release_of_a_package_is_its_tag(self):
        rows = "mac mlx-swift org/qwen-4bit short-chat\nmac mlx-swift org/gemma-4bit short-chat\n"
        self.assertEqual(self.check(rows), ([], [], Counter({None: 2})))
        self.assertEqual(len(self.check(rows, [dict(FORMS[3], release="3.34.0")])[0]), 1)

    def test_without_the_table_nothing_is_checked(self):
        self.assertEqual(self.check(CPU.format("a", ""), None), ([], [], Counter()))

    def test_the_command_ends_with_1_and_counts_in_its_last_line(self):
        count = Counter({("llama.cpp", "CPU"): 92, ("litert-lm", "GPU"): 7, None: 1500})
        for found, code, last in ((([], ["w"], count), 0, "99 of 1599 different rows in 3 lists run another form than the fastest public one that is known: 92 llama.cpp on the CPU; "
                                   "7 litert-lm on the GPU."), ((["e"], [], Counter({None: 2})), 1, "0 of 2 different rows in 3 lists run another form than the fastest public one that is known."),
                                  (([], [], Counter()), 1, "ERROR nothing was checked: methodology/fastest-forms.tsv is not here, or it names no form")):
            with patch.object(validate_cells, "check_forms", return_value=found), patch.object(validate_cells, "lists_that_run", return_value=["a", "b", "c"]), \
                    patch.object(sys, "argv", ["validate_cells.py", "--check-forms"]), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(int(validate_cells.main()), code)
            self.assertEqual(out.getvalue().splitlines()[-1], last)


if __name__ == "__main__":
    unittest.main()
