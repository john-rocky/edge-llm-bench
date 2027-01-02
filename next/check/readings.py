"""Check each pass and combine the readings of the same kind."""
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from decimal import Decimal, localcontext
from fnmatch import fnmatchcase
from fractions import Fraction
from math import isclose, isfinite
from statistics import median
from sys import float_info


MAC_FIRST = "on a Mac this also depends on which programs ran before it"
AFTER_SAME = "right after another start of the same program"
CLOCKS = "two clocks disagree"


def pause_differs(a, b, m="decode_tps"):
    def paused(n):
        return bool((n.get("watch") or {}).get("paused"))
    return m in ("decode_tps","prefill_tps","ttft_ms","total_ms") and paused(a) != paused(b)


def kept_apart(a, b, m):
    facts = {}
    if pause_differs(a,b,m):
        facts["reply pause"] = None
    unwatched = [MAC_FIRST in (n.get("asides") or ()) for n in (a,b)]
    if m in ("prefill_tps","ttft_ms","total_ms") and unwatched[0] != unwatched[1]:
        facts["first start"] = None
    return facts


def positive(v):
    return type(v) in (int, float) and v > 0 and isfinite(v)

def present(value):
    # False and zero are observations too.
    return value is not None and value != "" and value != [] and value != {}

def printed(value):
    return float(format(value, ".7g")) if type(value) in (int,float) else value

def endpoint(value, key):
    if key == "v" or value.get("how") != "estimate":
        return value["v"]
    return value.get(key)


def readings(p, measures):
    data = {m:v for m,v in (p.get("values") or {}).items() if isinstance(v,dict) and positive(v.get("v"))}
    for m,v in data.items():
        if "made" in v and (m != "total_ms" or v["made"] is not True):         # only a whole time is added up
            data[m] = {k:x for k,x in v.items() if k != "made"}
    for m in {"decode_tps","prefill_tps"} & data.keys():
        if data[m].get("how") == "estimate":
            for key in ("low","high"):
                if data[m].get(key) is not None and data[m][key] <= 0:
                    data[m] = dict(data[m], **{key:None})
    if p.get("total_unavailable"):
        data.pop("total_ms", None)
    else:
        whole_reply(p, data)
    return data if measures is None else {m:v for m,v in data.items() if m in measures}


def whole_reply(p, data):
    """Use a pass's own time. Only a pass without a decision needs the rate calculation."""
    n, delay, rate = p.get("reply_tokens"), data.get("ttft_ms"), data.get("decode_tps")
    if "total_ms" not in data and positive(n) and n >= 1 and delay and (rate or n == 1):
        rate = rate if n != 1 else {"v": 1}

        def total(d, r):
            dt, speed = endpoint(delay, d), endpoint(rate, r)
            if not positive(dt) or not positive(speed):
                return None
            ms = Fraction(str(dt)) + (Fraction(str(n)) - 1) * 1000 / Fraction(str(speed))
            return float(ms) if ms <= float_info.max else None

        kinds = {v.get("how") for v in (delay,rate)}
        how = "estimate" if "estimate" in kinds else "outside" if "outside" in kinds else "timed"
        if ms := total("v","v"):
            data["total_ms"] = dict(v=ms, low=total("low","high"), high=total("high","low"), how=how, made=True)
    value = data.get("total_ms")
    if value and value.get("how") == "estimate":
        value = data["total_ms"] = dict(value, **{k: None for k in ("low","high") if not positive(value.get(k))})
    outside = p.get("outside")
    if isinstance(outside, dict):
        fit_call(data, value, delay, outside)


def fit_call(data, value, delay, outside):
    """Check a pass supplied directly to the table against its text and return times."""
    start, last, end = (outside.get(k) if positive(outside.get(k)) else None
                        for k in ("first_text_ms", "last_text_ms", "end_ms"))
    earliest = endpoint(delay, "low") if delay else None
    low = max(start or 0, last or 0, earliest if positive(earliest) else 0)
    if (start and last and start > last) or (end and low > end):
        data.pop("total_ms", None)
        return
    if end:
        data["total_ms"] = dict(v=end, how="timed")
        return
    if not value:
        return
    high = None
    if value.get("how") == "estimate":
        low = max(low, value.get("low") or 0)
        high = value.get("high")
        value = dict(value, low=low or None, high=high)
    if high and max(low, value["v"]) > high:
        del data["total_ms"]
    else:
        ms = max(low, value["v"])
        data["total_ms"] = dict(value, v=ms)


