"""Measurements that could change which readings are green on the page or in bench compare."""
from __future__ import annotations

import collections
import csv
import functools
import json
import re
from fnmatch import fnmatch
from fractions import Fraction
from math import inf
from pathlib import Path
from statistics import median
from typing import NamedTuple, Union

import prompt_clock
import run_flags
from bench_common import of_sessions_that_count


class Effect(NamedTuple):
    kind: str
    low: Fraction
    high: Union[Fraction, float]
    reason: str
    finish: str
    records: str
    alternative: bool = False
    condition: tuple = ()
    scaled: bool = False

    def open_slow_end(self, metric):
        return self.low == 0 if metric.endswith("_tps") else self.high == inf


def exact(value):
    """Use the decimal on record, including at the boundary of the colour width."""
    return Fraction(str(value))


def printed_value(value, digits):
    """Read a displayed decimal exactly for the colour comparison."""
    if value == inf:
        return inf
    digits = digits(float(value)) if callable(digits) else digits
    return exact(round(float(value), digits) or float(value))


def rounded_effects(effects, digits):
    return {key: [e._replace(low=printed_value(e.low, digits), high=printed_value(e.high, digits))
                  for e in group] for key, group in effects.items()}


def supported(shown, effects):
    """Independent corrections share the displayed number, so their ranges form one interval.
    A measured alternative contributes only its own value."""
    ranges = [e for e in effects if not e.alternative]
    low = min([shown, *(e.low for e in ranges)])
    high = max([shown, *(e.high for e in ranges)])
    return ((low, high), *((e.low, e.high) for e in effects if e.alternative and not low <= e.low <= high))


def _reciprocal(value):
    return 1 / value if value else inf


def possible_colours(colours, support, metric, percent):
    """Find the greens that need no note for these readings."""
    if len(support) < 2:
        return {}
    line = 1 + exact(percent) / 100
    quality = support if metric.endswith("_tps") else {
        k: tuple((_reciprocal(high), _reciprocal(low)) for low, high in pieces) for k, pieces in support.items()
    }
    low = {k: min(a for a, _ in pieces) for k, pieces in quality.items()}
    high = {k: max(b for _, b in pieces) for k, pieces in quality.items()}
    return {k: "best" for k, colour in colours.items() if colour == "best"
            and all(high[o] <= line * low[k] for o in quality if o != k)}


def scenarios(values, effects):
    """The displayed conditions and each measured common condition, with their value sets."""
    common = sorted({e.condition for group in effects.values() for e in group if e.condition})
    for target in [(), *common]:
        row = {}
        for k, shown in values.items():
            group = effects.get(k, ())
            own = [e for e in group if not e.condition]
            paired = tuple(dict.fromkeys((e.low, e.high) for e in group if target and e.condition == target))
            row[k] = paired or supported(shown, own)
        yield target, row


def surviving(colours, values, effects, metric, percent):
    kept = dict(colours)
    for _, scenario in scenarios(values, effects):
        kept = possible_colours(kept, scenario, metric, percent)
    return kept


def _finite_witness(domain, percent):
    """Use finite positive readings to explain a loss at an open end."""
    bounds = [v for pieces in domain.values() for ends in pieces for v in ends]
    finite = [v for v in bounds if 0 < v < inf]
    if len(finite) == len(bounds):
        return domain
    margin = 2 * (1 + exact(percent) / 100)
    least, most = min(finite, default=Fraction(1)) / margin, max(finite, default=Fraction(1)) * margin
    return {k: tuple((low or least, most if high == inf else high) for low, high in pieces)
            for k, pieces in domain.items()}


def _losing_values(column, scenario, metric, percent):
    """Give a reading of the scenario where a rival is beyond the green width."""
    scenario = _finite_witness(scenario, percent)
    tps = metric.endswith("_tps")
    line = 1 + exact(percent) / 100
    quality = scenario if tps else {
        k: tuple((_reciprocal(high), _reciprocal(low)) for low, high in pieces) for k, pieces in scenario.items()
    }
    low = {k: min(a for a, _ in pieces) for k, pieces in quality.items()}
    high = {k: max(b for _, b in pieces) for k, pieces in quality.items()}
    rival = max((k for k in low if k != column), key=high.get)
    if high[rival] <= line * low[column]:
        return None
    point = {**low, rival: high[rival]}
    return point if tps else {k: 1 / value for k, value in point.items()}


def _contains(pieces, value):
    return any(lo <= value <= hi for lo, hi in pieces)


def loss_witness(column, values, effects, metric, percent):
    """Prefer one change with all other printed readings fixed, then a proven combination."""
    single, joint = [], []
    for condition, domain in scenarios(values, effects):
        if possible_colours({column: "best"}, domain, metric, percent):
            continue
        for source, shown in values.items():
            applicable = [e for e in effects.get(source, ()) if e.condition == condition or not e.condition]
            for effect in applicable:
                if all(_contains(pieces, values[k]) for k, pieces in domain.items() if k != source):
                    pieces = tuple((max(lo, effect.low), min(hi, effect.high))
                                   for lo, hi in domain[source] if max(lo, effect.low) <= min(hi, effect.high))
                    if pieces:
                        pinned = {k: ((v, v),) for k, v in values.items()}
                        pinned[source] = pieces
                        if point := _losing_values(column, pinned, metric, percent):
                            single.append((source, effect, point))
        point = _losing_values(column, domain, metric, percent)
        if point:
            for source, end in point.items():
                if end != values[source]:
                    joint.extend((source, e, point) for e in effects.get(source, ())
                                 if (not e.condition or e.condition == condition) and e.low <= end <= e.high)
    candidates = single or joint
    return max(candidates, key=lambda w: abs(w[2][w[0]] - values[w[0]]))


