#!/usr/bin/env python3
"""check_against: do these numbers agree with another set? (docs/check-against.md)

  ./bench check-against their.csv                        # against results/summary/device-runs.csv
  ./bench check-against their.csv --map my-map.json      # the file says which column holds what
  ./bench check-against bench.json --set device="Pixel 8a"      # llama-bench -o json names no device
  ./bench check-against their.csv --their-version v0.21.0 --their-run second   # what is the same for all their rows
  ./bench check-against their.csv --known known.json --csv out.csv --html out.html
  ./bench check-against their.csv --table                # both numbers side by side, only where the conditions are equal

A row of theirs goes with the row of ours whose conditions are nearest, then the newest, never with the one whose numbers
are nearest. The two are compared when the conditions of docs/check-against.md are known and the same. Then each number gets one word:
  agree   ours lies within the tolerance of theirs (--tolerance, 5 %)
  close   it does not, but theirs lies between the lowest and the highest of our own repeated runs
  differ  neither

A row with a condition that differs, or that one side does not give, gets no word. Both numbers stand there with the first
such condition: a fact about the two rows, in a fixed order, and no finding about the cause.

Exit code: 0 at least one number agrees and none differs, 1 something differs that is not in --known, 3 nothing to compare
(no row under the same conditions, or every compared number is in the list of known differences), 2 a file could not be read (or --need-all and a row of
theirs was not compared). An error of this program is 2 too, never 1.

Which runs of a device-runs.csv count, when two numbers agree and which clock limits are alike is decided in
render_leaderboard.py (why_not_counted, agreement, ceilings_alike).
"""
import argparse
import concurrent.futures
import csv
import datetime
import difflib
import fnmatch
import functools
import glob
import html
import io
import json
import math
import os
import re
import statistics
import sys
import traceback
from collections import Counter, defaultdict
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from bench_common import DEVICE_DISPLAY, in_cells, MIDDLE, atomic_write, get_records, launch_rows, left_out_here, left_out_records  # noqa: E402
from build_summary import as_csv_row, device_row, iter_device_records, keyed_jsonl, mark_first_ever_launches, with_first_tokens  # noqa: E402
from parsers import llama_bench_rate  # noqa: E402  (android/bench, on the path since build_summary)
from prompt_clock import TIMED, engine_sum  # noqa: E402
from render_leaderboard import (MEM_APART, PROTOCOL_TASK_PREFIX, REGIME, REPEATS_APART_PCT, SPREAD_FLAG, agreement,  # noqa: E402
                                arm_row, file_words, ceilings_alike, fnum, memory_apart, why_not_counted, place, reply_counted, sets_apart)
import exit_codes  # noqa: E402
import hub_history  # noqa: E402
import measured_files  # noqa: E402
import record_conditions  # noqa: E402
import run_flags  # noqa: E402

MAPS = os.path.join(HERE, "check_against_maps")
OURS = os.path.join(ROOT, "results", "summary", "device-runs.csv")
MODEL_LIST = os.path.join(ROOT, "models", "tracked-models.json")
FILE_BITS = os.path.join(ROOT, "models", "file-bits.json")
ENGINE_DEFAULT = "engine default"   # threads of a CPU run whose command names no number
FILE_DEFAULT = "the file's default"  # context size of a run whose command names none
CLOCK_EARLY = "prompt-clock-early"  # the flag of a run that counts, but whose prompt speed does not
OTHER_SITTINGS = 4  # how many more sittings of ours with the same conditions count as repeated runs
NEAR = 2.0          # percent; a row of ours with lengths this near is looked at, and two such output lengths count as the same

NUMBERS = {"decode": ("decode", "tok/s"), "prefill": ("prompt speed", "tok/s"),
           "first_token": ("first token", "ms"), "memory": ("memory", "MB")}
# The two times to the first token of a run (methodology/measurement.md, TTFT): from the question to the token, and what the engine prints.
# LiteRT-LM computes that one, and some clocks start late. They lie up to 4.8 times apart. None = the column does not say
MEASURED, PRINTED = "measured", "printed"
TWO_TIMES = {"litert-lm": "LiteRT-LM prints a time that it computes", "onnxruntime-genai": "ONNX Runtime's own clock starts when its generator is made",
             "executorch": "the clock of ExecuTorch's Gemma 4 runner starts when the question is cut into tokens"}
KEYS = ("device", "model", "runtime", "accelerator")
# the order in which "the first condition that differs" is looked for
CONDITIONS = ("chip", "version", "file", "threads", "run", "prompt_tokens", "output_tokens", "bits", "context", "unit", "clock",
              "depth", "backend", "settings", "counted", "task", "prompt_text")
# what makes two sittings of one side the same row; the clock limit is read, never set
FIXED = tuple(f for f in CONDITIONS if f != "clock")
IDENTITY = ("model", "file_sha256", "revision")  # and one file under two names, or two files under one, are two rows
WORDS = {"chip": "chip", "version": "version", "file": "file", "threads": "threads", "run": "first or second run",
         "prompt_tokens": "prompt length", "output_tokens": "output length", "bits": "bits", "context": "context size",
         "depth": "tokens before the reply", "backend": "backend", "settings": "settings", "counted": "which repetition counts",
         "task": "task", "prompt_text": "prompt text", "unit": "device unit", "clock": "CPU clock limit"}
# conditions that come after the thing the number measures: they cannot be the first difference of that number
AFTERWARDS = {"prefill": ("output_tokens", "depth"), "first_token": ("output_tokens", "depth")}
RUNS = {"first-ever": "first after install", "first": "first of a process", "later": "second or later in a process"}
FIELDS = KEYS + CONDITIONS + ("file_sha256", "revision", "repository", "platform", "date", "session", "launches")
# what a sheet often leaves out because it is the same for every row: an option --their-… says it once
SAID_ONCE = ("runtime", "accelerator", "version", "run", "context", "threads", "clock", "task", "prompt_tokens", "output_tokens", "date")
SAME, NEARLY, UNKNOWN, DIFFERS = range(4)


class CannotCompare(Exception):
    """The input cannot be read as a set of measurements; the text says what to change."""


class TwoReadings(CannotCompare):
    """A number that can be read in two ways. Nothing is compared then, for its other reading could make two numbers agree."""


# ------------------------------------------------------------------------------------------------ names

def _squash(text):
    return re.sub(r"[^a-z0-9.]", "", text.lower().replace("+", "plus"))  # a Galaxy S26+ is no Galaxy S26


@functools.lru_cache(maxsize=1)
def device_names():
    """{a way to write a device: its display name}, from the tables the repo already has."""
    names = {}

    def add(word, display):
        display = re.sub(r"\s*\(DDP [^)]*\)", "", display)
        names.setdefault(_squash(word), display)
        names.setdefault(_squash(display), display)
        samsung = re.match(r"(SM-[A-Z]\d{3})", word)
        if samsung:
            names.setdefault(_squash(samsung.group(1)), display)

    for path, read in (("ops/dashboard-v1/schedule.json", lambda d: [
            (w, e["display"]) for k, e in d["devices"].items() if isinstance(e, dict) and e.get("display")
            for w in ([e.get("identifier")] + ([k] if e.get("platform") != "mac" else [])) if w]),
            ("android/ddp/devices.json", lambda d: [
                (w, e["display"]) for k, e in d.items() if isinstance(e, dict) and e.get("display")
                for w in (k, e.get("product")) if w])):
        try:
            with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
                pairs = read(json.load(fh))
        except (OSError, ValueError, KeyError, AttributeError):
            continue  # an exported scripts folder has no such table
        for word, display in pairs:
            add(word, display)
    for word, display in DEVICE_DISPLAY.items():
        if re.match(r"(SM-|iPhone\d|iPad\d|Mac\d)", word):
            add(word, display)
    return names


@functools.lru_cache(maxsize=None)
def device_key(text):
    """The device's name without the brand, the unit and the way it is written."""
    names = device_names()
    text = str(text).strip()
    unit = re.search(r"\(DDP ([^)]*)\)", text)
    bare = re.sub(r"\s*\(DDP [^)]*\)", "", text)
    bare = re.sub(r"^(samsung|google|apple)\s+", "", bare, flags=re.I)
    samsung = re.search(r"SM-[A-Z]\d{3}", bare)
    for word in (bare, samsung.group(0) if samsung else None, unit.group(1) if unit else None):
        if word and _squash(word) in names:
            return _squash(names[_squash(word)])
    return _squash(bare)


_HANDHELD = re.compile(r"\b(pixel|galaxy|sm-[a-z]\d|s2\d|iphone|ipad|android|phone|tablet|oneplus|xiaomi|redmi|poco|oppo|vivo|realme|honor|huawei|"
                       r"moto(rola)?|xperia|fairphone|rog phone|snapdragon (?!x)|dimensity|exynos|tensor g\d)", re.I)


def handheld(device):
    """Whether a device's name says a phone or a tablet, by itself or by our tables ("akita"). Any other name is a computer's: most llama-bench
    files come from one, and few of their names say so ("AMD EPYC 7763", "MacBookPro18,3")."""
    text = f"{device} {device_names().get(device_key(device), '')}"
    return bool(_HANDHELD.search(text)) and not re.search(r"book|laptop|desktop|\bpc\b", text, re.I)


# words in a model's name that say how a file was made, not which model it is
_FORMAT = re.compile(r"(gguf|litert|litertlm|lm|mlx|onnx|coreai|pte|executorch|ort|it|instruct|chat|qat|ptq|optiq|ud|"
                     r"i?q\d+|[kmsl]|[01]|xs|xl|u?int\d+|\d+bits?|bits?|w\d+\w*|wi\d+\w*|\d+da\d+w|\d+w|emb\d+|emb|head|"
                     r"a?b?fp?\d+|mixed\w*|dynamic|quantized|gpu|cpu|npu|stock|ctx\d+|ekv\d+|et\d[\d.]*|xnnpack|main)")
_MODEL_FILE = re.compile(r"\.(gguf|litertlm|task|tflite|pte|onnx|safetensors|mlpackage|aimodel|bin)$", re.I)


@functools.lru_cache(maxsize=None)
def model_key(text):
    """The model's family, version and size: "litert-community/Qwen3.5-0.8B", "Qwen 3.5 0.8B" and
    "Qwen_Qwen3.5-0.8B-Q4_K_M.gguf" are one model. A word this function does not know stays in the key, so that
    "-Base", "-Coder" or "-VL" never meets the plain model."""
    text = str(text).strip()
    parts = [p for p in text.split("/") if p]
    if _MODEL_FILE.search(text) or text.startswith(("/", "~", ".")):
        text = _MODEL_FILE.sub("", parts[-1])
    elif len(parts) > 1:
        text = parts[1]
    org = re.match(r"([A-Za-z][A-Za-z0-9]*)_(?=[A-Za-z]\w*[-.]?\d)", text)
    if org and "-" in text[org.end():]:
        text = text[org.end():]  # Org_Model-…, the way some file names carry the publisher
    text = re.sub(r"(?<=[_-])([01])_(\d+b)(?![a-z0-9])", r"\1.\2", text.lower())  # qwen3_0_6b
    words = [w.strip(".") for w in re.split(r"[^a-z0-9.]+", text)]
    size = next((i for i, w in enumerate(words) if re.fullmatch(r"e?\d+(\.\d+)?[bm]", w)), -1)
    # a format word only counts as one after the size: "LFM2 1.2B 4-bit", but never the 0 or 1 of a version before it
    words = [w for i, w in enumerate(words) if w and (i <= size or not _FORMAT.fullmatch(w))]
    return "".join(words)


_BITS_IN_NAME = re.compile(r"(?<![a-z0-9])((?:ud[-_])?i?q\d+(?:_[a-z0-9]+)*|(?:mixed[-_]?)?u?int\d+|mixed\d+|wi?\d+(?:[be]\d+)?|\d+da\d+w|"
                           r"\d+w|\d+[-_ ]?bits?|b?fp?(?:16|32))(?![a-z0-9])", re.I)


@functools.lru_cache(maxsize=None)
def bits_in_name(*names):
    """What the first of these names says about the bits: "Q4_K_M", "int8", "4bit". A sheet without a column for them often
    has it there, and two files that differ in it are two rows."""
    hits = (_BITS_IN_NAME.search(_MODEL_FILE.sub("", str(name or ""))) for name in names)
    return next((h.group(1) for h in hits if h), None)


_FAMILIES = ((r"litert[-_. ]?lm", "litert-lm"), (r"llama[-_. ]?(cpp|cli|bench|server)", "llama.cpp"),
             (r"executorch", "executorch"), (r"mlx", "mlx"), (r"core[-_ ]?ai", "core-ai"),
             (r"onnx[-_ ]?runtime|ort[-_ ]?genai", "onnxruntime-genai"))
_ACCELERATORS = {"cpu": ("cpu", "xnnpack", "ynnpack"),
                 "gpu": ("gpu", "igpu", "metal", "mtl", "mtl0", "mps", "opencl", "gpuopencl", "vulkan", "vulkan0", "cuda",
                         "cuda0", "webgpu"),
                 "npu": ("npu", "ane", "hexagon", "htp", "htp0", "qnn")}
_ACCELERATOR_OF = {w: a for a, words in _ACCELERATORS.items() for w in words}
_BACKENDS = {"mtl": "metal", "mtl0": "metal", "gpuopencl": "opencl", "vulkan0": "vulkan", "cuda0": "cuda",
             "htp": "hexagon", "htp0": "hexagon"}


def _which(field, text, *words):
    """What to write in place of a cell, or the line of a map that says it for every row: which word is right, only they know."""
    return f'write {" or ".join(words)} there, or say which in a map (--map), "words": {{"{field}": {{{json.dumps(text)}: {" or ".join(map(json.dumps, words))}}}}} (for every row of the sheet)'


@functools.lru_cache(maxsize=None)
def engine_of(runtime, accelerator):
    """(runtime family, accelerator or None, backend or None) from their words for the two."""
    low = runtime.lower()
    family = next((name for pat, name in _FAMILIES if re.search(pat, low)), None)
    words = re.findall(r"[a-z0-9]+", low)
    if family is None:
        family = "-".join(w for w in words if w not in _ACCELERATOR_OF) or low
    said = re.findall(r"[a-z0-9]+", (accelerator or "").lower())
    if len({_ACCELERATOR_OF[w] for w in words + said if w in _ACCELERATOR_OF}) > 1:
        raise CannotCompare(f"names more than one accelerator ({' / '.join(x for x in (runtime, accelerator) if x)}), and a row of ours ran on one"
                            + (f": {_which('accelerator', accelerator, *_ACCELERATORS)}" if accelerator else ""))
    accel = next((_ACCELERATOR_OF[w] for w in said if w in _ACCELERATOR_OF), None)
    if accelerator and accel is None:
        raise CannotCompare(f"has the accelerator {accelerator!r}, none of cpu, gpu, npu: {_which('accelerator', accelerator, *_ACCELERATORS)}")
    if accel is None:  # "executorch-mlx" and "MLX" run on the GPU
        accel = next((_ACCELERATOR_OF[w] for w in words if w in _ACCELERATOR_OF), "gpu" if "mlx" in low else None)
    backend = sorted({_BACKENDS.get(w, w) for w in words + said if w in _ACCELERATOR_OF and w not in _ACCELERATORS})
    if family == "mlx":  # two packages, with different speeds on one file
        backend += ["Swift package"] if "swift" in low else ["Python package"] if re.search(r"mlx[-_ ]?lm|python", low) else []
    if family == "executorch" and "mlx" in low:
        backend.append("mlx")
    return family, accel, " ".join(backend) or None


# words that turn a run round: "first run discarded"
_TURNED = re.compile(r"\b(not|no|without|w/o|except|but|after|left out|(drop|discard|excl|skip|ignor|omit|remov)\w*)\b", re.I)
_NOT_LATER = re.compile(r"\bnot\b|\b(no|without|w/o) (a )?(warm|second|later|steady)", re.I)


def run_of(text):
    """first-ever, first or later: which run of its process a row is. A plain number counts from 1."""
    low = str(text).strip().lower()
    if re.fullmatch(r"\d+", low):
        return "first" if int(low) == 1 else "later"
    first = low == "true" or bool(re.search(r"\b(first|1st|cold)\b", low))
    later = low == "false" or bool(re.search(r"\b(second|2nd|later|warm|steady)\b", low))
    # "warm, first run discarded" and "after the first" are no first run
    left_out = _TURNED.search(low) if first else _NOT_LATER.search(low)
    if re.search(r"first.?ever|after install", low) and not re.search(r"\bnot\b", low):
        return "first-ever"
    if first != later and not left_out:
        return "first" if first else "later"
    raise CannotCompare(f"has the run {text!r}, which is not clearly a first or a later one: {_which('run', str(text), 'first', 'later')}. "
                        "A mean over both is neither: leave the cell empty, and the row is shown and not compared")


# ------------------------------------------------------------------------------------------------ numbers

_NO_NUMBER = re.compile(r"\s*(|-+|–|—|n/?a|nan|none|null|not measured|x)\s*", re.I)


def decimal_mark(texts, where, semicolons=False):
    """"." or ",": the decimal mark of a file, from the numbers that can be read one way only. Between semicolons "1.234" can be
    read two ways as well: that is how a sheet with decimal commas writes 1234."""
    comma = point = unclear = None
    for t in texts:
        if re.fullmatch(r"[+-]?(\d+,(\d{1,2}|\d{4,})|\d{1,3}(\.\d{3})+,\d+|0,\d+)", t):
            comma = comma or t
        elif re.fullmatch(r"[+-]?(\d+\.(\d{1,2}|\d{4,})|\d{1,3}(,\d{3})+\.\d+|0\.\d+|\d{1,3}(,\d{3}){2,})", t):
            point = point or t
        elif re.fullmatch(r"[+-]?\d{1,3},\d{3}", t) or semicolons and re.fullmatch(r"[+-]?\d{1,3}\.\d{3}", t):
            unclear = unclear or t
    if comma and point:
        raise CannotCompare(f"{where}: {comma!r} has a decimal comma and {point!r} a decimal point; write all the same way")
    if unclear and not comma and not point:
        raise CannotCompare(f'{where}: {unclear!r} can be read two ways; say "decimal": "." or "," in the map')
    return "," if comma else "."