def field_matches(record, path, test):
    """A missing field matches null. Only a counted pass can witness a pass field."""
    if path.startswith("passes."):
        return any(field_matches(p, path[7:], test) for p in record.get("passes") or ()
                   if isinstance(p,dict) and p.get("counts") is True)
    value = record
    for key in path.split("."):
        if not isinstance(value,dict) or key not in value:
            return test is None
        value = value[key]
    if not isinstance(test,dict):
        return value == test and (type(value) is bool) == (type(test) is bool)
    number = type(value) is int or type(value) is float and isfinite(value)
    if "any" in test:
        return number or bool(value)
    return number and ("below" not in test or value < test["below"]) and ("above" not in test or value > test["above"])


def exception(record, unless):
    path, allowed = next(iter(unless.items()))
    return any(field_matches(record, path, v) for v in (allowed if isinstance(allowed,list) else [allowed]))


def text_clock(lists, places, task):
    if task.startswith("native-benchmark-") or lists.get("tasks", {}).get(task, {}).get("family") == "native":
        return False
    platforms = lists.get("platforms", {})
    for place in reversed(places):       # A machine can replace its kind's patterns, even with an empty list.
        if line := platforms.get((place,"first_text")):
            return any(fnmatchcase(task,s) for s in line["value"])
    return False


def early_clocks(runtime):
    return any("first_token" in (entry.get("reads") or {})
               for entry in (runtime, *runtime.get("programs", {}).values()))


def native_pass(p, task, console):
    prompt = task["prompt_tokens"]
    if p.get("prompt_tokens") != prompt or p.get("reply_tokens") != task["tokens"]:
        return False
    if "prompt_split" in p:
        chunks = p["prompt_split"]
        if not isinstance(chunks,str) or not re.fullmatch(r"[1-9][0-9]{0,8}(?:\+[1-9][0-9]{0,8})*", chunks):
            return False
        if sum(map(int,chunks.split("+"))) != prompt:
            return False
    if not console and not positive((p.get("outside") or {}).get("end_ms")):
        return False
    values = p.get("values")
    for k in ("ttft_ms","prefill_tps","decode_tps"):
        v = values.get(k) if isinstance(values,dict) else None
        if not isinstance(v,dict) or not v.get("v") or amount(v["v"]) is None:
            return False
    return True


def rounded(ms):
    with localcontext() as context:
        context.prec = 12
        x = Fraction(str(ms))
        value = float(Decimal(x.numerator) / x.denominator)
        return value if positive(value) else None


def original_total(record, values, prompt, reply, start, last, end):
    """The first pick belongs to the prompt. Work in milliseconds on the original clocks."""
    program = record.get("runtime"), record.get("program")
    if program == ("llama.cpp", "llama-bench") or start and last and start > last:
        return
    floor = last or start or 0
    first, rate, speed = (values.get(k) for k in ("ttft_ms", "decode_tps", "prefill_tps"))

    def loop(n, speed):
        if not n:
            return dict(v=0, how="timed")
        if not speed:
            return
        def duration(k):
            v = speed.get(k)
            return 1000 * n / Fraction(str(v)) if positive(v) else None
        return dict(v=duration("v"), low=duration("high"), high=duration("low"), how=speed["how"])

    read = loop(prompt, speed) if prompt else None
    delay = first or read
    earliest = (endpoint(delay, "low") or 0) if delay else 0
    if end:
        if Fraction(str(end)) >= max(Fraction(str(floor)), Fraction(str(earliest))) and (ms := rounded(end)):
            return dict(v=ms, how="timed")
        return
    if "total_ms" in values:
        total = dict(values["total_ms"])
        total.pop("made", None)
        latest = endpoint(total, "high")
        if latest and Fraction(str(latest)) < Fraction(str(earliest)):
            return
    else:
        if not reply or not delay:
            return
        steps = reply - 1 if reply == 1 or program != ("executorch", "gemma4_e2e_runner") else reply
        tail = loop(steps, rate)
        if not tail:
            return
        if steps and read and read["how"] == tail["how"] == "timed":
            floor = max(floor, read["v"] + tail["v"])
        kinds = {delay["how"], tail["how"]}
        how = "estimate" if "estimate" in kinds else "outside" if "outside" in kinds else "timed"
        total = dict(how=how, made=True)
        for k in (("v","low","high") if how == "estimate" else ("v",)):
            a, b = endpoint(delay, k), endpoint(tail, k)
            total[k] = None if not a or b is None else Fraction(str(a)) + b
        # The same estimated first step added to the prompt and removed from the reply cancels.
        if (first and read and first["how"] == read["how"] == tail["how"] == "estimate"
                and first.get("low") and read["low"] and tail["high"] and not any(
                    (first.get("high"), read["high"], tail["low"]))
                and isclose(first["low"], read["low"]) and isclose(first["v"], read["v"])
                and isclose(first["v"] - read["low"], tail["v"] / steps)
                and isclose(tail["high"] - tail["v"], tail["v"] / steps)):
            total = dict(v=read["low"] + tail["high"], how="timed", made=True)
    if total["how"] == "estimate":
        floor = max(floor, total.get("low") or 0)
        total.update(low=floor or None, high=total.get("high") or None)
        if total["high"] and total["high"] < max(floor, total["v"]):
            return
    elif floor > total["v"]:
        total.update(dict.fromkeys({"low","high"} & total.keys(), floor))
    total["v"] = max(total["v"], floor)
    if total.get("made"):
        for k in ("v", "low", "high"):
            if total.get(k) is not None:
                total[k] = rounded(total[k])
    if total["v"]:
        return total