FIRST_WORD = "Time the first word."
_NOTE_WORDS = {
    "printed estimate": ("clock estimate", FIRST_WORD),
    "clock ends": ("recorded clock limits", FIRST_WORD),
    "late clock": ("its clock started late", "Time the whole call."),
    "reply clock range": ("recorded reply clock limits", "Time the first and last reply tokens."),
    "passes lost speed": ("earlier passes were faster", "Repeat at steady speed."),
    "reply clock": ("wall-clock reply timing", "Time the reply with both clocks."),
    "seconds outside the clock": ("recorded time outside its clock", "Time the whole call."),
    "measured form": ("same file in a measured form", "Retest with that form."),
    "measured form, another file": ("another file of this model in a measured form", "Retest with that form."),
    "other programs": ("less busy launches", "Retest with the machine to itself."),
    "state": ("measured in another state", "Retest in the same state."),
    "context": ("measured at another context length", "Retest at the same context length."),
    "wording": ("another wording was timed", "Retest with the same wording."),
    "prompt": ("text and repeated tokens were timed", "Retest with the same prompt type."),
    "draw": ("another token draw was timed", "Retest with the same token draw."),
    "cache clearing clock": ("clock included time before prefill", "Retest with the same cache setup."),
    "clock started after setup": ("setup time was measured separately", "Time setup through the first word."),
    "generator setup": ("clock included generator setup", "Time setup through the first word."),
    "measured build or setting": ("another build or setting was timed", "Retest with that build or setting."),
    "measured one-engine launcher": ("one-engine launcher was timed", "Retest with the same launcher."),
    "measured runtime repair": ("a measured runtime repair", "Retest with the repaired runtime."),
    "recorded estimate": ("recorded clock limits", FIRST_WORD),
    "two launches": ("two measured launches", "Count another launch in this set."),
    "direct clock endpoint": ("by another clock of the same runs", "Time the first word."),
    "same-release recorded anchor": ("in another set of runs in the same state", "Run both in turns."),
    "first-token clock": ("by its time to the first word", "Time the first word."),
}


BUILD_KINDS = {"measured build or setting", "measured form", "measured one-engine launcher", "measured runtime repair"}
ANOTHER_FILE = "measured form, another file"      # its size may differ on this file: it only withholds a green that rests on the shown numbers alone
GREEN_NOTE = re.compile(r": (?:no green, because|green by the numbers shown, but) ")


def loss_note(column, source, metric, digits, end, effect, joint=False, shown=None, *, withheld=False):
    reason, settle = _NOTE_WORDS[effect.kind]
    late = effect.kind == "late clock"
    if end is None or (shown is not None and effect.open_slow_end(metric) and column == source):
        settle = "Time the whole call." if late else FIRST_WORD
        why = f"the clock of {source} started late" if late else f"nobody timed {source}'s first word"
        headline = (f"{column}, {_METRIC_WORDS[metric]}: no green, because {why}, "
                    f"so {'with other readings ' * joint}it may be slower than shown. {settle}")
        return headline, headline
    if settle != FIRST_WORD and (effect.high == inf or effect.low == 0):
        settle = f"It takes {effect.finish} to settle it."
    if effect.condition:
        kind, condition = effect.condition
        if kind == "context":
            reason = f"measured at context length {condition}"
        elif kind == "state":
            reason = f"timed {condition}"
        elif kind == "prompt":
            reason = f"timed with {condition}"
    elif effect.kind in {*BUILD_KINDS, ANOTHER_FILE}:
        reason = effect.reason
    unit = "tok/s" if metric.endswith("_tps") else "ms"
    digits = digits(float(end)) if callable(digits) else digits
    number = f"{float(end):,.{digits}f}"
    # A boundary inside an interval can need one more decimal than a table reading.
    if exact(number.replace(",", "")) != end:
        number = f"{float(end):,.6f}".rstrip("0").rstrip(".")
    together = " with other readings" if joint else ""
    lead = "no green, because" if withheld else "green by the numbers shown, but"
    if effect.scaled or effect.kind in BUILD_KINDS:
        number = "an estimated " + number      # worked out with the ratio of another run, not measured here
    headline = (f"{column}, {_METRIC_WORDS[metric]}: {lead} "
                f"{source} could be at {number} {unit}{together} ({reason}). {settle}")
    detail = f"{headline} Records: {effect.records}." if effect.records else headline
    return headline, detail


BOUNDS_TSV = Path(__file__).resolve().parents[1] / "methodology" / "number-bounds.tsv"
DIRECT_BOUNDS_TSV = BOUNDS_TSV.with_name("direct-colour-bounds.tsv")


@functools.cache
def _bounds(path):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as stream:
        out = collections.defaultdict(list)
        for row in csv.DictReader(stream, delimiter="\t"):
            identity = ("machine", "processor", "model", "task", "number", "column", "release")
            key = (*[row[name] for name in identity], Path(row["set of runs"]).name)
            out[key].append(row)
        return out