def number(value, mark=".", name="the number", percent=False):
    """A cell as a float, or None for an empty one and for a word such as "OOM". The other mark is read only where it stands before
    each three digits, and never in a percentage."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = str(value).strip()
    if re.search(r"\d[\s\u00a0\u202f']+\d", text) and not re.fullmatch(r"[+-]?\d{1,3}([\s\u00a0\u202f']\d{3})+([.,]\d*)?(e[+-]?\d+)?", text, re.I):
        return None  # "30 31" is two numbers
    text = re.sub(r"[\s\u00a0\u202f']", "", text)
    other = "." if mark == "," else ","
    if other in text and re.fullmatch(r"[+-]?[\d.,]+(e[+-]?\d+)?", text, re.I) and (percent or not re.fullmatch(
            rf"[+-]?\d{{1,3}}([{other}]\d{{3}})+([{mark}]\d*)?(e[+-]?\d+)?", text, re.I)):
        kind = "comma" if other == "," else "point"
        where = "" if percent else " that does not stand before three digits"
        raise TwoReadings(f"{name} {str(value)!r} has a {kind}{where}; write {text.replace(other, mark)}")
    text = text.replace(other, "").replace(",", ".")
    try:
        n = float(text)
    except ValueError:
        return None
    return n if math.isfinite(n) else None


_UNITS = {
    "speed": {"tok/s": lambda v: v, "ms/tok": lambda v: 1000 / v if v else None, "s/tok": lambda v: 1 / v if v else None},
    "first_token": {"ms": lambda v: v, "s": lambda v: v * 1000, "us": lambda v: v / 1000, "ns": lambda v: v / 1e6},
    # MB is 1024 x 1024 bytes here and in the phones' own tools; a set that counts in millions says MB10
    "memory": {"MB": lambda v: v, "GB": lambda v: v * 1024, "KB": lambda v: v / 1024, "B": lambda v: v / 2 ** 20,
               "MB10": lambda v: v * 1e6 / 2 ** 20, "GB10": lambda v: v * 1e9 / 2 ** 20}}
_UNIT_WORDS = {"tok/s": "tok/s", "tokens/s": "tok/s", "token/s": "tok/s", "t/s": "tok/s", "tps": "tok/s",
               "tok/sec": "tok/s", "tokens/sec": "tok/s", "tok/second": "tok/s", "tokens/second": "tok/s", "t/sec": "tok/s", "tokens per second": "tok/s", "toks/s": "tok/s",
               "ms/tok": "ms/tok", "ms/token": "ms/tok", "s/tok": "s/tok", "s/token": "s/tok",
               "ms": "ms", "msec": "ms", "msecs": "ms", "milliseconds": "ms", "s": "s", "sec": "s", "secs": "s", "second": "s", "seconds": "s", "us": "us", "ns": "ns",
               "mb": "MB", "mib": "MB", "gb": "GB", "gib": "GB", "kb": "KB", "kib": "KB", "bytes": "B", "b": "B",
               "mb10": "MB10", "gb10": "GB10"}
_IN_BRACKETS_ONLY = ("b", "second")  # "Run second" is no time


@functools.lru_cache(maxsize=None)
def split_header(name):
    """"TTFT (s)" -> ("ttft", "s"), "decode_tps" -> ("decode", "tok/s"), "Phone" -> ("phone", None)."""
    low = re.sub(r"\s*/\s*", "/", re.sub(r"\s+", " ", str(name).strip().lower()))
    m = re.fullmatch(r"(.+?)\s*[(\[]\s*([^)\]]+?)\s*[)\]]", low)
    if m:
        name, unit = split_header(m.group(1))
        return name, _UNIT_WORDS.get(m.group(2), unit)
    for word in sorted(_UNIT_WORDS, key=len, reverse=True):
        if re.search(r"[ _\-,]" + re.escape(word) + "$", low) and word not in _IN_BRACKETS_ONLY:
            return re.sub(r"[_\-,]+", " ", low[:-len(word)]).strip(), _UNIT_WORDS[word]
    return re.sub(r"[_\-]+", " ", low).strip(), None


def without_unit(cell, column, kind, said=None):
    """A cell such as "13.1 tok/s" without its unit, when that is the unit of its column; any other cell as it is. said: the unit a map gives."""
    m = re.fullmatch(r"\s*([+-]?\d[\d.,' \u00a0\u202f]*?)\s*([a-z][a-z/ ]*)\s*", str(cell or ""), re.I)
    unit = _UNIT_WORDS.get(re.sub(r"\s*/\s*", "/", m[2].strip().lower())) if m else None
    of_column = _UNIT_WORDS.get(str(said).lower(), said) if said else split_header(column)[1] or ("tok/s" if kind == "speed" else None)
    return m[1] if unit in _UNITS[kind] and unit == of_column else cell


# ------------------------------------------------------------------------------------------------ reading a file

def read_file(path, m):
    """(records as dicts, each with its line number under None; the column names; whether semicolons stand between the cells) of
    a CSV, TSV or JSON file."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise CannotCompare(f"cannot read {path}: {e.strerror}")
    if data[:2] == b"PK":
        raise CannotCompare(f"{path} is a spreadsheet file: save it as CSV first")
    try:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        raise CannotCompare(f"{path} is not UTF-8 text: save it as CSV UTF-8")
    skipped = int(m.get("skip_lines") or 0)
    told = re.match(r"\"?sep=(.)\"?[;,\t]*\r?\n", text) if not skipped else None  # the first line of a sheet for Excel
    skipped += bool(told)
    text = "".join(text.splitlines(keepends=True)[skipped:])
    if not text.strip():
        raise CannotCompare(f"{path} is empty")
    if text.lstrip()[0] in "[{":
        return (*_read_json(path, text, m), False)
    lines = text.splitlines()
    first = next(line for line in lines if line.strip())
    delimiter = m.get("delimiter") or (told[1] if told else None) or max("\t;,", key=first.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header, records = None, []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        if header is None and len(cells) > 1 and sum(bool(c.strip()) for c in cells) == 1:
            continue  # a title above the names of the columns
        if header is None:
            header, header_line = [c.strip() for c in cells], reader.line_num + skipped
            twice = [n for n, k in Counter(h for h in header if h).items() if k > 1]
            if twice:
                raise CannotCompare(f"{path}: two columns are called {twice[0]!r}; give each a name of its own")
            continue
        if len(cells) > len(header) and any(c.strip() for c in cells[len(header):]):
            raise CannotCompare(f"{path}: line {header_line} has {len(header)} cells and line {reader.line_num + skipped} has {len(cells)}. "
                                f'Is line {header_line} a title above the column names? Then write "skip_lines": {header_line} in a map. Or is a '
                                "decimal comma inside a comma-separated file? Put such numbers in quotes or use ; between the cells")
        record = dict(zip(header, (c.strip() for c in cells)))
        record[None] = reader.line_num + skipped
        records.append(record)
    if not records:
        raise CannotCompare(f"{path} holds one line of text. It needs a line with the names of the columns and below it one line per measurement")
    return records, header, delimiter == ";"


def _read_json(path, text, m):
    try:
        data = json.loads(text)
    except ValueError:
        try:
            data = [json.loads(line) for line in text.splitlines() if line.strip()]
        except ValueError as e:
            raise CannotCompare(f"{path} is not JSON: {e}")
    for key in (m.get("rows") or "").split("."):
        if key:
            data = data.get(key) if isinstance(data, dict) else None
    if isinstance(data, dict):
        lists = [k for k, v in data.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
        if len(lists) > 1:
            raise CannotCompare(f'{path} holds several lists ({", ".join(lists)}): name one as "rows" in the map')
        data = data[lists[0]] if lists else [data]
    if not isinstance(data, list) or not data or not all(isinstance(r, dict) for r in data):
        raise CannotCompare(f"{path} holds no list of measurements")

    def flat(record, prefix=""):
        for k, v in record.items():
            if isinstance(v, dict):
                yield from flat(v, f"{prefix}{k}.")
            else:
                yield prefix + k, v
    records = [dict(flat(r)) for r in data]
    header = list(dict.fromkeys(k for r in records for k in r))
    for i, r in enumerate(records, 1):
        r[None] = i
    return records, header


# ------------------------------------------------------------------------------------------------ maps

def load_map(name):
    path = name if os.path.exists(name) else os.path.join(MAPS, f"{name}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            m = json.load(fh)
    except OSError:
        ready = ", ".join(sorted(f[:-5] for f in os.listdir(MAPS) if f.endswith(".json")))
        raise CannotCompare(f"no map {name!r}: give a file, or one of the ready ones ({ready})")
    except ValueError as e:
        raise CannotCompare(f"the map {name} is not JSON: {e}")
    known = {"about", "reader", "counting", "delimiter", "decimal", "skip_lines", "rows", "columns", "fixed", "words",
             "per_row", "accelerator_by_platform"}
    if not isinstance(m, dict) or set(m) - known:
        odd = sorted(set(m) - known)[0] if isinstance(m, dict) else m
        raise CannotCompare(f"the map {name} has an entry this program does not know: {odd!r}")
    for block in [m] + (m.get("per_row") or []):
        for field in list(block.get("columns") or {}) + list(block.get("fixed") or {}):
            if field not in FIELDS and field not in NUMBERS:
                raise CannotCompare(f"the map {name} names {field!r}; the names are {', '.join(FIELDS + tuple(NUMBERS))}")
    return m


def guess_map(header):
    """The ready map for a file whose columns say what it is, else the one for a plain sheet."""
    have = set(header)
    if {"n_prompt", "n_gen", "avg_ts"} <= have:
        return "llama-bench"
    if {"decode_tps", "cold_run", "engine_version", "campaign"} <= have:
        return "device-runs"
    return "sheet"


def resolve(m, header, path):
    """[(field or number, column, spec)] for this file: every column a map names must be there, unless the map gives a
    list of names to choose from."""
    by_name = {h.lower(): h for h in header}
    by_split = {}
    for h in header:
        by_split.setdefault(split_header(h)[0], h)
        by_split.setdefault(split_header(h), h)  # "output tok/s" is a speed, "output" a length
    out, taken = [], set()
    for field, specs in (m.get("columns") or {}).items():
        for spec in specs if isinstance(specs, list) and specs and isinstance(specs[0], dict) else [specs]:
            spec = spec if isinstance(spec, dict) else {"column": spec}
            names = spec.get("column")
            choice = isinstance(names, list)
            hit = None
            for name in names if choice else [names]:
                hit = by_name.get(str(name).lower()) or (by_split.get(split_header(name) if split_header(name)[1] else split_header(name)[0]) if choice else None)
                # "Prompt (tok/s)" is a speed, not the column "prompt" that holds a length
                if hit and not (choice and (hit in taken or (field not in NUMBERS and split_header(hit)[1]))):
                    break
                hit = None
            if hit is None and not choice:
                raise CannotCompare(f"{path} has no column {names!r}, which the map gives for {field}. Its columns: "
                                    + ", ".join(map(str, header)))
            if hit is not None:
                taken.add(hit)
                out.append((field, hit, spec))
    return out


def _kind(field):
    return "speed" if field in ("decode", "prefill") else field


def unit_of(field, column, spec):
    """The function that turns a cell of `column` into this program's unit."""
    kind = _kind(field)
    said = spec.get("unit") or split_header(column)[1]
    unit = _UNIT_WORDS.get(str(said).lower(), said) if said else ("tok/s" if kind == "speed" else None)
    if unit not in _UNITS[kind]:
        said = said or (re.search(r"[(\[]\s*(.*?)\s*[)\]]\s*$", str(column)) or [None, None])[1]
        raise CannotCompare(f"the unit of {column!r} is {'not said' if said is None else repr(said) + ', which is not known here'}: write one of "
                            f"{', '.join(_UNITS[kind])} behind the column's name, or as \"unit\" in the map")
    return _UNITS[kind][unit]


# ------------------------------------------------------------------------------------------------ rows

def load_set(path, map_name, side, fixed=None, where=None, capped=False, said=None):
    """One set of measurements: rows (one per set of conditions and sitting) with a median and the runs of each number.
    fixed: values for every row, whatever a cell says. said: values for the rows that do not say it themselves.
    path: a file, a results folder (its summary/device-runs.csv is read) or the folder of one run (its records are)."""
    folder, sessions, semicolons = None, [], False
    if os.path.isdir(path):
        folder, path = path, next((p for p in (os.path.join(path, x, "device-runs.csv") for x in
                                               ("", "summary", "results/summary")) if os.path.exists(p)), path)
        sessions = _sessions(folder)
    if os.path.isdir(path):  # the folder of one run, or a raw/ folder with several
        map_name = map_name or "device-runs"
        m, records = load_map(map_name), _raw_records(path)
        header = [k for k in records[0] if k is not None]
    elif map_name:
        m = load_map(map_name)
        records, header, semicolons = read_file(path, m)
    else:
        records, header, semicolons = read_file(path, {})
        map_name = guess_map(header)
        m = load_map(map_name)
    if map_name == "device-runs" and not os.path.isdir(path):
        records = in_cells(records)
    if not {"columns", "reader"} & set(m):  # it adds to the ready map
        m = {**load_map(guess_map(header)), **m}
    whole = records
    for column, want in where or []:
        if column not in header:
            raise CannotCompare(f"{path} has no column {column!r} to choose rows by. Its columns: {', '.join(header)}")
        records = [r for r in records if fnmatch.fnmatchcase(str(r.get(column) or ""), want)]
    if not records:
        raise CannotCompare(f"{path}: no row is left after " + ", ".join(f"{c}={w}" for c, w in where))
    if m.get("counting") == "bench":
        records = launch_rows(records)  # of a launch that names its passes the row that stands for it, as on the page
    read_as, hints = {}, []
    if m.get("reader") == "llama-bench":
        singles, unread = list(_llama_bench(records)), []
    else:
        unread = [h for h in header if h]
        singles = list(_table(records, header, m, path, {**(said or {}), **(fixed or {})}, unread, read_as, semicolons, hints))
        if m.get("counting") == "bench":
            unread = []
    out = SimpleNamespace(path=path, map=map_name, side=side, singles=[], left_out=[], rows=[], older=0, uncounted=[],
                          read_as=read_as, said={**(said or {}), **(fixed or {})}, own_words=Counter())
    out.unread, out.hints = unread, hints
    out.runs = _RunNumbers(singles, whole, m, fixed or {})
    for s in singles:
        _name(s, m, fixed or {}, out, said or {})
    taken = sorted({s["counted"] for s in singles if s.get("counted") and "mean" not in s["counted"]}) if m.get("reader") == "llama-bench" else []
    if taken:
        read_as["counted"] = ("of each llama-bench test one repetition is taken, the one that our own numbers are, and not the "
                              f"mean in avg_ts ({' / '.join(taken[:3])})")
    if not out.singles and out.left_out:
        raise CannotCompare(f"{path}: {out.left_out[0][1]}")
    here = os.path.abspath(path)
    # where the records named in the rows may lie: <root>/results/summary/device-runs.csv names results/raw/…, a results
    # folder of its own (build_summary.py --raw-dir) names them from its raw/, a run's folder from itself, and what lies in
    # this repository is named from its root
    summary = os.path.dirname(here)
    out.roots = [here] if os.path.isdir(here) else [os.path.dirname(os.path.dirname(summary)),
                                                    os.path.join(os.path.dirname(summary), "raw"), summary]
    out.roots += [ROOT] if here.startswith(ROOT + os.sep) else []
    out.counting = m.get("counting") == "bench"
    # a lab phone starts with its clock limit down, whatever is done; its runs count there, each row says how far
    out.capped = capped
    out.capped_in = {name for name, s in sessions if str(s.get("schema")).startswith("cloud-week-session")}
    out.without = [r for _, s in sessions for r in s.get("rows_without_number") or [] if isinstance(r, dict)]
    out.parts = [out]
    return out


def joined(sets):
    """Several sets of one side as one. Each row stays with the set it was read from, and so does the way it is counted."""
    if len(sets) == 1:
        return sets[0]
    every = {k: [x for s in sets for x in getattr(s, k)] for k in ("singles", "left_out", "without", "hints")}
    return SimpleNamespace(parts=sets, side=sets[0].side, rows=[], uncounted=[], unread=list(dict.fromkeys(c for s in sets for c in s.unread)),
                           read_as={x: x for s in sets for x in s.read_as.values()}, counting=any(s.counting for s in sets),
                           capped=any(s.capped for s in sets), capped_in=set().union(*(s.capped_in for s in sets)), **every)


def collect_all(data, keys=None):
    """collect() for each part of a set; a measurement that two parts hold is one row, that of the part named first."""
    for part in data.parts:
        collect(part, keys)
    if len(data.parts) > 1:
        data.rows, data.uncounted, seen = [], [r for p in data.parts for r in p.uncounted], set()
        for part in data.parts:
            data.rows += [r for r in part.rows if not r.origin & seen]
            seen |= {x for r in part.rows for x in r.origin}


def _sessions(folder):
    """(folder name, SESSION.json) of a run's folder, or of every run in a results folder."""
    found = []
    for pattern in ("", "*", "raw/*", "results/raw/*"):
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), pattern, "SESSION.json"))):
            try:
                with open(path, encoding="utf-8") as fh:
                    session = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(session, dict):
                found.append((os.path.basename(os.path.dirname(os.path.abspath(path))), session))
    return found


def _raw_records(folder):
    """The rows build_summary.py would write for the records of a run's folder, or of every run in a results folder (as _sessions)."""
    rows, screens = [], {}
    below = [os.path.join(folder, *parts) for parts in (("raw",), ("results", "raw"))]
    for path, record, key in iter_device_records([folder] + [p for p in below if os.path.isdir(p)], with_source_key=True):
        row = device_row(path, record, screens, raw_dirs=[folder])
        if row is not None:
            row["source_record"] = key
            rows.append(row)
    if not rows:
        raise CannotCompare(f"{folder} holds no device-runs.csv and no record of a run")
    mark_first_ever_launches(rows)
    return [{**as_csv_row(row), None: i} for i, row in enumerate(with_first_tokens(rows), 1)]


def _by_its_clock(numbers, record):
    """Puts the time to the first token of a row of our own table under the clock it was read by. Where the engine printed another number
    (prompt_clock.engine_sum), the row holds that one, and beside it the measured time where there is one. Every other time is measured; a
    sheet that says nothing means that."""
    shown, printed = numbers.pop(("first_token", None), None), engine_sum(record)
    if printed:
        numbers["first_token", PRINTED] = printed
    if shown and (not printed or record.get("ttft_how") == TIMED):
        numbers["first_token", MEASURED] = shown
    if shown and not printed:
        numbers["first_token", None] = shown


_CALLED = {"device": "Device", "model": "Model", "runtime": "Runtime", "accelerator": "Accelerator", "decode": "Decode (tok/s)", "prefill": "Prefill (tok/s)", "first_token": "TTFT (ms)",
           "memory": "Peak RSS (MB)", "version": "Version", "file": "SHA256", "chip": "Chip", "threads": "Threads", "run": "Run", "bits": "Bits",
           "context": "Context size", "clock": "Clock limit", "prompt_tokens": "Prompt tokens", "output_tokens": "Output tokens",
           "depth": "Tokens before the reply", "counted": "Which repetition counts", "settings": "Settings"}  # a name that sheet.json reads for each

_BLOCKS = ('A sheet with a block of columns for each processor needs a map (--map) such as {"per_row": [{"columns": {"decode": "CPU speed"}, '
           '"fixed": {"accelerator": "cpu"}}, {"columns": {"decode": "GPU speed"}, "fixed": {"accelerator": "gpu"}}]}')


def _shape(records, header):
    """What to do with a sheet whose columns are not those of one row per measurement."""
    if str(header[0]).startswith("|"):
        return "It is a Markdown table: put it into a spreadsheet and save that as CSV"
    names = {split_header(n)[0] for f in ("device", "model", "runtime") for n in load_map("sheet")["columns"][f]}
    for record in records[:20]:
        if sum(split_header(v)[0] in names for v in record.values() if isinstance(v, str)) > 1:
            return (f"The names of the columns seem to stand in line {record[None]}: delete the lines above it, or write "
                    f'"skip_lines": {record[None] - 1} in a map (--map)')
    return (f"Each measurement needs a row of its own under these names. Its columns: {', '.join(map(str, header))}")


def _speeds_not_read(unread, have, own_map):
    """A line for each column that holds a speed by its unit and is not read, when a speed is missing."""
    names = [f'"{f}"' if own_map else _CALLED[f] for f in ("decode", "prefill") if f not in have]
    return [f"The column {c!r} looks like a speed and is not read: {'add it to the map as' if own_map else 'call it'} {' or '.join(names)}" for c in unread
            if names and "tok/s" in (split_header(c)[1], _UNIT_WORDS.get(re.sub(r"\s*/\s*", "/", str(c).strip().lower())))]


def _table(records, header, m, path, fixed, unread, read_as, semicolons=False, hints=None):
    """The single rows; takes the columns it reads off the list `unread`, and notes in `read_as` what it took for granted."""
    blocks = m.get("per_row") or [{}]
    texts, plans = [], []
    for block in blocks:
        plan = resolve({"columns": {**(m.get("columns") or {}), **(block.get("columns") or {})}}, header, path)
        plan = [(f, c, spec, unit_of(f, c, spec) if f in NUMBERS else None) for f, c, spec in plan]
        plans.append((plan, {**(m.get("fixed") or {}), **(block.get("fixed") or {})}))
        unread[:] = [h for h in unread if h not in {p[1] for p in plan}]
        for field, column, spec, _ in plan:
            if field in ("decode", "prefill") and not spec.get("unit") and not split_header(column)[1]:
                read_as[column] = f"the column {column!r} names no unit; its numbers are taken as tok/s"
        have = {p[0] for p in plan} | set(plans[-1][1]) | set(fixed)
        needs = [f for f in ("device", "model", "runtime") if f not in have and not (f == "model" and {"file", "repository"} & have)]
        if needs:  # then all that no row can do without is asked for at once
            needs += [f for f, instead in (("accelerator", None), ("prompt_tokens", "task")) if f not in have and instead not in have]
            names = {"prompt_tokens": "prompt length"}
            raise CannotCompare(f"{path} has no column for the {', the '.join(names.get(f, f) for f in needs)}. Call {'it' if len(needs) == 1 else 'them'} "
                                + ", ".join(f'"{_CALLED[f]}"' for f in needs) + ", or say what is the same for all rows with "
                                + " ".join(f'{_option(f)}"…"' for f in needs) + f". {_shape(records, header)}")
        speeds = _speeds_not_read(unread, have, m.get("columns") != load_map("sheet")["columns"])
        if not have & set(NUMBERS):
            raise CannotCompare(f"{path} has no column for {', '.join(n for n, _ in NUMBERS.values())}. "
                                + (". ".join(speeds) or f"The names are {', '.join(_CALLED[f] for f in NUMBERS)}. {_shape(records, header)}. {_BLOCKS}"))
        if hints is not None and len(blocks) == 1:
            hints += speeds
        texts += [str(without_unit(r.get(c), c, _kind(f), spec.get("unit")) or "").strip() for f, c, spec, _ in plan if f in NUMBERS for r in records]
    mark = m.get("decimal") or decimal_mark(texts, path, semicolons)
    for record in records:
        for plan, always in plans:
            row = {"line": record[None], "source": record, "numbers": {}, "words": {}, "mark": mark, **always,
                   "measured": {p[1] for p in plan if p[3]}, "columns": {f: c for f, c, _, _ in plan}}
            for field, column, spec, convert in plan:
                raw = record.get(column)
                if convert:
                    value = number(without_unit(raw, column, _kind(field), spec.get("unit")), mark, f"the column {column!r}, line {record[None]}:")
                    if value is None and not _NO_NUMBER.fullmatch(str("" if raw is None else raw)):
                        row["words"][field] = f"says {str(raw)!r}" + ("; write one number there and nothing else" if re.search(r"\d", str(raw)) else "")
                    elif value is not None and value <= 0:
                        row["words"][field] = f"says {raw}, and nobody can measure that"
                    elif value:
                        row["numbers"].setdefault((field, spec.get("kind")), convert(value))
                elif raw not in (None, ""):
                    if spec.get("pattern"):
                        hit = re.search(spec["pattern"], str(raw))
                        if not hit:
                            continue
                        raw = hit.group(1)
                    if row.get(field) in (None, ""):
                        row[field] = raw
            if m.get("counting") == "bench":
                if record.get("mem_way", MIDDLE) != MIDDLE:     # a middle with the load in it is no steady value: the peak counts
                    row["numbers"] = {f: v for f, v in row["numbers"].items() if f[0] != "memory" or "peak" in str(f[1])}
                _by_its_clock(row["numbers"], record)
            if not row["numbers"] and not row["words"]:
                row["skip"] = "holds no number"
            elif m.get("counting") == "bench" and record.get("ttft_left_out"):
                row["words"].setdefault("first_token", f"leaves it out ({record['ttft_left_out']})")
            yield row


# The fields of a llama-bench test that are no option of it, and llama-bench's own values of its options. Our rows run on those
# values, so another value is a setting of the row, and so is an option that stands in neither list.
_BENCH_FACTS = {"model_filename", "model_type", "model_size", "model_n_params", "n_threads", "build_commit", "build_number", "backends",
                "devices", "cpu_info", "gpu_info", "n_prompt", "n_gen", "n_depth", "test_time", "avg_ns", "stddev_ns", "avg_ts", "stddev_ts",
                "samples_ns", "samples_ts"}
_NO, _YES = ("false", "0"), ("true", "1")
_BENCH_OPTIONS = {"n_batch": ("2048",), "n_ubatch": ("512",), "cpu_mask": ("0x0",), "cpu_strict": _NO, "poll": ("50",), "type_k": ("f16",),
                  "type_v": ("f16",), "n_cpu_moe": ("0",), "split_mode": ("layer",), "main_gpu": ("0",), "tensor_split": ("0.00", "0"),
                  "tensor_buft_overrides": ("none",), "no_kv_offload": _NO, "no_op_offload": _NO, "no_host": _NO, "embeddings": _NO,
                  "repack": _YES, "load_mode": ("auto",), "lazy_mode": ("auto",), "use_mmap": _YES, "use_direct_io": _NO,
                  "fit_target": ("0",), "fit_min_ctx": ("0",)}