def amount(x):
    """Read the recorded counts and clocks. Integer spelling matters for short replies."""
    if type(x) not in (int,float,str):
        return
    try:
        if isinstance(x,str):
            x = int(x) if re.fullmatch(r"\s*[+-]?\d+\s*", x) else float(x)
        if isfinite(x):
            return x
    except (ValueError, OverflowError):
        pass


def recorded_pass(p):
    fields = {}
    for k in ("prompt_tokens","reply_tokens"):
        if k in p:
            n = amount(p[k])
            fields[k] = n if n is not None and n >= 0 else None
    if "outside" in p:
        outside = p["outside"] if isinstance(p["outside"],dict) else {}
        fields["outside"] = {k:amount(v) if k.endswith("_ms") else v for k,v in outside.items()}
    return dict(p, **fields)


def clock_number(x):
    n = amount(x)
    if n and n > 0:
        return int(n) if int(n) == n else n


def original_values(record, p, text, early):
    raw = p.get("values")
    values = {m:dict(v) for m,v in (raw.items() if isinstance(raw,dict) else ())
              if isinstance(v,dict) and positive(v.get("v")) and v.get("how") in ("timed","estimate","outside")}
    if early:
        for m in ("ttft_ms", "prefill_tps", "decode_tps", "total_ms"):
            values.pop(m, None)
    for v in values.values():
        if v["how"] == "estimate":
            for k in ("low","high"):
                if type(v.get(k)) not in (int, float) or v[k] < 0:
                    v[k] = None
    outside = p.get("outside")
    start, last, end = (clock_number(outside.get(k)) if isinstance(outside, dict) else None
                        for k in ("first_text_ms", "last_text_ms", "end_ms"))
    prompt, reply = (n if type(n := clock_number(p.get(k))) is int else None
                     for k in ("prompt_tokens", "reply_tokens"))
    total = original_total(record, values, prompt, reply, start, last, end)
    first_text = text and start is not None
    can_sum = "ttft_ms" in values and p.get("reply_tokens") and ("decode_tps" in values or reply == 1)
    unavailable = not total and (first_text or bool(can_sum))
    short = type(p.get("reply_tokens")) is int and reply and reply < 32
    if "total_ms" not in values and "ttft_ms" in values and short:
        values.pop("decode_tps", None)
    if text:
        engine = values.pop("prefill_tps", {})
        values.pop("ttft_ms", None)
        if start:
            values["ttft_ms"] = dict(v=start, how="timed")
            if prompt and positive(speed := prompt / start * 1000):
                values["prefill_tps"] = dict(v=speed, how="timed")
                if engine.get("how") != "timed":
                    values["prefill_tps"]["no_engine"] = True
                elif speed != engine["v"]:
                    values["prefill_tps"]["order"] = engine["v"]
    return values, total, first_text, unavailable


def package_names(runtime):
    """The first program built from several packages gives their order."""
    for spec in runtime.get("programs", {}).values():
        names = spec["built_from"]["packages"] if "built_from" in spec else spec.get("python")
        if isinstance(names,(dict,list)) and len(names) > 1:
            return tuple(names)
    return ()


def program_aliases(lists):
    aliases = {}
    for rt,entry in lists.get("runtimes", {}).items():
        for name in package_names(entry):
            aliases[entry.get("runtime",rt),name] = name
            aliases[entry.get("runtime",rt),name+" package"] = name
    for line in lists.get("today_names", {}).values():
        rt, name = line.get("runtime"), line.get("name")
        if (rt,name) in aliases and (alias := line.get("when", {}).get("program")):
            aliases[rt,alias] = name
    return aliases


def release_text(tag):
    """A leading v is optional on a version, including a prerelease, but not a named build."""
    text = str(tag or "")
    if re.fullmatch(r"v\d+(?:\.\d+)*(?:[._-]?(?:rc|[abc]|alpha|beta|dev|pre|preview|nightly)[._-]?\d*)*", text, re.I):
        return text[1:]
    return text


