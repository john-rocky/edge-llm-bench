"""Trials with made-up records. No device, downloads or changes to the public table."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import forms
import forms_mac


class Trials(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.folder = self.home / "runs"
        self.folder.mkdir()

    def trial(self, order="ABBA", speed=150, device="New Mac", bad=None, python=False, folder=None):
        with ((folder or self.folder) / "runs.jsonl").open("w") as out:
            for n, side in enumerate(order):
                version = "b13368"
                model = "Qwen3-0.6B-" + ("Q4_0" if side == "B" else "Q4_K_M")
                mid, file = "a/Qwen3-0.6B-GGUF/" + model, model + ".gguf"
                if python:
                    mid, file = "mlx-community/Qwen3-0.6B-4bit", ""
                    version = "0.33.0" if side == "B" else "0.32.5"
                for i in range(4):
                    row = dict(id=f"{n}-{i}", schemaVersion=1, task=forms.NATIVE, engineVersion=version,
                               runtime="mlx-lm" if python else "llama.cpp", timestamp=f"2026-12-23T10:00:{n:02}Z",
                               device=dict(modelIdentifier=device, systemName="macOS"),
                               model=dict(id=mid, primaryFile=file, quantization="Q4"),
                               metrics=dict(coldRun=i == 0, generatedTokenCount=256, promptTokenCount=1024,
                                            promptTokensPerSecond=1024, firstTokenLatencyMS=1000,
                                            decodeTokensPerSecond=100 if side == "A" else speed),
                               conditions=bad if side == "B" and i == 1 else {})
                    out.write(json.dumps(row) + "\n")
        return forms.read([folder or self.folder])

    def test_two_computers(self):
        a, _ = self.trial(python=True)
        b, _ = self.trial(python=True, speed=80, device="Another Mac")
        self.assertEqual([(x["devices"], x["status"]) for x in forms.lines(a + b)],
                         [("New Mac", "fastest"), ("Another Mac", "slower")])

    def test_plan(self):
        with patch.dict(os.environ), patch.object(forms_mac.stage_mac, "stage") as stage, \
                patch.object(forms_mac, "package", return_value=""), patch("builtins.print"):
            with patch.object(forms_mac.compare, "memory_bytes", return_value=8 * 2**30):
                plan = forms_mac.plan(forms.LISTS, "q06,g26", self.home, False)
            self.assertEqual([len(rows) for rows in plan.values()], [6, 4])
            self.assertTrue(all(call.kwargs["check"] for call in stage.call_args_list))
            with patch.object(forms_mac, "package", side_effect=lambda row: "missing" if "beside=" in row else ""):
                plan = forms_mac.plan(forms.LISTS, "Qwen/Qwen3-0.6B", self.home, True)
            self.assertEqual(len(plan["q06-text"]), 3)

    def test_a_failed_group_does_not_stop_the_next(self):
        import argparse
        args = argparse.Namespace(models="", plan=False, publish=False)
        f = dict(repo="a", revision="r", file="m", model_id="a/q")
        groups = {label: [(row, f) for row in ("one", "two")] for label in ("q06", "q17")}

        def run(cells, raw, campaign, log):
            (raw / (campaign + "-mac")).mkdir(parents=True)
            return int("q06" in campaign)

        with patch.object(forms_mac, "plan", return_value=groups), patch.object(forms_mac, "matrix", side_effect=run), \
                patch.object(forms_mac.stage_mac, "stage"), patch("builtins.print"), \
                patch.object(forms_mac.stage_mac.run_mac_matrix, "screen_campaign"):
            folder, = forms_mac.run(forms.LISTS, args, "New Mac")
        self.assertIn("q17", folder.name)

    def test_no_order_from_a_marked_reply(self):
        trials, skipped = self.trial(bad=dict(textCheck=dict(status="FAIL", flags=["reply-off-task"])))
        self.assertFalse(trials)
        self.assertIn("text check", str(skipped))

    def test_compare_uses_the_local_file(self):
        import compare
        data, model, known = compare.resolve_model("Qwen/Qwen3-0.6B")
        files = compare.select_files(model, known, "w4", {})
        swift = next(f for f in files if f["runtime"] == "mlx-swift")
        files_here = [("qwen/qwen3-0.6b-mlx-4bit", ""), ("mlx-community/qwen3-0.6b-4bit", "")]
        trial = self.trial()[0][0]._replace(base="mac-gpu-mlx", form="mac-gpu-mlx-groups-of-128", files=files_here,
                                           verdict="slower")
        forms.save([trial])
        before = swift["repo"]
        compare.local_forms(files, model, known, "Another Mac")
        self.assertEqual(swift["repo"], before)
        compare.local_forms(files, model, known, "New Mac")
        self.assertEqual(swift["repo"], "mlx-community/Qwen3-0.6B-4bit")
        self.assertIn(swift["repo"], compare.form_notes(files)[0])
        cells, _ = compare.make_cells(model, files, "test")
        self.assertIn("mac mlx-swift " + swift["repo"] + " long-context", cells)
        fresh = compare.select_files(model, known, "w4", {})
        self.assertEqual(next(f["repo"] for f in fresh if f["runtime"] == "mlx-swift"), before)

        args = ["Qwen/Qwen3-0.6B", "--device", "mac", "--set", "w4", "--dry-run"]
        with patch.object(compare, "on_a_mac", return_value=True), patch.object(compare.bench_setup, "output", return_value="New Mac"), \
                patch.object(compare, "prepare_mac", return_value=0) as plan:
            self.assertEqual(compare.main(args), 0)
            self.assertTrue(compare.form_notes(plan.call_args.args[5]))
            self.assertEqual(compare.main(args + ["--default-forms"]), 0)
            self.assertFalse(compare.form_notes(plan.call_args.args[5]))

    def test_file_order(self):
        base = "mac-gpu-mlx"
        repos = [("mlx-community/gemma-4-e2b-it-4bit", ""), ("mlx-community/gemma-4-e2b-it-qat-optiq-4bit", "")]
        t = self.trial()[0][0]._replace(base=base, form=base + "-file-gemma-4-e2b", model="Gemma 4 E2B",
                                       files=repos, usual=0, verdict="same")
        self.assertEqual(next(iter(forms.choices([t]).values()))[1], repos[0][0])
        for verdict, winner in (("faster", 0), ("slower", 1)):
            left, right = ((1, 2) if not winner else (2, 1))
            path = forms.save([t._replace(verdict=verdict, first=left, second=right, gains={"decode_tps": right / left})])
            line, = [x for x in forms.forms.load(path) if x["status"] == "file"]
            self.assertTrue(forms.forms.fits(line["shows"], dict(model_id=repos[winner][0])))
            self.assertEqual(line["times"][0][2]["decode_tps"], 2)

    def test_compare_flag(self):
        import compare
        _, model, known = compare.resolve_model("google/gemma-4-E2B-it")
        both = [("mlx-community/gemma-4-e2b-it-4bit", "")] * 2
        trial = self.trial()[0][0]._replace(model="Gemma 4 E2B", base="mac-gpu-mlx", form="mac-gpu-mlx", files=both)
        forms.save([trial])
        with patch("builtins.print"):
            files = compare.select_files(model, known, "w4", {})
        compare.local_forms(files, model, known, "New Mac")
        flag = "MLX_SDPA_D512_MIN_KL=1000000"
        self.assertIn(flag, compare.form_notes(files)[0])
        self.assertIn(flag, compare.run_command("test", self.home, self.home, self.home, files))

    def test_stop(self):
        self.trial()
        path = self.folder / "runs.jsonl"
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(b"".join(lines[:6]) + b'{"runtime":')
        forms_mac.resume(self.folder)
        self.assertEqual(path.read_bytes(), b"".join(lines[:4]))
        self.assertTrue(path.with_suffix(".partial").is_file())
        with path.open("ab") as out:
            out.writelines(lines[4:])
        forms_mac.resume(self.folder)
        self.assertEqual(len(forms.read([self.folder])[0]), 1)

    def test_local(self):
        a, _ = self.trial(device="Mac16,1")
        import doctor
        with patch.object(doctor.sys, "platform", "darwin"), patch.object(doctor, "_RESULTS", []), \
                patch.object(doctor.bench_setup, "check_mac", side_effect=doctor.bench_setup.Stop("setup")):
            doctor.check_mac(True)
            self.assertIn("./bench forms --plan", str(doctor._RESULTS))
        self.assertIn("./bench forms --plan", forms.mac_hint())
        path = forms.save(a)
        with patch.object(forms, "this_mac", return_value="Mac16,1"):
            self.assertFalse(forms.mac_hint())
        with patch.object(forms, "this_mac", return_value="Mac16,2"):
            self.assertTrue(forms.mac_hint())
        with patch.object(forms, "this_mac", return_value="Mac Studio (M4 Max)"):       # the public table has its trials
            self.assertFalse(forms.mac_hint())
        b, _ = self.trial(speed=50, device="Mac16,2")
        forms.save(b)
        forms.save(a)
        self.assertEqual(len(forms.forms.load(path)), 4)
        place = ("mac", "GPU", "llama.cpp")
        for device, status in (("Mac16,1", "open"), ("Mac16,2", "slower")):
            row = dict(place=place, shown=device)
            here = forms.forms.for_device(row, forms.forms.table(local=True))
            self.assertEqual([x["status"] for x in here if "q4_0@" in x["id"]], [status])
        # the tables and the page show what the public records show, on this computer too
        self.assertEqual(forms.forms.table(), forms.forms.load(forms.TABLE))
        with self.assertRaisesRegex(ValueError, "Unknown device"):
            forms.save(b, publish=True)

    def test_public(self):
        table = self.home / "test.tsv"
        table.write_bytes(forms.TABLE.read_bytes())
        with patch.object(forms, "TABLE", table), patch("builtins.print") as said:
            trials, _ = self.trial(device="Mac16,9")
            before = table.read_bytes()
            forms.save(trials, publish=True)
            self.assertEqual(before, table.read_bytes())
            self.assertIn("Written by hand", str(said.call_args_list))
            forms.save(trials, publish=True, replace=True)
            forms.save(trials, publish=True)
            self.assertEqual(len([x for x in forms.forms.load(table) if x.get("trials")]), 1)

    def test_launches(self):
        for order in ("ABB", "AABB", "ABAB"):
            trials, reasons = self.trial(order)
            self.assertFalse(trials)
            self.assertTrue(reasons)
        other = self.home / "other"
        other.mkdir()
        self.trial("AB")
        self.trial("BA", folder=other)
        self.assertFalse(forms.read([self.folder, other])[0])
        self.assertFalse(forms.read([self.home])[0])

    def test_rejected(self):
        for bad, word in ((dict(textCheck=dict(status="FAIL", flags=["loop"])), "text check"),
                          (dict(hostGpu=dict(launch=dict(othersGpuPercent=20))), "GPU")):
            trials, reasons = self.trial(bad=bad)
            self.assertFalse(trials)
            self.assertIn(word, str(reasons))
        path = self.home / "disturbed.tsv"
        path.write_text("campaign\tplace\twhy\nruns\tGPU\tbusy\n")
        with patch.object(forms.board, "DISTURBED_RUNS_TSV", str(path)):
            self.assertFalse(self.trial()[0])

    def test_whole_task_and_answers(self):
        trial, = self.trial(speed=106)[0]
        self.assertEqual(trial.verdict, "same")
        path = self.home / "quality.csv"
        for questions, correct, verdict in (("one", 9, "more right"), ("one", 5, "fewer right"), ("two", 9, "same")):
            path.write_text("runtime,model_id,bundle,n,correct\n"
                            "llama.cpp,a/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M,one,10,7\n"
                            f"llama.cpp,a/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0,{questions},10,{correct}\n")
            with patch.object(forms, "quality", return_value=forms.quality(path)):
                trial, = self.trial(speed=106)[0]
                self.assertEqual(trial.verdict, verdict)


if __name__ == "__main__":
    unittest.main()