_FLASH_ATTN_OFF_UNTIL = 8999  # the last build whose logs here say false without the option; from b11469 on they say -1, auto


def _bench_settings(test, several=()):
    """What a llama-bench test was told that llama-bench does not do by itself, and the options its file tries several values of."""
    said = {k: str(v).strip() for k, v in test.items() if v not in (None, "") and k not in _BENCH_FACTS}
    build, layers = number(test.get("build_number")), number(test.get("n_gpu_layers"))
    device = str(test.get("devices") or "").lower()
    gpu = any(_ACCELERATOR_OF.get(w) in ("gpu", "npu") for w in re.findall(r"[a-z0-9]+", str(test.get("backends") or "").lower()))
    out = []
    for name, value in sorted(said.items()):
        low, words = value.lower(), f"{name}={value}"
        if name == "n_gpu_layers":  # a part of the layers there; or none, and a build with a GPU still sends it the long prompts
            off = device == "none" or said.get("no_op_offload", "0").lower() in _YES
            odd = 0 < (layers or 0) < 99 or layers == 0 and gpu and not off
        elif name == "no_op_offload" and layers == 0:
            odd = False  # nothing runs on the GPU then: a CPU run
        elif name == "flash_attn":
            odd = low != "-1" and not (low in _NO and build and build <= _FLASH_ATTN_OFF_UNTIL)
        elif name in _BENCH_OPTIONS:
            odd = low not in _BENCH_OPTIONS[name]
        else:
            odd, words = True, words + " (an option that is not known here)"
        if odd or name in several:
            out.append(words)
    return " ".join(out) or None


def _bench_context(prompt, output, depth):
    """The context llama-bench makes for its larger test: it has no option for it and takes prompt + reply + depth."""
    return max(int(prompt or 0), int(output or 0) + int(depth or 0)) or None


def _llama_bench(records):
    """llama-bench writes one line per test: -p 1024 is a prompt test, -n 256 a reply test. The two of one command become
    one row, called native-benchmark-1024x256 as the bench calls the same command. Which repetition of a test is its number
    is decided where our own records are read (parsers.llama_bench_rate, same-pass-rule)."""
    groups = defaultdict(lambda: (defaultdict(list), defaultdict(list)))
    result = ("n_prompt", "n_gen", "n_depth", "test_time", "avg_ns", "stddev_ns", "avg_ts", "stddev_ts", "samples_ns", "samples_ts")
    ran = 0  # the passes that stand earlier in the file: they have warmed the device
    for r in records:
        get = {str(k).lower(): v for k, v in r.items() if k is not None}
        p, n, d, speed = (number(get.get(k)) for k in ("n_prompt", "n_gen", "n_depth", "avg_ts"))
        samples = get.get("samples_ts") if isinstance(get.get("samples_ts"), list) else []
        passes, earlier = len(samples) or 1, ran
        ran += passes
        if not speed or bool(p) == bool(n):
            yield {"line": r[None], "skip": "is a test of prompt and reply together, which measures neither" if speed else "holds no speed"}
            continue
        build, layers = number(get.get("build_number")), number(get.get("n_gpu_layers"))
        name, device = re.split(r"[\\/]", str(get.get("model_filename") or ""))[-1], str(get.get("devices") or "")
        accel = next((w for w in re.findall(r"[a-z0-9]+", f"{device} {get.get('backends') or ''}".lower())
                      if _ACCELERATOR_OF.get(w) in ("gpu", "npu")), "cpu")
        quant = re.search(r"(?:UD-)?I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32", name, re.I)
        # llama.cpp stores a download from the Hub as <publisher>_<repository>_<file>
        hub = re.fullmatch(r"([^_]+)_(.+?-GGUF)_.+\.gguf", name, re.I)
        row = {"model": f"{hub[1]}/{hub[2]}" if hub else name or get.get("model_type"), "file": name, "runtime": "llama.cpp",
               "accelerator": "cpu" if layers == 0 or device.lower() == "none" else accel,
               "version": f"b{build:.0f}" if build else get.get("build_commit"), "threads": get.get("n_threads"),
               "bits": quant.group(0) if quant else None, "run": "later", "date": get.get("test_time")}
        samples = samples if all(map(number, samples)) else []
        read = {"n_gen": int(n or 0), "avg_ts": speed, "samples_ts": [number(v) for v in samples]}
        rate, which = llama_bench_rate(read)
        test = SimpleNamespace(row=row, line=r[None], speed=rate, which=which, computer=llama_bench_rate(read, middle=True), repetitions=len(samples), depth=int(d or 0),
                               passes=passes, earlier=earlier, said=get)
        same = tuple((k, str(v)) for k, v in sorted(get.items()) if k not in result)
        groups[same][0 if p else 1][int(p) if p else (int(n), int(d or 0))].append(test)
    values = defaultdict(set)
    for same in groups:
        for k, v in same:
            values[k].add(v)
    for same, (prompts, replies) in groups.items():
        first = next(t for tests in (prompts, replies) for found in tests.values() for t in found)
        settings = _bench_settings(first.said, {k for k, v in values.items() if len(v) > 1 and k != "n_gpu_layers"})
        for p, prompt in (prompts or {None: []}).items():
            for (n, depth), reply in (replies or {(None, None): []}).items():
                if p and depth and depth != p and depth in prompts:
                    continue  # -p 128,1024 with -d 128,1024: a reply test belongs to the prompt of its own depth
                row = {**(reply or prompt)[0].row, "prompt_tokens": p, "output_tokens": n, "depth": depth, "settings": settings, "words": {},
                       "context": _bench_context(p, n, depth),
                       "line": (prompt or reply)[0].line, "source": {}, "numbers": {}, "parts": set()}
                if p and n:
                    row["task"] = f"{PROTOCOL_TASK_PREFIX}{p}x{n}"
                counted, numbers, middle = [], {}, []
                for field, tests in (("prefill", prompt), ("decode", reply)):
                    if len(tests) > 1:
                        row["words"][field] = f"has {len(tests)} rows for it ({_lines(t.line for t in tests)}), so none is taken"
                    elif tests and field == "prefill" and tests[0].depth:
                        row["words"][field] = f"was measured after {tests[0].depth} other tokens, so it is not taken"
                    elif tests:
                        row["numbers"][(field, None)] = tests[0].speed
                        # tests of one depth come from one command, and there the reply follows every repetition of the prompt
                        own = [t for t in prompt if t.line < tests[0].line] if field == "decode" else []
                        before = sum(t.repetitions for t in own if t.depth == tests[0].depth)
                        other = tests[0].earlier - sum(t.passes for t in own)
                        after = " and ".join(f"{k} {word} passes" for k, word in ((before, "prompt"), (other, "other")) if k)
                        counted.append(f"{field} {tests[0].which}" + (f" after {after}" if after else ""))
                        numbers[(field, None)] = tests[0].computer[0]
                        middle.append(f"{field} {tests[0].computer[1]}" + (f" after {after}" if after else ""))
                    if tests:
                        row["parts"].add((field, tests[0].line))
                row["counted"] = "; ".join(counted) or None
                row["on_a_computer"] = (numbers, "; ".join(middle) or None)  # _key takes these once it knows the device
                yield row


def _lines(lines):
    lines = sorted({int(x) for x in lines})
    few = ", ".join(map(str, lines[:6])) + (" …" if len(lines) > 6 else "")
    return f"lines {few}" if len(lines) > 1 else f"line {few}"


def _option(field):
    """How a value for every row is given on the command line."""
    return f"--their-{field.replace('_', '-')} " if field in SAID_ONCE else f"--set {field}="


# what a column for the run may be called when it counts the runs, and when a 1 in it means yes, the first run
_COUNTS_RUNS = re.compile(r"(?:(?:number|no|nr|num|n|index|idx|id|of|the) )*(?:run|iteration|iter|pass|launch|loop|round|repetition|repeat|rep|attempt|trial|index)"
                          r"(?: (?:number|no|nr|num|n|index|idx|id|of|in|per|the|a|process))*")
_IS_FIRST = re.compile(r"(?:is |was )?(?:cold|first|1st|fresh|new|initial)(?: (?:run|start|launch|pass|iteration|process|or|warm|later|second|2nd|of|the|a))*")
_FIRST, _LATER = r"cold|first|1st|initial|fresh", r"warm|second|2nd|later|steady"
# "Run (0 = cold, 1 = warm)", "Run (cold = 0)"
_IS = r"\s*(?:[=:]|is\b)\s*"
_NUMBER_IS = re.compile(rf"(?<![\w.])(\d+)\+?{_IS}(?:the\s+)?({_FIRST}|{_LATER})(?=(?:\s+(?:run|start|launch|pass|one|state))*\s*(?:[,;/)\]|.\d]|and\b|$))"
                        rf"|\b({_FIRST}|{_LATER}){_IS}(\d+)(?![\w.])(?!{_IS})", re.I)
# a cell for the run that is no plain number and still shows a count from 0: "0 (cold)", "run 0", "1 (warm)"
_SHOWS_0 = re.compile(rf"\s*(?:run|iteration|pass|launch)?\s*#?(?:0+(?![\w.])(?!.*\b(?:{_LATER}))|1(?![\w.])\W*(?:{_LATER})\b).*", re.I | re.S)
_COLD_1 = re.compile(rf"\s*1(?![\w.])\W*(?:{_FIRST})\b.*", re.I | re.S)
_RUNS_FROM_1 = "their run 1 is read as the first run of a process, run 2 and up as later runs of the same process"
_RUNS_FROM_0 = "their run 0 is read as the first run of a process, run 1 and up as later runs of the same process"
_RUNS_YES_NO = "in their column for the run a 1 is read as the first run of a process, and a 0 as a later one"


class _RunNumbers:
    """How one sheet counts its runs. 1 is the first run of a process, unless a 0 stands under the same conditions too: then 0 is. The name of the column or
    a map may say it otherwise. A 0 or a 1 that nothing of this makes clear is no run at all: the row is left out, and the report asks."""

    # what tells two programs in one sheet apart. The lengths do not: they may change from run to run
    GROUP = ("device", "unit", "model", "repository", "file", "file_sha256", "bits", "runtime", "accelerator", "backend", "version", "threads", "context")

    def __init__(self, singles, records, m, fixed):
        """records: all rows of the sheet, also those that --where or a missing number leaves out."""
        self.columns = {f: sorted({s["columns"][f] for s in singles if f in (s.get("columns") or {})}) for f in ("run", *self.GROUP)}
        if fixed.get("run") is not None:  # --set wins over the column
            self.columns["run"] = []
        own = {str(k).lower(): str(v) for k, v in ((m.get("words") or {}).get("run") or {}).items()}
        spec = (m.get("columns") or {}).get("run")
        pattern = spec.get("pattern") if isinstance(spec, dict) else None
        self.numbers, self.with_0, self.cold_1, self.cells_with_0 = set(), set(), set(), set()  # the numbers of the column, and the groups that hold a 0 or a "1 (cold)"
        self.numbered_groups = set()
        for r in records:
            for c in self.columns["run"]:
                text = str(r.get(c))
                text = (re.search(pattern, text) or ["", ""])[1] if pattern else text
                text = own.get(text.lower(), text).strip()
                if re.fullmatch(r"\d+", text):
                    self.numbers.add(int(text))
                    if int(text) > 1:
                        self.numbered_groups.add(self.group(r))
                if int(text) == 0 if re.fullmatch(r"\d+", text) else _SHOWS_0.fullmatch(text):
                    self.numbers.add(0)
                    self.with_0.add(self.group(r))
                elif _COLD_1.fullmatch(text):
                    self.cold_1.add(self.group(r))
            if 0 in _numbered_runs(self.cell(r)):
                self.cells_with_0.add(self.group(r))
        self.named, self.unclear = {}, False
        names = [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(c)) for c in self.columns["run"]]
        for name in names:
            says = [(int(m[1] or m[4]), "first" if re.fullmatch(_FIRST, m[2] or m[3], re.I) else "later") for m in _NUMBER_IS.finditer(name)]
            if {0, 1} & (Counter(int(x) for x in re.findall(r"(?<![\w.])\d+(?![\w.])", name)) - Counter(n for n, _ in says)).keys():
                self.unclear = True  # "Run (0-based)", "Run (0/1 = cold/warm)"
            else:
                self.named.update(says)
        for number_, word in own.items():
            if re.fullmatch(r"\d+", number_) and not re.fullmatch(r"\s*\d+\s*", word):
                try:
                    self.named[int(number_)] = run_of(word).removesuffix("-ever")
                except CannotCompare:  # {"0": "average"}: then what is a 1?
                    self.unclear = True
        names = [" ".join(re.findall(r"[a-z]+|\d+[a-z]+", name.lower())) for name in names]
        self.counts, self.yes_or_no = all(map(_COUNTS_RUNS.fullmatch, names)), all(map(_IS_FIRST.fullmatch, names))

    def cell(self, r):
        return " ".join(str(r.get(c) or "") for f in ("runtime", "accelerator") for c in self.columns[f])

    def group(self, r):
        texts = " | ".join(str(r.get(c)) for f in self.GROUP for c in self.columns[f])
        return " ".join(_RUN_WORD.sub(" ", _RUN_NUMBER.sub(" ", texts)).lower().split())

    def read(self, n, r, typed):
        """"first" or "later", or None when it is not clear. typed: the number comes from an option and not from the sheet."""
        if typed and not self.numbers:
            return "first" if n < 2 else "later"
        if n in self.named or n > 1:
            return self.named.get(n, "later")
        other, two = self.named.get(1 - n), self.group(r) not in self.numbered_groups
        if other:
            return "later" if other == "first" else "first" if two else None
        if self.unclear or two and not self.counts and not self.yes_or_no or typed and n == 0 and 0 not in self.numbers:
            return None
        if two and not self.counts:
            return "first" if n == 1 else "later"
        if self.group(r) in self.with_0:
            return None if self.group(r) in self.cold_1 else "first" if n == 0 else "later"
        return "first" if n == 0 or not self.with_0 else None

    def said(self, n, run):
        """How the report says it."""
        if n > 1 or (n, run) == (1, "first"):
            return _RUNS_FROM_0 if n > 1 and self.with_0 else _RUNS_YES_NO if n == 1 and 0 in {*self.numbers, *self.named} else _RUNS_FROM_1
        return _RUNS_FROM_0 if (run == "first") == (n == 0) else _RUNS_YES_NO

    def cells_from_0(self, r):
        """Whether the runs named behind the runtime count from 0, or None when it is not clear."""
        groups = self.cells_with_0 | (self.with_0 if self.read(0, r, False) == "first" else set())
        return self.group(r) in groups or (None if groups else False)


@functools.lru_cache(maxsize=None)
def _numbered_runs(text):
    return {int(n) for n in _RUN_NUMBER.findall(text)}


def _name(s, m, fixed, out, said):
    """Gives a single row its key and its conditions, or notes why it cannot be compared."""
    try:
        if s.get("skip"):
            if m.get("counting") != "bench":  # there a record without a speed is another kind of test
                raise CannotCompare(s["skip"])
            return
        _key(s, m, fixed, out, said)
        out.singles.append(s)
    except TwoReadings as e:
        raise CannotCompare(f"{out.path}, line {s['line']}: {e}")
    except CannotCompare as e:
        out.left_out.append((s, f"line {s['line']} {e}"))