def release_line(lists, runtime, tag):
    # Read the literal keys. The list loader also provides its own spelling rules on lookup.
    lines = lists.get("releases", {})
    exact = dict.get(lines, (runtime,tag))
    if exact:
        return exact
    version = release_text(tag)
    return next((row for (rt,name),row in lines.items() if rt == runtime and release_text(name) == version), {})


def public_name(text):
    # Private records have no launch. A home directory in a public command becomes a tilde.
    if isinstance(text,str):
        return re.sub(r"""(?i)(?:[a-z]:)?[/\\]+(?:home|users)[/\\]+[^/\\\s"']+""", "~", text)


def launch_facts(d, x, lists, runtime):
    tag, order = public_name(d.get("release")), d.get("order") if isinstance(d.get("order"),list) else None
    if tag and runtime.get("system_release") and (system := x.get("system") or "").startswith("macOS "):
        tag, order = f"{tag} + {system}", None
        match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:-(\d+)-g[a-f0-9]+)? \+ macOS (\d+\.\d+)(?:\.(\d+))?(?: \((\d+)([A-Z])(\d+)\))?", tag)
        if match:
            runner,rev,mac,patch,build,letter,n = match.groups()
            order = [int(i or 0) for i in (*runner.split("."),rev,*mac.split("."),patch,build,ord(letter or "@"),n)]
    elif "order" not in d and (v := re.match(r"(?!\d{4}-\d\d-\d\d)(?:[vb]\d+|\d{1,6})(?:\.\d+)*(?=$|[+ -])", tag or "")):
        order = list(map(int,re.findall(r"\d+",v[0])))
    rt = d.get("runtime")
    program = d.get("program")
    way = {k:v for k,v in d["way"].items() if isinstance(v,str)} if isinstance(d.get("way"),dict) else {}
    if way.get("runner") == "next/run.py" and not way.get("program"): way.pop("program", None)
    # The reader indexes the winning rows by the spelling written in each row.
    releases = {(r["runtime"], r["release"]):r for r in lists.get("releases", {}).values()}
    line = releases.get((rt,tag), {})
    if program == "mlx-swift":
        pair = lists.get("packages", {}).get((program,tag), {})
        commit = pair.get("commits", {}).get("mlx-swift-lm")
        numbered = releases.get((rt,commit), {})
        if commit and pair.get("packages") == d.get("packages") and numbered.get("order") and numbered.get("label") == tag:
            tag, line = commit, numbered
    return dict(release=tag or "not told", order=line.get("order",order), refused=d.get("refused"),
                program=program, driver=public_name(way.get("program")), runner=way.get("runner"))


def aside_file(d, files):
    file = d["file"] if isinstance(d.get("file"),dict) else {}
    mark = file.get("mark")
    line = files.get(mark, {}) if isinstance(mark,str) else {}
    public = line.get("public", file.get("public"))
    if public is None and str(line.get("from")).startswith("hf:"):
        public = True
    return dict(file, public=public)


def number_warnings(d, x, access, ratios):
    """Pool access warnings and compare the engine clock with gaps between text updates."""
    public = d["file"]["public"]
    if public is False: access.add("file not public")
    if public is None: access.add("whether anybody can download the model file is not known")
    if not d.get("release"): access.add("not a release")
    for raw, p in zip(d["passes"], x["passes"]):
        if not p.get("counts") or not isinstance(raw,dict) or not p["values"].get("decode_tps", {}).get("v"):
            continue
        values = raw.get("values")
        rate = values.get("decode_tps") if isinstance(values,dict) else None
        speed = rate.get("v") if isinstance(rate,dict) else None
        outside = raw.get("outside") or {}
        first, last, texts = (outside.get(k) for k in ("first_text_ms","last_text_ms","texts"))
        if all(map(positive, (speed,first,last,texts))) and last > first and texts > 1:
            ratios.append(speed / (1000 * (texts-1) / (last-first)))


