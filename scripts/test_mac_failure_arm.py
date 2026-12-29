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


if __name__ == "__main__":
    unittest.main()