_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co)/([^/\s]+/[^/\s?#]+)(?:/(?:blob|resolve|tree|raw)/([^/\s]+)(?:/([^\s?#]+))?)?\S*", re.I)


def _from_link(s):
    """Repository, revision and file of a row that gives them as an address of the Hub."""
    for field in ("model", "repository", "file"):
        link = _LINK.fullmatch(str(s[field] or "").strip())
        if link:
            repo, revision, path = link.groups()
            s["repository"] = repo if field == "repository" else s["repository"] or repo
            s["revision"] = s["revision"] or revision
            s["file"] = path or None if field == "file" else s["file"] or path
            s["model"] = repo if field == "model" else s["model"]


def _cell(words):
    """A word with a number in a runtime's cell: nothing of the number may be left over behind it."""
    return re.compile(rf"(?:{words})(?![0-9a-z]|\.\d)", re.I)


_OUR_THREADS = re.compile(r"litert-lm-cpu-threads(\d+)")  # a name that only this bench gives, for runs with 8 or 16 threads
_BEFORE_A_VERSION = re.compile(r"(?<![a-z0-9])(?:version|ver|release|rel|tag|build)(?=[\s.:#]*v?\d)[\s.:#]*", re.I)
# numbers that are no condition: of a chip, a driver, a system, a language, and the width of the weights, which has its own reading
_NO_CONDITION = _cell(r"(?<![a-z0-9])(?:(?:adreno|mali|immortalis|xclipse|powervr|snapdragon|dimensity|exynos|tensor|cortex|geforce|rtx|gtx|radeon)"
                      r"(?:\s*\(tm\))?[\s-]*[a-z]{0,2}\d{1,4}[a-z]{0,2}|(?:hexagon|htp)[\s-]*v?\d{1,2}|(?:\d\s+)?gen[\s-]*\d|\d+[\s-]?bits?|\d+da\d+w|driver[\s:v.]*\d+(?:\.\d+)*"
                      r"|(?:android|ubuntu|debian|windows|macos|ios|ipados)[\s-]*(?:9|[12]\d)(?:\.\d+){0,2}|linux[\s-]*[3-7]\.\d+(?:\.\d+)*"
                      r"|python[\s-]*3\.\d{1,2}|swift[\s-]*[56](?:\.\d)?|arm64(?:-v8a)?|x86(?:[_-]64)?)")
_THREADS = _cell(r"(?<![a-z0-9])(?:-t|--threads|--num[_-]threads|--num_cpu_threads|threads?)[\s:=]*(\d+)|(?<![a-z0-9.])(\d+)[\s-]*(?:threads?|t)")
_CONTEXT = _cell(r"(?<![a-z0-9])(?:-c|--ctx-size|n_ctx|ctx|context(?:[\s-]*(?:size|length))?)[\s:=]*(\d+)|(?<![a-z0-9.])(\d+)[\s-]*(?:ctx|context)")
_RUN_NUMBER = _cell(r"(?<![a-z0-9])(?:run|launch|pass|iteration)[\s#:=]*(\d+)(?:\s*(?:of|/)\s*\d+)?(?!\s*(?:-|–|to|and|&|,)\s*\d)")
_RUN_WORD = _cell(r"(?<![a-z0-9])(?:cold|warm(?:[\s-]*up|ed)?|steady|(?:first|1st|second|2nd|third|3rd)(?!\s+(?:token|\d))|later\s+(?:run|launch|pass|iteration)s?)")
# a word turns the one beside it: "not the first run" and "first run discarded" speak of a later one, "no warm-up" of a first one
_LEAVES_OUT = r"(?:drop|discard|excl|skip|ignor|omit|remov)\w*"
_LEFT_OUT = rf"(?:\s+of\s+\d+)?(?:\s+(?:run|launch|pass|iteration|start)(?:e?s)?)?(?:\s+(?:is|was|were))?[\s(]+(?:left out|thrown away|not (?:counted|used|included|measured)|{_LEAVES_OUT})"
_FIRST_RUN = r"(?:(?:first|1st|cold)\b|run[\s#:=]*1(?!\d))"
_NOT_THE_FIRST = re.compile(rf"(?<![a-z0-9])(?:(?:not|no|without|w/o|except|but|after|minus|{_LEAVES_OUT}\.?)\s+(?:(?:the|a|measured)\s+){{0,2}}{_FIRST_RUN}|{_FIRST_RUN}{_LEFT_OUT})", re.I)
_BUT_THE_FIRST = re.compile(rf"(?<![a-z0-9])(?:(?:not|no|without|w/o|except|before|minus|{_LEAVES_OUT}\.?)\s+(?:(?:the|a|measured)\s+){{0,2}}(?:warm|second|2nd|later|steady)\w*"
                            rf"|(?:warm(?![\s-]*up)|second|2nd|later){_LEFT_OUT})", re.I)
_COUNTED = _cell(r"(?<![a-z0-9.])\d+[\s-]*(?:runs|launches|passes|iterations|repetitions|repeats)")
_INDEX = _cell(r"(?<![a-z0-9])(?:gpu|npu|device)[\s:#]*\d(?![-_+])")
# an interface has a version of its own. No release of LiteRT-LM or llama.cpp looks like one of these; of the others some do
_INTERFACE = _cell(r"(?<![a-z0-9])(?:opencl[\s:v-]*[1-3](?:\.\d)?|vulkan[\s:v-]*1\.[0-4](?:\.\d+)?|metal[\s:v-]*[1-4](?:\.\d)?|cuda[\s:v-]*(?:9|1[0-3])(?:\.\d+){0,2}"
                   r"|(?:qnn|qairt)[\s:v-]*2\.\d+(?:\.\d+)*|opengl(?:[\s-]*es)?[\s:v-]*[1-4]\.\d|direct(?:x|3d)[\s-]*1[12])")
# a release, a build, a commit, or a word that says it is none of these
_VERSION = _cell(r"(?<![a-z0-9.])(?:v?\d+(?:\.(?:\d+|x))+(?:[-._+]?(?:(?:rc|dev|alpha|beta|post|pre)\.?\d*|[ab]\d+))?(?:-pregpu)?|b\d{4,}(?:-snapdragon)?"
                 r"|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40})"
                 r"|(?<![\w.])(?:main|master|head|trunk|nightly|patched|custom|fork|dev|alpha|beta|preview|prerelease|snapshot|canary|modified|unreleased)")
_BUILD = _cell(r"(?<![a-z0-9.])(\d{5,6})")
_WITH_A_DIGIT = re.compile(r"[^\s,;/()\[\]|]*\d[^\s,;/()\[\]|]*")
_WORD_OR_SIGN = re.compile(r"[^\W\d_]+|[^\w\s.,;:/()\[\]|@-]+")
# words that change nothing about the release, the threads, the context or the run beside them. One that is missing here costs a row, never a wrong "agree".
# "threads" and "context" are missing: with their number they are taken out before, and in "Snapdragon 8 threads" the number went to the chip
_PLAIN = frozenset(_ACCELERATOR_OF) | frozenset(
    "adreno and android api app backend bench build cli delegate directx engine elite es gen genai ios ipados java kotlin launch linux lm macos main mali "
    "mlx on opengl package pass process python qairt qualcomm release run runs runtime sdk snapdragon start state swift ubuntu version windows with".split())


def _runs_in(text):
    """Which runs the words of a runtime's cell speak of: "first", "later", or both."""
    text, turned = _NOT_THE_FIRST.subn(" ", text)
    runs = {"later"} if turned else set()
    text, turned = _BUT_THE_FIRST.subn(" ", text)
    runs |= {"first"} if turned else set()
    runs |= {run_of(n) for n in _RUN_NUMBER.findall(text)}
    return runs | {"first" if re.match("first|1st|cold", word, re.I) else "later" for word in _RUN_WORD.findall(_RUN_NUMBER.sub(" ", text))}


@functools.lru_cache(maxsize=None)
def _in_the_runtime_cell(text):
    """What "LiteRT-LM v0.20.0 CPU, 4 threads, warm" says besides the runtime: {field: its values}, {field: what may speak of it}, and the numbers and the
    words that mean nothing here. Nothing for a runtime that is not known here: there the whole cell is its name."""
    name, family = next((f for f in _FAMILIES if re.search(f[0], text, re.I)), (None, None))
    if name is None:
        return {}, {}, (), ()
    rest = _BEFORE_A_VERSION.sub(" ", re.sub(name, " ", text, count=1, flags=re.I))
    rest, found = _NO_CONDITION.sub(" ", rest), {}
    for field, words in (("threads", _THREADS), ("context", _CONTEXT)):
        found[field] = [next(filter(None, m.groups())) for m in words.finditer(rest)]
        rest = words.sub(" ", rest)
    found["run"], rest = sorted(_runs_in(rest)), _RUN_WORD.sub(" ", _RUN_NUMBER.sub(" ", rest))
    counted, rest = _COUNTED.findall(rest), _INDEX.sub(" ", _COUNTED.sub(" ", rest))
    interface, rest = _INTERFACE.findall(rest), _INTERFACE.sub(" ", rest)
    found["version"], rest = _VERSION.findall(rest), _VERSION.sub(" ", rest)
    if family == "llama.cpp":
        found["version"] += [f"b{n}" for n in _BUILD.findall(rest)]
        rest = _BUILD.sub(" ", rest)
    rest = _BITS_IN_NAME.sub(" ", rest)
    return ({f: tuple({v.lower().removeprefix("v"): v for v in values}.values()) for f, values in found.items() if values},
            {"version": () if family in ("litert-lm", "llama.cpp") else tuple(interface), "run": tuple(counted)}, tuple(_WITH_A_DIGIT.findall(rest)),
            tuple(w for w in _WORD_OR_SIGN.findall(_WITH_A_DIGIT.sub(" ", rest).lower()) if w not in _PLAIN))


def _is_said(field, own, value, option, family):
    """Whether what the runtime's cell names is the row's value. A column may say more than the cell; an option has to say the same."""
    if field == "run":
        return own == value or (own, value) == ("first", "first-ever")
    if field != "version":
        return str(int(own)) == str(value)
    if option:
        return len({re.sub(r"^[vb](?=\d)", "", str(x).strip().lower()) for x in (own, value)}) == 1
    return _same_version(own, str(value), family) or _version(own, family) in re.split(r"[\s,;()/+-]+", _version(str(value), family))


def _heed_the_runtime_cell(s, fixed, taken, runs):
    """A sheet may write the release, the threads, the context or the run behind the runtime's name. That only ever leaves a row out: when the cell names
    something else than the row's column or than the option `taken` for it, and, with an option, when anything in the cell is not understood. It never
    fills a field: "before v0.21.0" and "up to 4 threads" name what was not measured."""
    cell = f"{s['runtime']} {s['accelerator'] or ''}".strip()
    from_0 = _numbered_runs(cell) and runs.cells_from_0(s.get("source") or {})
    unclear = from_0 is None and 1 in _numbered_runs(cell)
    if unclear and "run" in taken and s["run"] is not None and fixed.get("run") is None:
        raise CannotCompare(f"names run 1 in {cell!r}, and other rows of this sheet have a run 0: write first or later in a column of its own")
    found, may_be, left, words = _in_the_runtime_cell(_RUN_NUMBER.sub(lambda n: f"run {int(n[1]) + 1}", cell) if from_0 else cell)
    for field, own in found.items():
        if fixed.get(field) is None and s[field] is not None and not (field == "run" and unclear) and not all(_is_said(field, x, s[field], field in taken, s["family"]) for x in own):
            named = f"a {' and a '.join(own)} run" if field == "run" else f"{WORDS[field]} {' and '.join(own)}"
            raise CannotCompare(f"names {named} in {cell!r}, and " + (
                f"that is not {_option(field)}{s[field]}: the option is not taken for such a row. Write the right one in a column of its own" if field in taken else
                f"the column for it says {s[field]}: one of them is wrong"))
    if fixed.get("version") is None and s["version"] is not None and "version" not in taken:  # "rev0.20.0", "b.13368", "b13642-1", "LiteRT-LM 20"
        names = _squash(f"{s['model']} {s['file'] or ''}")
        for x in left:
            alone = re.fullmatch(r"[-+._#]?\d+", x) and (x[0] in "-+._" or len(left) == 1 and not words and not found)
            if (alone or re.search(r"\d[._]\d", x) or s["family"] == "llama.cpp" and re.search(r"(?<!\d)\d{5,6}(?!\d)", x)) and not (
                    re.search("[a-z]", x, re.I) and _squash(x) in names):  # "Qwen3-0.6B"
                raise CannotCompare(f"has {x!r} in {cell!r}, which looks like a version, and the column for it says {s['version']}: take it out of that cell, or correct the column")
    options = [f for f in ("version", "threads", "run", "context", "prompt_tokens", "output_tokens") if f in taken and s[f] is not None and fixed.get(f) is None]
    unclear = [x for f in options for x in may_be.get(f, ())] + list(left) + [w for w in words if {*options} & {"version", "threads", "run", "context"}]
    if options and unclear:
        raise CannotCompare(f"has {unclear[0]!r} in {cell!r}, and this program does not know what that changes: {', '.join(_option(f).strip() for f in options)} "
                            f"{'is' if len(options) == 1 else 'are'} not taken for such a row. Write the {' and the '.join(WORDS[f] for f in options)}{', each' if len(options) > 1 else ''} in a column of its own")


def _key(s, m, fixed, out, said):
    words = {f: {str(k).lower(): v for k, v in w.items()} for f, w in (m.get("words") or {}).items()}
    taken = set()  # what the options --their-… fill in
    if s.get("on_a_computer") and not handheld(fixed.get("device") or s.get("device") or said.get("device") or ""):
        s["numbers"], s["counted"] = s["on_a_computer"]  # same-pass-rule: there our number is the middle one of three repetitions
    for field in FIELDS:
        value = fixed.get(field, s.get(field))
        if field == "settings" and fixed.get(field) and s.get(field):  # what a llama-bench file says stays beside what --set adds
            value = f"{fixed[field]} {s[field]}"
        value = None if value is None or (isinstance(value, str) and _NO_NUMBER.fullmatch(value)) else value
        s[field] = words.get(field, {}).get(str(value).lower(), value) if value is not None else None
        ours = _OUR_THREADS.fullmatch(str(s["runtime"] or "").strip()) if field == "threads" and s[field] is None else None
        if ours:
            s[field] = ours[1]
        elif s[field] is None:
            s[field] = said.get(field)
            taken.add(field)
        elif field in said and str(s[field]).strip().lower() != str(said[field]).strip().lower():
            out.own_words[field] += 1
    _from_link(s)
    s["model"] = s["model"] or s["repository"] or s["file"]
    missing = [k for k in ("device", "model", "runtime") if not s[k]]
    if missing:
        column = (s.get("columns") or {}).get(missing[0])
        raise CannotCompare(f"has nothing under {column!r}: fill it in on every line (a merged cell is saved on its first line only)" if column else
                            f'has no {missing[0]}: add a column, or {_option(missing[0])}"…"')
    family, accel, backend = engine_of(str(s["runtime"]), str(s["accelerator"]) if s["accelerator"] else None)
    accel = accel or (m.get("accelerator_by_platform") or {}).get(s["platform"])
    if accel is None:
        raise CannotCompare(f"does not say whether {s['runtime']} ran on the cpu, the gpu or the npu: "
                            + (f"fill in {s['columns']['accelerator']!r}" if "accelerator" in (s.get("columns") or {}) else "add a column")
                            + ", or --their-accelerator gpu")
    s["backend"] = s["backend"] or backend
    if re.fullmatch(r"\s*\d+(\s+(launches|runs))?\s*", str(s["launches"]), re.I):
        s["launches"] = None  # how many they made, not which of them count
    s["accel"], s["family"] = accel, family
    if family not in TWO_TIMES:     # one time to the first token, whatever the column of a sheet with several runtimes is called
        s["numbers"] = {("first_token", None) if f[0] == "first_token" else f: v for f, v in s["numbers"].items()}
    s["key"] = (device_key(s["device"]), model_key(s["model"]), family, accel)
    if re.fullmatch(r"\s*\d+\s*", str(s["run"])):
        n = int(s["run"])
        run = out.runs.read(n, s.get("source") or {}, "run" in taken or fixed.get("run") is not None)
        if run is None:
            raise CannotCompare(f"has the run {str(s['run'])!r}, and this sheet does not make clear whether that is a first or a later one: {_which('run', str(s['run']), 'first', 'later')}")
        out.read_as["run"] = out.read_as["run"] if n > 1 and "run" in out.read_as else out.runs.said(n, run)
        s["run"] = run
    s["run"] = run_of(s["run"]) if s["run"] is not None else None
    s["date"], s["stamp"] = date_of(s["date"], out)
    mark = s.get("mark") or "."
    s["clock"] = number(re.sub(r"\s*(%|percent|down)", "", str(s["clock"])), mark, WORDS["clock"], percent=True) if s["clock"] is not None else None
    for field in ("prompt_tokens", "output_tokens", "context", "depth", "threads"):
        value = s[field]
        if field == "threads" and re.fullmatch(r"((engine|runtime)('s)? )?default", str(value).strip().lower()):
            s[field] = ENGINE_DEFAULT
            continue
        if isinstance(value, str):  # a count: a mark before three digits is not a decimal one
            value = re.sub(r"(?<=\d)[., \u00a0\u202f'](?=\d{3}(\D|$))", "", value)
        if field == "context" and re.fullmatch(r"((the )?(file|bundle|model)('s)?[- ])?default", str(value).strip().lower()):
            s[field] = FILE_DEFAULT
            continue
        count = number(value, mark, WORDS[field])
        if count is None and value is not None:
            s["odd"] = {**s.get("odd", {}), field: str(s[field])}  # "1K", "a short story", "4 big cores"
        s[field] = int(count) if count is not None else None
    _heed_the_runtime_cell(s, fixed, taken, out.runs)
    s["bits"] = s["bits"] if s["bits"] not in (None, "") else bits_in_name(s["file"], s["model"])
    s["path"] = str(s["file"] or "").strip().strip("/")
    s["file"] = os.path.basename(s["path"]) or None
    said = str(s["revision"] or "").strip()
    s["state"] = said if said.lower() != "main" else ""  # what the Hub is asked for; the main branch is every day another state
    s["revision"] = None if re.fullmatch(r"main|[0-9a-f]{7,39}", said, re.I) else s["revision"]
    for field, size in (("file_sha256", 64), ("revision", 40)):
        text = str(s[field] or "").strip().lower()
        if text and not re.fullmatch(rf"[0-9a-f]{{{size}}}", text):
            out.read_as[field] = f"{text!r} is not used as a {field.replace('_', ' ')}: that has {size} hexadecimal digits"
            text = ""
        s[field] = text or None
    if s["unit"] is None and re.match(r"(SM-|iPhone\d|iPad\d|Mac\d)", str(s["device"])):
        s["unit"] = str(s["device"])


def date_of(value, out):
    """(the date as written, the same as text that sorts by time)."""
    if value is None:
        return None, ""
    text = str(value).strip()
    day = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text)
    if not day:
        out.read_as["date"] = (f"their dates are not written as YYYY-MM-DD ({text!r}): of two sittings the later one in the "
                               "file counts as the newer")
        return text, ""
    return text, "{}-{:0>2}-{:0>2}".format(*day.groups()) + text[day.end():]


def clock_early(r):
    """Whether the summary flags this run's prompt speed as wrong (column run_flags)."""
    return CLOCK_EARLY in (r.get("run_flags") or "").split(",")


@functools.lru_cache(maxsize=None)
def passes(text):
    """((phase, which repetition, the passes before it), …) from the words of the summary's bench_pass or of a sheet:
    "prefill 1 of 5; decode 2 of 5 after 5 prompt passes". Words without a phase hold for both. How many repetitions
    follow the counted one is no condition: they come after it, and our own runs of five and of two are one row. Words
    that are not understood to their end stay as they are, with None for the passes before."""
    out = {}
    for part in str(text or "").lower().split(";"):
        m = re.fullmatch(r"(?:(prefill|prompt|decode|reply)(?: speed)?:?\s+)?(.+)", part.strip())
        if not m:
            continue
        read = re.fullmatch(r"(?:(first|\d+|only \d+|middle of \d+ to \d+) of \d+|(?:the )?mean of (\d+))(?: after (.+) pass(?:es)?)?", m[2])
        if read and read[3] and not re.fullmatch(r"\d+ (prompt|other)( passe?s? and \d+ other)?", read[3]):
            read = None
        which = (m[2], None)
        whole = re.fullmatch(r"runs? (\d+)(?: ?(?:to|-|–) ?(\d+))?(?: of \d+)?", m[2])
        if whole:  # passes of prompt and reply in one process, each a run
            which = (f"run {whole[1]}-{whole[2] or whole[1]}", "0")
        elif read:
            which = ("1" if "first" == read[1] or read[2] == "1" else read[1] or f"mean of {read[2]}", read[3] or "0")
        for phase in ("prefill", "decode") if not m[1] else ("prefill",) if m[1] in ("prefill", "prompt") else ("decode",):
            out[phase] = which
    return tuple(sorted((phase, *which) for phase, which in out.items()))


def _as_text(value, field):
    """One condition as text, the same for two ways to write one thing."""
    return str(passes(value)) if field == "counted" else str(value)


def _same(s, counting):
    """What two rows of one set have in common when they measure the same thing. A task of this bench sets the output length,
    and a reply may end early. The clock limit tells the rows of another set apart; in ours it is read, never set."""
    return tuple(_as_text(s[f], f) for f in FIXED + IDENTITY if f != "output_tokens" or not (counting and s["task"])
                 ) + (() if counting else (str(s["clock"]),))


def _meet(row, lines, singles):
    """Rows of another set that nothing this program reads tells apart. Their median is a number nobody measured, so none is
    taken; row.met says which rows they are and which columns could tell them apart."""
    lines = sorted({*lines, *row.lines})
    row.singles = row.singles + [s for s in singles if s not in row.singles]
    row.lines, row.values, row.medians, row.words = lines, {}, {}, {}
    apart = {}
    for column in dict.fromkeys(c for s in row.singles for c in s["source"] if c is not None and c not in s.get("measured", ())):
        found = list(dict.fromkeys(str(s["source"].get(column) or "nothing")[:40] for s in row.singles))
        if len(found) > 1:
            apart[column] = found
    told = "; ".join(f"{c}: {', '.join(v[:4])}" + (" …" if len(v) > 4 else "") for c, v in list(apart.items())[:4])
    row.met = (f"{len(lines)} rows ({_lines(lines)}) have the same conditions here, so no number is taken from them. "
               + (f"They differ in {told}" if told else "No other column tells them apart"))


def collect(data, keys=None):
    """Fills data.rows: the runs of ours with the same conditions and sitting become one row. Two rows of another set never
    do: they are repeated runs only if somebody says so. keys: only these."""
    groups = defaultdict(list)
    for s in data.singles:
        if keys is not None and s["key"] not in keys:
            continue
        s["day"] = s["stamp"][:10] or str(s["date"] or "")
        sitting = str(s["session"] or "") or s["day"]
        if s["session"] == "flat":  # device-runs.csv: records from before the campaign folders; the day is the sitting
            sitting = "flat " + s["day"]
        groups[(s["key"], sitting, s["day"], s["device"], _same(s, data.counting)) if not data.counting else
               (s["key"], sitting, "", s["device"], _same(s, True))].append(s)
    data.rows, data.uncounted = [], []
    for (key, sitting, *_), runs in groups.items():
        counted, notes = runs, []
        if data.counting:
            low_too = data.capped or os.path.basename(sitting) in data.capped_in
            verdicts = [(s, why_not_counted(s["source"], low_too)) for s in runs]
            counted = [s for s, why in verdicts if not why]
            capped = [s["source"] for s in counted if s["source"].get("cpu_capped") == "true"]
            falls = [v for v in (fnum(r.get("cpu_cap_drop_pct")) for r in capped) if v is not None]
            if capped:
                notes.append(f"the clock limit fell in {len(capped)} of {len(counted)} runs"
                             + (f", by up to {max(falls):.0f} %" if falls else ""))
            if len(counted) < len(runs):
                more = len(runs) - len(counted)
                notes.append(f"{more} more run{'s' if more > 1 else ''} did not count")
            warm = {s["source"].get("thermal_initial") for s in counted} - {"", None, "nominal"}
            if warm:
                notes.append(f"the device was not cool at the start ({', '.join(sorted(warm))})")
            notes += filter(None, [words([s["source"] for s in counted]) for words in (run_flags.told_words, run_flags.noted_words, run_flags.stopped_words, file_words)])
            if any(clock_early(s["source"]) for s in counted):
                notes.append("prompt speed left out: until 2026-12-05 the app stopped llama.cpp's prompt clock too early; its "
                             "decode is a few percent too low")
        first = runs[0]
        row = SimpleNamespace(**{f: first[f] for f in FIELDS}, key=key, family=first["family"], accel=first["accel"],
                              sitting=sitting, line=first["line"], notes=notes, values={}, medians={}, words={}, mem_apart="",
                              parts=first.get("parts"), record=None, absent=None, origin=set(), side=data, file_open=None, settles=None, serial=None, origin_text="",
                              day=max(s["day"] for s in runs), job=None, rest=None, heat=set(), met=None, singles=[first], lines=[first["line"]], counted_reply=False,
                              ceiling=None if first["clock"] is None else [first["clock"]] * 2, stamp=first["stamp"], runs=[])
        if len(runs) > 1 and not data.counting:
            _meet(row, [s["line"] for s in runs], runs)
            data.rows.append(row)
            continue
        if not counted:
            why = Counter(w for _, w in verdicts)
            row.why = "; ".join(f"{n} runs: {w}" if n > 1 else f"1 run: {w}" for w, n in why.most_common())
            row.why += " (--include-cpu-capped counts such runs)" if any("clock limit" in w for w in why) else ""
            data.uncounted.append(row)
            continue
        if data.counting:
            row.bits = arm_row([counted[0]["source"]])["quant"].rstrip("†")
            row.record = (counted[0]["source"].get("source"), counted[0]["source"].get("source_record"))
            row.origin_text = " ".join(filter(None, row.record if str(row.record[0]).endswith((".jsonl", ".jsonl.attempt1")) else row.record[:1]))
            if os.path.isdir(data.path) and not str(row.record[0]).startswith("results/raw/"):
                row.origin_text = os.path.join(data.path, row.origin_text)
            down = [fnum(s["source"].get("cpu_cap_start_drop_pct")) for s in counted]
            row.ceiling = None if None in down else [min(down), max(down)]
            row.clock = statistics.median(down) if row.ceiling else None
            row.heat = {s["source"].get("thermal_initial") or "" for s in counted}
            row.mem_apart = next((why for s in counted if (why := memory_apart(s["source"]))), "")
            row.origin = {(os.path.basename(s["source"].get("source") or ""), s["source"].get("source_record"), s["date"])
                          for s in counted}
            row.runs = [(s["source"].get("source"), s["source"].get("source_record")) for s in counted]
        lengths = [s["output_tokens"] for s in counted if s["output_tokens"]]
        row.output_tokens = round(statistics.median(lengths)) if lengths else None
        if data.counting and reply_counted(s["source"] for s in counted):
            row.counted_reply = True
            notes.append("the reply's length was counted from the stored reply")
        row.stamp = max(s["stamp"] for s in counted)
        for s in counted:
            row.words.update(s["words"])
        row.values, row.medians = _medians(counted, data)
        # a cold run is one launch; an Android launch may hold later runs too, and they carry its time. The first launch may be
        # one that does not count, after an install: then nothing more is left out
        if data.counting and (row.run == "first" or first["source"].get("platform") == "android" and row.run == "later"):
            launch = min(s["stamp"] for s in runs)
            row.rest = _medians([s for s in counted if s["stamp"] != launch], data)
        data.rows.append(row)


def _medians(counted, data):
    """({number: the value of each run}, {number: their median}) of the runs that count."""
    values = {}
    for s in counted:
        for field, value in s["numbers"].items():
            if not (field[0] == "prefill" and data.counting and clock_early(s["source"])):
                values.setdefault(field, []).append(value)
    if len(values.get(("first_token", MEASURED), ())) < len(values.get(("first_token", PRINTED), ())):
        values.pop(("first_token", MEASURED), None)     # a number is a measured one only when every run of it is
    return values, {field: v[0] if len(v) == 1 else statistics.median(v) for field, v in values.items()}


_REST = re.compile(r"(?:median of (?:\d+|all) )?(?:without|not|except|but|skip(?:s|ping)?|leav(?:es|ing) out)(?: the)? first(?: (?:launch|run|one))?"
                   r"|(?:the )?first(?: (?:launch|run|one))? (?:is )?(?:left out|excluded|skipped|dropped)")
_EVERY = re.compile(r"(?:median of )?(?:all|every)(?: \d+)?(?: (?:launch(?:es)?|runs?))?|median(?: of \d+)?")


def as_they_count(t, o):
    """(our row with its numbers taken over the launches that theirs takes, why there is no such number)."""
    said = re.sub(r"\s+", " ", str(t.launches or "").strip().lower())
    if not said or _EVERY.fullmatch(said):
        return o, None
    if not _REST.fullmatch(said):
        return o, f"theirs counts its launches as {t.launches!r}, and that is not known here"
    if o.rest is None:
        return o, "theirs leaves out the first launch, and ours does not say which of its runs that is"
    if not o.rest[1]:
        return o, "theirs leaves out the first launch, and ours holds no launch after the first"
    return SimpleNamespace(**{**vars(o), "values": o.rest[0], "medians": o.rest[1], "notes": o.notes + ["without the first launch, as theirs"]}), None


def newest_only(data):
    """Leaves out the earlier numbers of a row that was measured again under the same conditions."""
    best, data.older = {}, 0
    for row in data.rows:
        same = (row.key,) + _same(vars(row), data.counting)
        other = best.get(same)
        if other is None:
            best[same] = row
        elif not data.counting and row.stamp == other.stamp and (row.stamp or row.day == other.day):
            _meet(other, row.lines, row.singles)  # two sittings, and nothing says which one is the newer
        else:
            data.older += 1
            if row.stamp >= other.stamp:
                best[same] = row
    data.rows = sorted(best.values(), key=lambda r: r.line)


# ------------------------------------------------------------------------------------------------ conditions

@functools.lru_cache(maxsize=1)
def _listed_files():
    """{(repository, file, commit): sha256}, as the model list read them from the Hub."""
    try:
        with open(MODEL_LIST, encoding="utf-8") as fh:
            files = [f for m in json.load(fh)["models"] for f in m["files"]]
    except (OSError, ValueError, KeyError, TypeError):
        return {}  # an exported scripts folder has no list
    return {(str(f.get("repo")).lower(), os.path.basename(str(f.get("file"))).lower(), f.get("revision")): f.get("sha256")
            for f in files if f.get("file")}


def repository(row, as_written=False):
    """"publisher/name" as the sheet or the record names it, else of a model id that has both, else None. as_written: the Hub tells capital letters from small ones."""
    parts = str(row.repository or row.model or "").strip().split("/")
    name = "/".join(parts[:2]) if len(parts) in (2, 3) and all(parts) else None
    return name if as_written or not name else name.lower()


def _known_here(ours):
    """({(repository, file): {sha256}} of the model list and the list of bits, the same of the rows of our side,
    {(repository, file, commit): sha256} of the model list)."""
    known, measured, at = defaultdict(set), defaultdict(set), {}
    for (repo, file, revision), sha in _listed_files().items():
        known[repo, file].add(sha)
        at[repo, file, revision] = sha
    try:
        with open(FILE_BITS, encoding="utf-8") as fh:
            read = {sha: str(x.get("read_from")).lower().split("/") for sha, x in json.load(fh).items()}
    except (OSError, ValueError, AttributeError):
        read = {}
    for sha, parts in read.items():
        known["/".join(parts[:2]), parts[-1]].add(sha)
    for s in ours.singles:
        repo = repository(SimpleNamespace(repository=s["repository"], model=s["model"]))
        if s["file_sha256"] and repo and s["file"]:
            before = repo.replace("/", "_") + "_"  # a phone keeps the file under publisher_name_file
            measured[repo, s["file"].lower().removeprefix(before)].add(s["file_sha256"])
    return known, measured, at


def _day(stamp):
    return stamp[:10]


def _of_hub(t, history):
    """(sha256 or None, what is said about it, the column that would settle it) for a file by its history on the Hub."""
    name = t.singles[0].get("path") or t.file
    state = t.singles[0].get("state")
    if state:
        if not re.fullmatch(r"[0-9a-f]{7,40}", state, re.I):
            return None, f"the revision {state!r} is no commit, and only the main branch is looked at: give the commit or the sha256", "Model revision"
        return history.at(state.lower(), name), f"looked up on the Hub at revision {state[:8].lower()}", None
    contents, day = history.contents(name), _day(str(t.day or ""))
    first = _day(contents[0].since)
    if day and day < first:
        return None, f"public under this name since {first}, and theirs is of {day}", "SHA256"
    if len({c.sha256 for c in contents}) == 1:
        return contents[0].sha256, f"looked up on the Hub: one content since {first}", None
    starts = list({c.sha256: _day(c.since) for c in reversed(contents)}.values())[::-1]  # of a content that came back its first day
    several = f"{len(starts)} files were public under this name, from {', '.join(starts[:-1])} and {starts[-1]}"
    if not day:
        apart = all(a.until and a.until <= b.since for a, b in zip(contents, contents[1:]))  # else one of them was pushed at a time nobody knows
        return None, f"{several}: give the {'date of the measurement or the ' if apart else ''}revision", "Date" if apart else "Model revision"
    # a day of theirs has no time zone, and a file may have been fetched the day before
    near_by = [str(datetime.date.fromisoformat(day) + datetime.timedelta(days=n)) for n in (-1, 1)]
    then = [c for c in contents if _day(c.since) <= near_by[1] and (c.until is None or _day(c.until) >= near_by[0])]
    if len({c.sha256 for c in then}) != 1:
        return None, f"{several}, and the date of theirs, {day}, does not settle which: give the revision or the sha256", "Model revision"
    until = f"until {_day(then[-1].until)}" if then[-1].until else "on,"
    return then[0].sha256, f"looked up on the Hub: {len(starts)} contents, the one from {_day(then[0].since)} {until} by the date of theirs", None


def name_files(rows, ours, offline=False):
    """Gives the rows that name a repository and a file, and no hash, the hash of that file, or says why it stays open. The history of the
    file on the Hub answers; without a network the files this repository knows do. A name alone is never enough."""
    for t in rows:
        several = "an MLX model is a folder" if t.family == "mlx" else "the file is one part of its model" if _SHARD.search(str(t.file)) else None
        if several and not t.file_sha256 and not t.revision:
            t.file_open, t.settles = f"{several}: give the commit on the Hub, with all 40 digits", "Model revision"
    rows = [t for t in rows if t.file and not t.file_sha256 and repository(t) and t.family != "mlx" and not _SHARD.search(t.file)]
    histories = {repository(t): hub_history.Repository(repository(t, as_written=True)) for t in rows}
    silent = {repo: "the Hub was not asked (--offline)" for repo in histories if offline}

    def ask(t):
        if repository(t) in silent or len(silent) > 1:  # one repository may be slow; after two without an answer the Hub is left alone
            return None
        try:
            return _of_hub(t, histories[repository(t)])
        except hub_history.NotFound as e:
            return None, str(e), "SHA256"
        except hub_history.NoAnswer as e:
            silent.setdefault(repository(t), str(e))
            return None

    if rows and not offline:
        print("Asking the Hugging Face Hub which bytes their files held (--offline does not ask) ...", file=sys.stderr)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(ask, rows))
    listed, measured, at = _known_here(ours) if None in answers else ({}, {}, {})
    for t, answer in zip(rows, answers):
        if answer is None:
            name, state = (repository(t), t.file.lower()), str(t.singles[0].get("state") or "").lower()
            why = silent.get(name[0]) or next(iter(silent.values()))
            found = {sha for sha in listed.get(name, ()) if sha}
            every = found | measured.get(name, set())
            if state:  # a revision that is given names one state, and no other counts
                there = {sha for (*n, commit), sha in at.items() if tuple(n) == name and commit and len(state) > 6 and commit.startswith(state)}
                answer = ((*there, f"{why}; from this repository's own list, revision {state[:8]}", None) if len(there) == 1 else
                          (None, f"{why}; this repository's own list has no file of this name at revision {state[:12]}", "SHA256"))
            else:
                answer = ((*found, f"{why}; from this repository's own list, the one content it knows", None) if len(found) == len(every) == 1 else
                      (None, f"{why}; " + (f"this repository knows {len(every)} files of this name" if len(every) > 1 else "this repository's own list has no file of this name"), "SHA256"))
        t.file_sha256, words, t.settles = answer
        if t.file_sha256:
            t.notes.append(f"file: {words}")
        else:
            t.file_open = words