def check_asides(d, x, counted, lines, warnings, errors):
    """Only counted passes still showing the measure can support its aside."""
    if x.get("broken") and not isinstance(x.get("asides") or [],list):
        return
    access, ratios = warnings.get(x["id"], ((),()))
    clocks = bool(ratios) and not 1/1.1 <= median(ratios) <= 1.1
    seen = d.copy()
    restrictions = []
    for line in lines:
        names, word = line.get("measures"), line["id"]
        seen["passes"] = [p for p in counted if any(m in p["values"] for m in names)] if names else d["passes"]
        when = line["when"]
        choices = when if isinstance(when,list) else [when]
        applies = (not names or bool(seen["passes"])) and any(all(field_matches(seen,k,v) for k,v in part.items()) for part in choices)
        for entry in line.get("order") or ():
            measures = names or ["decode_tps","prefill_tps","ttft_ms"]
            restrictions.append((dict(says=line["label"], measures=measures) | entry, applies))
        automatic = clocks and word == CLOCKS
        if (word in (x.get("asides") or ())) != (applies or automatic or word in (d.get("asides") or ())):
            errors.locate(launch=x["id"])
            errors.add("words", f"Launch {x['id']} differs in aside {word}")
    # Each matching rule adds a copy. The number adds each automatic warning once more.
    expected = [entry for entry, applies in restrictions if applies]
    expected.extend(dict(says=word, measures=["prefill_tps","decode_tps","ttft_ms"]) for word in access)
    if clocks:
        expected.append(dict(says=CLOCKS, measures=["decode_tps"]))
    for entry,_ in restrictions:
        if (x.get("for_order") or []).count(entry) != expected.count(entry):
            errors.locate(launch=x["id"])
            errors.add("words", f"Launch {x['id']} differs in order restrictions for {entry['says']}")


def legacy_clocks(x, errors):
    """Some older passes name no clock. Do not infer one from the machine."""
    for p in x.get("passes", ()):
        n, values = p.get("n"), p.get("values") or {}
        clock = x.get("details", {}).get(f"passes.{n}.ttft_clock")
        timed = positive(values.get("ttft_ms", {}).get("v"))
        if (clock or not timed) and p.get("first_text", False) is not (timed and clock == "call to first text"):
            errors.locate(launch=x["id"])
            errors.add("passes", f"Launch {x['id']}, pass {n} differs in first_text")


def has_offset(text):
    """A start without a date, a time and an offset orders nothing, so the reader may leave it out."""
    try: return datetime.fromisoformat(re.sub("[zZ]$", "+00:00", text)).tzinfo is not None
    except (TypeError, ValueError): return False


def context_column(d, lists, machine):
    """The length goes by what was asked for. One that the list calls usual has no column of its own."""
    told = lists.get("sets", {}).get(d.get("set"), {}).get("conditions") or {}
    if "context" in told: return told["context"]
    asked, lines = d.get("asked_context", d.get("context")), lists.get("usuals", {})
    places = [("context",rt,m) for rt in (d.get("runtime"),"*") for m in (machine,"*")]
    usual = next((lines[k].get("usual") for k in places if k in lines), None)
    return asked if asked and usual is not None and asked not in (usual if isinstance(usual,list) else [usual]) else "usual"


def form_one(d):
    return (type(d.get("form")) is int and d["form"] == 1 and
            (isinstance(d.get("passes"),list) or {"passes","runtime","task"} <= d.keys()))


def set_names(originals, scope, errors):
    """The first folder keeps its set name. A repeated ID renames the entire later set."""
    names, first, split = {}, {}, set()
    for key,d in originals.items():
        with errors.record(key):
            if not form_one(d):
                continue
            folder = str(PurePosixPath(key[0].removeprefix(scope)).parent)
            machine, rid, name, start = (v.strip() if isinstance(v,str) else "" for v in
                                         (d.get(k) for k in ("machine","id","set","start")))
            names[key] = folder, name or " ".join((machine,start[:10])).strip()
            if rid and first.setdefault((machine,rid), folder) != folder:
                split.add(names[key])
    return {key:folder if (folder,name) in split else name for key,(folder,name) in names.items()}


def reply_marks(x, task, kind, reply, seconds, later, errors, before=None):
    """The pause belongs to later replies. Only a Mac's first replies name the preceding start."""
    paused = later and not task.startswith("native-benchmark") and positive(seconds)
    expected = {f"{seconds} s pause between replies"} if paused else set()
    asks = task == "chat" or task.startswith(("short-chat","long-context","endurance-chat-","native-benchmark-"))
    if kind in ("Mac","macOS") and reply in ("first","after start-up") and asks:
        if before == "same": expected.add(AFTER_SAME)
        elif before == "legacy": expected.add(MAC_FIRST)
    actual = {w for w in x.get("asides") or () if w in (MAC_FIRST,AFTER_SAME) or w.endswith(" s pause between replies")}
    if x.get("paused",False) is not paused or actual != expected:
        errors.locate(launch=x["id"])
        errors.add("words", f"Launch {x['id']} differs in paused or first reply asides, expected {sorted(expected)}")


