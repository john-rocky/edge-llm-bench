"""Small console fixtures for testing the reader without the Android runner."""
import re
import sys, unittest.mock        # a helper of tests, not a test: scripts/every_test_runs.py asks for no line of it
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace


patch = unittest.mock.patch
RE_BENCHMARK_INFO = re.compile(r'^.*BenchmarkInfo:', re.M)
RE_AGGREGATED_BENCHMARK_INFO = re.compile(r'^.*Aggregated BenchmarkInfo', re.M)
LINE_CREATING = 'Creating conversation'
LINE_RUNNING = 'Running single-turn conversation'
RE_GLOG_TIME = re.compile(r'^[IWEF]\d{4} \d\d:\d\d:(\d+\.\d+)')
RE_DURATION_PART = re.compile(r'(\d+(?:\.\d+)?)(ms|us|ns|h|m|s)')
RE_PREFILL_TIME = re.compile(r'Prefill Turn 1: Processed \d+ tokens in (\S+) duration')
RE_DECODE_TIME = re.compile(r'Decode Turn 1: Processed \d+ tokens in (\S+) duration')
RE_LATER_PREFILL_TIME = re.compile(r'Prefill Turn (?:[2-9]|\d\d+): Processed \d+ tokens in (\S+) duration')
RE_PREFILL_TOKENS = RE_DECODE_TOKENS = re.compile(r'Processed (\d+) tokens')
RE_PREFILL_TURN1 = re.compile(r'Prefill Turn 1: Processed (\d+) tokens .*\s+Prefill Speed: ([\d.]+)')
RE_DECODE_TURN1 = re.compile(r'Decode Turn 1: .*\s+Decode Speed: ([\d.]+)')


def cut_aggregated(text):
    return RE_AGGREGATED_BENCHMARK_INFO.split(text)[0]


def litert_first_steps(text):
    """The test console prints the first token relative to engine creation."""
    found = []
    engine = opened = start = end = first = None
    for line in cut_aggregated(text).splitlines():
        if match := RE_GLOG_TIME.match(line):
            ms = Fraction(match[1]) * 1000
            if 'Creating engine' in line:
                engine = ms
            elif LINE_CREATING in line:
                opened = ms
            elif LINE_RUNNING in line:
                start = ms
        if 'BenchmarkInfo:' in line:
            end = ms if match else None
            first = None
            found.append({})
            if opened and start:
                found[-1]['conversationMS'] = float(start - opened)
        elif engine and start and (m := re.search(r'Init to first token: ([\d.]+) s', line)):
            first = engine + Fraction(m[1]) * 1000
        elif found and first and (m := RE_PREFILL_TIME.search(line)):
            step = first - start - Fraction(m[1][:-2])
            if step > 0:
                found[-1]['firstStepMS'] = float(step)
        elif found and 'firstStepMS' in found[-1] and end and (m := RE_DECODE_TIME.search(line)):
            overlap = first - end + Fraction(m[1][:-2])
            found[-1]['firstStepInReplyMS'] = float(max(0, min(step, overlap)))
    return found


def unused(*args, **kwargs):
    raise AssertionError('unexpected legacy parser call')


def is_llama_bench_record(d):
    return False


def rss_after_load_mb(*args):
    return None


RE_YNNPACK_OP = RE_CHINESE = RE_LLAMA_BRACKET = RE_LLAMA_LOG = RE_ORTGENAI_OUTPUT = re.compile('(?!)')
llama_timings = llama_bench_counted = _work_window = litert_replies = litert_reply = unused
llama_cli_reply = parse_llama_two_pass = text_integrity = unused
WRONG_LANGUAGE = 'language'


def setUpModule():
    """Only supply missing inputs. Use the actual adapters, summary and prompt clocks."""
    root = Path(__file__).resolve().parents[2]
    fixtures = {}
    if not (root / "android/bench/parsers.py").is_file() and "parsers" not in sys.modules:
        fixtures["parsers"] = sys.modules[__name__]
    if not (root / "android/bench/device_probe.py").is_file() and "device_probe" not in sys.modules:
        fixtures["device_probe"] = SimpleNamespace(THERMAL_NAMES={})
    if fixtures:
        modules = patch.dict(sys.modules, fixtures)
        modules.start()
        unittest.addModuleCleanup(modules.stop)
    if not (root / "ops/autopilot/regression-watch.json").is_file():
        watch = patch("next.read.way.watch.load_definitions", return_value={"stand_in": {}})
        watch.start()
        unittest.addModuleCleanup(watch.stop)
    if not (root / "ops/dashboard-v1/schedule.json").is_file():
        orders = patch("next.read.measure.say")
        orders.start()
        unittest.addModuleCleanup(orders.stop)
    # Some checkouts include the older readers without their auxiliary tables.
    if (root / "scripts/build_summary.py").is_file():
        auxiliary_tables(root)


def auxiliary_tables(root):
    import json
    from next.read.measure import Public
    tables = {}
    if not (root / "prompts/text/budgets.tsv").is_file():
        tasks = (root / "next/lists/tasks.jsonl").read_text().splitlines()
        tables["build_summary._reply_limits"] = {t["id"]: t["tokens"] for t in map(json.loads, tasks)}
    if not (root / "models/tracked-models.json").is_file():
        tables["render_leaderboard._tracked_models"] = []
    if not (root / "devices/other-programs.tsv").is_file():
        tables["render_leaderboard.cores_beside"] = 1
    if tables:
        Public(root / "results/raw")
    for name, result in tables.items():
        replacement = patch(name, return_value=result)
        replacement.start()
        unittest.addModuleCleanup(replacement.stop)