def _record(row, source, key):
    """(where the record of a run lies, "" when it is not here; the record, None when it cannot be read)."""
    path = next((p for p in (os.path.join(r, str(source)) for r in row.side.roots) if os.path.exists(p)), "")
    try:
        if path.endswith((".jsonl", ".jsonl.attempt1")):
            return path, keyed_jsonl(path).get(key) or {}
        with open(path, encoding="utf-8") as fh:
            return path, json.load(fh)
    except (OSError, ValueError, TypeError):
        return path, None


def _passes_of_the_app(row):
    """Which passes of a process a row of the app's forced benchmark is, from its records: "runs 2 to 4", or None.
    `run` of the row says no more than first or later."""
    said = [record_conditions.read(record) for _, record in (_record(row, *run) for run in row.runs) if record]
    if not said or len(said) < len(row.runs) or not all(r.run for r in said):
        return None
    low, high = min(r.run for r in said), max(r.run for r in said)
    return f"run {low}" if low == high else f"runs {low} to {high}"


def from_record(row):
    """Threads, context size, file hash, chip and phone of a row of device-runs.csv: they are in the run's record, not in the
    table."""
    if row.record is None:
        return
    source, key = row.record
    row.record = None
    path, record = _record(row, source, key)
    row.absent = None if path else str(source)
    if record is None:
        return
    cond, model = record.get("conditions") or {}, record.get("model") or {}
    launches = cond.get("launches") if isinstance(cond.get("launches"), list) else []
    # one command, or one for each launch: a llama-bench run has two
    commands = [str(c["engineCommand"]) for c in (cond, *launches) if isinstance(c, dict) and c.get("engineCommand")]
    said = [re.search(r"(?:^|\s)(?:-t|--threads|--num_threads|--num_cpu_threads|--cpu_threads)[ =](\d+)", c) for c in commands]
    said = {int(m.group(1)) if m else ENGINE_DEFAULT for m in said if m or row.accel == "cpu"}
    threads = number(cond.get("intraOpThreads") or cond.get("threads") or cond.get("cpuThreads"))
    default = ENGINE_DEFAULT if row.accel == "cpu" and cond.get("threads") else None
    row.engine_chose = cond.get("threadsChosenBy") == "engine"
    row.threads = row.threads or (int(threads) if threads else default if not said else said.pop() if len(said) == 1 else None)
    # the phone runner never gave LiteRT-LM a thread count, and until 2026-12-23 it left the command out of some records
    runner = (record.get("provenance") or {}).get("harness") == "android/bench/run_cell.py"
    if row.threads is None and not commands and runner and (row.family, row.accel) == ("litert-lm", "cpu"):
        row.threads = ENGINE_DEFAULT
        row.notes.append("threads: the engine's default, the runner sets none (the record holds no command)")
    known = record_conditions.read(record, path)
    if row.threads is None and known.threads and row.accel == "cpu":
        row.threads = known.threads
        row.notes.append(f"threads: {known.threads}, {known.why['threads']}")
    mask = re.match(r"taskset (\w+)", str(cond.get("cpuAffinity") or ""))
    if mask and row.accel == "cpu":  # the run was kept on some of the phone's cores
        row.settings = row.settings or mask.group(0)
    row.repository = known.repo or row.repository
    row.revision = row.revision or known.revision
    row.file_sha256 = (row.file_sha256 or known.sha256
                       or _listed_files().get((repository(row), str(row.file or "").lower(), row.revision)))
    if known.sha256 and known.why["file"] not in ("the record", "the commit the record names"):
        row.notes.append(f"file: its sha256 is from {known.why['file']}")
    if row.context is None and known.context and row.family != "mlx":
        row.context = known.context
    if row.counted is None and row.family == "llama.cpp" and row.platform in ("mac", "ios") and \
            str(row.task or "").startswith(PROTOCOL_TASK_PREFIX):
        row.counted = _passes_of_the_app(row)
    ubatch = re.match(r"\d+", str(cond.get("ubatch") or ""))
    if row.counted and ubatch and ubatch.group(0) not in _BENCH_OPTIONS["n_ubatch"]:
        row.settings = row.settings or f"n_ubatch={ubatch.group(0)}"
    if row.context is None and cond.get("contextTokens") == "bundle-default":
        row.context = FILE_DEFAULT
    if row.context is None and cond.get("contextTokens") == "llama-bench-managed" and row.depth is not None:
        row.context = _bench_context(row.prompt_tokens, row.output_tokens, row.depth)
    device, lab = record.get("device"), cond.get("ddp")
    row.job = lab.get("jobId") if isinstance(lab, dict) else None
    if isinstance(device, dict):
        row.serial = device.get("serialSha256")  # the records hold a hash, no serial
        row.chip = row.chip or device.get("soc")


@functools.lru_cache(maxsize=None)
def _version(text, family):
    low = str(text).strip().lower()
    for pat, name in _FAMILIES:
        if name == family:
            low = re.sub(pat, "", low)
    low = re.sub(r"^[^a-z0-9]*(?:(?:build|version|release|tag)[^a-z0-9]*)?(?:[vb](?=\d))?", "", low.strip())
    return re.sub(r"(\.0)+$", "", low) if re.fullmatch(r"[\d.]+", low) else low


def _same_version(a, b, family):
    a, b = _version(a, family), _version(b, family)
    short, long = sorted((a, b), key=len)
    return a == b or (re.fullmatch(r"(?=.*[a-f])[0-9a-f]{7,}", short) is not None and long.startswith(short))


def _release(text):
    """(version, kind): a llama.cpp build and a LiteRT-LM release have several files, and our name of one says which it is when it
    is not the plain one, "b12345-snapdragon". The commit in "b12345-0123abcde" is no kind: a build has one commit."""
    m = re.fullmatch(r"(b?\d+|v?[\d.]+(?=-pregpu$))-(?:[0-9a-f]{7,}|([a-z][\w-]*))", str(text or "").strip().lower())
    return (m[1], m[2]) if m else (text, None)


_SHARD = re.compile(r"-\d{5}-of-\d{5}\.")


def _file_status(t, o):
    """Only the hash of its bytes, or its repository, name and commit there, says that two files are one: publishers use the
    same names, and some files were changed under one name."""
    if t.file_sha256 and o.file_sha256:
        one, other = (measured_files.model_sha256(str(r.file_sha256).lower()) for r in (t, o))
        if one == other:
            return SAME
        several = t.family == "mlx" or any(_SHARD.search(str(r.file)) for r in (t, o))
        if not several or t.side.counting and o.side.counting:
            return DIFFERS  # for a folder or numbered shards ours is one hash of all their files, theirs may be that of one of them
    commit = t.revision and t.revision == o.revision and repository(t) and repository(t) == repository(o)
    if t.family == o.family == "mlx" and commit:
        return SAME  # MLX loads the whole folder, and one commit has one
    by_name = _name_status(t, o)
    return UNKNOWN if by_name == SAME and not commit else by_name


def _name_status(t, o):
    if not t.file or not o.file:
        return UNKNOWN
    names = [str(r.file).lower() for r in (t, o)]
    kinds = {m.group(0) for m in map(_MODEL_FILE.search, names) if m}
    short, long = sorted((_MODEL_FILE.sub("", n) for n in names), key=len)
    if len(kinds) > 1:
        return DIFFERS
    if short == long:
        return SAME
    inside = re.search(r"(^|[_\-.])" + re.escape(short) + r"($|[_\-.])", long)
    if model_key(short) == t.key[1]:  # one name may carry the publisher before it
        return SAME if inside and long.endswith(short) else DIFFERS
    # "model.gguf" and "int4" do not say which file it is; "wi8_afp32" beside a name without it does
    return UNKNOWN if inside or not re.search(r"\d", short) else DIFFERS


_SAMSUNG = re.compile(r"SM-[A-Z]\d{3}[A-Z0-9]*", re.I)


def _chip_status(t, o):
    """A Galaxy phone of one name is sold with two chips. Its model number says which one it has, its name does not."""
    a, b = (_squash(str(r.chip or "")) for r in (t, o))
    if a and b:
        short, long = sorted((a, b), key=len)
        code = re.compile(r"[a-z]+\d{3,}[a-z]?")  # SM8850; a name such as "Snapdragon 8 Elite" cannot be held against it
        return SAME if short in long else DIFFERS if code.fullmatch(a) and code.fullmatch(b) else UNKNOWN
    if not re.match(r"galaxy|sm-?[a-z]\d{3}", t.key[0]):
        return SAME
    models = [m.group(0).upper() if m else None for m in (_SAMSUNG.search(str(r.device)) for r in (t, o))]
    return SAME if models[0] and models[0] == models[1] else UNKNOWN


_COMPUTER = re.compile(r"\b(i?mac|macbook|mac\d+,\d+|m\d|laptop|desktop|pc|windows|linux|rtx|ryzen|xeon|server|core (ultra|i\d))\b", re.I)


def phone_cpu(t, o):
    """Whether the pair ran on a phone's CPU: there the clock limit moves a number by up to two times."""
    platforms = {t.platform, o.platform} - {None, ""}
    if t.accel != "cpu":
        return False
    return bool(platforms & {"android", "ios"}) if platforms else not any(_COMPUTER.search(str(r.device)) for r in (t, o))


def _clock_status(t, o):
    if "ios" in (t.platform, o.platform) and all(r.heat == {"nominal"} or not r.side.counting and r.ceiling == [0, 0] for r in (t, o)):
        return SAME  # no program can read the limit there; a cool phone is what stands in for it, and for a sheet's "0 % down"
    alike = ceilings_alike(t.ceiling, o.ceiling, bool(t.job) and t.job == o.job)
    return UNKNOWN if alike is None else SAME if alike else DIFFERS


def _unit_status(t, o):
    """Two phones of one model are two units; only a serial number (its hash) says that they are one."""
    if t.serial and o.serial:
        return SAME if t.serial == o.serial else DIFFERS
    lab = re.compile(r"\s*\(DDP [^)]*\)")
    a, b = (lab.sub("", str(r.unit or "")).lower() for r in (t, o))
    if t.side.counting and o.side.counting and bool(lab.search(str(t.device))) != bool(lab.search(str(o.device))):
        return DIFFERS
    return DIFFERS if a and b and a != b else UNKNOWN


@functools.lru_cache(maxsize=None)
def _bits(text):
    low = re.sub(r"\s+", " ", text.strip().lower()).replace(" - medium", "_m").replace(" - small", "_s")
    gguf = re.search(r"(?:ud-)?\bi?q\d+(?:_[a-z0-9]+)+", low)
    return gguf.group(0) if gguf else re.sub(r"[^a-z0-9.]+", " ", low).strip()


_WIDTH = re.compile(r"(?<![a-z0-9])(?:(?:ud[-_])?i?q(\d+)|(?:u?int|wi|w)(\d+)|\d+da(\d+)w|(\d+)(?:[-_ ]?bits?|w)(?![a-z])|mixed(\d)(\d)(?!\d))")


@functools.lru_cache(maxsize=None)
def _widths(text):
    """The bits of a file's weights as its label names them, in its order: "mixed: INT4 block-32, others INT8" -> (4, 8)."""
    low = str(text).strip().lower()
    alone = re.fullmatch(r"(?:b?fp?)?(\d+)", low)
    found = [alone.group(1)] if alone else [w for m in _WIDTH.finditer(low) for w in m.groups() if w]
    return tuple(dict.fromkeys(found))


def _bits_status(a, b):
    words, widths = [_bits(str(x)) for x in (a, b)], [_widths(x) for x in (a, b)]
    if any(w.startswith("unrecorded") for w in words):
        return UNKNOWN
    if words[0] == words[1]:
        return SAME
    if not all(widths) or set(widths[0]) != set(widths[1]):
        return DIFFERS if all(widths) and not set(widths[0]) & set(widths[1]) else UNKNOWN
    if all(re.fullmatch(r"(ud-)?i?q\d+(_[a-z0-9]+)+", w) for w in words):
        return DIFFERS  # Q4_0 and Q4_K_M are two recipes; "int4" beside one of them says how many bits, not which recipe
    return SAME if all(re.fullmatch(r"(?:u?int|wi|w|i|q)? ?\d+(?: ?bits?)?", w) for w in words) else UNKNOWN


def _labels_contradict(a, b):
    """Two labels of one file that cannot both be right. "int4" may stand for a file whose first bits are 4."""
    a, b = _widths(a), _widths(b)
    return bool(a and b) and set(a) != set(b) and not (a[0] == b[0] and 1 in (len(a), len(b)))


def _one_pass(a, b):
    """Whether two numbers of one phase are the same repetition; a, b: [which, the passes before it], or None."""
    if not a or not b:
        return UNKNOWN
    if a == b:  # a mean that does not say of how many repetitions is not known to be the other one
        return UNKNOWN if "mean" in a[0] and not re.search(r"\d", a[0]) else SAME
    runs = [re.fullmatch(r"run (\d+)-(\d+)", x[0]) for x in (a, b)]
    if all(runs):  # run 3 is one of runs 2 to 4: each has whole runs before it. The first has none: a mean with it is no later run
        (low, high), (other_low, other_high) = (tuple(map(int, r.groups())) for r in runs)
        return SAME if 1 not in (low, other_low) and low <= other_high and other_low <= high else DIFFERS
    return UNKNOWN if None in (a[1], b[1]) else DIFFERS


def _counted_status(t, o):
    """Which repetition the numbers are, for each phase whose number both sides have."""
    phases = {"prefill": ("prefill", "first_token"), "decode": ("decode",)}
    both = [p for p, names in phases.items() if all(any(f[0] in names for f in r.medians) for r in (t, o))] or list(phases)
    theirs, ours = ({p: found for p, *found in passes(r.counted)} for r in (t, o))
    return max(_one_pass(theirs.get(p), ours.get(p)) for p in both)


def status(field, t, o):
    """SAME, NEARLY, UNKNOWN or DIFFERS for one condition of a pair."""
    special = {"file": _file_status, "unit": _unit_status, "chip": _chip_status, "clock": _clock_status,
               "counted": _counted_status}.get(field)
    if special:
        return special(t, o)
    a, b = getattr(t, field), getattr(o, field)
    given = a not in (None, "") and b not in (None, "")
    if field == "bits" and _file_status(t, o) == SAME:
        return UNKNOWN if given and _labels_contradict(a, b) else SAME
    if not given:
        return UNKNOWN
    if field == "version":
        (a, kind), (b, other) = _release(a), _release(b)
        return DIFFERS if not _same_version(a, b, t.family) or kind and other and kind != other else SAME if kind == other else UNKNOWN
    if field == "bits":
        return _bits_status(a, b)
    if field == "output_tokens" and a != b and near(a, b):
        return NEARLY  # of the prompt every token counts: LiteRT-LM fills 128 at a time
    if field == "threads" and any(d == ENGINE_DEFAULT and getattr(r, "engine_chose", False) for d, r in ((a, o), (b, t))):
        return SAME  # theirs gave no number, and ours is the number the engine took when given none
    if field in ("threads", "context") and a != b and {ENGINE_DEFAULT, FILE_DEFAULT} & {a, b}:
        return UNKNOWN
    return SAME if str(a).strip().lower() == str(b).strip().lower() else DIFFERS