def _console_setup_windows(text):
    """Pair the engine timing with the wall timing of each successful pass."""
    launches, engine = [], None
    for line in text.splitlines():
        if line.startswith("YARDSTICK_NOTE ortgenai_run "):
            match = re.search(r"\bengine_ttft_ms=([\d.]+)", line)
            engine = _number(match[1]) if match else None
        elif line.startswith("YARDSTICK_RUN_OK "):
            match = re.search(r"\brun=(\d+) cold=([01]).*?\bttft_ms=([\d.]+)", line)
            if match:
                if match[1] == "1":
                    launches.append([])
                if launches:
                    launches[-1].append((match[2] == "1", engine, _number(match[3])))
            engine = None
    return launches


@functools.lru_cache(maxsize=64)
def _setup_limits(path, regime):
    """Absolute medians of both clocks taken on the same recorded passes."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if path.suffix == ".json":
        counted = [r for r in json.loads(text).get("runs", ()) if r.get("run") in (2, 3, 4)]
        launches = [[(False, 1000 * (exact(r["prefillSeconds"]) + exact(r["firstStepSeconds"])),
                      1000 * sum(exact(r[k]) for k in ("prefillSeconds", "firstStepSeconds", "generatorSeconds")))
                     for r in counted if all(k in r for k in ("prefillSeconds", "firstStepSeconds", "generatorSeconds"))]]
    else:
        launches = _console_setup_windows(text)
    windows = [[(engine, wall) for cold, engine, wall in launch
                if not regime or cold == (regime == "cold")] for launch in launches]
    windows = [window for window in windows if window]
    if windows and all(engine and wall for launch in windows for engine, wall in launch):
        return tuple(median(median(pair[i] for pair in launch) for launch in windows) for i in (0, 1))
    return None


def _cache_clock_limits(board, point):
    """Use the engine and wall readings of the same counted first-token passes."""
    records, groups = _pair_index(Path(board.SUMMARY) / "device-runs.csv")
    windows, refs = [], []
    for launch in point.get("launch_records", {}).get("ttft_ms", ()):
        pairs = []
        for source, record in launch:
            key = _source_key(source, record)
            family = records.get(key)
            rows = (r for r in groups.get(family, ()) if _record_key(r) == key)
            found = []
            for r in rows:
                known = r["runtime"].startswith(prompt_clock.AT_THE_FIRST_TOKEN.get(r["platform"], ()))
                first = _number(r.get("ttft_ms"))
                count, speed = (_number(r.get(k)) for k in ("prompt_tokens", "prefill_tps"))
                if known and first and count and speed and r.get("ttft_clock") == prompt_clock.FIRST_TEXT:
                    found.append((1000 * count / speed, first))
                    refs.append((source, record))
            if not found:
                return None
            pairs.extend(found)
        if pairs:
            windows.append(pairs)
    if windows:
        return [median(median(pair[i] for pair in launch) for launch in windows) for i in (0, 1)], _record_paths(refs)
    return None


def _stored_bounds(board, plat, task, where, column, a, metric, value, arm=""):
    model = board.fastest_forms.one_model(board._form_model(a))
    run_set = Path(a.get("campaign") or "").name
    key = a.get("device", ""), where, model, task, metric, str(column), a.get("engine", ""), run_set
    for row in _bounds(BOUNDS_TSV).get(key, ()):
        if row["effect"].startswith("measured") and not _stored_trial_matches(board, plat, task, arm, a, row):
            continue
        kind = row["kind"]
        records = row["records"]
        if row["effect"] == "cache clearing clock":
            if not (clock := _cache_clock_limits(board, a)):
                continue
            ends, records = clock
            low, high = min(value, *ends), max(value, *ends)
        elif row["effect"] in ("generator setup", "clock started after setup"):
            path = Path(board.SUMMARY).parents[1] / row["records"]
            ends = _setup_limits(path, a.get("prefill_regime") or "")
            if not ends:
                continue
            low, high = min(value, *ends), max(value, *ends)
        else:
            low, high = (exact(row[name]) * value for name in ("low ratio", "high ratio"))
        if kind == "alternative":
            endpoint = low if low != value else high
            low = high = endpoint
        yield Effect(row["effect"], low, high, row["why"], row["settle with"], records, kind == "alternative")
    for row in _bounds(DIRECT_BOUNDS_TSV).get(key, ()):
        if _same_content(a, row) and (endpoint := _number(row["value"])):
            yield Effect(row["effect"], endpoint, endpoint, row["why"], row["settle with"], row["records"], True)


def _stored_trial_matches(board, plat, task, arm, point, bound):
    records = bound["records"].split(", ")
    for folder, release, _, _, files in _PHONE_FORM_TRIALS.values():
        if folder in records:
            return point.get("device") == "SM-S942Q" and point.get("engine") == release and any(
                _same_content(point, file) for file in files)
    anchor = Path(point.get("campaign") or "").name
    other_sets = {Path(source).name for source in records} - {anchor}
    for trial in _trial_rows(Path(board.SUMMARY) / "device-runs.csv").get((plat, point.get("device"), task), ()):
        if (Path(trial["campaign"]).name in other_sets
                and trial["runtime"] == arm
                and _same_content(point, trial) and board._counts(trial)
                and (bound["effect"] != "measured one-engine launcher" or trial["engine_version"] == point.get("engine"))):
            return True
    return False


def _number(value):
    try:
        return exact(value) if value is not None else None
    except (ValueError, TypeError):
        return None


def _record_paths(records):
    paths = set()
    for source, record in records:
        if source:
            local, _ = _source_key(source, record)
            path = "results/" + local if local.startswith(("raw/", "trials/", "summary/")) else source
            paths.add(path + ("#" + str(record) if record else ""))
    return ", ".join(sorted(paths))


_METRIC_WORDS = {
    "prefill_tps": "prompt speed", "decode_tps": "reply speed", "ttft_ms": "time to the first word"
}


def _same_content(left, right):
    hashes = [r.get("model_sha256") for r in (left, right)]
    if all(hashes):
        return hashes[0].lower() == hashes[1].lower()
    return bool(left.get("model_id")) and all(
        (left.get(field) or "") == (right.get(field) or "") for field in ("model_id", "model_file"))


_GMEM_TRIAL = "results/trials/2026-12-24-llama.cpp-fa-gmem-s26-gpu"
_CPU_BUILD_TRIAL = "results/trials/2026-12-23-llama.cpp-files-s26-cpu"
_GPU_BUILD_TRIAL = "results/trials/2026-12-23-llama.cpp-builds-s26-gpu"
# Each trial's README identifies the file used by both settings.
_GMEM_FILES = (
    {"model_id": "unsloth/gemma-4-E2B-it-GGUF", "model_file": "gemma-4-E2B-it-Q4_K_M.gguf",
     "model_sha256": "740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8"},
    {"model_id": "unsloth/Qwen3-0.6B-GGUF", "model_file": "Qwen3-0.6B-Q4_K_M.gguf",
     "model_sha256": "ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a"},
)
_S26_CPU_FILES = _GMEM_FILES
_S26_GPU_FILES = (
    _GMEM_FILES[0],
    {"model_id": "unsloth/Qwen3-1.7B-GGUF", "model_file": "Qwen3-1.7B-Q4_K_M.gguf",
     "model_sha256": "b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897"},
    {"model_id": "unsloth/Qwen3-4B-GGUF", "model_file": "Qwen3-4B-Q4_K_M.gguf",
     "model_sha256": "f6f851777709861056efcdad3af01da38b31223a3ba26e61a4f8bf3a2195813a"},
)
_PHONE_FORM_TRIALS = {
    "android-gpu-llama.cpp-on-chip": (_GMEM_TRIAL, "b13642-snapdragon", "P", "G", _GMEM_FILES),
    "android-s26-cpu-llama.cpp": (_CPU_BUILD_TRIAL, "b13368", "A", "C", _S26_CPU_FILES),
    "android-gpu-llama.cpp": (_GPU_BUILD_TRIAL, "b11469-snapdragon", "A", "C", _S26_GPU_FILES),
}


@functools.lru_cache(maxsize=12)
def _launches(path):
    if not path.is_file():
        return ()
    with path.open(encoding="utf-8", newline="") as stream:
        return tuple(csv.DictReader(stream, delimiter="\t"))


def _phone_trial(board, candidate, shown, point, metric):
    folder, release, baseline, alternative, files = _PHONE_FORM_TRIALS[candidate]
    if (point.get("device"), shown["engine_version"]) != ("SM-S942Q", release):
        return None
    column = {"prefill_tps": "prompt_tok_s", "decode_tps": "reply_tok_s"}.get(metric)
    if not column or not any(_same_content(point, file) for file in files):
        return None
    source = folder + "/launches.tsv"
    runs = collections.defaultdict(list)
    for trial in _launches(Path(board.SUMMARY).parents[1] / source):
        if (trial["task"] == shown["task"]
                and board.fastest_forms.one_model(trial["model"]) == board.fastest_forms.one_model(shown["model"])
                and (rate := _number(trial[column]))):
            runs[trial["setting"]].append(rate)
    if not runs[baseline] or not runs[alternative]:
        return None
    # The CPU trial reports that its 1K replies were unstable on the general build.
    if candidate == "android-s26-cpu-llama.cpp" and metric == "decode_tps" and shown["task"] != "short-chat":
        return None
    return median(runs[alternative]) / median(runs[baseline]), source


@functools.lru_cache(maxsize=2)
def _trial_rows(path):
    groups = collections.defaultdict(list)
    if path.exists():
        with path.open(encoding="utf-8", newline="") as stream:
            for row in of_sessions_that_count(csv.DictReader(stream)):
                groups[row["platform"], row["device"], row["task"]].append(row)
    return groups


def _form_gain(board, candidate, shown, point, metric, gain, packaged):
    if candidate["id"] in _PHONE_FORM_TRIALS:
        return _phone_trial(board, candidate["id"], shown, point, metric)

    sources = candidate["source"].split("; ")
    paths = [source.removeprefix("results/") for source in sources if source.startswith("results/raw/")]
    all_summary = "results/summary/device-runs.csv" in sources
    if not (all_summary or paths):
        return None
    platform, processor, _ = shown["place"]
    readings = collections.defaultdict(list)
    for trial in _trial_rows(Path(board.SUMMARY) / "device-runs.csv").get(
            (platform, point.get("device"), shown["task"]), ()):
        if (board.place(platform, trial["runtime"]) != processor
                or not _same_content(point, trial) or not board._counts(trial) or trial.get("session_rejected")):
            continue
        source, _ = _record_key(trial)
        if not all_summary and not any(fnmatch(source, path + "/*") for path in paths):
            continue
        changed = board.fastest_forms.fits(candidate["shows"], trial)
        if not changed and (trial["runtime"] != shown["runtime"] or trial["engine_version"] != point.get("engine")):
            continue
        if not changed and packaged and board.of_package(trial):
            continue
        if changed and board.runtime_name(trial["runtime"]) != board.runtime_name(shown["runtime"]):
            continue
        if board.pass_state(trial) != board.headline_state(platform, shown["task"], point):
            continue
        if read := _read_pass(board, trial, metric):
            key = (trial["context_tokens"], trial["prompt_version"], trial.get("ttft_clock"))
            readings[key].append((changed, trial["campaign"], read, source))
    for matches in readings.values():
        unchanged, changed = (collections.defaultdict(list), collections.defaultdict(list))
        for other, campaign, value, source in matches:
            (changed if other else unchanged)[campaign].append((value, source))
        pairs = [(median(x for x, _ in base), median(x for x, _ in alt), base + alt)
                 for base in unchanged.values() for alt in changed.values()]
        if not pairs:
            continue
        # Use a recorded pair with the ratio closest to the published figure.
        direction = 1 if metric.endswith("_tps") else -1
        ratios = [(abs((alt / base) ** direction - exact(gain)), (alt / base) ** direction, records)
                  for base, alt, records in pairs]
        _, ratio, records = min(ratios, key=lambda item: item[0])
        if ratio > 1:
            return ratio, ", ".join("results/" + source for source in sorted({source for _, source in records}))
    return None


def _project_first_token(effect, tokens, shown_ms=None, shown_rate=None):
    """The other reading of the same clock, with the same condition and records."""
    def rate(ms):
        if not effect.alternative and ms == shown_ms and shown_rate:
            return shown_rate
        return 1000 * tokens * _reciprocal(ms)

    ends = rate(effect.high), rate(effect.low)
    kind = effect.kind if effect.kind in {*BUILD_KINDS, ANOTHER_FILE, "late clock"} else "first-token clock"
    return effect._replace(kind=kind, low=min(ends), high=max(ends))


@functools.lru_cache(maxsize=256)
def _session(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _anchors(board, plat, task, line, effects):
    """Use a campaign's admitted companion anchor, with the same counted state."""
    summary = Path(board.SUMMARY) / "device-runs.csv"
    for column, (_, a) in line.items():
        name = Path(a.get("campaign") or "").name
        if not name or a.get("own_run"):
            continue
        root = summary.parents[2]
        campaign = f"results/raw/{name}"
        session = _session(root / campaign / "SESSION.json")
        anchor = session.get("anchor_phase") or ""
        if not anchor.startswith("results/raw/"):
            continue
        recorded = _session(root / anchor / "SESSION.json")
        if not recorded.get("admitted") or recorded.get("phase") != "anchor":
            continue
        records, groups = _pair_index(summary)
        keys = {_source_key(*r) for r in a.get("records", ())}
        for family in {records[k] for k in keys if k in records}:
            rows = groups[family]
            bases = [r for r in rows if _record_key(r) in keys
                     and board.pass_state(r) == board.headline_state(plat, task, a)]
            passes = [r for r in rows if (r.get("campaign") == anchor
                      and any(_anchor_matches(board, r, base) for base in bases)
                      and _within_reply_budget(board, task, r.get("gen_tokens"))
                      and _read_pass(board, r, "decode_tps"))]
            if passes:
                end = median(_read_pass(board, r, "decode_tps") for r in passes)
                refs = _record_paths([(r["source"], r.get("source_record")) for r in [*bases, *passes]])
                effects[column].append(Effect("same-release recorded anchor", end, end,
                                             "a matched anchor was timed", "repeat the matched runs",
                                             f"{refs}, {campaign}/SESSION.json, {anchor}/SESSION.json", True))