def legacy_marks(x, originals, errors, listed=None):
    """listed: the machine list's kind. Without one the pause goes by what each record says itself. Only the mark of a Mac's
    first reply knows the kind that another record of the machine filled in."""
    from .plain import legacy_kind      # plain reads this module first
    from next import read_lists
    task = x.get("task") or ""
    reply = (x.get("conditions") or {}).get("reply")
    ps, refs = x.get("passes") or [], x["records"]
    counted = [r for p,r in zip(ps,refs) if p.get("counts")] if len(ps) == len(refs) else []
    # Without a reply that counts, any later reply keeps the mark.
    later = reply == "later" if any(p.get("counts") for p in ps) else any((p.get("role") or reply) == "later" for p in ps)
    seconds = None
    for ref in counted or refs:
        d = originals.get((ref["source"],ref["record"]), {})
        kind = read_lists.platform_kind(listed or legacy_kind(d)[0] or "")
        conditions = d.get("conditions")
        seconds = amount(conditions.get("pauseBetweenRunsSeconds")) if isinstance(conditions,dict) else None
        app = kind == "iPhone" or kind == "Mac" and "parameters" in d and "harnessStamp" not in d
        if seconds is None and app and (task == "chat" or task.startswith(("short-chat","long-context","endurance-chat-"))):
            seconds = .2
        if positive(seconds): break
    reply_marks(x, task, x.get("kind"), reply, seconds, later, errors, "legacy")


LOG_READ = datetime(2027, 1, 2, 9, tzinfo=timezone.utc)     # a later record was written by a bench that had read the log itself


def with_log(path, d):
    """The record with what the log beside it says: whether LiteRT-LM took every part of the model from its saved files."""
    if not form_one(d) or d.get("runtime") != "litert-lm" or d.get("kept_files") != "made": return d
    try: lines = path.with_suffix(".err.txt").read_text("utf-8", errors="replace").splitlines()
    except OSError: lines = []
    def said(words): return sum(line.count(words) for line in lines)
    taken = said("Initialized InferenceContext from serialized data")
    parts = said("external tensors are used for delegate inputs and outputs"), said("-based API from serialized data")
    return dict(d, log_says_read=taken > 0 and taken == max(parts))


def only_read(d, kind):
    """A Mac gave a saved file a new time when a program read it, and an early record calls such a start one that made the file."""
    return (kind == "Mac" and d.get("kept_files") == "made" and d.get("log_says_read") is True
            and has_offset(d.get("start")) and datetime.fromisoformat(re.sub("[zZ]$", "+00:00", d["start"])) < LOG_READ)


def prepare(originals, sources, lists, errors, groups, kinds, scope=""):
    """Read each record before deciding which memory readings can stand together."""
    sets = set_names(originals, scope, errors)
    aliases = program_aliases(lists)
    files = {k:f for f in lists.get("files", {}).values() for k in (f.get("mark"), *(f.get("also") or ())) if k}
    machines = lists.get("machines", {})
    names = {name:k for k,m in machines.items() for name in m.get("also", ())}
    asides = [r for r in lists.get("asides", {}).values() if "when" in r]
    rows, held, warnings = {}, {}, {}
    for members in groups:
        # All launches of a number share the same automatic warnings.
        warnings.update(dict.fromkeys((x["id"] for x,_ in members), (set(), [])))
    for key, d in originals.items():
        with errors.record(key):
            group, task = sources.get(key), d.get("task")
            if not group or not isinstance(task, str):
                continue
            if not form_one(d):
                for x in group:
                    if x.get("records") and x["records"][0] == dict(source=key[0], record=key[1]):
                        legacy_clocks(x, errors)
                        machine = machines.get(x.get("machine")) or machines.get(names.get(x.get("machine"))) or {}
                        legacy_marks(x, originals, errors, machine.get("kind"))
                continue
            ps = [recorded_pass(p) if isinstance(p,dict) else p for p in d["passes"]] if isinstance(d["passes"],list) else []
            rt = d.get("runtime") if isinstance(d.get("runtime"),str) else None
            program = public_name(d.get("program"))
            d = dict(d, set=sets[key], passes=ps, runtime=rt, program=aliases.get((rt,program),program))
            machine = str(d.get("machine") or "").strip()
            if machine not in machines:
                machine = names.get(machine,machine)
            kind = machines.get(machine, {}).get("kind") or kinds.get(machine, (None,d.get("kind")))[1]
            if not isinstance(kind,str):
                kind = (str(d.get("system") or "").split() or [None])[0]
            kind = {"macOS":"Mac", "iOS":"iPhone"}.get(kind,kind)
            if only_read(d, kind): d["kept_files"] = "read"
            places = ("kind:" + str(kind), machine)
            rules = [r for r in lists.get("withheld", {}).values() if ps and r["machine"] in places
                     and r.get("runtime", rt) == rt
                     and any(fnmatchcase(task,s) for s in r["tasks"]) and not exception(d, r["unless"])]
            d["file"] = aside_file(d, files)
            for x in group:
                if x["id"] in warnings:
                    number_warnings(d, x, *warnings[x["id"]])
            row = d.get("conditions")
            override = lists.get("sets", {}).get(d["set"], {}).get("conditions", {})
            default = override.get("reply", row.get("reply") if isinstance(row,dict) else None)
            if default not in ("first","later","after start-up"): default = None
            passes = []
            for i,p in enumerate(ps, 1):
                if not isinstance(p,dict): continue
                role = p.get("role")
                if role not in ("first","later","after start-up","after start-up run"):
                    role = default
                reply = "after start-up" if role in ("after start-up","after start-up run") else "later" if role == "later" else "first"
                role = "later" if reply == "later" else "first"
                hidden = {m for r in rules if r.get("reply",role) == role for m in r["measures"]}
                passes.append((i,p,reply,hidden))
                if isinstance(p.get("values"),dict):
                    for x in group: held[x["id"],i] = p["values"].keys() - hidden
            rows[key] = d, machine, text_clock(lists,places,task), default, passes, kind, scope+d["set"], files, asides, warnings
    # A complete memory pair always survives. With one in the group, discard
    # singles. Otherwise steady readings take precedence over peaks.
    memory = {}
    for members in groups:
        values = (held.get((x["id"],i), p.get("values") or {}) for x,_ in members
                  for i,p in enumerate(x["passes"], 1) if p.get("counts"))
        paired = ["memory_mb" in v for v in values if "memory_steady_mb" in v]
        if paired:
            memory.update(dict.fromkeys((x["id"] for x,_ in members), any(paired)))
    return memory, rows


