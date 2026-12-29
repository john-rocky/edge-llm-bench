"""A missing second pass after a server crash is already a failed launch."""
from pathlib import Path
import tempfile
import unittest

import session_check as check
import held_rows
import run_cell


class CrashedAnchor(unittest.TestCase):
    def test_anchor_has_two_good_launches(self):
        name = "llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat"
        group = tuple(name.split())
        session = {"admitted": True, "anchor": {"anchors": [{"primary": True, "cell": name, "n": 2}]}}
        source = Path(check.ROOT) / "results/raw/2026-12-29-dashboard-v1-s26-anchor-android/app-path-android"
        log = next(source.glob("llama.cpp*short-chat*run1.log")).read_text()
        # llama_two_pass.sh finish prints both answer files and exits 1 if the server dies in pass 2.
        crash = (log.split("===TWO_PASS answer 2===")[0] + "===TWO_PASS answer 2===\n\n"
                 "===TWO_PASS server log===\n\n===TWO_PASS stopped 139 the server ended in pass 2===\nEXIT_CODE=1\n")
        with tempfile.TemporaryDirectory() as folder:
            items, members = [], []
            for i, console in enumerate((log, crash, log)):
                passes, flags = run_cell.two_pass_launch(console, group[0], 2048, 128, 120)
                for j, one in enumerate(passes):
                    path = Path(folder) / f"run{i}_iter{j+1}.json"
                    text = path.with_suffix(".decoded.txt")
                    text.write_text(one["reply"])
                    cond = dict(flags, exitCode=int(i == 1), textCheck=run_cell.parsers.text_integrity(one["reply"]))
                    record = dict(runtime=group[0], task=group[2], model={"id": group[1]}, conditions=cond,
                                  provenance={"decodedText": text.name}, metrics=one["metrics"])
                    items.append((str(path), record))
                    members.append(dict(record=path.name, group=group, exit=cond["exitCode"]))
            directory = held_rows.Dir("payload", session, members)

            def plan():
                review = check.Check(folder, {"repos": {}})
                review.add("failures", name + " rc=1 (cell records in the dir: 6)")
                review.check_cell_text(name, items, group[2], "android")
                return held_rows.plan([dict(name="payload", findings=review.findings)], {"payload": directory})

            self.assertFalse(items[3][1]["metrics"].get("generatedTokenCount"))
            self.assertEqual(plan().whole, [])
            # A measured empty reply still needs review, even if the engine later failed.
            items[3][1]["metrics"].update(promptTokenCount=20, generatedTokenCount=1)
            self.assertIn("text-fail", str(plan().whole))


if __name__ == "__main__":
    unittest.main()