def _anchor_matches(board, other, base):
    fields = (*_PAIR_FIELDS, "context_tokens", "prompt_version", "harness_stamp",
              "prompt_tokens", "gen_tokens", "ttft_clock", "run_settings", "cold_run")
    return (not any(r.get("session_rejected") or _clock_capped(r) or not board._counts(r) for r in (other, base))
            and all((other.get(k) or "") == (base.get(k) or "") for k in fields)
            and board.pass_state(other) == board.pass_state(base)
            and board.of_package(other) == board.of_package(base)
            and _same_content(other, base))


def _fast_first_token(board, point):
    """The fastest recorded first-token clock in the same set of passes."""
    records, groups = _pair_index(Path(board.SUMMARY) / "device-runs.csv")
    keys = {_source_key(*record) for record in point["records"]}
    fastest = []
    campaign = Path(point.get("campaign") or "").name
    for family in {records[k] for k in keys if k in records}:
        rows = groups[family]
        bases = [r for r in rows if _record_key(r) in keys]
        for r in rows:
            if (Path(r.get("campaign") or "").name != campaign or r.get("ttft_clock") != prompt_clock.FIRST_TEXT
                    or not board._counts(r) or _clock_capped(r) or r.get("session_rejected")):
                continue
            if (time := _number(r.get("ttft_ms"))) and (r in bases or any(
                    _same_except(board, r, base, _conditions(board, r), "state") for base in bases)):
                fastest.append((time, r["source"], r.get("source_record")))
    if fastest:
        time, source, record = min(fastest)
        return time, _record_paths([(source, record)])
    return None


