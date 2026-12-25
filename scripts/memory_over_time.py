#!/usr/bin/env python3
"""The memory of one stored run over time, with the load, the prompt and the reply apart (docs/memory-of-one-run.md).

  ./bench memory results/raw/<campaign>/app-path-android/<run>.json
  ./bench memory results/raw/<campaign>/<file>.jsonl:4                       # its fourth record; without a number the first
  ./bench memory "SM-S942Q litert-lm-gpu gemma-4-E2B long-context-1024-gen256"    # words, as ./bench profile takes them

What a record holds differs by platform:
  Android     a read of the process's memory every half second, in the log beside the record. Its lines carry no time: the first
              comes 1 s after the launch, and the record's elapsedSeconds gives the time from one to the next. The three parts
              come from the times the engine printed.
  Linux       a read every half second with its time, and the times of the parts, in the record itself (provenance.memoryReads).
  Mac, iPhone single values: before the load, after it, the highest from there to the end of the reply, after the reply.
  Windows     the highest value of the whole run.

Exit code: 0 something was printed, 3 the record holds no memory, 2 no such record.
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(HERE, "why_slow")]
from bench_common import DEVICE_DISPLAY, plain_arm  # noqa: E402
import exit_codes  # noqa: E402
import rows  # noqa: E402

FIRST_READ = 1.0    # android/bench/run_cell.py sampler_shell: "sleep 1" before the first read, "sleep 0.5" after each
AROUND = 1.2        # elapsedSeconds = this + the time from read to read * the reads, in the stored runs of three Galaxy phones (1.1 to 1.3 s)
SPACING = 0.53      # of a record without elapsedSeconds
NEAR = 0.98         # "came near its highest value": a high-water mark creeps up by a few pages until the end
REST = 1.0          # a gap between two passes that is longer is a part of its own
WIDTH, HEIGHT = 64, 8

Read = collections.namedtuple("Read", "at mb mark")     # seconds after the launch, VmRSS, VmHWM (or None)
Part = collections.namedtuple("Part", "name begin end")
Row = collections.namedtuple("Row", "name begin end start highest last")
LOADED_BEFORE = "The load is not in this record: an earlier pass of the same process loaded the model."
LETTERS = {"load": "L", "prompt": "P", "reply": "R", "again": "S", "rest": "-", "after": "."}
TITLES = {"again": "second prompt turn", "after": "after the reply", "rest": "between two passes"}


# ---- the reads -------------------------------------------------------------------------------------------------------

def reads_of(console, elapsed=None, since=0.0):
    """The reads an Android log holds, each with its time after the launch."""
    found, mark = [], None
    for line in console.partition("===ENGINE_OUTPUT===")[0].splitlines():
        m = re.match(r"(VmHWM|VmRSS):\s+(\d+) kB", line)
        if m and m[1] == "VmHWM":
            mark = int(m[2]) / 1024
        elif m:
            found.append((int(m[2]) / 1024, mark))
            mark = None
    if not found:
        return []
    spacing = max(0.5, (elapsed - AROUND) / len(found)) if elapsed else SPACING
    return [Read(since + FIRST_READ + i * spacing, mb, mark) for i, (mb, mark) in enumerate(found)]


# ---- the parts, from what the engine printed ---------------------------------------------------------------------------

def seconds(text):
    """A duration as LiteRT-LM prints it: "725.93ms", "2.89s", "1m2.5s"."""
    return sum(float(n) * {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}[unit]
               for n, unit in re.findall(r"([\d.]+)(h|ms|us|ns|m|s)", text))


def in_turn(load, passes, ends=None):
    """load, then each pass's prompt and reply, and a second prompt turn after the reply. ends: when each pass ended;
    without it one follows the other."""
    parts, now = [], load
    for i, (prompt, reply, *again) in enumerate(passes):
        done = ends[i] if ends else now + prompt + reply + sum(again)
        end = done - sum(again)
        begin = end - reply - prompt
        if not parts:
            parts.append(Part("load", 0.0, begin))
        elif begin - now > REST:
            parts.append(Part("rest", now, begin))
        else:
            begin = now
        parts += [Part("prompt", begin, end - reply), Part("reply", end - reply, end)]
        if sum(again):
            parts.append(Part("again", end, done))
        now = done
    return parts


def litert_parts(output):
    output = output.split("Aggregated BenchmarkInfo")[0]
    load = re.search(r"Init Total: ([\d.]+) ms", output)
    passes = []
    for block in output.split("BenchmarkInfo:")[1:]:
        prompts, replies = ([seconds(d) for d in re.findall(rf"{turn} Turn \d+: Processed \d+ tokens in (\S+) duration", block)]
                            for turn in ("Prefill", "Decode"))
        # A second prompt turn beside one reply comes after that reply: the time to the first token holds the first turn alone,
        # and the log's first decode step stands right behind it
        if prompts and replies:
            passes.append((sum(prompts[:len(replies)]), sum(replies), sum(prompts[len(replies):])))
    if not load or not passes:
        return []
    load = float(load[1]) / 1000
    stamp = r"^[IWEF]\d{4} \d\d:\d\d:(\d+\.\d+) .*"
    lines = [float(t) for t in re.findall(stamp, output, re.M)]
    ends = [float(t) for t in re.findall(stamp + "BenchmarkInfo:", output, re.M)]
    if len(ends) != len(passes):    # an older version: its report carries no time
        return in_turn(load, passes)
    launch = min(lines[0], ends[0] - sum(passes[0]) - load)
    return in_turn(load, passes, [end - launch for end in ends])


def llama_parts(output):
    """llama-cli with its log on (the GPU and NPU builds): each line opens with the time since the start."""
    def at(what):
        m = re.search(r"(\d+)\.(\d\d)\.(\d{3})\.\d{3} [IWED] [^\n]*" + what, output)
        return m and int(m[1]) * 60 + int(m[2]) + int(m[3]) / 1000

    begin = at("new prompt, n_ctx_slot")
    end = at(r"[|:]\s+eval time =")
    reply = re.search(r"[|:]\s+eval time =\s+([\d.]+) ms", output)
    if begin is None or end is None or not reply:
        return []
    return [Part("load", 0.0, begin), Part("prompt", begin, end - float(reply[1]) / 1000),
            Part("reply", end - float(reply[1]) / 1000, end)]


def executorch_parts(output):
    if m := re.search(r"^PyTorchObserver (\{.*\})", output, re.M):
        t = json.loads(m[1])
        loaded = re.search(r"^I (\d+):(\d+):([\d.]+) executorch:.*RSS after loading model", output, re.M)
        load = (int(loaded[1]) * 3600 + int(loaded[2]) * 60 + float(loaded[3]) if loaded
                else (t["model_load_end_ms"] - t["model_load_start_ms"]) / 1000)
        return in_turn(load, [((t["prompt_eval_end_ms"] - t["inference_start_ms"]) / 1000,
                               (t["inference_end_ms"] - t["prompt_eval_end_ms"]) / 1000)])
    m = re.search(r"Model load:\s+([\d.]+) s\s+Prefill:\s+([\d.]+) ms.*\s+Generation:\s+([\d.]+) s", output)
    return in_turn(float(m[1]), [(float(m[2]) / 1000, float(m[3]))]) if m else []


def ortgenai_parts(output):
    t = {k: float(v) / 1000 for k, v in re.findall(r"\b(load_ms|generator_ms|prefill_ms|decode_ms_total)=([\d.]+)", output)}
    return in_turn(t["load_ms"] + t["generator_ms"], [(t["prefill_ms"], t["decode_ms_total"])]) if len(t) == 4 else []


ENGINES = (("litert-lm", litert_parts), ("llama.cpp", llama_parts), ("executorch", executorch_parts),
           ("onnxruntime-genai", ortgenai_parts))


def android_run(record, log):
    """(reads, parts, what to say about them) of an Android record and its log."""
    conditions, notes = record.get("conditions") or {}, []
    if "===LAUNCH " in log:     # llama-bench: one process reads prompts, the next one writes replies
        reads, parts, since = [], [], 0.0
        launches = conditions.get("launches") or []
        for i, text in enumerate(re.split(r"===LAUNCH \d+/\d+ ", log)[1:]):
            elapsed = launches[i].get("elapsedSeconds") if i < len(launches) else None
            own = reads_of(text, elapsed, since)
            if not own:
                continue
            end = own[-1].at + 0.5
            work = "prompt" if text.startswith("prefill") else "reply"
            reads, parts, since = reads + own, parts + [Part(f"load and {work}", since, end)], end
        notes.append("llama-bench ran twice: one process loaded the model and read prompts, a second one loaded it again and wrote "
                     "replies. Its log does not say when each load ended.")
        return reads, parts, notes
    reads = reads_of(log, conditions.get("elapsedSeconds"))
    if not reads:
        return [], [], []
    runtime, output = record["runtime"], log.partition("===ENGINE_OUTPUT===")[2].replace("\r", "")
    parts = next((read(output) for name, read in ENGINES if runtime.startswith(name)), [])
    step = reads[1].at - reads[0].at if len(reads) > 1 else SPACING
    end = reads[-1].at + step
    if not parts:
        notes.append("The engine's log does not say when the load ended or the reply began, so the run stands here as one part."
                     + longest_reply(record))
        return reads, [Part("load, prompt and reply", 0.0, end)], notes
    if any(p.name == "again" for p in parts):
        more = sorted(set(map(int, re.findall(r"Prefill Turn 2: Processed (\d+) tokens", output))))
        notes.append(f"After the reply the engine read {' or '.join(map(str, more))} more tokens: its log has a second prompt turn. The "
                     "record's speeds leave it out.")
    if parts[-1].end <= reads[-1].at:
        parts.append(Part("after", parts[-1].end, end))
    notes.append(f"The reads carry no time. They are laid out from 1 s after the launch, one every {step:.2f} s, so the edge between two "
                 "parts can be off by about one read.")
    if output.count("BenchmarkInfo:") and not re.search(r"^[IWEF]\d{4} \d\d:\S+ .*BenchmarkInfo:", output, re.M) \
            and end - parts[-1].begin > 3 and parts[-1].name == "after":
        notes.append(f"The engine's own times end {end - parts[-1].begin:.0f} s before the process did, and its log does not say where "
                     "those seconds were. They stand after the reply here.")
    return reads, parts, notes


def longest_reply(record):
    """For llama.cpp without its log: the speed and the token limit still say how long the reply was at most."""
    conditions, speed = record.get("conditions") or {}, (record.get("metrics") or {}).get("decodeTokensPerSecond")
    limit = conditions.get("outputTokenBudget")
    return f" The reply took at most the last {limit / speed:.1f} s ({limit} tokens at {speed:g} a second)." if limit and speed else ""


# ---- what the two say together -------------------------------------------------------------------------------------------

def part_at(parts, at):
    return next((i for i, p in enumerate(parts) if at < p.end), len(parts) - 1)


def table_of(reads, parts):
    """Each part with its first, highest and last read. The kernel's high-water mark holds a peak between two reads: it goes
    to the part in the middle of the two."""
    inside, peaks = [[] for _ in parts], [[] for _ in parts]
    for i, read in enumerate(reads):
        where = part_at(parts, read.at)
        inside[where].append(read.mb)
        peaks[where].append(read.mb)
        # a later pass of a process begins with the mark of the passes before it
        before = reads[i - 1] if i else Read(0.0, 0, 0 if parts[0].name != "prompt" else read.mark)
        if read.mark and read.mark > (before.mark or 0) and "load and" not in parts[where].name:
            peaks[part_at(parts, (before.at + read.at) / 2)].append(read.mark)
        elif read.mark and "load and" in parts[where].name:     # each process of the two has a mark of its own
            peaks[where].append(read.mark)
    return [Row(p.name, p.begin, p.end, own[0] if own else None, max(high) if high else None, own[-1] if own else None)
            for p, own, high in zip(parts, inside, peaks)]


def rose_in(reads, parts, table):
    """The parts in which the run can have come near its highest value first: it did so between two reads, and those can lie in
    two parts or more."""
    top = max(row.highest for row in table if row.highest is not None)
    i = next((i for i, read in enumerate(reads) if max(read.mb, read.mark or 0) >= NEAR * top), None)
    if i is None:
        return []
    return list(dict.fromkeys(p.name for p in parts[part_at(parts, reads[i - 1].at if i else 0.0):part_at(parts, reads[i].at) + 1]))


def said_of_the_highest(table, names=()):
    """In which part the run came near its highest value first. names: rose_in; more than one = the reads do not say in which."""
    top = max(row.highest for row in table if row.highest is not None)
    first = next(row for row in table if row.highest is not None and row.highest >= NEAR * top)
    where = [{"after": "after the reply", "rest": "between two passes", "again": "in the second prompt turn, after the reply"}.get(
        name, f'in the part "{name}"' if " " in name else f"in the {name}") for name in names or [first.name]]
    if first.name == "load, prompt and reply":
        return f"The highest value is {top:,.0f} MB."
    return (f"The highest value is {top:,.0f} MB. The run first came within 2 % of it {' or '.join(where)}"
            + ("." if len(where) == 1 else ": it rose between two reads, and they do not say in which of these."))


def titles(table):
    """The parts' names as the table shows them: a second prompt is "prompt, pass 2"."""
    passes = sum(row.name == "prompt" for row in table)
    count, out = collections.Counter(), []
    for row in table:
        count[row.name] += 1
        plain = TITLES.get(row.name, row.name)
        out.append(f"{plain}, pass {count[row.name]}" if passes > 1 and row.name in ("prompt", "reply", "again") else plain)
    return out