def check_passes(originals, sources, lists, errors, memory, rows):
    """Both launches of a split reply belong to the same record. Returns how many of its values were compared. Each counts once, also where both launches hold it."""
    compared = 0
    for key in originals:
        group = sources[key]
        d,machine,text,main,passes,kind,name,files,asides,warnings = rows[key]
        task = d["task"]
        first_id = group[0]["id"] + "#first"
        visible = {x["id"]:[] for x in group}
        spec = lists.get("tasks", {}).get(task, {})
        native = spec.get("family") == "native"
        runtime = lists.get("runtimes", {}).get(d.get("runtime"), {})
        early = "asked_replies" not in d and early_clocks(runtime)
        program = d.get("program")
        strict = native and isinstance(d.get("way"),dict) and d["way"].get("runner") == "next/run.py" and (
            program in ("mlx-swift","litert_lm_advanced_main","litert_lm_replies.py","llama_server_replies.py","BenchmarkAppDDP.app")
            or program == "replies" and d.get("runtime") == "core-ai")
        cold = opener = None
        here = f"Record {key[0]}" + (f" {key[1]}" if key[1] is not None else "")
        for x in group:
            if len(x.get("passes") or []) != len(passes) and (not x.get("broken") or not passes):
                errors.locate(launch=x["id"])
                errors.add("passes", f"{here}, launch {x['id']} should have {len(passes)} passes")
        for i,p,reply,hidden in passes:
            values, total, first_text, unavailable = original_values(d, p, text, early)
            valid = not strict or not early and native_pass(p, spec, program == "litert_lm_advanced_main")
            counted = p.get("counts") is True and valid
            if counted and (not main or reply == "later"): main = reply
            if (valid and cold is None and reply != "later" and values and p.get("reply_tokens") != 0
                    and (counted or p.get("why") == "Only the later replies count")):
                cold, opener = i, reply
            raw = p.get("values")
            measured = isinstance(raw,dict) and any(isinstance(v,dict) and positive(v.get("v")) for v in raw.values())
            seen = set()
            for x in group:
                if len(x.get("passes") or []) < i:
                    continue
                got = x["passes"][i-1]
                counts = counted
                if len(group) > 1:
                    counts = i == cold if x["id"] == first_id else counted and i != cold
                expected = {m:v for m,v in values.items() if m not in hidden}
                if counts:
                    # The list sees the stated time, before deferred totals and memory selection.
                    visible[x["id"]].append(dict(p, counts=True, role=reply, values=expected.copy()))
                wrong = set()
                if counts is not got.get("counts") and (got.get("counts") or measured):
                    wrong.add("counts")
                if got.get("counts") or isinstance(p.get("counts"), bool) and not native:
                    if got.get("first_text", False) is not first_text:
                        wrong.add("first_text")
                    expected.pop("total_ms", None)
                    if total and "total_ms" not in hidden:
                        expected["total_ms"] = total
                    if got.get("counts") and x["id"] in memory:
                        if "memory_steady_mb" not in expected: expected.pop("memory_mb", None)
                        elif memory[x["id"]] and "memory_mb" not in expected: expected.pop("memory_steady_mb", None)
                    shown = {m:v for m,v in got["values"].items() if positive(v.get("v"))}
                    if shown.get("prefill_tps", {}).get("no_engine") is not expected.get("prefill_tps", {}).get("no_engine"):
                        wrong.add("no_engine")
                    both = shown.keys() | expected.keys()
                    seen |= both
                    wrong.update(m for m in both if shown.get(m) != expected.get(m))
                    wrong.update(k for k in ("prompt_tokens","reply_tokens") if clock_number(p.get(k)) != clock_number(got.get(k)))
                    if got.get("total_unavailable", False) is not (unavailable or "total_ms" in hidden):
                        wrong.add("total_unavailable")
                    if ("total_ms" in readings(got, None)) != ("total_ms" in expected):
                        wrong.add("total_ms")
                if clock_number(p.get("n")) != clock_number(got.get("n")) or wrong:
                    errors.locate(launch=x["id"])
                    fields = ", ".join(sorted(wrong)) or "pass number"
                    errors.add("passes", f"{here}, launch {x['id']}, pass {p.get('n') or i} differs in {fields}")
            compared += len(seen)
        for x in group:
            check_asides(d, x, visible[x["id"]], asides, warnings, errors)
            reply = opener if len(group) > 1 and x["id"] == first_id else main or "later"
            counted = visible[x["id"]]
            later = any(p["role"] == "later" for p in counted) if counted else any(r == "later" for _,_,r,_ in passes)
            wait = d.get("reply_wait", .2 if kind == "iPhone" else None)
            reply_marks(x, task, kind, reply, wait, later, errors, d.get("start_before"))
            if x.get("broken"): continue
            way = x.get("way") or {}
            got = dict(x, driver=way.get("program"), runner=way.get("runner"), reply=x["conditions"].get("reply"))
            facts = launch_facts(d,x,lists,runtime)
            facts.update(reply=reply, set=name, start_before=d.get("start_before"))
            file = d.get("file") or {}
            mark = file.get("mark")
            listed = files.get(mark, {}).get("mark", "")
            facts["file mark"] = listed if listed.startswith("sha256:") and not str(mark).startswith("sha256:") else mark
            got["file mark"] = x["file"].get("mark")
            # Who ran what, and when. A name may be another spelling of the list's own.
            facts.update(machine=machine, model=d.get("model"), task=task, runtime=d.get("runtime"), processor=d.get("processor"))
            facts.update(context=d.get("context"), column=context_column(d, lists, machine))
            got["column"] = x["conditions"].get("context")
            got["start"] = x.get("recorded_start", x.get("start"))
            facts["start"] = d.get("start") if has_offset(d.get("start")) else got["start"]
            if wrong := [k for k,v in facts.items() if got.get(k) != v]:
                errors.locate(launch=x["id"])
                errors.add("watch", f"{here}, launch {x['id']} differs in {', '.join(wrong)}")
    return compared