def _clock_range(board, point, metric, ordered, printed):
    if metric == "ttft_ms" and (ends := point.get("ttft_open")):
        return min(exact(ends[0]), printed), inf
    if metric == "prefill_tps" and (ends := point.get("prefill_open")):
        return Fraction(0), max(exact(ends[1]), printed)
    if ordered is None or metric != "prefill_tps" and not (metric == "ttft_ms" and point.get("ttft_ends")):
        return None
    clock = board.clock_ends(point, metric, (ordered, None))
    if not clock or any(end is None for end in clock):
        return None
    slow, fast = (end[0] for end in clock)
    if slow is None and fast is not None:
        if metric == "ttft_ms":
            return min(exact(fast), printed), inf
        return Fraction(0), max(exact(fast), printed)
    if slow is not None and fast is not None and slow != fast:
        ends = [printed, exact(slow), exact(fast)]
        return min(ends), max(ends)
    return None


def _within_reply_budget(board, task, tokens):
    count = _number(tokens)
    if count is None:
        return True
    limit = board._budgets().get(task)
    if limit is None and task.startswith(board.PROTOCOL_TASK_PREFIX):
        length = task.removeprefix(board.PROTOCOL_TASK_PREFIX).partition("x")[2]
        limit = int(length) if length.isdigit() else None
    return limit is None or count <= limit