def drawing(reads, parts):
    """One column a read (or the highest of several), and under it the part it is in."""
    each = -(-len(reads) // WIDTH)
    groups = [reads[i:i + each] for i in range(0, len(reads), each)]
    values = [max(r.mb for r in g) for g in groups]
    top = max(values)
    lines = [f"{(row + 1) * top / HEIGHT:>8,.0f} |" + "".join("#" if v > row * top / HEIGHT + top / HEIGHT / 2 else " " for v in values)
             for row in reversed(range(HEIGHT))]
    letters = "".join(LETTERS.get(parts[part_at(parts, g[0].at)].name, " ") for g in groups)
    lines.append(f"{0:>8} +" + "-" * len(values))
    if letters.strip():
        names = {"L": "load", "P": "prompt", "R": "reply", "S": "second prompt turn", "-": "between two passes", ".": "after the reply"}
        lines += [" " * 10 + letters, " " * 10 + ", ".join(f"{k} {names[k]}" for k in names if k in letters)]
    return ["  MB", *(line.rstrip() for line in lines), f"{'':10}one column = {each * (reads[1].at - reads[0].at) if len(reads) > 1 else SPACING:.1f} s"]


def print_table(table):
    number = lambda v: "-" if v is None else f"{v:,.0f}"     # noqa: E731
    span = lambda r: "-" if r.begin is None else f"{r.begin:.1f} to {r.end:.1f} s"     # noqa: E731
    lines = [("part", "time", "start", "highest", "end")]
    lines += [(name, span(row), number(row.start), number(row.highest), number(row.last)) for name, row in zip(titles(table), table)]
    wide = [max(len(line[i]) for line in lines) for i in range(5)]
    for line in lines:
        print("  " + line[0].ljust(wide[0]) + "  " + "  ".join(cell.rjust(w) for cell, w in zip(line[1:], wide[1:])))


# ---- one record ------------------------------------------------------------------------------------------------------------

def name_of(record):
    model, device = record.get("model") or {}, record.get("device") or {}
    machine = device.get("modelIdentifier") or "?"
    return ", ".join(x for x in (" ".join(filter(None, (record.get("runtime"), record.get("engineVersion")))), model.get("id"),
                                 model.get("file"), record.get("task"), DEVICE_DISPLAY.get(machine, machine)) if x)


def linux_run(record):
    """The same of a record that holds its reads itself. A read counts to the part it was taken in."""
    kept = (record.get("provenance") or {}).get("memoryReads") or {}
    return [Read(*r) for r in kept.get("reads", [])], [Part(*p) for p in kept.get("parts", [])], []


def tell_reads(record, reads, parts, notes):
    """The table, the drawing and what they say, of a record with reads over time."""
    if not reads or not parts:
        return False
    table = table_of(reads, parts)
    print_table(table)
    print()
    print("\n".join(drawing(reads, parts)))
    print()
    if table[0].name == "prompt":
        print(f"The highest value is {max(row.highest or 0 for row in table):,.0f} MB, and {reads[0].mb:,.0f} MB were in use when the prompt began.\n{LOADED_BEFORE}")
    else:
        print(said_of_the_highest(table, rose_in(reads, parts, table)))
    short = [f"{name} ({row.end - row.begin:.1f} s)" for name, row in zip(titles(table), table) if row.start is None]
    if short:
        print(f"No read fell into: {', '.join(short)}. There is one about every half second"
              + (", the first one 1 s after the launch." if notes else "."))
    for note in notes:
        print(note)
    print("This is the memory of the engine's process: VmRSS at each read, and VmHWM for the highest.")
    if plain_arm(record["runtime"]).endswith(("-gpu", "-npu")):
        print("Memory of the GPU or NPU is not all in it. How much is missing depends on the phone: methodology/android.md, "
              '"GPU memory and VmRSS".')
    return True


def tell_apple(record):
    """The single values of a Mac or iPhone record, or of a Mac runner that reads the same counter."""
    m = record.get("metrics") or {}
    before, loaded, highest, after = (m.get(k) for k in ("memoryBaselineMB", "memoryAfterLoadMB", "memoryPeakDuringDecodeMB",
                                                         "memoryAfterGenerationMB"))
    if highest is None or loaded is None:
        return False
    # a pass on a model that an earlier pass of the same process loaded has no load of its own
    own_load, took = before is not None and bool(m.get("loadTimeSeconds")), m.get("totalGenerationTimeSeconds")
    begin = m["loadTimeSeconds"] if own_load else 0.0
    table = [Row("load", 0.0, begin, before, None, loaded)] if own_load else []
    table.append(Row("prompt and reply", begin if took else None, begin + (took or 0), loaded, highest, after))
    print_table(table)
    print()
    if own_load:
        print(f"The load brought the process from {before:,.0f} to {loaded:,.0f} MB. The prompt and the reply took it to "
              f"{highest:,.0f} MB at most.")
    else:
        print(f"{loaded:,.0f} MB were in use when the prompt began, {highest:,.0f} MB at most from there on.")
        print(LOADED_BEFORE
              if m.get("coldRun") is False else "The memory before the load is not in this record.")
    print("This record holds single values and no reads over time, so the prompt and the reply are not apart"
          + (", and the highest value of the load is not in it." if own_load else "."))
    say_footprint(m)
    return True


def say_footprint(m):
    print("This is the memory the system charges the process with (phys_footprint). A model file that is mapped, as LiteRT-LM and "
          "llama.cpp do, is not in it: methodology/memory.md.")
    if m.get("memoryPeakTotalMB"):
        print(f"With the mapped file and the memory only the GPU holds, the highest value of the prompt and the reply is "
              f"{m['memoryPeakTotalMB']:,.0f} MB.")


def tell_highest(record):
    m = record.get("metrics") or {}
    for field, what in (("memoryPeakDuringDecodeMB", "of the prompt and the reply (the load is not in it)"),
                        ("memoryPeakResidentMB", "of the whole run: load, prompt and reply")):
        if m.get(field):
            print(f"This record holds only the highest value: {m[field]:,.0f} MB, {what}.")
            basis = (record.get("provenance") or {}).get("rssBasis")
            if basis:
                print(f"How it was read: {basis}.")
            if field == "memoryPeakDuringDecodeMB":     # the speed rows of the Mac and the iPhone
                say_footprint(m)
            return True
    print("This record holds no memory.")
    return False


def stored_text(path):
    """A file of the working copy, else of the last commit: a clone without results/raw/ has it there. None: neither."""
    try:
        with open(os.path.join(ROOT, path), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        rel = os.path.relpath(os.path.join(ROOT, path), ROOT)
        got = subprocess.run(["git", "-C", ROOT, "show", f"HEAD:{rel}"], stdin=subprocess.DEVNULL, capture_output=True)
        return None if got.returncode else got.stdout.decode("utf-8", "replace")


def find(name):
    """(record, its file, what to say about the choice) of a file, a file:number or the words of a row."""
    path, number = (m[1], int(m[2])) if (m := re.fullmatch(r"(.+\.jsonl(?:\.attempt1)?):(\d+)", name)) else (name, None)
    if not path.endswith(rows.JSON_RECORD + rows.JSONL_RECORD):
        runs = rows.find(name, rows.load())
        row = next((r for r in runs if r["cold_run"] == "True"), runs[0])      # the pass that has the load
        return rows.read_record(row), row["source"], ""
    path = os.path.abspath(os.path.expanduser(path)) if os.path.exists(os.path.expanduser(path)) else path
    text = stored_text(path)
    if text is None:
        raise rows.NoRow(f"no such file: {path}")
    if path.endswith(rows.JSON_RECORD):
        return json.loads(text), path, ""
    from build_summary import keyed_jsonl_text
    records = list(keyed_jsonl_text(text).values())
    if not 1 <= (number or 1) <= len(records):
        raise rows.NoRow(f"{path} holds {len(records)} record{'s' * (len(records) != 1)}")
    choice = f"Record 1 of the {len(records)} in this file. For the second, put :2 behind the file name." \
        if len(records) > 1 and number is None else ""
    return records[(number or 1) - 1], path, choice


def main(argv=None):
    ap = argparse.ArgumentParser(prog="./bench memory", description="The memory of one stored run over time: load, prompt and reply "
                                 "apart where the record holds that.", epilog="docs/memory-of-one-run.md has an example of each platform.")
    ap.add_argument("record", nargs="+", help="a record file, <file>.jsonl:<number>, or the words of a row")
    name = " ".join(ap.parse_args(argv).record)
    try:
        record, path, choice = find(name)
        if not isinstance(record, dict) or "metrics" not in record or "runtime" not in record:
            raise rows.NoRow(f"{path} is no record of a run")
    except (rows.NoRow, rows.CannotProfile) as exc:
        print(f"./bench memory: {str(exc).replace('./bench profile', './bench memory')}", file=sys.stderr)
        return exit_codes.NO_ANSWER
    except ValueError as exc:
        print(f"./bench memory: {name} cannot be read: {exc}", file=sys.stderr)
        return exit_codes.NO_ANSWER
    print(name_of(record))
    full = os.path.join(ROOT, path)
    print(os.path.relpath(full, ROOT) if full.startswith(ROOT + os.sep) else path)
    if choice:
        print(choice)
    print()
    log = (record.get("provenance") or {}).get("rawLog")
    if log and (record.get("device") or {}).get("systemName") == "Android":
        text = stored_text(os.path.join(os.path.dirname(path), log))
        if text is not None and tell_reads(record, *android_run(record, text)):
            return exit_codes.DONE
        print("Its log is not here." if text is None else "Its log holds no reads.")
    return exit_codes.DONE if tell_reads(record, *linux_run(record)) or tell_apple(record) or tell_highest(record) else exit_codes.OPEN


if __name__ == "__main__":
    sys.exit(main())