def middle(values):
    return None if None in values else median(values)


def summarize(groups, how, memory):
    """Keep launch votes separate from the runs used to test an order."""
    passes = [v for group in groups for v in group]
    votes = [median(v["v"] for v in group) for group in groups]
    value = dict(v=median([v["v"] for v in passes] if memory else votes),
                 how=how, runs=len(groups), passes=len(passes), low=min(votes), high=max(votes))
    # With a single start the passes themselves are the runs.
    runs = groups if len(groups) > 1 else [[v] for v in passes]
    if any(v.get("no_engine") for v in passes):
        value["no_engine"] = True
    if how == "estimate":
        limits = []
        for end, extreme in (("low", min), ("high", max)):
            # An end of the number is made as the number is: the middle of each start, then the middle of these.
            value[end] = middle([endpoint(v, end) for v in passes] if memory else [middle([endpoint(v, end) for v in group]) for group in groups])
            votes_at_end = [middle([endpoint(v, end) for v in run]) for run in runs]
            limits.append(None if None in votes_at_end else extreme(votes_at_end))
        shown = [median(v["v"] for v in run) for run in runs]
    elif value.get("no_engine"):
        shown = [median(v["v"] for v in run) for run in runs]
        limits = min(shown), max(shown)
    else:
        def clock(group):
            return median(v.get("order", v["v"]) for v in group)
        shown = [clock(run) for run in runs]
        limits = min(shown), max(shown)
        if any("order" in v for v in passes):
            value["order"] = dict(v=median(map(clock, groups)), low=limits[0], high=limits[1])
    return value, (*limits, min(shown), max(shown))
