#!/usr/bin/env python3
"""Device-free checks of scripts/sitting_facts.py: records that do not belong to their Mac or iPhone sitting, each planted into
a sitting that is sound otherwise.

  python3 scripts/test_sitting_facts.py
"""
import copy
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_summary  # noqa: E402
import dashboard_post  # noqa: E402
import render_leaderboard as board  # noqa: E402
import sitting_facts  # noqa: E402

LONG = "long-context-1024-gen256"
MAC = {"platform": "mac", "device_identifier": "Mac16,9", "device_display": "Mac Studio (M4 Max)",
       "started": "2026-12-21 03:20:14", "ended": "2026-12-21 03:39:13"}
PHONE = {**MAC, "platform": "iphone", "device_identifier": "iPhone19,2", "device_display": "iPhone 18 Pro"}


def launch(runtime, minute, device="Mac16,9", context=2048, **chip):
    """Four passes, six seconds apart; the sitting's 03:20 local time is 18:20 UTC of the day before."""
    return [{"id": f"{runtime}{minute}-{i}", "runtime": runtime, "task": LONG, "engineVersion": "v1", "model": {"id": f"org/{runtime}"},
             "timestamp": f"2026-12-20T18:{minute:02d}:{i * 6:02d}Z", "device": {"modelIdentifier": device, **chip},
             "metrics": {"coldRun": i == 0, "decodeTokensPerSecond": 142.05816554809843, "contextTokensConfigured": context,
                         "loadTimeSeconds": 0.076}} for i in range(4)]


def cells(*asked, **opts):
    return [{"base_arm": runtime, "arm": runtime, "model_id": f"org/{runtime}", "task": LONG, "context_tokens": context,
             "opts": {k: str(v) for k, v in opts.items()}} for runtime, context in asked]


