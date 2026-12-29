"""A Mac backend failure must leave the other backend in the commit."""
import json
from pathlib import Path
import unittest
import held_rows as held
from session_check import Check


class MacFailure(unittest.TestCase):
    def test_cpu_only(self):
        raw = Path(__file__).resolve().parents[1] / "results/raw/2026-12-21-dashboard-v1-m4max-q-ctx1024-mac"
        group = ("litert-lm", "litert-community/Qwen3-0.6B", "native-benchmark-1024x256")
        cpu = ("litert-lm-cpu", *group[1:])
        for backend, wanted in (("cpu", cpu), ("gpu", group)):
            with self.subTest(backend=backend):
                line = f"FAIL litert-lm {group[1]}/dynamic_wi4b32_afp32 {group[2]} backend={backend} ctx=2048 round=1"
                recs = [(str(p), json.loads(r)) for p in raw.glob("litert-lm_*native*.jsonl")
                        for r in p.read_text().splitlines()[:2 if f"_{backend}_" in p.name else 4]]
                self.assertEqual(Check.cell_records(line, recs), 2)
                session = json.loads((raw / "SESSION.json").read_text())
                directory = held.Dir(raw.name, session, [], [], [])
                directory.owners = [{"group": g, "record": g[0]} for g in [group, cpu]]
                result = dict(name=raw.name, findings=[dict(rule="failures", severity="HOLD", detail=line, allowed_by=None)])
                plan = held.plan([result], {raw.name: directory})
                self.assertEqual([r.group for r in plan.rows], [wanted])

    def plan_of(self, line, present):
        """(the arms held, the records counted) for a failure line beside records of the arms `present`."""
        _, _, model, task = line.split()[:4]
        d = held.Dir("d", {"platform": "mac", "anchor": {"anchors": [
            {"primary": True, "cell": "mlx-swift org/anchor short-chat"}]}}, [], [], [])
        d.owners = [{"group": held.row_group(arm, model, task), "record": arm} for arm in present]
        result = dict(name="d", findings=[dict(rule="failures", severity="HOLD", detail=line, allowed_by=None)])
        plan = held.plan([result], {"d": d})
        self.assertFalse(plan.whole)
        return {r.group[0] for r in plan.rows}

    def test_arms_that_the_line_does_not_spell(self):
        line = "FAIL litert-lm org/model short-chat backend={} round=1"
        for backend, present, wanted in (
                ("gpu", {"litert-lm-gpu"}, {"litert-lm-gpu"}),                       # records before the arm was renamed
                ("gpu", {"litert-lm-gpu", "litert-lm-cpu"}, {"litert-lm-gpu"}),
                ("cpu", {"litert-lm"}, {"litert-lm-cpu"}),                           # the CPU left no record: the GPU goes out
                ("cpu", {"litert-lm-gpu"}, {"litert-lm-cpu"}),
                ("gpu", {"litert-lm-metal"}, {"litert-lm"}),
                ("gpu", {"litert-lm", "litert-lm-metal"}, {"litert-lm"}),            # the build's own line names it
                ("gpu engine-build=v0.21.0-metal", {"litert-lm", "litert-lm-metal"}, {"litert-lm-metal"}),
                ("gpu engine-build=v0.21.0-metal", {"litert-lm"}, {"litert-lm-metal"}),     # the build left no record: the released one goes out
                ("cpu", {"litert-lm-cpu", "litert-lm-cpu-drafter-on"}, {"litert-lm-cpu"}),           # a row with a helper model says drafter=
                ("gpu", {"litert-lm", "litert-lm-cpu-drafter-on", "litert-lm-npu"}, {"litert-lm"}),
                ("gpu", {"litert-lm", "litert-lm-drafter-on"}, {"litert-lm"}),
                ("gpu drafter=on", {"litert-lm", "litert-lm-drafter-off", "litert-lm-drafter-on"}, {"litert-lm-drafter-on"}),
                ("gpu drafter=on", {"litert-lm", "litert-lm-drafter-off"}, {"litert-lm-drafter-on"}),       # this half left no record
                ("cpu drafter=off", {"litert-lm-cpu", "litert-lm-drafter-off", "litert-lm-cpu-drafter-off"}, {"litert-lm-cpu-drafter-off"}),
                ("cpu", {"litert-lm-cpu", "litert-lm", "litert-lm-drafter-on"}, {"litert-lm-cpu"})):
            with self.subTest(backend=backend, present=sorted(present)):
                self.assertEqual(self.plan_of(line.format(backend), present), wanted)

    def test_an_engine_that_writes_its_backend_in_every_arm(self):
        for runtime, backend, present, wanted in (
                ("onnxruntime-genai", "cpu", {"onnxruntime-genai-cpu", "onnxruntime-genai-webgpu"}, "onnxruntime-genai-cpu"),
                ("onnxruntime-genai", "webgpu", {"onnxruntime-genai-cpu", "onnxruntime-genai-webgpu"}, "onnxruntime-genai-webgpu"),
                ("executorch", "mlx", {"executorch-mlx", "executorch-xnnpack"}, "executorch-mlx"),
                ("executorch", "xnnpack", {"executorch-mlx", "executorch-xnnpack"}, "executorch")):       # a kernel variant goes by the plain name
            with self.subTest(runtime=runtime, backend=backend):
                self.assertEqual(self.plan_of(f"FAIL {runtime} org/model short-chat backend={backend} round=1", present), {wanted})

    def test_a_helper_model_where_the_line_has_no_backend(self):
        arms = {"mlx-swift", "mlx-swift-drafter-off", "mlx-swift-drafter-on"}
        for words, wanted in (("", "mlx-swift"), (" drafter=on", "mlx-swift-drafter-on"), (" drafter=off", "mlx-swift-drafter-off")):
            for line in (f"FAIL mlx-swift org/model short-chat{words} round=2", f"GATE_FAIL mlx-swift org/model short-chat{words} first='SPREAD 9' retry='SPREAD 8'"):
                with self.subTest(line=line):
                    self.assertEqual(self.plan_of(line, arms), {wanted})

    def test_older_records_are_counted_and_held(self):
        folder = next((p for p in sorted((Path(__file__).resolve().parents[1] / "results/raw").glob("*-mac"))
                       if any("smolvlm" in f.name.lower() and "litert-lm" in f.name for f in p.glob("*.jsonl"))), None)
        if folder is None:
            self.skipTest("no such records in this checkout")
        recs = [(str(p), json.loads(r)) for p in folder.glob("litert-lm*.jsonl") if "smolvlm" in p.name.lower()
                for r in p.read_text().splitlines()]
        first = next(r for _, r in recs if r["runtime"] == "litert-lm-gpu")      # the name of the arm at that time
        model, task = first["model"]["id"], first["task"]
        gpu = [r for _, r in recs if (r["runtime"], r["model"]["id"], r["task"]) == ("litert-lm-gpu", model, task)]
        self.assertEqual(Check.cell_records(f"FAIL litert-lm {model} {task} backend=gpu round=1", recs), len(gpu))


if __name__ == "__main__":
    unittest.main()