def weighs(field, t, o):
    """What a condition that is not known does to a pair: "out" keeps it from being compared, "beside" is named under the
    row, "" is a condition that neither side gives and that does not matter there."""
    a, b = (getattr(r, field) not in (None, "") for r in (t, o))
    one, ours_twice = a != b, t.side.counting and o.side.counting
    if field == "unit":
        return "beside"
    if field == "clock":
        return "out" if phone_cpu(t, o) else "beside" if one else ""
    if field == "threads" and t.accel != "cpu" or field in ("prompt_text", "task"):
        return "beside" if one and field != "task" else ""
    if field in ("backend", "settings", "depth"):
        return "out" if one else ""
    if field == "counted":  # llama-bench repeats each test, and its first repetition has another speed than the mean
        bench = t.family == "llama.cpp" and any(r.depth is not None or str(r.task or "").startswith(PROTOCOL_TASK_PREFIX) for r in (t, o))
        if ours_twice and {t.platform, o.platform} <= {"mac", "ios"}:
            return ""  # the app's own benchmark, no llama-bench: `run` says which of its calls a row is
        return "out" if a or b or bench else ""
    if field == "context" and not one and t.depth is not None and o.depth is not None:
        return ""  # two llama-bench runs: it takes the context size from the lengths
    if field == "context" and t.family == o.family == "mlx":
        return "beside" if one else ""  # its cache grows with the text; a size beside an MLX row allocates nothing
    if field in ("prompt_tokens", "output_tokens") and not one and ours_twice and t.task and t.task == o.task:
        return ""  # one task of this bench is one text
    return "out"


def conditions(t, o):
    """(the state of each condition, those that differ, those whose being unknown keeps the pair apart, those named beside
    it). The pair is compared when the second and the third are empty; report, table and exit code all go by that."""
    states = {f: status(f, t, o) for f in CONDITIONS}
    differs = [f for f in CONDITIONS if states[f] == DIFFERS and (f != "clock" or phone_cpu(t, o))]
    role = {f: weighs(f, t, o) for f in CONDITIONS if states[f] == UNKNOWN}
    return states, differs, [f for f in role if role[f] == "out"], [f for f in role if role[f] == "beside"]


def near(a, b):
    return abs(a - b) <= NEAR / 100 * max(a, b)


def lengths_match(t, o):
    """The same task, or the same prompt and output length."""
    if t.task and o.task and str(t.task).lower() == str(o.task).lower():
        return True
    if not t.prompt_tokens or not o.prompt_tokens:
        # a reply test alone (llama-bench -p 0) has no prompt; the tokens before its reply stand in for one
        if t.prompt_tokens or not t.output_tokens or not o.output_tokens or t.depth is None or not o.prompt_tokens:
            return False
        return near(t.output_tokens, o.output_tokens) and near(t.depth, o.prompt_tokens)
    if not near(t.prompt_tokens, o.prompt_tokens):
        return False
    return not t.output_tokens or bool(o.output_tokens and near(t.output_tokens, o.output_tokens))


def choose(t, candidates):
    """(the row of ours whose conditions are nearest to theirs, the conditions theirs leaves out and in which other rows of
    ours fit as well). What theirs leaves out is not known beside any row of ours, so it moves none of them further away.
    Among equals a file with weights of a width that theirs does not name comes last; then it is the row a table shows (REGIME),
    then the newest. The measured numbers are not looked at."""
    from_record(t)
    def rank(o):
        from_record(o)
        states, differs, out, beside = conditions(t, o)
        plain = bool(o.backend and not t.backend)
        shown = True
        if t.run is None and o.run and o.platform in REGIME:
            native = str(o.task or "").startswith(PROTOCOL_TASK_PREFIX)
            shown = o.run == ("later" if native or REGIME[o.platform] == "warm" else "first")
        lowered = ceilings_alike([0, 0], o.ceiling) is False  # when theirs says nothing, a free clock is the nearer guess
        ours_lacks = [f for f in out + beside if getattr(t, f) not in (None, "")]
        other_width = bool(_widths(t.bits) and set(_widths(o.bits)) - set(_widths(t.bits)))
        return (bool(differs or out), bool(differs), 2 * len(differs) + len(ours_lacks), list(states.values()), other_width, plain, not shown, lowered)
    ranked = [(rank(o), o) for o in candidates]
    best = min(r for r, _ in ranked)
    fit = [o for r, o in ranked if r == best]
    chosen = max(fit, key=lambda o: o.stamp)
    apart = [f for f in FIXED if len({str(getattr(o, f)) for o in fit}) > 1 and status(f, t, chosen) == UNKNOWN]
    return chosen, apart


# ------------------------------------------------------------------------------------------------ comparing

def repeats(o, field, rows):
    """(lowest, highest, how many runs and sittings) of our own repeated measurements of one number: the runs of the
    sitting that is compared, and the medians of the newest other sittings with the same conditions."""
    same = [r for r in rows if r is not o and r.key == o.key and field in r.medians and str(r.task) == str(o.task)]
    for r in same:
        from_record(r)
    same = [r for r in same if all(_as_text(getattr(r, f), f) == _as_text(getattr(o, f), f) for f in FIXED + IDENTITY if f != "output_tokens")
            and not (phone_cpu(r, o) and _clock_status(r, o) == DIFFERS)]
    others = [r.medians[field] for r in sorted(same, key=lambda r: r.stamp, reverse=True)[:OTHER_SITTINGS]]
    values = o.values[field] + others
    return min(values), max(values), len(o.values[field]), len(others)


def pick_memory(t, o):
    """(the memory number both sides have, None), or (None, why there is none). A kind is resident, footprint, resident
    peak, …: a number whose kind is not said, or only half ("peak"), stands beside none."""
    theirs, ours = ([f[1] for f in r.medians if f[0] == "memory"] for r in (t, o))
    if theirs and ours and (t.mem_apart or o.mem_apart):
        return None, MEM_APART[t.mem_apart or o.mem_apart]
    both = next((k for k in theirs if k and k in ours), None)
    if both:
        return ("memory", both), None
    return None, f"not the same kind of memory: {' and '.join(k or 'kind not said' for k in theirs)} theirs, " \
                 f"{' and '.join(k or 'kind not said' for k in ours)} ours" if theirs and ours else None


def pick_first_token(t, o):
    """(the time to the first token both sides have by one clock, None), or (None, why there is none)."""
    theirs, ours = ({f[1]: v for f, v in r.medians.items() if f[0] == "first_token"} for r in (t, o))
    both = next((("first_token", k) for k in (MEASURED, None, PRINTED) if k in theirs and k in ours), None)
    if both or not theirs or not ours:
        return both, None

    def said(times):
        return " and ".join(f"{value_text(v)} ms {k or 'without a word on its clock'}" for k, v in times.items() if k or len(times) == 1)
    return None, (f"not by the same clock: {said(theirs)} theirs, {said(ours)} ours. {TWO_TIMES[t.family]}"
                  + (f": name the column TTFT {PRINTED} or TTFT {MEASURED}" if [None] in (list(theirs), list(ours)) else ""))


def by_which_clock(t, o, field):
    """What is said where one side has only the number the engine printed, and the other a measured one too; else None."""
    lacks = [who for who, r in (("theirs", t), ("ours", o)) if ("first_token", MEASURED) not in r.medians]
    if field != ("first_token", PRINTED) or len(lacks) != 1:
        return None
    other, r = ("ours", o) if lacks == ["theirs"] else ("theirs", t)
    return (f"both are the engine's own number ({TWO_TIMES[t.family]}); {lacks[0]} has no measured one, {other} is "
            f"{value_text(r.medians['first_token', MEASURED])} ms measured")


def hint(field, theirs, ours, same_tool):
    """A factor that a mistaken unit would make; two sets written by this bench share their units."""
    ratio = max(theirs, ours) / min(theirs, ours)
    if same_tool:
        return None
    if field == "first_token" and 700 < ratio < 1400:
        return "a factor of about 1,000: are both in the same unit (ms or s)?"
    if field == "memory" and (min(abs(ratio - 1.0486), abs(ratio - 1.0737)) < 0.003 or 900 < ratio < 1100):
        return "about the factor between two ways to count a MB or GB: check the unit (MB10 in the map: millions of bytes)"
    return None


def show(field, value):
    if value is None:
        return "not given"
    if field == "run":
        return RUNS[value]
    return f"{value:,}" if isinstance(value, int) else str(value)


PAIRS_COUNTED = 5  # the largest of a few differences says little: it grows with how many were counted


def own_runs_apart(t, o, number):
    """(how many % two sets of our own runs of one row have been apart at most on the machine of this pair, in how many pairs), or None: where too few
    were counted, and where they lie so far apart that anything would be smaller. Not for two rows of one set of runs, which lie closer, nor
    where the chip is another one or not known."""
    if _chip_status(t, o) != SAME or o.run is None or t.origin and t.sitting == o.sitting:
        return None
    # a column "runtime" of a sheet of their own holds no name that place() knows
    where = place(o.platform, (o.side.counting and o.singles[0]["source"].get("runtime")) or f"{o.family}-{o.accel}")
    apart = sets_apart(o.device, where, o.task, o.run == "first", {"decode": "decode_tps", "prefill": "prefill_tps", "first_token": "ttft_ms"}.get(number))
    return apart if apart and apart[0] <= REPEATS_APART_PCT and apart[1] >= PAIRS_COUNTED else None


def compare(t, o, rows, tolerance, max_spread):
    """One pair: its conditions and, where they are all the same, a verdict for each number both sides have."""
    rows = [r for r, why in (as_they_count(t, r) for r in rows if r is not o) if not why]
    o, why_none = as_they_count(t, o)
    states, differs, out, beside = conditions(t, o)
    pair = SimpleNamespace(theirs=t, ours=o, numbers=[], only=[], differs=differs, out=out, comparable=not differs and not out,
                           nearly=[f for f in CONDITIONS if states[f] == NEARLY],
                           loose=[f for f in CONDITIONS if states[f] == DIFFERS and f not in differs],
                           unknown=[f for f in CONDITIONS if f in out or f in beside])
    if why_none:
        pair.only.append(why_none)
    for name in NUMBERS if not why_none else ():
        pick = {"memory": pick_memory, "first_token": pick_first_token}.get(name)
        field, why = pick(t, o) if pick else ((name, None), None)
        a, b = t.medians.get(field), o.medians.get(field)
        if a is None or b is None:
            said = [f"{who} {r.words[name]}" for who, r in (("theirs", t), ("ours", o))
                    if name in r.words and not any(f[0] == name for f in r.medians)]
            if said or any(f[0] == name for f in t.medians):
                pair.only.append(f"{NUMBERS[name][0]}: {'; '.join(said) or why or 'only theirs has it'}")
            continue
        low, high, runs, others = repeats(o, field, rows)
        width = (high - low) / b * 100
        diff = (b / a - 1) * 100
        near = agreement(a, b, low, high, tolerance[name], max_spread)
        verdict = near if pair.comparable else "not compared"
        same_tool = t.side.counting and o.side.counting
        notes = [n for n in (hint(name, a, b, same_tool) if verdict in ("differ", "not compared") else None, by_which_clock(t, o, field)) if n]
        rest = o.rest[0].get(field, ()) if o.rest and not t.launches and not same_tool and runs > 2 else ()
        if rest and value_text(statistics.median(rest)) != value_text(b):
            notes.append(f"ours is the median of {runs} launches; without the first it is {value_text(statistics.median(rest))}")
        if abs(diff) > tolerance[name] and not set(differs) - {"version"} and (apart := own_runs_apart(t, o, field[0])) and abs(a - b) / min(a, b) * 100 < apart[0]:
            notes.append(f"on our {o.device} two sets of runs under the same conditions have differed by up to {apart[0]:g} % (at least {apart[1]} pairs counted); "
                         "this difference is smaller")
        if width > max_spread:
            notes.append(f"our own repeated runs lie {width:.0f} % apart: measure ours again")
        theirs = t.values[field]
        if (max(theirs) - min(theirs)) / a * 100 > max_spread:
            notes.append(f"their {len(theirs)} runs lie {(max(theirs) - min(theirs)) / a * 100:.0f} % apart")
        first = next((f for f in pair.differs if f not in AFTERWARDS.get(name, ())), None)
        pair.numbers.append(SimpleNamespace(name=name, theirs=a, ours=b, diff=diff, verdict=verdict, low=low, high=high,
                                            runs=runs, others=others, notes=notes, first=first, known=None, moved=None, outside=near == "differ"))
    return pair


def said_why(t, data):
    """What the run itself wrote about a row it planned and has no number for (SESSION.json rows_without_number)."""
    for r in data.without:
        words = str(r.get("row") or "").split()
        if not any(model_key(w) == t.key[1] for w in words if "/" in w or w == t.model):
            continue
        for w in words:
            family, accel, _ = engine_of(w, None)
            if family == t.key[2] and (accel or next((_ACCELERATOR_OF.get(x[8:].lower()) for x in words
                                                      if x.startswith("backend=")), None)) in (None, t.key[3]):
                return f"ours planned the row {r['row']!r} and has no number: {r.get('reason')}"
    return None


def _known_as(device):
    """A device as people call it beside its identifier: "SM-S942Q (Galaxy S26)"."""
    bare = re.sub(r"\s*\(DDP [^)]*\)", "", str(device))
    name = {_squash(n): n for n in device_names().values()}.get(device_key(device))
    return bare if not name or _squash(name) == _squash(bare) else f"{bare} ({name.replace(' (', ', ').replace(')', '')})"


def missing(t, data):
    """Why a row of theirs has no row of ours, in words that say what to change."""
    said = said_why(t, data)
    if said:
        t.ask = "Is there a number of ours?"
        return said
    dev, model, family, accel = t.key
    t.ask = "Same device?"
    named = {}
    for s in data.singles:
        named.setdefault(s["key"], s)
    here = [k for k in named if k[0] == dev]
    if not here:
        have = sorted({_known_as(s["device"]) for s in named.values()})
        return f"ours has no {t.device}. It has: {', '.join(have[:12])}" + (" …" if len(have) > 12 else "")
    models = {}
    for s in data.singles:  # each by its shortest name, without the owner
        if s["key"][0] == dev:
            name = "/".join(str(s["model"]).split("/")[1:2]) or str(s["model"])
            models[s["key"][1]] = min(models.get(s["key"][1], name), name, key=lambda n: (len(n), n))
    t.ask = "Same model?"
    if model not in models:
        like = difflib.get_close_matches(model, models, n=3, cutoff=0.6)
        return (f"ours has no {t.model} on this device"
                + (f". Similar names: {', '.join(models[x] for x in like)}" if like else
                   f". It has: {', '.join(sorted(models.values())[:20])}" + (" …" if len(models) > 20 else "")))
    engines = sorted({f"{k[2]} {k[3]}" for k in here if k[1] == model})
    t.ask = "Same runtime and accelerator?"
    if f"{family} {accel}" not in engines:
        return f"ours has this model on this device with {', '.join(engines)}, not with {family} {accel}"

    def lengths(r):
        if r.task and not r.prompt_tokens and not r.output_tokens:
            return r.task
        size = f"{show('n', r.prompt_tokens)} in, {shown(r, 'output_tokens')} out"
        return f"{r.task} ({size})" if r.task else size
    empty = [r for r in data.uncounted if r.key == t.key and lengths_match(t, r)]
    if empty:
        t.ask, t.group = "Is there a run of ours that counts?", "uncounted"
        last = max(empty, key=lambda r: r.day)  # the newest of them
        return f"ours has this row ({last.day}), but none of its runs counts: {last.why}"
    t.ask = "Same prompt and output length?"
    have = {r.task or lengths(r): lengths(r) for r in data.rows + data.uncounted if r.key == t.key}
    ours = "; ".join(sorted(have.values())[:6])
    if not t.prompt_tokens:
        odd = t.singles[0].get("odd", {}).get("prompt_tokens")
        return ("theirs gives no prompt length" + (f" ({odd!r} is no number of tokens)" if odd else "") + (f", and ours has no task {t.task!r}" if t.task else "")
                + f". Ours has {ours}. " + ('Write the numbers as "Prompt tokens" and "Output tokens"' if t.task else
                                             'Write "Prompt tokens" and "Output tokens", or as "Task" one of our tasks whose text you ran'))
    return (f"other lengths: theirs is {lengths(t)}; ours has {ours}"
            + ('. If you ran the text of one of our tasks, write its name as "Task" and the tokens your runtime counted'
               if not t.task and any(r.task for r in data.rows + data.uncounted if r.key == t.key) else ""))


# ------------------------------------------------------------------------------------------------ known disagreements

_KNOWN_NEEDS = ("device", "model", "runtime", "accelerator", "number", "diff_pct", "reason", "date")
_KNOWN_COUNTS = ("prompt_tokens", "output_tokens", "threads", "context")  # numbers, or the word "default" for the last two


def load_known(path):
    """The entries of --known that can be used, and a line for each that cannot."""
    try:
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
    except (OSError, ValueError) as e:
        raise CannotCompare(f"cannot read the known differences in {path}: {e}")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise CannotCompare(f"{path} is not a list of known differences")
    good, bad = [], []
    for i, e in enumerate(entries, 1):
        lacks = [k for k in _KNOWN_NEEDS if e.get(k) in (None, "")]
        if not e.get("task") and not e.get("prompt_tokens"):
            lacks.append("task (or prompt_tokens)")
        try:
            datetime.date.fromisoformat(str(e.get("date") or "2000-01-01"))
        except ValueError:
            lacks.append("date as YYYY-MM-DD")
        if e.get("number") and e["number"] not in NUMBERS:
            lacks.append("number: one of " + ", ".join(NUMBERS))
        lacks += [f"{f} as a number" for f in _KNOWN_COUNTS[:2] if e.get(f) and number(e[f], name=f"{path}, entry {i}: {f}") is None]
        if not lacks and number(e["diff_pct"], name=f"{path}, entry {i}: diff_pct", percent=True) is None:
            lacks.append("diff_pct as a number")
        if lacks:
            bad.append(f"entry {i} of {path} is not used: it lacks {lacks[0]}")
            continue
        number(e.get("within"), name=f"{path}, entry {i}: within", percent=True)
        e = dict(e)
        for field in _KNOWN_COUNTS:
            value = number(e.get(field), name=f"{path}, entry {i}: {field}")
            if value is not None:
                e[field] = int(value)
        family, accel, _ = engine_of(str(e["runtime"]), str(e["accelerator"]))
        good.append(SimpleNamespace(entry=e, covers=[], key=(device_key(e["device"]), model_key(e["model"]), family, accel)))
    return good, bad


def _covers(k, pair, n):
    e, t = k.entry, pair.theirs
    if k.key != t.key or e["number"] != n.name:
        return False
    if e.get("task") and str(e["task"]).lower() not in (str(t.task or "").lower(), str(pair.ours.task or "").lower()):
        return False
    for field in ("prompt_tokens", "output_tokens"):
        have = getattr(t, field) or getattr(pair.ours, field)
        if e.get(field) and not (have and near(int(e[field]), have)):
            return False
    if e.get("run") and run_of(e["run"]) != (t.run or pair.ours.run):
        return False
    for field in ("threads", "context", "bits", "file_sha256", "file"):
        have = getattr(t, field) if getattr(t, field) not in (None, "") else getattr(pair.ours, field)
        said, have = (str(x or "").strip().lower() for x in (e.get(field), have))
        # "default" stands for "engine default" and "the file's default"
        if said and said != have and not (said == "default" and have.endswith(" default")):
            return False
    return not e.get("version") or (bool(t.version) and _same_version(e["version"], t.version, t.family))


def apply_known(pairs, known, tolerance):
    """A known disagreement does not fail the job while it stays as large as it was when somebody looked at it."""
    for k in known:
        k.covers = [n for pair in pairs for n in pair.numbers if _covers(k, pair, n)]
        was, room = number(k.entry["diff_pct"]), number(k.entry.get("within"))
        for n in k.covers:
            if n.verdict == "differ" and not n.known:
                if abs(n.diff - was) <= (tolerance[n.name] if room is None else room):
                    n.known, n.moved = k.entry, None
                else:
                    n.moved = (f"known at {was:+.1f} % ({k.entry['reason']}, {k.entry['date']}), now {n.diff:+.1f} %: "
                               "counted as new")


