"""oMLX stream contract tests. Only scripted events and clock readings are used."""
import asyncio
from dataclasses import dataclass
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import omlx_mac


@dataclass
class Event:
    completion_tokens: int
    generated_at: float
    generated_until: float
    new_text: str
    text: str
    finished: bool = False
    finish_reason: str = "stop"
    prompt_tokens: int = 3
    cached_tokens: int = 0


class Engine:
    def __init__(self, events):
        self.events = events
        self.tokenizer = Mock()
        self.tokenizer.apply_chat_template.return_value = {"input_ids": [16, 17, 18]}

    async def stream_generate(self, **kwargs):
        self.request = kwargs
        for event in self.events:
            yield event


class Stream(unittest.TestCase):
    def generate(self, events, context=2048):
        self.engine = Engine(events)
        # Start, template complete, nonempty text deliveries, stream end.
        times = [100, 101, *[104 + i * 4 for i, e in enumerate(events) if e.new_text], 125]
        with patch.object(omlx_mac, "perf_counter", side_effect=times):
            return asyncio.run(omlx_mac.generate(self.engine, "dashboard prompt", 256, context))

    def test_batches_text_counts_and_clocks(self):
        text, metrics = self.generate([Event(2, 102, 103, "ab", "ab"), Event(6, 104, 107, "cdef", "abcdef"),
                                       Event(6, 108, 108, "", "abcdef", finished=True)])
        self.assertEqual(text, "abcdef")
        self.assertEqual(metrics, {"promptTokenCount": 3, "generatedTokenCount": 6, "streamedChunkCount": 2,
                                   "firstTokenLatencyMS": 4000, "stopReason": "stop", "totalGenerationTimeSeconds": 25,
                                   "prefillMS": 1000, "promptTokensPerSecond": 3, "decodeSeconds": 5, "decodeTokensPerSecond": 1,
                                   "promptTokensPerSecondWallClock": 0.75, "decodeTokensPerSecondWallClock": 0.25})
        self.engine.tokenizer.apply_chat_template.assert_called_once_with([{"role": "user", "content": "dashboard prompt"}],
                                                                          tokenize=True, add_generation_prompt=True)
        self.assertEqual(self.engine.request, {"prompt": [16, 17, 18], "max_tokens": 256, "temperature": 0.0,
                                               "top_p": 1.0, "ignore_eos": False, "skip_cache_store": True})

    def test_eos_after_one_token_has_no_decode_interval(self):
        _, metrics = self.generate([Event(1, 102, 102, "hi", "hi", finished=True)])
        self.assertEqual(metrics["generatedTokenCount"], 1)
        self.assertNotIn("decodeTokensPerSecond", metrics)
        self.assertNotIn("decodeTokensPerSecondWallClock", metrics)

    def test_rejects_cached_truncated_and_over_budget_runs(self):
        for event in [Event(1, 102, 102, "a", "a", finished=True, cached_tokens=1),
                      Event(1, 102, 102, "a", "a", finished=True, prompt_tokens=2),
                      Event(1, 102, 102, "a", "a", finished=True, finish_reason="length"),
                      Event(257, 102, 103, "a", "a", finished=True), Event(2, 102, 103, "a", "a")]:
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.generate([event])
        with self.assertRaisesRegex(ValueError, "must fit context"):
            self.generate([], context=258)



class Registry(unittest.TestCase):
    def test_refuses_each_mismatched_package_before_reading_weights(self):
        build = "omlx-qwen4-20261209"
        pin = json.loads((omlx_mac.REPO / "environment.lock.json").read_text())["mac_side_builds"][build]["arms"]["omlx"]
        args = SimpleNamespace(engine_build=build)
        for key, revision, mlx in [("revision", "0" * 40, pin["mlx"]), ("mlx", pin["revision"], "0.0.0")]:
            dist = Mock(version=pin["version"])
            dist.read_text.return_value = json.dumps({"vcs_info": {"commit_id": revision}})
            with self.subTest(key=key), patch.object(omlx_mac.metadata, "distribution", return_value=dist), \
                    patch.object(omlx_mac.metadata, "version", return_value=mlx):
                with self.assertRaisesRegex(ValueError, f"oMLX {key}: observed"):
                    omlx_mac.check_inputs(args)

    def test_freeze_drift_refused_before_reading_weights(self):
        build = "omlx-qwen4-20261209"
        pin = json.loads((omlx_mac.REPO / "environment.lock.json").read_text())["mac_side_builds"][build]["arms"]["omlx"]
        dist = Mock(version=pin["version"])
        dist.read_text.return_value = json.dumps({"vcs_info": {"commit_id": pin["revision"]}})
        with patch.object(omlx_mac.metadata, "distribution", return_value=dist), \
                patch.object(omlx_mac.metadata, "version", return_value=pin["mlx"]), \
                patch.object(omlx_mac.subprocess, "check_output", return_value=b"unregistered==1\n") as freeze:
            with self.assertRaisesRegex(ValueError, "freeze sha256"):
                omlx_mac.check_inputs(SimpleNamespace(engine_build=build))
            freeze.assert_called_once_with([omlx_mac.sys.executable, "-m", "pip", "--no-cache-dir", "freeze"])


if __name__ == "__main__":
    unittest.main()
