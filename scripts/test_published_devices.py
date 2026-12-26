#!/usr/bin/env python3
"""Check the files git tracks, including forced additions and archived runs."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

from published_devices import ROOT, identity, names, pattern, records

MEASURE = re.compile(
    r"(?<![a-z0-9])\d(?:[\d,.]*\d)?\s*(?:tok(?:en)?s?\s*(?:/|per |a )\s*s(?:ec(?:ond)?)?|t/s|tps|"
    r"[kmgt]i?b(?:/s)?|bytes?|[munµ]?s|msec|milliseconds?|seconds?|mins?|minutes?|hours?|hr|hrs|h|days?|"
    r"[kmgt]?hz|°\s*c|mah|mwh|watts?|m?w|joules?|degrees?(?: c)?|launches?|runs?|times\s+(?:as\s+)?(?:fast|slow)\w*|[x×]\s*(?:as\s+)?(?:fast|slow)\w*)\b"
    r"|\d\s*(?:%|percent)\s*(?:faster|slower|higher|lower|drop|fall|gain|less|more|cap)"
    r"|(?:decode|prefill|ttft|rss|battery|clock|speed|memory|thermal|bandwidth|peak_rss)(?:_\w+)?[\"': =]+\d"
    r"|\d+\s*(?:times as slow|[×x] as quick)|\d\s*[×x]\s*(?:\W|$)|\d\s*%|(?:faster|slower) (?:on|than)|times as fast|\d+\s+(?:tokens? (?:per|a) second|iterations?|jobs? completed)", re.I)

# Only these contexts can put instructions or synthetic data beside units.
EXCEPTIONS = [
    (r"^scripts/(?:test_(?:check_against|compare|empty_cells|faster_form|launch_replies|track)|"
     r"(?:autopilot|night_report|session_check|version_trigger)_selftest)\.py$",
     r"decode|speed:|clock=|9x|20 tok/s|list limit|test/toy-|speed=|prefill_|prune:|stored:|23 launches", "synthetic inputs and assertions"),
    (r"^scripts/why_slow/test_why_slow.py$", r"at most once in 6 days", "synthetic lab scheduling interval"),
    (r"^matrices/dashboard-tracked.*android\.cells$", r"largest file is", "generated model file limits"),
    (r"^matrices/(?:catalog-.*pixel|gemma4e2b-|qwen306b-|native-pregpu-s26-)",
     r"exceeds 2 h|cooldown|default of 3 runs", "reboot, cooldown and repeat instructions"),
    (r"^results/raw/2026-10-1[56]-.*-dev/.*(?:selftest|dryrun)",
     r"conditions.ddp:|campaign dir:|upload candidates|^\{.?(job|session)", "mock log and cloud plan timeouts"),
    (r"^results/raw/2026-10-18-bench-autopilot-dev/p-prompt-version.patch$",
     r"Regression Tracking|LiteRT-LM across the weekly", "Galaxy example and a device menu"),
    (r"^results/raw/2026-12-04-dashboard-v1-s26-b1-android/.*/GATE_DEFERRED.txt$",
     r"^GATE_DEFERRED .*exclude-on=", "Galaxy gate and an exclusion setting"),
]

# What the model itself wrote: a word there ("pixel changes in a picture") names no phone that was measured.
REPLY = re.compile(r'(?<!\\)"(?:outputSample|decodedText|response)"[ \t]*:[ \t]*"(?:[^"\\\r\n]|\\[^\r\n])*\\?"?')

# A reason code in stored plans. The size in its name is the memory the phone was sold with.
REASON = "pixel8a-8gb-4b-class-does-not-fit-swap-thrash"


def check(root):
    blocked = pattern(root)
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    seen = set()
    for path in tracked:
        if path.startswith(("results/raw/", "results/trials/")):
            folder = str(Path(path).parent)
            if blocked.search(folder) and folder not in seen:
                seen.add(folder)
                yield folder, 0, "result folder"
    # git does the first pass in C, so even a full checkout stays cheap.
    args = ["git", "grep", "-Ilz", "-i", "-F"]
    for word in sorted({s.split()[0] for s in names(root)}):
        args.extend(["-e", word])
    proc = subprocess.run(args + ["--"], cwd=root, stdout=subprocess.PIPE)
    if proc.returncode not in (0, 1):
        proc.check_returncode()
    for path in proc.stdout.decode().split("\0"):
        if not path:
            continue
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        raw = path.startswith(("results/raw/", "results/trials/"))
        if raw and (".json" in path or ".ndjson" in path):
            if any(blocked.search(identity(r)) for r in records(text)):
                yield path, 1, "record"
                continue
            text = REPLY.sub('""', text)
        summary = path.startswith("results/summary/") and not path.endswith(".md")
        for i, line in enumerate(text.splitlines(), 1):
            if not blocked.search(line):
                continue
            if summary or (raw and path.endswith((".tsv", ".csv"))):
                yield path, i, "result row"
            elif MEASURE.search(line.replace(REASON, "")) and not any(
                    re.search(rule, path) and re.search(context, line) for rule, context, _ in EXCEPTIONS):
                yield path, i, "measurement"


class ReplyFields(unittest.TestCase):
    def test_only_string_replies_are_removed(self):
        phone = names(ROOT)[0]
        blocked = pattern(ROOT)
        for field in ("outputSample", "decodedText", "response"):
            with self.subTest(field=field):
                reply = fr'{{"{field}": "the model said \"{phone}\""'
                self.assertIsNone(blocked.search(REPLY.sub('""', reply + '}')))
                self.assertIsNotNone(blocked.search(REPLY.sub('""', reply + f', "other": "{phone}"}}')))
                self.assertIsNotNone(blocked.search(REPLY.sub('""', f'{{"{field}": {{"other": "{phone}"}}}}')))

    def test_a_cut_reply_ends_at_its_line(self):
        phone = names(ROOT)[0]
        for field in ("outputSample", "decodedText", "response"):
            for cut in ("", "\\"):
                with self.subTest(field=field, cut=cut):
                    following = f'{phone}: "a line of its own"'
                    text = f'"{field}": "{phone} and a cut reply{cut}\n{following}'
                    self.assertEqual(REPLY.sub('""', text).splitlines(), ['""', following])


if __name__ == "__main__":
    if not unittest.main(exit=False).result.wasSuccessful():
        sys.exit(1)
    issues = list(check(ROOT))
    for file, line, kind in issues:
        print(f"{file}:{line}: unpublished device in {kind}")
    print(f"{len(issues)} publication issue(s)")
    sys.exit(bool(issues))