class SittingFacts(unittest.TestCase):
    def setUp(self):
        self.records = launch("litert-lm", 21) + launch("llama.cpp", 25)

    def rules(self, records=None, session=MAC, asked=(("litert-lm", "2048"), ("llama.cpp", "2048"))):
        return [rule for rule, _ in sitting_facts.facts(session, self.records if records is None else records, cells(*asked))]

    def test_a_sound_sitting(self):
        # the four passes have one rate, as ExecuTorch's whole milliseconds give it: no finding
        self.assertEqual(self.rules(), [])
        self.assertEqual(self.rules([]), [])
        self.assertEqual(sitting_facts.facts(None, self.records), [])
        # MLX's context grows with the text, and its cell asks for none
        self.assertEqual(self.rules(self.records + launch("mlx-swift", 30, context=2554)), [])

    def test_another_device(self):
        records = launch("litert-lm", 21, "iPhone18,1") + launch("llama.cpp", 25, "iPhone19,2")
        self.assertEqual(sitting_facts.facts(PHONE, records), [("another-device", "4 records say iPhone18,1, the sitting ran on iPhone19,2")])
        self.assertEqual(self.rules(launch("litert-lm", 21, chip="Apple M4 Max")), [])
        self.assertEqual(self.rules(launch("litert-lm", 21, chip="Apple M3 Max")), ["another-device"])

    def test_the_time(self):
        for old, new in (("2026-12-20T", "2027-12-20T"), ("2026-12-20T", "1970-01-01T")):
            records = copy.deepcopy(self.records)
            for r in records:
                r["timestamp"] = r["timestamp"].replace(old, new)
            self.assertEqual(self.rules(records), ["sitting-time"], new)
        # one cell of the day before: 24 hours off, and in a zone 14 hours away a record may still lie at the sitting's edge
        records = copy.deepcopy(self.records)
        for r in records[4:]:
            r["timestamp"] = r["timestamp"].replace("12-20T", "12-19T")
        self.assertEqual(self.rules(records), ["sitting-time"])
        for r in records[4:]:
            r["timestamp"] = r["timestamp"].replace("12-19T18", "12-20T14")
        self.assertEqual(self.rules(records), ["sitting-span"])     # within the zones, and longer than the sitting took
        # several tries of one cell in one number: one four and a half hours before, and five over 53 minutes in a sitting of 19
        early = [dict(copy.deepcopy(r), id=f"early-{r['id']}", timestamp=r["timestamp"].replace("T18:21", "T13:51")) for r in self.records[:4]]
        self.assertEqual(self.rules(self.records + early), ["sitting-time"])
        tries = [r for minute in (1, 14, 28, 41, 54) for r in launch("litert-lm", minute)]
        self.assertEqual(sitting_facts.time_facts(MAC, tries), [("sitting-time", f"litert-lm org/litert-lm {LONG}: its records span 0:53:18, "
                                                                 "the sitting took 0:18:59")])
        # the same span over cells that ran once each
        apart = [r for minute, name in ((1, "litert-lm"), (54, "llama.cpp")) for r in launch(name, minute)]
        self.assertEqual([rule for rule, _ in sitting_facts.time_facts(MAC, apart)], ["sitting-span"])

    def test_one_pass_three_times(self):
        self.assertEqual(self.rules(self.records + [dict(copy.deepcopy(self.records[1]), id=f"copy-{i}") for i in range(2)]), ["same-pass-twice"])

    def test_no_pass_marked_as_the_first(self):
        records = copy.deepcopy(self.records)
        records[0]["metrics"]["coldRun"] = False
        self.assertEqual(self.rules(records), ["no-first-pass"])
        # with two passes the first one is half of the number, with one all of it
        asked = [("litert-lm", "2048"), ("llama.cpp", "2048")]
        for left in (2, 1):
            self.assertEqual([r for r in self.rules(records[:left] + records[4:], asked=asked) if r != "too-few-passes"], ["first-pass-counts"], left)
        self.assertEqual(self.rules(records[:3] + records[4:]), ["no-first-pass"])
        self.assertNotIn("first-pass-counts", sitting_facts.MARKS)

    def test_two_engines_at_once(self):
        both = launch("litert-lm", 21) + [dict(r, timestamp=r["timestamp"].replace(":25:", ":21:")) for r in launch("llama.cpp", 25)]
        self.assertEqual(self.rules(both), ["launches-overlap"])

    def test_a_failed_try_left_in(self):
        def slow(times):
            return [dict(r, id=f"again-{r['id']}", metrics={**r["metrics"], "decodeTokensPerSecond": r["metrics"]["decodeTokensPerSecond"] * times})
                    for r in launch("litert-lm", 30)]
        self.assertEqual(self.rules(self.records + slow(0.7)), ["launches-apart"])
        self.assertEqual(self.rules(self.records + slow(0.9)), [])

    def test_too_few_passes(self):
        asked = ("litert-lm", "2048"), ("llama.cpp", "2048")
        short = launch("litert-lm", 21) + launch("llama.cpp", 25)[:2]
        self.assertEqual(sitting_facts.facts(MAC, short, cells(*asked)),
                         [("too-few-passes", f"llama.cpp org/llama.cpp {LONG}: 1 passes after a launch's first one, a number needs 3")])
        # four launches of one pass each: every pass is a first one
        cold = launch("litert-lm", 21) + [dict(r, metrics={**r["metrics"], "coldRun": True}) for r in launch("llama.cpp", 25)]
        self.assertEqual([rule for rule, _ in sitting_facts.facts(MAC, cold, cells(*asked))], ["too-few-passes"])
        # the check of the machine's state asks for three passes, a long ladder for one
        self.assertEqual(sitting_facts.facts(MAC, short, cells(*asked, runs=1)), [])

    def test_another_context(self):
        records = launch("litert-lm", 21) + launch("llama.cpp", 25, context=1536)
        self.assertEqual(sitting_facts.facts(MAC, records, cells(("litert-lm", "2048"), ("llama.cpp", "2048"))),
                         [("context-off", f"llama.cpp org/llama.cpp {LONG}: asked for 2048 tokens of context, ran with 1536 x4")])
        # a cell that asks for two contexts has a row for each; one that asks for none takes any
        self.assertEqual(self.rules(records, asked=(("llama.cpp", "2048"), ("llama.cpp", "1536"))), [])
        self.assertEqual(self.rules(records, asked=(("llama.cpp", ""),)), [])
        # a row whose context was changed asks for the new one, while the tables still show it with the older one
        changed = [{**one, "opts": {"context-tokens": "1536", "context-was": "2048"}} for one in cells(("llama.cpp", "2048"))]
        self.assertEqual(sitting_facts.facts(MAC, records, changed), [])
        # a list's anchor asks for none beside the line that asks for 2,048: both ran, or only the anchor did
        lines, anchor = (("llama.cpp", ""), ("llama.cpp", "2048")), launch("llama.cpp", 21, context=672)
        self.assertEqual(self.rules(anchor + launch("llama.cpp", 25), asked=lines), [])
        self.assertEqual(self.rules(anchor, asked=lines), ["context-off"])

    def test_a_cell_that_moved_against_its_last_sitting(self):
        def number(arm, reply, prompt, first, plat="mac", task=LONG, **over):
            return board.arm_row([{**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": "c", "platform": plat, "runtime": arm,
                                   "task": task, "timestamp": f"2026-12-21T01:00:0{i}Z", "model_id": "org/m", "engine_version": "v1",
                                   "decode_tps": str(reply), "prefill_tps": str(prompt), "ttft_ms": str(first), "cold_run": str(i == 0),
                                   "prompt_tokens": "1355", "gen_tokens": "256", **over} for i in range(4)])
        moved = lambda arm, now, then, plat="mac", task=LONG: [  # noqa: E731
            what for what, _, _ in sitting_facts.moved(plat, task, number(arm, *now, plat, task), number(arm, *then, plat, task))]
        every = ["reply speed", "prompt speed", "time to the first token"]
        # numbers as these runtimes give them, and what each error makes of them
        self.assertEqual(moved("litert-lm", (161.8, 967, 1518), (385.3, 8794, 167)), every)              # the GPU's row on the CPU
        self.assertEqual(moved("mlx-swift", (363.5, 113586, 12.4), (363.5, 9465, 149)), every[1:])       # a prompt from the cache
        self.assertEqual(moved("core-ai-ane", (227.6, 10333, 131), (87.6, 5438, 249)), every)            # the Neural Engine's row on the GPU
        self.assertEqual(moved("core-ai-ane", (65, 4000, 340), (87.6, 5438, 249)), every)                # a compiled copy of an older model
        self.assertEqual(moved("mlx-swift", (185.8, 57350, 24), (185.8, 4779, 291), "ios"), every[1:])
        # what two sittings of one cell differ by
        self.assertEqual(moved("litert-lm", (385.3, 8794, 167), (382.2, 8736, 171)), [])
        self.assertEqual(moved("litert-lm", (125, 1250, 80), (100, 1000, 100)), [])                      # 1.25 times itself is within
        self.assertEqual(moved("litert-lm", (126, 1000, 100), (100, 1000, 100)), every[:1])
        # the short chat's prompt says nothing; its reply does
        self.assertEqual(moved("llama.cpp", (418, 700, 30), (418, 1305, 15), task="short-chat"), [])
        self.assertEqual(moved("llama.cpp", (200, 1305, 15), (418, 1305, 15), task="short-chat"), every[:1])

    def test_another_export_in_the_core_ai_folder(self):
        line = "core-ai bundle {}: /Users/USER/x/stock main=x_static.aimodel main.hash={} asset_bytes=1 compiled=2026-10-08\n"
        model, old, new = "core-ai/qwen3-0.6b-stock-ctx2048", "dc5a2f58c10a" + "0" * 52, "72e59b118321" + "0" * 52
        mine, before = (sitting_facts.bundles(line.format(model, digest) * 2) for digest in (new, old))
        self.assertEqual(sitting_facts.bundle_facts(mine, [("b", {"core-ai/other": {new}}), ("a", before)]),
                         [("another-bundle", f"{model}: this sitting loaded the export 72e59b118321, a had dc5a2f58c10a")])
        self.assertEqual(sitting_facts.bundle_facts(before, [("a", before), ("older", mine)]), [])      # the last sitting that has the id decides
        self.assertEqual(sitting_facts.bundle_facts(mine, []), [])
        both = sitting_facts.bundles(line.format(model, old) + line.format(model, new))
        self.assertEqual(sitting_facts.bundle_facts(both, [("a", both)]),
                         [("another-bundle", f"{model}: this sitting loaded 2 exports, 72e59b118321, dc5a2f58c10a")])
        # the line of a folder without the hash, and the second line of Apple's own exports
        self.assertEqual(sitting_facts.bundles(line.format(model, "n/a") + f"core-ai stock bundle {model}: compression=x sha256={old}\n"), {})

    def test_a_phone_that_was_hot(self):
        def rows(*heat):        # one launch that began at 40.5 tokens a second and got hot, as an iPhone's did on 2026-11-27
            return [{"thermal_initial": a, "thermal_final": b, "decode_tps": v, "prefill_tps": p, "ttft_ms": t}
                    for (a, b), v, p, t in zip(heat, ("40.5", "23.9", "21.3"), ("2400", "1500", "1300"), ("210", "300", "340"))]
        cool, hot = rows(("nominal", "nominal")), rows(("nominal", "nominal"), ("nominal", "fair"), ("fair", "fair"))
        reply, prompt, first = "reply speed", "prompt speed", "time to the first token"
        for case in ((reply, 39.7, 23.9, cool, hot), (prompt, 2350, 1500, cool, hot), (first, 200, 300, cool, hot)):
            self.assertTrue(sitting_facts.by_heat(*case), case)
        for case in ((reply, 23.9, 39.7, hot, cool), (reply, 39.7, 23.9, cool, cool), (reply, 39.7, 23.9, hot, hot),
                     (reply, 23.9, 39.7, cool, hot), (first, 300, 200, cool, hot),
                     (reply, 39.7, 23.9, cool + rows(("nominal", "")), hot), (reply, 39.7, 23.9, cool, rows(("", ""))),
                     # a prompt from the cache: no pass of the hot launch came near it
                     (prompt, 113586, 1500, cool, hot), (first, 12.4, 300, cool, hot), (reply, 60, 23.9, cool, hot),
                     (prompt, 2350, 1500, cool, [dict(r, prefill_tps="") for r in hot]),
                     # the one pass that came near it, or the hot ones, have a reply that failed the text check: they are in no number
                     (reply, 39.7, 23.9, cool, [dict(hot[0], text_check="FAIL:reply-broken"), *hot[1:]]),
                     (reply, 39.7, 23.9, cool, [hot[0], *(dict(r, text_check="FAIL:reply-broken") for r in hot[1:])])):
            self.assertFalse(sitting_facts.by_heat(*case), case)

    def test_a_person_is_told_what_to_do(self):
        source = "".join((ROOT / "scripts" / name).read_text(encoding="utf-8") for name in ("sitting_facts.py", "session_check.py"))
        for rule in ("cell-moved", "another-device", "sitting-time", "same-pass-twice", "first-pass-counts", "launches-overlap", "context-off",
                     "launches-apart", "another-bundle"):
            self.assertIn(f'"{rule}"', source)
            self.assertIn(rule, dashboard_post.ACTION)
        for rule in sitting_facts.MARKS:        # they hold nothing, so nobody has to do anything
            self.assertIn(f'("{rule}"', source)
            self.assertNotIn(rule, dashboard_post.ACTION)


if __name__ == "__main__":
    unittest.main()
