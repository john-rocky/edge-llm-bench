"""python3 -B next/tools/test_beside_today.py"""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import beside_today as tool

RAW = tool.ROOT / "results/raw"
LOGS = [RAW / name for name in (
    "2026-12-22-dashboard-v1-s26-t-retake3-android/app-path-android/litert-lm-cpu_litert-community_LFM3-1.7B-LiteRT_short-chat_2026-12-22T03-56-06.267429_run1.log",
    # Two replies. The clocks do not part the first step of the first one.
    "2026-12-23-dashboard-v1-s26-a-android/app-path-android/litert-lm-cpu_litert-community_Qwen3-0.6B_long-context-1024-gen256__ctx2048_filece1f954f9d4239c1af5cf911d6df51cbdf005c99b1ec52a749cf2409851f9f44_2026-12-22T20-15-23.101165_run1.log")]


@unittest.skipUnless(all(p.is_file() for p in LOGS), "the stored logs are not here")
class Beside(unittest.TestCase):
    def told(self, *logs, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(code, tool.main(list(map(str, logs))), out.getvalue())
        return out.getvalue()

    def test_the_same(self):
        self.assertIn("3 replies in 2 logs read twice, 0 differ", self.told(*LOGS))

    def test_the_engines_own_clock(self):
        """The fault that this is for: the engine's two speeds taken as it prints them."""
        on = tool.engines.on
        def without(entry, platform):
            entry = on(entry, platform)
            return dict(entry, reads={k: v for k, v in entry["reads"].items() if k != "first_token"})
        with patch.object(tool.engines, "on", side_effect=without):
            told = self.told(*LOGS, code=1)
        self.assertIn("prefill_tps is 175.93. The Android parser reports 144.256", told)

    def test_a_reply_that_one_side_misses(self):
        """Also one that both miss, and one that only the entry calls timed."""
        for name, change, told in (("now", lambda *a: [], "2 replies started. The Android list has 2 entries including gaps. The runtime entry found 0."),
                                   ("today", lambda text: [], "reply 2: The runtime entry reports a timing for decode_tps but the Android parser does not."),
                                   ("today", lambda text: [None, None], "reply 2: The runtime entry reports a timing for decode_tps but the Android parser does not.")):
            with self.subTest(told), patch.object(tool, name, side_effect=change):
                self.assertIn(told, self.told(LOGS[1], code=1))


if __name__ == "__main__":
    unittest.main()