def _reply_clock_range(board, task, point, printed):
    if not _within_reply_budget(board, task, point.get("gen_tokens_most")):
        return None
    ends = point.get("reply_bounds")
    if ends and all(ends) and ends[0] != ends[1]:
        limits = [printed, *(exact(end) for end in ends)]
        return min(limits), max(limits)
    return None


def collect(board, plat, task, where, line, values, metric, spans):
    """Collect measured effects and each number's own doubts. Differences wait until we know which greens survive."""
    effects, doubts = collections.defaultdict(list), collections.defaultdict(list)
    for k, one in line.items():
        arm, a = one
        value = values[k]
        source = _record_paths(a["records"])
        shown = _number(board.ordered_number(plat, task, one, metric))

        def add(kind, lo, hi, why, finish, records=source, alternative=False, condition=(), scaled=False):
            lo, hi = _number(lo), inf if hi == inf else _number(hi)
            if lo is not None and hi is not None and min(lo, hi) >= 0 and (lo != value or hi != value):
                effects[k].append(Effect(kind, min(lo, hi), max(lo, hi), why, finish, records, alternative, condition, scaled))

        late = metric == "ttft_ms" and any(w.startswith(prompt_clock.NO_START) for w in a.get("ttft_words", ()))
        if span := spans.get(k):
            low, high = map(_number, span)
            if metric == "prefill_tps" and low is None and high is not None:
                low = 0
            if metric == "ttft_ms" and high is None and low is not None:
                high = inf
            add("late clock" if late else "printed estimate", min(low or 0, value) if low is not None else value,
                max(high, value) if high is not None else value,
                "the printed estimate has a range", "a run that times the first word")

        ends = _clock_range(board, a, metric, shown, value)
        if ends and not any((e.low, e.high) == ends for e in effects[k]):
            add("clock ends", *ends, "the recorded clocks allow a different time", "a run that times the first word")
        if shown and shown > 0:
            if metric == "decode_tps" and (reply := _reply_clock_range(board, task, a, value)):
                add("reply clock range", *reply, "the reply clock has a recorded range", "a run that times the whole reply")
            fall = a.get("fall", {}).get(metric, 1)
            if slowed := a.get("slowed", {}).get(metric):
                fall = max(fall, slowed[1][0])
            if fall > 1 and not (metric == "prefill_tps" and a.get("shared_first_token_tokens")):
                better = value * exact(fall) if metric.endswith("_tps") else value / exact(fall)
                records = source
                if metric == "ttft_ms" and a.get("shared_first_token_tokens") and (reading := _fast_first_token(board, a)):
                    better, endpoint = reading
                    records = ", ".join(filter(None, dict.fromkeys((source, endpoint))))
                add("passes lost speed", value, better, "its own earlier passes were faster", "a run that holds its speed", records)
            if (metric == "decode_tps" and a.get("wall_reply") and not task.startswith(board.PROTOCOL_TASK_PREFIX)
                    and _within_reply_budget(board, task, a.get("gen_tokens_most"))):
                wall = exact(a["wall_reply"])
                if max(wall, value) > exact(board.CLOCKS_APART) * min(wall, value):
                    add("reply clock", wall, wall, "its wall clock gives a different reply speed", "a run with the reply timed by both clocks",
                        alternative=True)
            clock_unfit = board._second_clock(task, tuple(a["records"]))[0]
            if metric in clock_unfit and not (metric == "prefill_tps" and a.get("request_timed")):
                rests = [max(0, rest) for _, _, _, rest in board._call_times(task, a["records"]) if rest is not None]
                if rests and (rest := median(rests)):
                    charged = board._charged(float(value), a, metric, rest)
                    add("seconds outside the clock", value, charged, "its call took longer than the time on its own clock",
                        "a run that times the whole call")

        row, lines = board.form_row(plat, task, arm, a)
        answer = board.form_answer(plat, task, one, metric)
        form_answers = board.form_answers
        fast = board.fastest_forms
        # Use each measured form by itself. The order answer may join factors
        # or use a size borrowed from another model. Neither affects a colour.
        measured = set()
        for candidate in fast.for_device(row, lines):
            if candidate["status"] not in ("fastest", "open", "file"):
                continue
            if candidate.get("package", "-") != "-":
                gain, own = form_answers.package_size(row, [candidate], metric)
                if not own:
                    continue
            else:
                already = (fast.in_form(candidate, row) if candidate["status"] == "fastest"
                           else candidate["shows"] and fast.fits(candidate["shows"], row))
                if already or not form_answers.measured(candidate, row, metric):
                    continue
                if candidate["status"] == "file" and form_answers.width(row) != candidate["form"][0]:
                    continue
                gain = fast.factors(candidate, row).get(metric)
            if not gain or gain <= 0:
                continue
            name = candidate.get("name") or candidate["form"]
            trial = _form_gain(board, candidate, row, a, metric, gain, candidate.get("package", "-") != "-")
            if not trial:
                doubts[k].append(f"The effect of {name} on this file was not measured here")
                other = value * exact(gain) if metric.endswith("_tps") else value / exact(gain)
                add(ANOTHER_FILE, other, other, f"{name}, measured here with this model but not with this file",
                    "a run with that form", "", alternative=True, scaled=True)
                continue
            ratio, witness = trial
            measured.add(candidate["id"])
            other = value * ratio if metric.endswith("_tps") else value / ratio
            add("measured form", other, other, f"using {name}",
                "a run with that form", witness, alternative=True)
        for note in answer.notes:
            if note.line["id"] not in measured:
                doubts[k].append(note.says or f"The effect of {note.name} on this number was not measured here")
        for words in a.get("open", {}).get(metric, {}).get("words", ()):
            doubts[k].append(words)
        if untried := board._untried_file(plat, arm, a):
            doubts[k].append(untried)
        for why, *_ in board.held_back(plat, task, one, metric):
            doubts[k].append(why)
        for reason in (board.gpu_shared(plat, arm, a), board._disturbed(plat, arm, a),
                       board._out_of_reach(a), board._older(plat, arm, a)):
            if reason:
                doubts[k].append(reason)
        # A load from the list of programs cannot move a colour against a whole-machine reading.
        alike = all(not board.unlike_loads(a, b) for _, b in line.values())
        if alike and "pass_limits" in a and (cost := board.beside_cost(plat, one, metric)):
            factor = 1 + exact(cost) / 100
            best = value / factor if metric == "ttft_ms" else value * factor
            add("other programs", value, best, "the losses measured at these loads allow a better reading",
                "a run with the machine to itself", scaled=True)
        elif alike and (found := a.get("few_beside", {}).get(metric)):
            best = max(found["ends"][:2]) if metric.endswith("_tps") else min(found["ends"][:2])
            if (best > value if metric.endswith("_tps") else 0 < best < value):
                add("other programs", value, best, "its own less busy launches allow a better reading",
                    "a run with the machine to itself")
        effects[k].extend(_stored_bounds(board, plat, task, where, k, a, metric, value, arm))
    _paired(board, plat, task, line, values, metric, effects)
    if metric == "prefill_tps":
        shared = {k: tokens for k, (_, a) in line.items()
                  if (tokens := a.get("shared_first_token_tokens")) and a.get("ttft")}
        if shared:
            times = {k: exact(a["ttft"]) for k, (_, a) in line.items() if a.get("ttft")}
            measured, _ = collect(board, plat, task, where, {k: line[k] for k in times}, times, "ttft_ms", {})
            for k, tokens in shared.items():
                effects[k].extend(_project_first_token(e, tokens, times[k], values[k]) for e in measured.get(k, ()))
    elif metric == "decode_tps":
        _anchors(board, plat, task, line, effects)
        for k, one in line.items():
            if board._second_pass_effect(plat, one, metric) != 1:
                doubts[k].append("The second pass alone supplied this number")
    return effects, doubts