def add_known(path, new):
    """Writes the new entries into the list that is there, if there is one. Of the old ones only those go that nobody gave a reason
    and that a new entry repeats."""
    old = []
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            old = None
        if not isinstance(old, list) or not all(isinstance(e, dict) for e in old):
            raise CannotCompare(f"{path} is there and is no list of known differences; it stays as it is")

    def same(e):
        return {k: v for k, v in e.items() if k not in ("diff_pct", "date", "reason")}
    kept = [e for e in old if e.get("reason") or same(e) not in [same(n) for n in new]]
    with atomic_write(path, "w", encoding="utf-8") as fh:
        json.dump(kept + new, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    return len(kept)


def known_entry(pair, n, day):
    t, o = pair.theirs, pair.ours
    entry = {"device": str(t.device), "model": str(t.model), "runtime": t.family, "accelerator": t.accel,
             "task": t.task or o.task, "prompt_tokens": t.prompt_tokens, "output_tokens": t.output_tokens,
             "run": t.run, "version": t.version, "threads": t.threads, "context": t.context, "bits": t.bits, "file_sha256": t.file_sha256,
             "file": None if t.file_sha256 else t.file, "number": n.name, "diff_pct": round(n.diff, 1), "date": day, "reason": ""}
    return {k: v for k, v in entry.items() if v is not None}


# ------------------------------------------------------------------------------------------------ output

TITLE = ("device", "model", "runtime", "task", "run")


def title(t):
    engine = f"{t.family} {t.accel}" + "".join(f" ({x})" for x in (t.backend, t.settings) if x)
    lengths = (f"{show('n', t.prompt_tokens)} in, {show('n', t.output_tokens)} out"
               if t.prompt_tokens or t.output_tokens else "")
    return str(t.device), str(t.model), engine, str(t.task or lengths), RUNS.get(t.run, "first or second run not given")


def shown(row, field):
    value = getattr(row, field)
    if field == "unit":
        return str(value or row.device) + (f" unit {row.serial[:6]}" if row.serial else "")
    if field == "chip":
        return f"{row.device} ({value or 'chip not given'})"
    if field == "clock" and row.ceiling:
        low, high = (round(v) for v in row.ceiling)
        return (f"{low} to {high} % down" if low != high else f"{high} % down" if high else "not down") + " at the start"
    if field == "output_tokens" and row.counted_reply:
        return f"{show(field, value)} (counted)"
    text = show(field, value)
    return text if len(text) <= 90 else text[:87] + "…"  # some recipes fill a paragraph


def _n(count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}"


def sides(pair, field):
    a, b = (shown(r, field) for r in (pair.theirs, pair.ours))
    if field == "file" and a == b and pair.theirs.file_sha256 and pair.ours.file_sha256:  # one name, other bytes
        a, b = (f"{r.file} (sha256 {r.file_sha256[:8]})" for r in (pair.theirs, pair.ours))
    return f"{WORDS[field]}: {a} theirs, {b} ours"


def guessed(pair):
    """Theirs leaves a condition out in which several rows of ours differ: another of them could have been meant."""
    return ("theirs does not say which " + ", ".join(WORDS[f] for f in pair.apart)
            + ", and ours has several; the newest of the nearest is used" if pair.apart else "")


def loose(pair):
    """A condition that differs and is not one here: only a CPU's numbers follow the CPU's clock."""
    return "differs and does not count here: " + "; ".join(sides(pair, f) for f in pair.loose) if pair.loose else ""


def same_name(pair):
    """What is missing where two files have one name and nothing says that they hold the same bytes, else None."""
    if "file" in pair.out and pair.theirs.file_open:
        return pair.theirs.file_open
    lacks = [who for who, r in (("theirs", pair.theirs), ("ours", pair.ours)) if not r.file_sha256]
    if "file" in pair.out and _name_status(pair.theirs, pair.ours) == SAME:
        if not lacks:  # ours is one hash of all files of the model
            return "same name, but the sha256 of theirs is that of one part or of other files"
        return f"same name, no sha256 on {'either side' if len(lacks) > 1 else lacks[0]}"
    return None


def same_build(pair):
    """What is missing where two versions are one build and only one side names the kind of its file, else None."""
    if "version" in pair.out and pair.theirs.version and pair.ours.version:
        a, b = ("theirs", "ours") if not _release(pair.theirs.version)[1] else ("ours", "theirs")
        return f"{a} does not say which file of that build, {b} is {getattr(pair, b).version}"
    return None


def not_known(pair):
    """The conditions nobody can compare, each with the side that leaves it out."""
    out = []
    for field in pair.unknown:
        a, b = (getattr(r, "serial" if field == "unit" else field) not in (None, "") for r in (pair.theirs, pair.ours))
        who = same_name(pair) if field == "file" and same_name(pair) else same_build(pair) if field == "version" and same_build(pair) else \
            "not clear: " + sides(pair, field).split(": ", 1)[1] if a and b or field == "chip" else (
            "neither side" if not a and not b else "not in theirs" if b else "not in ours")
        odd = pair.theirs.singles[0].get("odd", {}).get(field)
        if odd:
            who = f"{odd!r} is no number, theirs"
        if field == "settings" and a != b:
            who = f"{pair.theirs.settings or pair.ours.settings} {'theirs' if a else 'ours'}, {who}"
        out.append(f"{WORDS[field]} ({who})")
    return ", ".join(out)


def value_text(v):
    return f"{v:,.0f}" if v >= 1000 else f"{v:,.1f}" if v >= 10 else f"{v:,.2f}"


def percent(diff, limit):
    """One decimal; two where one would show a difference on the wrong side of the tolerance."""
    return f"{diff:+.2f} %" if (abs(round(diff, 1)) <= limit) != (abs(diff) <= limit + 1e-9) else f"{diff:+.1f} %"


def first_text(pair, n):
    if n.first:
        return sides(pair, n.first)
    return f"none known. Not known: {not_known(pair)}" if pair.unknown else "none, all known ones are the same"


ORDER = {"differ": 0, "known": 1, "close": 2, "agree": 3, "not compared": 4, "none": 5}


def worst(pair):
    if not pair.comparable:
        return "not compared"
    return min((("known" if n.known else n.verdict) for n in pair.numbers), key=ORDER.get, default="none")


def closeness(pairs):
    """How near the speeds of two sets lie of which no row could be compared: a list of one line, or of none without a speed on both
    sides. 5 % and 10 % are fixed: --tolerance belongs to numbers that were compared."""
    rows = [found for found in ([abs(n.diff) for n in p.numbers if n.name in ("prefill", "decode")] for p in pairs) if found]
    speeds = [x for found in rows for x in found]
    if not speeds:
        return []
    five, ten = (sum(x <= limit + 1e-9 for x in speeds) for limit in (5, 10))
    most, m = math.ceil(max(speeds) - 1e-9), len(speeds)
    if m == 1:
        text = f"the one speed lies within {5 if five else most} % of theirs"
    elif five == m:
        text = f"all {m} speeds lie within 5 % of theirs"
    else:
        text = (f"{five or 'none'} of {m} speeds {'lie' if five > 1 else 'lies'} within 5 % of theirs"
                + ("" if ten == m else f", {ten or 'none'} within 10 %") + f", all within {most} %")
    return [f"Not compared, and no proof of agreement: in the {'one row' if len(rows) == 1 else f'{len(rows)} rows'} with numbers on both sides, {text}. "
            f"In {'this row' if len(rows) == 1 else 'each of these rows'} at least one condition differs or is not known."]


def outside(pair):
    """Whether one number of a row lies further apart than a machine's own runs do: not within the tolerance, nor inside the spread of ours."""
    return any(n.outside for n in pair.numbers)


def _within(tolerance):
    limits = sorted(set(tolerance.values()))
    return f"{limits[0]:g} %" if len(limits) == 1 else ", ".join(f"{NUMBERS[k][0]} {v:g} %" for k, v in tolerance.items())


def at_the_end(result):
    """The line at the end, for the question a reader has then: a list of one line, or of none without a number on both sides. It counts rows by
    the rule of "agree" and "close". A row that was not compared is counted apart. The table form judges nothing and has no such line."""
    rows = [p for p in result.pairs if p.numbers]
    compared, others = [p for p in rows if p.comparable], [p for p in rows if not p.comparable]
    k, near = (sum(not outside(p) for p in some) for some in (compared, others))
    limits = _within(result.tolerance)
    within = f"within its limit of theirs ({limits})" if "," in limits else f"within {limits} of theirs"
    if compared:
        far = len(compared) - k
        said = [f"Do the two sides agree? {k or 'None'} of {_n(len(compared), 'compared row')} {'do' if k > 1 else 'does'}: "
                + (f"each number is {within}, or theirs lies inside the spread of our own repeated runs." if k else
                   f"each has a number that is not {within}, and the spread of our own repeated runs does not explain it.")]
        if k and far:
            said.append("The other row is listed first above." if far == 1 else f"The other {far} rows are listed first above.")
        if others:
            said.append(f"Of {_n(len(others), 'row')} with a condition that differs or is not known, {near or 'none'} {'lie' if near > 1 else 'lies'} as near."
                        + (" That is no proof of agreement." if near else ""))
    elif others:
        why = Counter(WORDS[f] for p in others for f in p.differs + p.out)
        said = ["This comparison cannot tell: no row has all conditions in common.", f"What differs or is not known: {', '.join(f'{w} ({n})' for w, n in why.most_common())}."]
        if near:
            said.append(f"In {near} of {_n(len(others), 'row')} each number is {within}, or theirs lies inside the spread of our own repeated runs. That is no proof of agreement.")
    else:
        return []
    return [" ".join(said)]


def summary(result):
    """The lines on top: what was compared and how it ended."""
    compared = [p for p in result.pairs if p.comparable and p.numbers]
    numbers = [n for p in compared for n in p.numbers]
    count = Counter("known" if n.known else n.verdict for n in numbers)
    rows = len(result.pairs) + len(result.alone)
    lines = [f"Compared {len(compared)} of their {_n(rows, 'row')}, {_n(len(numbers), 'number')}: "
             f"{count['differ']} {'differs' if count['differ'] == 1 else 'differ'}, "
             f"{count['known']} {'differs and is' if count['known'] == 1 else 'differ and are'} known, {count['close']} close, {count['agree']} agree (within {_within(result.tolerance)})."
             if compared else f"Nothing to compare: {'their one row does not have' if rows == 1 else f'none of their {rows} rows has'} all conditions in "
              "common with a row of ours."]
    if not compared:
        lines += closeness(result.pairs)
    apart = [p for p in result.pairs if not p.comparable]
    if apart:
        differ = sum(bool(p.differs) for p in apart)
        lines.append(f"Not compared: {_n(len(apart), 'row')}, {differ} because a condition differs and {len(apart) - differ} because one is not "
                     "known. Their numbers say nothing about agreement.")
        lines += to_add(result)
    if result.older:
        lines.append(f"Left out: {_n(result.older, 'earlier row')} of theirs that {'was' if result.older == 1 else 'were'} "
                     "measured again under the same conditions.")
    return lines


_FILE_OR_BUILD = ("version", "file", "bits", "backend")


def _lacks(row, other, field):
    """Whether a row does not say a condition that is not known. For a file only its hash says it, for a phone its chip or its
    model number, and for a build of which the other side names the kind of file, that kind."""
    said = {"file": row.file_sha256, "clock": row.ceiling, "chip": row.chip or _SAMSUNG.search(str(row.device)),
            "version": _release(row.version)[1] or (None if other.version else row.version)}
    return said.get(field, getattr(row, field)) in (None, "")


def _column(pair, field):
    """What a column would be called that says a condition nobody can compare yet."""
    return "file sha256" if field == "file" else "kind of release file" if field == "version" and same_build(pair) else WORDS[field]


def _option_says(pair, field):
    """Whether an option --their-… would say this condition: theirs leaves it out and ours has it."""
    if field in ("file", "bits"):  # the date may settle which file it was, and the file says its bits
        return "file" in pair.out and pair.theirs.settles == "Date"
    return field in SAID_ONCE and _lacks(pair.theirs, pair.ours, field) and not _lacks(pair.ours, pair.theirs, field)


def to_type(result):
    """The options that would be enough for some rows, and for how many. Without our values: a person says what they ran, not what we ran."""
    more = [p for p in result.pairs if p.numbers and p.out and not p.differs and all(_option_says(p, f) for f in p.out)]
    need = {"date" if f == "file" else f for p in more for f in p.out} - {"bits"}
    any_yet = any(p.comparable and p.numbers for p in result.pairs)
    return [f"What to type next: {' '.join(f'{_option(f)}…' for f in SAID_ONCE if f in need)} could bring {_n(len(more), 'more row' if any_yet else 'row')} beside ours."] if more else []


def to_add(result):
    """The columns their sheet lacks and ours has, each with the number of rows that need it. A file of llama-bench is told with --set, and ours has its own."""
    if result.theirs.map in ("device-runs", "llama-bench"):
        return []
    def column(t, field):
        if field != "file":
            return _CALLED[field]
        if t.family == "mlx":
            return "Model revision" if repository(t) else "Repository"
        return "File" if not t.file else "Repository" if not repository(t) else t.settles or "SHA256"
    lacks = [(f, column(p.theirs, f)) for p in result.pairs for f in p.out if f in _CALLED and _lacks(p.theirs, p.ours, f) and not _lacks(p.ours, p.theirs, f)
             and not (f == "bits" and "file" in p.out)]  # the file says its bits
    then = to_type(result)
    once = [_option(f).strip() for f in SAID_ONCE if not then and any(f == x or f == "date" and c == "Date" for x, c in lacks)]
    return [f"Their sheet leaves out what a row needs to be compared: {', '.join(f'{c} ({n})' for c, n in Counter(c for _, c in lacks).most_common())}. "
            "docs/check-against.md says how to write each." + (f" What is the same for every row can be said once: {', '.join(once)}." if once else ""), *then] if lacks else []


def said_once(side):
    """What the command line said for a whole sheet, and where a row said otherwise."""
    words = ", ".join(f"{f.replace('_', ' ')} {v}" for f, v in side.said.items())
    other = ", ".join(f"{f.replace('_', ' ')} in {_n(n, 'row')}" for f, n in side.own_words.items())
    return [f"You said this for the whole sheet: {words}." + (f" The sheet itself says something else, and that counts: {other}." if other else "")] if words else []


def group(pair):
    """(the group of the first line that a pair belongs to, what put it there). A gap on our side comes before one on theirs."""
    t, o = pair.theirs, pair.ours
    if question(pair) is None:
        return "beside", []
    if any(f in pair.differs for f in _FILE_OR_BUILD):
        return "build", [WORDS[f] for f in pair.differs if f in _FILE_OR_BUILD]
    # a setting that only theirs has is no gap in our row: ours ran without one
    apart = pair.differs or [f for f in pair.out if f == "settings" and not o.settings]
    if apart:
        return "other", [WORDS[f] for f in apart]
    for name, row, other in (("ours", o, t), ("columns", t, o)):
        lacks = [_column(pair, f) for f in pair.out if _lacks(row, other, f)]
        if lacks:
            return name, lacks
    return ("other", [WORDS[f] for f in pair.out]) if pair.out else ("number", [])


GROUPS = {"beside": "beside ours", "columns": "complete on our side and waiting only for columns of their sheet", "build": "need their file or build",
          "none": "not measured by us yet"}
MORE_GROUPS = {"other": "measured by us under another condition", "ours": "waiting for a column on our side",
               "number": "without a number that both sides have", "uncounted": "measured by us in runs that do not count",
               "same": "the same measurement as ours", "met": "with several rows under the same conditions", "unread": "not read"}


def first_line(result):
    """How many rows of theirs are how far. Each row is in one group, so the numbers add up to all of them."""
    count, names = Counter(), defaultdict(Counter)
    for pair in result.pairs:
        name, fields = group(pair)
        count[name] += 1
        names[name].update(fields)
    for t, _ in result.alone:
        count[t.group] += len(t.lines)
    count["unread"] = len(result.theirs.left_out)
    total = sum(count.values())
    said = [f"{count[k]} {words}" + (f" ({', '.join(f'{w} {n}' for w, n in names[k].most_common())})" if names[k] else "")
            for k, words in {**GROUPS, **MORE_GROUPS}.items() if count[k] or k in GROUPS]
    return f"{total} row{'s' if total != 1 else ''} of theirs: {', '.join(said)}."


def sets(result):
    """The first line, and which two sides were read."""
    ours = [f"{'Ours:  ' if not i else '       '} {s.path} (map {s.map})" for i, s in enumerate(result.ours.parts)]
    return [first_line(result), f"Theirs: {result.theirs.path} (map {result.theirs.map})", *ours, ""]


def left_out(result):
    """What a clone without the raw records says: the rows below whose record it leaves out, and how to get those."""
    rows = [r.absent for p in result.pairs for r in (p.theirs, p.ours) if r.absent]
    absent = left_out_records(ROOT) if rows else ()
    rows = [r for r in rows if r in absent]
    many = f"the records of {len(rows)} rows below" if len(rows) > 1 else "the record of one row below"
    return [f"This clone leaves out {many}. What only a record says counts as not known here, such as the threads and the "
            f"file hash: {get_records(rows)}."] if rows else []


def taken_as(result):
    """What this program took for granted while it read the two files, and what it did not read."""
    out = said_once(result.theirs) + left_out(result) + [f"{x}." for x in result.theirs.hints + result.ours.hints] + [f"Read as: {x}." for x in result.theirs.read_as.values()] + [f"Read as (ours): {x}." for x in result.ours.read_as.values()]
    return out + [f"Columns of {side.side} that are not read: {', '.join(side.unread)}." for side in (result.theirs, result.ours)
                  if side.unread]


def not_read_here(row):
    """What the columns that are not read say in this row: any of them can be the reason for a difference."""
    said = [(c, row.singles[0]["source"].get(c)) for c in row.side.unread]
    said = [f"{c}: {str(v)[:40]}" for c, v in said if v not in (None, "")]
    return "not read: " + ", ".join(said[:6]) + (f" and {len(said) - 6} more" if len(said) > 6 else "") if said else ""


def not_read(result):
    out = []
    for side in (result.theirs, result.ours):
        if side.left_out:
            lines = [f"  {why}" for _, why in side.left_out]
            out += ["", f"NOT READ ({side.side})"] + lines[:20] + ([f"  and {len(lines) - 20} more"] if len(lines) > 20 else [])
    return out


def text_report(result):
    out = sets(result) + summary(result) + taken_as(result)
    capped = [s.side for s in (result.theirs, result.ours) if s.counting and (s.capped or s.capped_in)]
    if capped:
        out.append(f"CPU runs under a low clock limit count too ({' and '.join(capped)}); each row says how far it was down.")
    heads = {"differ": "DIFFER", "known": "DIFFER, KNOWN", "close": "CLOSE (inside the spread of our own repeated runs)",
             "agree": "AGREE", "none": "NO NUMBER IN COMMON", "not compared": "NOT COMPARED: A CONDITION DIFFERS OR IS NOT KNOWN"}
    last = None
    for pair in sorted(result.pairs, key=lambda p: (ORDER[worst(p)], not outside(p), not p.differs)):
        group = worst(pair)
        if group != last:
            out += ["", heads[group]]
            last = group
        out += ["", "  " + " | ".join(title(pair.theirs))]
        for n in pair.numbers:
            label, unit = NUMBERS[n.name]
            word = "known" if n.known else n.verdict if pair.comparable else ""
            out.append(f"    {label:<13}{value_text(n.theirs):>9} theirs {value_text(n.ours):>9} ours {unit:<6}"
                       f"{percent(n.diff, result.tolerance[n.name]):>9}{' (median)' if n.name == 'memory' else ''}  {word}".rstrip())
            if n.known:
                out.append(f"      reason: {n.known['reason']} ({n.known['date']})")
            out += [f"      {x}" for x in [n.moved] + n.notes if x]
        out += [f"    {x}" for x in pair.only]
        bad = [n for n in pair.numbers if n.verdict in ("differ", "not compared")]
        said = []
        for n in bad:
            line = f"    first condition that differs: {first_text(pair, n)}"
            if line not in said:
                said.append(line)
        if len(said) > 1:
            said = [f"    first condition that differs, {NUMBERS[n.name][0]}: {first_text(pair, n)}" for n in bad]
        out += said
        rest = [f for f in pair.differs if not (bad and len(said) == 1 and f == bad[0].first)]
        if rest:
            out.append(f"    {'also differs' if bad else 'conditions that differ'}: " + "; ".join(sides(pair, f) for f in rest))
        if bad and len([f for f in pair.differs if f not in AFTERWARDS.get(bad[0].name, ())]) > 1:
            out.append("    several conditions differ at once: this pair cannot show which one matters")
        if pair.nearly:
            out.append("    nearly the same: " + "; ".join(sides(pair, f) for f in pair.nearly))
        if pair.unknown and not (bad and all(n.first is None for n in bad)):
            out.append(f"    not known: {not_known(pair)}")
        out += [f"    {x}" for x in (loose(pair), guessed(pair), not_read_here(pair.theirs)) if x]
        for name, row in (("theirs", pair.theirs), ("ours", pair.ours)):
            runs = max((len(v) for v in row.values.values()), default=0)
            line = "" if os.path.isdir(row.side.path) else f"line {row.line}, "
            unit = f"{row.device}, " if row.side.side == "ours" and str(row.device) != str(pair.theirs.device) else ""
            out.append(f"    {name}: {unit}{line}{runs} run{'s' if runs != 1 else ''}, {row.day or 'no date'}"
                       + (f", {row.sitting}" if row.sitting not in ("", row.day) else "")
                       + "".join(f"; {x}" for x in row.notes))
    for word in dict.fromkeys(t.result for t, _ in result.alone):
        out += ["", word.upper()] + [f"  {' | '.join(title(t))}\n    {why}" for t, why in result.alone if t.result == word]
    out += not_read(result)
    if result.known_lines:
        out += ["", "THE LIST OF KNOWN DIFFERENCES"] + [f"  {x}" for x in result.known_lines]
    return "\n".join(out + [x for line in at_the_end(result) for x in ("", line)]) + "\n"


CSV_FIELDS = ("result",) + TITLE + (
    "number", "unit", "theirs", "ours", "diff_pct", "ours_low", "ours_high", "ours_runs", "ours_other_sessions",
    "first_difference", "all_differences", "not_known", "known_reason", "known_date", "note", "their_line", "our_date",
    "our_device", "our_version", "our_file", "our_session", "our_record")


def csv_rows(result):
    for pair in result.pairs:
        t, o = pair.theirs, pair.ours
        shared = {**dict(zip(TITLE, title(t))), "all_differences": "; ".join(sides(pair, f) for f in pair.differs),
                  "not_known": not_known(pair), "their_line": t.line,
                  "our_date": o.day, "our_session": o.sitting, "our_device": o.device, "our_version": o.version,
                  "our_file": o.file, "our_record": o.origin_text}
        counted = "our reply's length was counted from the stored reply" if o.counted_reply else ""
        for n in pair.numbers:
            known = n.known or {}
            yield {**shared, "result": "known" if n.known else n.verdict, "number": NUMBERS[n.name][0],
                   "unit": NUMBERS[n.name][1], "theirs": round(n.theirs, 3), "ours": round(n.ours, 3),
                   "diff_pct": round(n.diff, 2), "ours_low": round(n.low, 3), "ours_high": round(n.high, 3),
                   "ours_runs": n.runs, "ours_other_sessions": n.others,
                   "first_difference": first_text(pair, n) if n.verdict in ("differ", "not compared") else "",
                   "known_reason": known.get("reason", ""), "known_date": known.get("date", ""),
                   "note": "; ".join(x for x in [n.moved] + n.notes + pair.only + [loose(pair), guessed(pair), not_read_here(t), counted] if x)}
        if not pair.numbers:
            yield {**shared, "result": "no number in common", "note": "; ".join(pair.only)}
    for t, why in result.alone:
        yield {**dict(zip(TITLE, title(t))), "result": t.result, "note": why,
               "their_line": t.line}
    for s, why in result.theirs.left_out:
        yield {"result": "not read", "note": why, "their_line": s["line"]}


_STYLE = """<style>
.check-against{color-scheme:light dark;font:14px/1.45 system-ui,sans-serif}
.check-against .scroll{overflow-x:auto}
.check-against table{border-collapse:collapse;min-width:60rem}
.check-against th,.check-against td{padding:.35rem .6rem;text-align:left;vertical-align:top;border-bottom:1px solid #8884}
.check-against .n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.check-against .r{font-weight:600;white-space:nowrap;border-left:4px solid #888}
.check-against .differ .r{border-left-color:#d9730d}
.check-against .known .r{border-left-color:#b59a5a}
.check-against .close .r{border-left-color:#2a78d6}
.check-against small,.check-against details{display:block;font-size:12px;opacity:.75;overflow-wrap:anywhere}
.check-against td.w{min-width:18rem}
.check-against th.c{text-align:center}
.check-against h3{margin:1.4rem 0 .4rem;font-size:16px}
</style>"""


def record(path):
    """The file one of our numbers comes from, behind one click: some of these names fill five lines."""
    return f"<details><summary>our record</summary>{html.escape(str(path))}</details>" if path else ""


def html_report(result):
    """One section with one table, for a page to include as it is: no script, no outside file, ASCII only."""
    def esc(x):
        return html.escape(str(x))
    pairs = sorted(result.pairs, key=lambda p: not outside(p))
    rows = sorted(csv_rows(SimpleNamespace(**{**vars(result), "pairs": pairs})), key=lambda r: ORDER.get(r["result"], len(ORDER)))
    out = ['<section class="check-against">', _STYLE]
    out += [f"<p>{esc(x)}</p>" for x in [first_line(result)] + summary(result) + taken_as(result) + result.known_lines]
    out.append('<div class="scroll"><table><thead><tr>' + "".join(
        f'<th scope="col"{c}>{h}</th>' for h, c in (
            ("Result", ""), ("Device", ""), ("Model", ""), ("Runtime", ""), ("Task", ""), ("Run", ""), ("Number", ""),
            ("Theirs", ' class="n"'), ("Ours", ' class="n"'), ("Difference", ' class="n"'),
            ("First condition that differs", ""), ("Also", ""))) + "</tr></thead><tbody>")
    names = {label: key for key, (label, _) in NUMBERS.items()}
    for r in rows:
        kind = r["result"] if r["result"] in ("differ", "known", "close", "agree") else "none"
        head = f'<tr class="{kind}"><td class="r">{esc(r["result"])}</td>' + "".join(
            f"<td>{esc(r.get(k) or '')}</td>" for k in TITLE)
        if "theirs" not in r:
            out.append(head + f'<td colspan="6">{esc(r.get("note") or "")}</td></tr>')
            continue
        limit = result.tolerance[names[r["number"]]]
        differs = r["all_differences"]
        also = [f"reason: {r['known_reason']} ({r['known_date']})" if r["known_reason"] else "",
                f"conditions that differ: {differs}" if differs else "",
                f"not known: {r['not_known']}" if r["not_known"] else "", r["note"],
                f"ours: {r['our_date']}, {r['ours_runs']} runs"]
        out.append(head + f'<td>{esc(r["number"])} <small>{esc(r["unit"])}</small></td>'
                   f'<td class="n">{value_text(r["theirs"])}</td><td class="n">{value_text(r["ours"])}</td>'
                   f'<td class="n">{esc(percent(r["diff_pct"], limit))}</td><td>{esc(r["first_difference"])}</td>'
                   '<td class="w">' + "".join(f"<small>{esc(x)}</small>" for x in also if x) + record(r["our_record"]) + "</td></tr>")
    out.append("</tbody></table></div>" + "".join(f"<p>{esc(x)}</p>" for x in at_the_end(result)) + "</section>")
    return "\n".join(out).encode("ascii", "xmlcharrefreplace").decode("ascii") + "\n"


# ------------------------------------------------------------------------------------------------ the table form
# Numbers stand side by side only where the report compares them. Every other row gives one open question and no number.

SAME_WORDS = {"threads": "number of threads", "run": "run of the process", "counted": "repetition counted",
              "depth": "number of tokens before the reply"}


def question(pair):
    """The first condition that keeps a pair out of the table, as a question; None when the pair may stand in it."""
    fields = pair.differs + pair.out
    if fields:
        field = "chip" if "chip" in fields else fields[0]  # another chip is another device, whatever else differs
        a, b = (shown(r, field) if field in ("chip", *pair.differs) or getattr(r, field) not in (None, "") else None
                for r in (pair.theirs, pair.ours))
        several = field in pair.apart and field not in pair.differs
        special = {"file": same_name, "version": same_build}.get(field, lambda _: None)(pair)
        said = (f"{special[0].upper()}{special[1:]}" if special else sides(pair, field).split(": ", 1)[1] if a and b else
                "Neither side says" if not a and not b else
                f"Theirs does not say, ours {'has several' if several else 'is ' + b}" if b else f"Ours does not say, theirs is {a}")
        more = len(fields) - 1
        return (f"Same {SAME_WORDS.get(field, WORDS[field])}? {said}."
                + (f" {more} more condition{' is' if more == 1 else 's are'} not the same or not known." if more else ""))
    if not pair.numbers:
        return "Do both sides give the same number? " + ("; ".join(pair.only) or "They have none in common") + "."
    return None


def table_parts(result):
    """(the pairs whose conditions are equal, [(row of theirs, question)] for all others), in the order of their file."""
    equal, asked = [], []
    for pair in result.pairs:
        q = question(pair)
        if q is None:
            equal.append(pair)
        else:
            asked.append((pair.theirs, q))
    asked += [(t, f"{t.ask} {why[0].upper()}{why[1:]}.") for t, why in result.alone]
    return sorted(equal, key=lambda p: number(p.theirs.line) or 0), sorted(asked, key=lambda x: number(x[0].line) or 0)


def beside(pair):
    """What a reader of a row in the table has to know: what both sides ran, what is not known, where ours comes from."""
    t, o = pair.theirs, pair.ours
    both = [f"{WORDS[f]} {shown(o, f)}" for f in ("version", "file", "threads", "bits", "context")
            if getattr(o, f) not in (None, "") and f not in pair.unknown]
    runs = max((len(v) for v in o.values.values()), default=0)
    return [x for x in ["both: " + ", ".join(both) if both else "",
                        "nearly the same: " + "; ".join(sides(pair, f) for f in pair.nearly) if pair.nearly else "",
                        f"not known: {not_known(pair)}" if pair.unknown else "", loose(pair), guessed(pair), not_read_here(t)]
            + [f"{NUMBERS[n.name][0]}: {x}" for n in pair.numbers for x in n.notes] + pair.only
            + [f"theirs: {t.day or 'no date'}" + "".join(f"; {x}" for x in t.notes),
               f"ours: {o.day or 'no date'}, {runs} run{'s' if runs != 1 else ''}" + "".join(f"; {x}" for x in o.notes)] if x]


def table_summary(result):
    lines = [] if table_parts(result)[0] else ["Nothing to compare."]
    if result.older:
        lines.append(f"Left out: {_n(result.older, 'earlier row')} of theirs that {'was' if result.older == 1 else 'were'} "
                     "measured again under the same conditions.")
    return lines


def text_table(result):
    equal, asked = table_parts(result)
    out = sets(result) + table_summary(result) + taken_as(result)
    if equal:
        out += ["", "THE SAME CONDITIONS"]
    for pair in equal:
        out += ["", "  " + " | ".join(title(pair.theirs)), f"    {'':<20}{'theirs':>10}{'ours':>10}"]
        for n in pair.numbers:
            label, unit = NUMBERS[n.name]
            out.append(f"    {f'{label}, {unit}':<20}{value_text(n.theirs):>10}{value_text(n.ours):>10}")
        out += [f"    {x}" for x in beside(pair) + ([f"our record: {pair.ours.origin_text}"] if pair.ours.origin_text else [])]
    if asked:
        out += ["", "CANNOT BE COMPARED"]
        out += [f"  {' | '.join(title(t))}\n    {q}" for t, q in asked]
    return "\n".join(out + not_read(result)) + "\n"


def html_table(result):
    """The same as one section for a page: the table, and the open questions apart from it."""
    def esc(x):
        return html.escape(str(x))

    def head(cells):
        return "<thead>" + "".join("<tr>" + "".join(f'<th scope="col"{a}>{h}</th>' for h, a in row) + "</tr>" for row in cells) + "</thead>"
    equal, asked = table_parts(result)
    names = [("Device", ""), ("Model", ""), ("Runtime", ""), ("Task", ""), ("Run", "")]
    used = [n for n in NUMBERS if any(n == x.name for p in equal for x in p.numbers)]
    out = ['<section class="check-against">', _STYLE] + [f"<p>{esc(x)}</p>" for x in [first_line(result)] + table_summary(result) + taken_as(result)]
    if equal:
        two = ' rowspan="2"'
        out.append('<h3>The same conditions</h3><div class="scroll"><table>' + head((
            [(h, two) for h, _ in names] + [(f"{NUMBERS[n][0].capitalize()}, {NUMBERS[n][1]}", ' colspan="2" class="c"') for n in used]
            + [("Also", two)], [(w, ' class="n"') for _ in used for w in ("theirs", "ours")])) + "<tbody>")
        for pair in equal:
            have = {n.name: n for n in pair.numbers}
            out.append("<tr>" + "".join(f"<td>{esc(x)}</td>" for x in title(pair.theirs)) + "".join(
                f'<td class="n">{value_text(v) if v is not None else "&#8211;"}</td>' for n in used
                for v in ((have[n].theirs, have[n].ours) if n in have else (None, None)))
                + '<td class="w">' + "".join(f"<small>{esc(x)}</small>" for x in beside(pair)) + record(pair.ours.origin_text) + "</td></tr>")
        out.append("</tbody></table></div>")
    if asked:
        out.append('<h3>Cannot be compared</h3><div class="scroll"><table>' + head([names + [("Open question", "")]]) + "<tbody>")
        out += ["<tr>" + "".join(f"<td>{esc(x)}</td>" for x in title(t)) + f'<td class="w">{esc(q)}</td></tr>' for t, q in asked]
        out.append("</tbody></table></div>")
    out += [f"<p>{esc(x.strip())}</p>" for x in not_read(result) if x]
    return "\n".join(out + ["</section>"]).encode("ascii", "xmlcharrefreplace").decode("ascii") + "\n"


# ------------------------------------------------------------------------------------------------ the command

def check(theirs, ours, tolerance, max_spread=REPEATS_APART_PCT, known=(), known_bad=(), offline=True):
    """Compares two sets made by load_set. offline: the history of a file on the Hub is not asked for."""
    collect(theirs)
    newest_only(theirs)
    collect_all(ours, {r.key for r in theirs.rows})
    by_key = defaultdict(list)
    same_file = {id(s) for s in ours.parts if os.path.realpath(theirs.path) == os.path.realpath(s.path)}
    for o in ours.rows:
        by_key[o.key].append(o)
    if not theirs.counting:
        name_files([t for t in theirs.rows if by_key[t.key]], ours, offline)
    result = SimpleNamespace(theirs=theirs, ours=ours, pairs=[], alone=[], tolerance=tolerance, older=theirs.older)
    # A measurement always agrees with itself, so what one build did in a sitting of theirs is not compared with what it did in
    # a sitting of ours that holds one of the same records, or the same line of the same file. The name of a sitting is no sign:
    # two people can run the same list on the same day.
    def held(r):
        return r.origin | ({("line", n) for n in r.lines} if r.side is theirs or id(r.side) in same_file else set())

    holder = {record: (t.sitting, t.version) for t in theirs.rows for record in held(t)}
    shared = {(holder[record], (o.sitting, o.version)) for o in ours.rows for record in held(o) if record in holder}
    for t in theirs.rows:
        rows = [o for o in by_key[t.key] if ((t.sitting, t.version), (o.sitting, o.version)) not in shared]
        candidates = [o for o in rows if lengths_match(t, o)]
        t.result, t.group = "no row of ours", "none"
        o, apart = choose(t, candidates) if candidates and not t.met else (None, None)
        met = [(who, r) for who, r in (("their", t), ("our", o)) if r and r.met]
        if met:
            t.result, t.ask, t.group = "several rows in one place", f"Which of {met[0][0]} {len(met[0][1].lines)} rows?", "met"
            result.alone.append((t, met[0][1].met))
        elif o:
            result.pairs.append(compare(t, o, rows, tolerance, max_spread))
            result.pairs[-1].apart = apart
        elif any(lengths_match(t, o) for o in by_key[t.key]):
            t.ask, t.group = "Is there another measurement of ours?", "same"
            result.alone.append((t, "ours holds only the same measurement, and that is not compared with itself"))
        else:
            result.alone.append((t, missing(t, ours)))
    # llama-bench: a number that found its partner in one pair of tests needs none in the others
    used = {part for p in result.pairs for part in p.theirs.parts or ()}
    result.alone = [(t, why) for t, why in result.alone if not (t.parts and t.parts <= used)]
    apply_known(result.pairs, known, tolerance)
    result.known_lines = list(known_bad)
    for k in known:
        e = k.entry
        name = f"{e['device']}, {e['model']}, {e['runtime']} {e['accelerator']}, {NUMBERS[e['number']][0]}"
        words = {n.verdict for n in k.covers} - {"not compared"}
        if words and "differ" not in words:
            result.known_lines.append(f"{name}: no longer differs ({e['reason']}, {e['date']}); take it off the list")
        elif not words:
            result.known_lines.append(f"{name}: not compared this time ({e['reason']}, {e['date']})")
    return result


def exit_code(result, need_all=False):
    """0 says that something agrees and nothing differs; a set of which no row can be compared never gives it."""
    numbers = [n for p in result.pairs for n in p.numbers]
    if any(n.verdict == "differ" and not n.known for n in numbers):
        return exit_codes.TROUBLE
    if not any(n.verdict in ("agree", "close") for n in numbers):
        return exit_codes.OPEN
    whole = not result.alone and not result.theirs.left_out and all(p.comparable and p.numbers for p in result.pairs)
    return exit_codes.DONE if whole or not need_all else exit_codes.NO_ANSWER


def last_words(result, code):
    """What the last line says of this exit code."""
    compared = any(p.comparable and p.numbers for p in result.pairs)
    return {exit_codes.DONE: "Nothing new differs.",
            exit_codes.TROUBLE: "Something differs that is not on the list of known differences.",
            exit_codes.NO_ANSWER: "Some rows of theirs were not compared.",
            exit_codes.OPEN: "No number agrees: what was compared is on the list of known differences." if compared else "Nothing to compare."}[code]


def _pairs(items, what):
    out = []
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep or not name:
            raise CannotCompare(f"{what} takes NAME=VALUE, not {item!r}")
        out.append((name.strip(), value.strip()))
    return out


def _tolerance(items):
    limits = dict.fromkeys(NUMBERS, SPREAD_FLAG)
    for item in items or []:
        name, sep, value = item.rpartition("=")
        limit = number(value, name="--tolerance", percent=True)
        if limit is None or limit < 0 or (sep and name not in NUMBERS):
            raise CannotCompare(f"--tolerance takes a percentage, or one for a number: 5, or first_token=10 "
                                f"({', '.join(NUMBERS)}); not {item!r}")
        limits.update({name: limit} if sep else dict.fromkeys(NUMBERS, limit))
    return limits


def parser():
    ap = argparse.ArgumentParser(prog="bench check-against", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("theirs", help="the other set: a CSV, TSV or JSON file")
    ap.add_argument("--map", help="how to read it: device-runs, llama-bench, sheet or a file (default: from its columns)")
    ap.add_argument("--set", action="append", metavar="NAME=VALUE",
                    help="a value for every row of theirs, e.g. device='Pixel 8a' or run=first")
    once = ap.add_argument_group("what their sheet leaves out, said once for all rows", "A cell that says something else wins; --set would win over the cell.")
    for field in SAID_ONCE:
        once.add_argument(_option(field).strip(), metavar=_CALLED.get(field, field).split(" (")[0].upper().replace(" ", "_"))
    ap.add_argument("--offline", action="store_true",
                    help="do not ask the Hugging Face Hub which bytes a file of theirs held; without it the Hub is asked for the history of a "
                         "file that is given by repository and name, and has no sha256")
    ap.add_argument("--ours", action="append", metavar="PATH",
                    help="our set: a file, a results folder or the folder of one run (default: results/summary/device-runs.csv). Give it "
                         "again for another set beside the first; nothing is copied")
    ap.add_argument("--ours-map", help="how to read ours (default: from its columns)")
    ap.add_argument("--where", action="append", metavar="COLUMN=VALUE", help="only these rows of theirs (* matches anything)")
    ap.add_argument("--ours-where", action="append", metavar="COLUMN=VALUE", help="only these rows of ours")
    ap.add_argument("--tolerance", action="append", metavar="PERCENT",
                    help="how far two numbers may lie apart and agree (default 5); first_token=10 sets one number's")
    ap.add_argument("--max-spread", type=float, default=REPEATS_APART_PCT, metavar="PERCENT",
                    help="repeated runs of ours further apart than this never make a difference close (default 15)")
    ap.add_argument("--known", metavar="FILE", help="differences somebody has looked at (docs/check-against.md)")
    ap.add_argument("--write-known", metavar="FILE", help="write the new differences in the form --known reads, without reasons; "
                                                                "entries that are in the file already stay")
    ap.add_argument("--need-all", action="store_true", help="exit 2 when a row of theirs was not compared")
    ap.add_argument("--include-cpu-capped", action="store_true",
                    help="count CPU runs of a phone whose clock limit was far down (always so for a folder of ./bench cloud-week)")
    ap.add_argument("--table", action="store_true",
                    help="show both numbers side by side, only for the rows that are compared; each other row gives one open "
                         "question and no number. --html follows it; --csv and the exit code stay the same")
    ap.add_argument("--csv", metavar="FILE", help="also write one line per number")
    ap.add_argument("--html", metavar="FILE", help="also write one HTML section with one table")
    return ap


def in_this_clone(*paths):
    """Stops with the command that gets them when a path is one that this clone leaves out."""
    why = left_out_here(*paths, root=ROOT)
    if why:
        raise CannotCompare(why)


def run(argv):
    args = parser().parse_args(argv)
    tolerance = _tolerance(args.tolerance)
    fixed = dict(_pairs(args.set, "--set"))
    odd = sorted(set(fixed) - set(FIELDS))
    if odd:
        raise CannotCompare(f"--set does not know {odd[0]!r}; the names are {', '.join(FIELDS)}")
    said = {f: v for f in SAID_ONCE if (v := getattr(args, f"their_{f}")) is not None}
    twice = sorted(set(said) & set(fixed))
    if twice:
        raise CannotCompare(f"{_option(twice[0]).strip()} and --set {twice[0]}= say the same thing; give one of them")
    known, bad = load_known(args.known) if args.known else ((), ())
    capped = args.include_cpu_capped
    args.ours = args.ours or [OURS]
    in_this_clone(args.theirs, *args.ours)
    for option, path in (("--csv", args.csv), ("--html", args.html), ("--write-known", args.write_known)):
        read = [args.theirs, *args.ours] + [p for p in (args.map, args.ours_map, args.known if option != "--write-known" else None) if p]
        if path and not os.path.isdir(os.path.dirname(os.path.abspath(path))):
            raise CannotCompare(f"{option}: there is no folder {os.path.dirname(os.path.abspath(path))}")
        if path and os.path.isdir(path):
            raise CannotCompare(f"{option}: {path} is a folder; name a file in it")
        if path and os.path.exists(path) and any(os.path.exists(p) and os.path.samefile(p, path) for p in read):
            raise CannotCompare(f"{option} would write over {path}, which is read here; give another name")
    theirs = load_set(args.theirs, args.map, "theirs", fixed, _pairs(args.where, "--where"), capped, said)
    ours = joined([load_set(path, args.ours_map, "ours", None, _pairs(args.ours_where, "--ours-where"), capped) for path in args.ours])
    result = check(theirs, ours, tolerance, args.max_spread, known, bad, args.offline)
    sys.stdout.write(text_table(result) if args.table else text_report(result))
    if args.csv:
        with atomic_write(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_FIELDS, restval="")
            w.writeheader()
            w.writerows(csv_rows(result))
    if args.html:
        with atomic_write(args.html, "w", encoding="utf-8") as fh:
            fh.write(html_table(result) if args.table else html_report(result))
    if args.write_known:
        day = datetime.date.today().isoformat()
        entries = [known_entry(p, n, day) for p in result.pairs for n in p.numbers if n.verdict == "differ" and not n.known]
        kept = add_known(args.write_known, entries)
        print(f"\nWrote {len(entries)} entries to {args.write_known}" + (f" beside the {kept} that were there" if kept else "")
              + ". Each needs a reason before --known accepts it.")
    code = exit_code(result, args.need_all)
    alone = len(result.alone) + len(result.theirs.left_out) + sum(not p.comparable or not p.numbers for p in result.pairs)
    words = last_words(result, code)
    if args.table:
        words = f"Exit code {code}: {words[0].lower()}{words[1:]}" + (" Without --table the report says what." if code == 1 else "")
    print("\n" + words + (f" {alone} of their rows {'was' if alone == 1 else 'were'} not compared." if alone and code < 2 else ""))
    return code


def main(argv=None):
    try:
        return run(sys.argv[1:] if argv is None else argv)
    except CannotCompare as e:
        print(f"could not compare: {e}", file=sys.stderr)
        return exit_codes.NO_ANSWER
    except Exception:  # an exit code of 1 would read as "the numbers differ"
        traceback.print_exc()
        print("could not compare: this program failed", file=sys.stderr)
        return exit_codes.NO_ANSWER


if __name__ == "__main__":
    sys.exit(main())
