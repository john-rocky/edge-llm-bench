#!/usr/bin/env python3
"""No stored Windows row moves without a new record.

scripts/testdata/windows-rows.json holds what every Windows cell of every campaign read when it was written: the regime, the
prompt speed, the reply speed, the first token and how many runs count. The test reads the same cells from the committed
results/summary/device-runs.csv with the reading of today and fails on any that differs or is gone. New campaigns are not in the
file and may read anything; --write adds them, and leaves every cell it holds already as it is.

  python3 scripts/test_windows_rows_stay.py            the test
  python3 scripts/test_windows_rows_stay.py --write    adds the cells that are not in the file yet
"""
import csv
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import render_leaderboard  # noqa: E402

SUMMARY = ROOT / "results" / "summary" / "device-runs.csv"
HELD = ROOT / "scripts" / "testdata" / "windows-rows.json"
CELL = ("campaign", "runtime", "engine_version", "model_id", "model_file", "task", "context_tokens")


def cells(rows):
    """{the cell in words: [regime, prompt tok/s, reply tok/s, first token ms, runs that count]} of the summary's Windows rows."""
    groups = {}
    for r in rows:
        if r["platform"] == "windows":
            groups.setdefault(" | ".join(r[k] for k in CELL), []).append(r)
    out = {}
    for key, group in groups.items():
        a = render_leaderboard.cell_row(group)
        regime = render_leaderboard.headline_regime("windows", group[0]["task"], a)
        reply, n = (a["warm"], a["warm_n"]) if regime == "warm" else (a["cold_median"], a["cold_n"])
        out[key] = [regime, *(None if v is None else round(v, 3) for v in (a["prefill"], reply, a["ttft"])), n]
    return out


def read(path=SUMMARY):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def moved(held, now):
    """The held cells that read something else now, or nothing."""
    return [f"{key}: {want} is {now.get(key, 'gone')} now" for key, want in held.items() if now.get(key) != want]


class WindowsRowsStay(unittest.TestCase):
    def test_no_stored_row_moves(self):
        held = json.loads(HELD.read_text(encoding="utf-8"))
        self.assertGreater(len(held), 50)
        got = moved(held, cells(read()))
        self.assertEqual(got, [], f"{len(got)} of {len(held)} stored Windows cells read another number, and no record is new")

    def test_launches_of_two_passes_keep_the_first(self):
        """LiteRT-LM's text launches made two passes before 2026-12-23, and the first one is their number (cold-warm-split)."""
        got = {}
        for key, v in cells(read()).items():
            campaign, runtime, _, model, _, task, _ = key.split(" | ")
            if campaign.endswith("2026-11-10-windows-qos-e2b-litert") and task == "short-chat":
                got[runtime, model] = [v[0], *(round(x, 1) for x in v[1:4])]
        self.assertEqual(got["litert-lm-npu", "litert-community/gemma-4-E2B-it-litert-lm"], ["cold", 383.6, 53.5, 70.0])

    def test_a_move_is_seen(self):
        rows = [r for r in read() if r["platform"] == "windows"]
        before = cells(rows)
        key = next(k for k, v in before.items() if v[0] == "cold" and v[2])
        rows = [{**r, "decode_tps": str(float(r["decode_tps"]) * 1.01)}
                if " | ".join(r[k] for k in CELL) == key and r["cold_run"] == "True" and r["decode_tps"] else r for r in rows]
        self.assertEqual(len(moved(before, cells(rows))), 1)
        # a campaign that is new says nothing about the ones before it, and one that is gone is seen
        self.assertEqual(moved(before, {**before, "a new campaign": ["warm", 1, 2, 3, 3]}), [])
        self.assertEqual(len(moved(before, {k: v for k, v in before.items() if k != key})), 1)


def write():
    held = json.loads(HELD.read_text(encoding="utf-8")) if HELD.exists() else {}
    new = {k: v for k, v in cells(read()).items() if k not in held}
    held.update(new)
    HELD.write_text("{\n" + ",\n".join(f"{json.dumps(k)}: {json.dumps(held[k])}" for k in sorted(held)) + "\n}\n", encoding="utf-8")
    print(f"{len(new)} cells added, {len(held)} held")


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        write()
    else:
        unittest.main()