def pair_doubts(board, plat, task, line, metric, effects, green):
    """Yield the number concerned and the difference, in both directions where it applies to both."""
    for k, one in line.items():
        for o, other in line.items():
            if k == o or (k not in green and o not in green):
                continue
            for why, mine, theirs in board.unlike(plat, task, one, other, metric):
                if mine != theirs and why.startswith(("the context length", "not the same context length",
                                                       "not timed in the same state", "not the same wording",
                                                       "the prompt had not", "the first token was not timed")):
                    yield k, why
            if board._warmer_by(plat, one, other):
                yield k, "The runs started warmer here and the cost for this number is unknown"
            if board._heat_effect(plat, one, other) != 1:
                yield k, "The runs did not take turns and the cost of heat for this number is unknown"
            if board._hidden_tag_ms(plat, task, one, other, metric):
                yield k, "The first text may follow an unrecorded token"
            if one[1].get("sampler") and not other[1].get("sampler") and not any(e.kind == "draw" for e in effects.get(k, ())):
                yield k, "Tokens were drawn at random and the cost for this number is unknown"
            if board.prompt_allowance(plat, task, one, other, metric):
                yield k, "A repeated token stood in for text"


def _source_key(source, record):
    _, marker, local = source.rpartition("/results/")
    return (local if marker else source.removeprefix("results/")), record


def _record_key(r):
    return _source_key(r.get("source") or "", r.get("source_record") or "")


_PAIR_FIELDS = (
    "device", "platform", "runtime", "task",
    "engine_version", "engine_artifact", "cpu_mask", "cpu_threads", "cpu_library",
    "os_version", "os_build",
)


@functools.lru_cache(maxsize=2)
def _pair_index(path):
    by_record, groups = {}, collections.defaultdict(list)
    if path.exists():
        with path.open(encoding="utf-8", newline="") as stream:
            for r in of_sessions_that_count(csv.DictReader(stream)):
                key = tuple(r.get(field) or "" for field in _PAIR_FIELDS)
                groups[key].append(r)
                by_record[_record_key(r)] = key
    return by_record, groups


def _conditions(board, r):
    sampler = board.widths.sampler_of(r)
    native = (r.get("task") or "").startswith(board.PROTOCOL_TASK_PREFIX)
    repeats = board._engine(r.get("runtime") or "") == "litert-lm" and not board.text_prompt(r)
    return {
        "state": board.pass_state(r),
        "context": r.get("context_tokens") or "",
        "wording": r.get("prompt_version") or "",
        "prompt": ("repeated token" if repeats else "text") if native else "",
        "draw": "file" if sampler == "file" else "top1",
    }


_PAIR_WORDS = {
    "state": ("the same work was timed in another state", "a run in the same state"),
    "context": ("the same work was timed at another context length", "a run with the same context length"),
    "wording": ("another wording was timed here", "a run with the same prompt"),
    "prompt": ("a text and a repeated token were both timed here", "a run with the same kind of prompt"),
    "draw": ("the same work was timed with a different token draw", "a run that chooses tokens the same way"),
}


def _row_conditions(board, plat, task, one):
    arm, a = one
    return {
        "state": board.headline_state(plat, task, a),
        "context": str(board._runs_longer(plat, one) or board._asked_length(a) or ""),
        "wording": a["wordings"][0] if len(a["wordings"]) == 1 else "",
        "prompt": ("text" if board._engine(arm) != "litert-lm" or board.reads_text(a) else "repeated token")
                  if task.startswith(board.PROTOCOL_TASK_PREFIX) else "",
        "draw": "file" if a.get("sampler") else "top1",
    }


def _paired(board, plat, task, line, values, metric, effects):
    """Match the baseline records, then use pairs that changed one condition.
    The widths table pools these measurements over models and adds room for
    orders. Here each measured destination is one attainable value."""
    conditions = {k: _row_conditions(board, plat, task, one) for k, one in line.items()}
    for k, (arm, a) in line.items():
        own = conditions[k]
        targets = {dim: {cond[dim] for cond in conditions.values()} - {"", own[dim]}
                   for dim in _PAIR_WORDS if own[dim]}
        if (not any(targets.values()) or not any(source for source, _ in a["records"]) or a.get("own_run")
                or (metric == "prefill_tps" and a.get("shared_first_token_tokens"))):
            continue
        by_record, groups = _pair_index(Path(board.SUMMARY) / "device-runs.csv")
        printed = {_source_key(*record) for record in a["records"]}
        keys = {by_record[record] for record in printed if record in by_record}
        for key in sorted(keys):
            family = groups[key]
            bases = [r for r in family if _record_key(r) in printed]
            changes = collections.defaultdict(list)
            matched = collections.defaultdict(list)
            for r in family:
                how = _conditions(board, r)
                for dim, acceptable in targets.items():
                    if how[dim] not in acceptable or dim == "draw" and not a.get("sampler"):
                        continue
                    same = [base for base in bases if _conditions(board, base)[dim] == own[dim]
                            and _same_except(board, r, base, how, dim)]
                    if same:
                        group = dim, how[dim], r["campaign"]
                        changes[group].append(r)
                        matched[group].extend(same)
            for (dim, target, campaign), runs in changes.items():
                reads = [_read_pass(board, r, metric) for r in runs]
                if not all(reads):
                    continue
                other = median(reads)
                value = values[k]
                if dim == "draw" and (other < value if metric.endswith("_tps") else other > value):
                    continue
                if dim == "prompt" and metric in ("prefill_tps", "ttft_ms") and board.one_token_prompt(task, arm, a, metric):
                    continue
                why, finish = _PAIR_WORDS[dim]
                records = _record_paths([(r["source"], r.get("source_record")) for r in
                                         [*matched[dim, target, campaign], *runs]])
                condition = () if dim == "draw" else (dim, target)
                effects[k].append(Effect(dim, other, other, why, finish, records, True, condition))


def _clock_capped(row):
    return str(row.get("cpu_capped") or "").lower() == "true" or any(
        flag.startswith(("cpu-capped", "clock-not-back-at-start", "second-program-clock-"))
        for flag in run_flags.row_flags(row))


def _same_except(board, other, base, how, dim):
    if (other.get("session_rejected") or base.get("session_rejected")
            or not _same_content(other, base) or _clock_capped(other) or _clock_capped(base)
            or any((other.get(field) or "") != (base.get(field) or "") for field in _PAIR_FIELDS)
            or board.of_package(other) != board.of_package(base)
            or not board._counts(other) or not board._counts(base)):
        return False
    mine = _conditions(board, base)
    if how[dim] == mine[dim] or any(how[k] != value for k, value in mine.items() if k != dim):
        return False
    if tuple(other.get(k) for k in ("gen_tokens", "ttft_clock")) != tuple(base.get(k) for k in ("gen_tokens", "ttft_clock")):
        return False
    if dim not in ("wording", "prompt") and other.get("prompt_tokens") != base.get("prompt_tokens"):
        return False
    stamps = [r.get("harness_stamp") or "" for r in (other, base)]
    if dim == "draw":
        if (board.widths.sampler_of(base), board.widths.sampler_of(other)) != ("file", "top1"):
            return False
        stamps = [s.replace("+litert-top1", "").replace("+litert-file-sampler", "") for s in stamps]
    if dim == "prompt":
        stamps = [s.replace(board.TEXT_PROMPT, "") for s in stamps]
    return (stamps[0] == stamps[1] and board.widths._settings(other, both=dim == "draw")
            == board.widths._settings(base, both=dim == "draw"))


def _read_pass(board, row, metric):
    if metric == "prefill_tps":
        speed = board.prompt_speed(row)
        value = speed.value if speed else None
    elif metric == "ttft_ms":
        value = prompt_clock.as_reported([row])[0].get(metric)
    else:
        value = row.get("reply_tps") or row.get(metric)
    return _number(value)
