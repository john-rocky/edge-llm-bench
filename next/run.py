"""Measure the programs described in the lists."""
import argparse, contextlib, difflib, functools, itertools, json, math, os, re, shlex, shutil, signal, stat, sys, threading, time
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory, gettempdir

import add, engines, fetch, llama_bench, phone, places, read_lists, releases
from places import Here, clock_range, hold, no_places, outside, put_program, ready, save_record, too_busy, with_home
from plan import plan
from replies import problem, remark

ROOT = Path(__file__).resolve().parents[1]
KINDS = read_lists.KINDS
BY_HAND = {"own_build", "cooled"}       # facts that no program is told; only the one who measures knows them
WAIT, DOWNLOAD = 5, 100         # minutes and GB, where the command says nothing
CHANGED = "The file changed while it was measured."
MINUTE = 60
CROWDED = 2       # launches left out beside other work before one stays and does not count
BRIEF = 5         # seconds, the most that a start which does not count rests before it

def say(message):
    print(message, file=sys.stderr, flush=True)

def now():
    return datetime.now().astimezone().isoformat()

def told(answer):
    """The plan answers with an error instead of raising one."""
    if "error" in answer:
        raise ValueError(f"plan.json:1: {answer['error']}")
    return answer

def of_this_computer(place):
    return isinstance(place, str) and not place.startswith(("hf:", "https:"))

def programs_of(entry):
    """The programs of an engine's entry, and those of its builds."""
    for spec in entry.get("programs", {}).values():
        yield from (part for part in (spec, *spec.get("builds", {}).values()) if "program" in part)

def handed_over(lines):
    """The files, folders, programs and questions that the lists give as paths. Each stands in a set by its name alone."""
    files = [p for f in lines["files"].values() for p in (f["from"], *f.get("with", {}).values()) if of_this_computer(p)]
    programs = [s["program"] for e in lines["runtimes"].values() for s in programs_of(e)]
    prompts = [t["prompt"] for t in lines["tasks"].values() if t.get("prompt")]
    # A folder inside this program's own can tell as much as one outside.
    return [*files, *(p for p in programs if Path(p).expanduser().is_absolute()), *prompts, *(str(ROOT / Path(p).expanduser()) for p in prompts)]

def for_others(doc):
    """The questions and their chat forms must keep every letter, even when they look like paths."""
    doc = plan.for_machine(doc)
    paths = handed_over(doc["lines"])
    lines = {k: v if k == "models" else no_places(v, paths) for k, v in doc["lines"].items()}
    return dict(doc, lines=dict(lines, tasks={k: dict(t, text=doc["lines"]["tasks"][k]["text"]) for k, t in lines["tasks"].items()}))

def whole(saved, now, paths):
    """Restore local paths from the current lists when their shortened forms match the saved plan."""
    if isinstance(saved, dict) and isinstance(now, dict):
        return {k: whole(v, now[k], paths) if k in now else v for k, v in saved.items()}
    if isinstance(saved, list) and isinstance(now, list) and len(saved) == len(now):
        return [whole(*pair, paths) for pair in zip(saved, now)]
    # The place may have lost its folder for the sake of a file that no list names any more.
    if isinstance(now, str) and saved in (no_places(now, paths), no_places(now, [now] if Path(now).is_absolute() else paths)):
        return now
    return saved

def find_again(doc, book):
    """A saved plan holds no places of this computer, so its files and programs are looked up in the lists. Gives what these do not know."""
    lines, lost = doc["lines"], {}
    now = {t: {k: book[t][k] for k in lines[t] if k in book.get(t, {})} for t in ("files", "runtimes", "tasks")}
    now["runtimes"] = {k: engines.on(e, doc["platform"]) for k, e in now["runtimes"].items()}
    paths = handed_over(now)
    lines.update({t: with_home(whole(lines[t], now[t], paths)) for t in ("files", "runtimes")},
                 machine=with_home(whole(lines["machine"], book.get("machines", {}).get(doc["machine"], {}), paths)))
    def gone(place):
        return of_this_computer(place) and Path(place).name == place and not Path(place).exists()
    for key, f in lines["files"].items():
        if place := next(filter(gone, (f["from"], *f.get("with", {}).values())), None):
            lost[key] = (f"{key} was measured from {place}, a file of this computer, and no line of the lists names it now. "
                         f"Add it again: {add.ADD} file {add.join(['FOLDER/' + place, '--id', key, '--model', f['model']])}")
    for key, entry in lines["runtimes"].items():
        spec = entry.get("programs", {}).get(doc["platform"], {})
        if not engines.COMES.intersection(spec) and gone(spec.get("program")):
            lost[key] = (f"{key} was measured with {spec['program']}, a program of this computer, and no line of the lists names it now. "
                         f"Add it again: {add.ADD} runtime ENGINE.json")
    return lost

def explain(entry, done, values):
    print("Exit code:", done.exit)
    text = done.out.rstrip(b"\r\n") + b"\n" + done.err
    lines = text.rstrip().splitlines()
    sources = {}
    for line in lines:
        numbers, fields, reply, _ = engines.reads(entry, line, b"")
        for key, value in dict(numbers, **fields, reply=reply).items():
            if value and values.get(key) == value:
                sources[key] = line.decode("utf-8", "replace")
    keys = [key for key in entry["reads"] if key not in ("first_token", "outside", "prompt_split")]
    laid = ["prefill_tps", "ttft_ms", "decode_tps"] if "first_token" in entry["reads"] else []
    for key in dict.fromkeys(keys + laid):
        value = values.get(key)
        source = sources.get(key) or (value if key == "reply" else "the program's clocks around the first token" if key in laid else text.decode("utf-8", "replace"))
        if isinstance(value, dict):
            low, high = (f"{value[end]:g}" if value[end] is not None else "nobody knows" for end in ("low", "high"))
            value = f"{value['v']:g}, an estimate between {low} and {high},"
        print(key, f"{value} in {source}" if value else "not found")
    if any(not values.get(k) for k in keys):
        print(*(line.decode("utf-8", "replace") for line in lines[-15:]), sep="\n")
    for key, clock in (("total_ms", "start_to_end_ms"), ("ttft_ms", "start_to_reply_ms")):
        own = values.get(key)
        own = own["v"] if isinstance(own, dict) else own
        if own and clock in values and 500 < values[clock] / own < 2000:
            print(f"The engine says {own:g} ms, the clock outside {values[clock]:,.0f} ms. "
                  "Is this number in seconds?")

def reply_roles(entry, replies):
    if entry.get("llama_bench") and replies == 1: return ("later",)
    first = "after start-up" if entry.get("warm_up") else "first"
    return (first, "later") if replies > 1 and "replies" in entry else (first,)

def roles_in(entry, q):
    """The replies that a launch of this row gives."""
    return reply_roles(entry, q["replies"]) if q.get("replies", 1) > 1 else [q["conditions"].get("reply")]

def read_pass(entry, done, part, texts, n, replies, notes, trial):
    offset, out, err = part
    log = done.err.partition(b"] Captured model output: ")[0] if engines.captured_replies(entry) else done.out + b"\n" + done.err
    numbers, fields, text, extra = engines.reads(entry, out, err, *texts, log=log)
    notes.extend(note for note in extra if note not in notes)
    span = engines.where(entry, out, err, *texts)
    if not isinstance(span, str):
        # The clock follows the entire byte stream, including the banner and markers.
        span = tuple(offset + at for at in span)
    clock, missing = outside(done, numbers, fields.get("reply_tokens"), entry["reads"], span)
    if replies > 1:
        numbers.pop("start_to_end_ms")
    if n > 1:
        numbers.pop("start_to_reply_ms", None)
    elif missing and missing not in notes:
        notes.append("start_to_reply_ms: " + missing)
    if "decode_tps" not in entry["reads"] and "decode_tps" not in numbers:
        note = "decode_tps: no clock out here can tell the speed. Read the program's own with reads.decode_tps."
        if note not in notes:
            notes.append(note)
    if trial:
        explain(entry, done, dict(numbers, **fields, reply=text))
    values = {k: dict(v, how="estimate") if isinstance(v, dict) else dict(v=v, how="outside" if k in clock else "timed") for k, v in numbers.items()}
    return dict(fields, values=values, reply=text if "reply" in entry["reads"] else None)

def llama_clocks(done, parts, passes, chat, notes):
    """The program prints ET_PASS, loads the model before the first reply, reads the prompt, echoes it and writes."""
    starts = [done.out.rfind(b"\n", 0, at - 1) + 1 if at else 0 for at, _, _ in parts]
    echo = chat.encode()
    for (at, _, _), p, stop in zip(parts, passes, starts[1:] + [len(done.out)]):
        reply = (p["reply"] or "").encode()
        first = at + len(echo)
        end = first + len(reply)
        report = re.match(rb"\r?\n(PyTorchObserver [^\r\n]+)", done.out[end:stop])
        stats = report and engines.llama_stats(report[1])
        if not reply or not done.out.startswith(echo + reply, at) or not stats or done.out.count(b"PyTorchObserver ", first, stop) != 1:
            clock = "could not separate the echo, reply and observer report"
        else:
            clock = places.llama_clock(done, first, first + len(p["reply"][0].encode()), end, stats)
        if isinstance(clock, dict):
            p["outside"] = clock
        elif "outside: " + clock not in notes:
            notes.append("outside: " + clock)


def measure(entry, cpu, done, tokens, notes, trial, changed=False, question="", answer=True, replies=1, chat=None, rests=0,
            prompt_tokens=None, tests=None, threads=None, saved=None, weights=None, platform=""):
    notes = list(notes)
    broken = None
    texts = (question,) if chat is None else (question, chat)
    spec = next(iter(entry.get("programs", {}).values()), {})
    driver = releases.android_driver(spec)
    start = driver.report_start(done.out, question) if driver else 0
    out = done.out[start:] if start is not None else b""
    extra = False
    if tests:
        proof, parts = True, []
        try:
            parts = llama_bench.passes(entry, cpu, tests, prompt_tokens, tokens, replies, threads, rests)
        except ValueError as error:
            proof, broken = False, str(error)
        if trial and parts: print(parts)
    else:
        parts = engines.parts(entry, out, done.err, *texts) if start is not None else None
        if parts is None:
            extra, parts = True, []
        log, errors = engines.messages(entry, out, done.err, parts, *texts)
        proof = engines.ran_on(entry, cpu, log, errors)
    if proof is None and "ios-arm64" not in entry.get("programs", {}):   # The app's runtime label was checked on every pass.
        notes.append(f"processor not proven: the entry of {entry.get('id', 'the engine')} has no proof for {cpu}")
    if proof is not False and not broken and not extra and not done.killed and not done.exit and cpu == "gpu" and engines.card_seen(entry, platform):
        if why := places.not_one_card(done.cards): proof, broken = False, why
    if proof is False and not broken and not extra:
        broken = f"Asked for {cpu}; the program does not say that it ran there."
    elif not broken and done.ended - done.started < rests:
        broken = f"it did not rest: told to rest {rests:g} seconds in all between its replies, it ended after {done.ended - done.started:.3g} seconds"
    if done.exit:
        broken = f"The program exited with code {done.exit}."
        if tests and len(tests) == 2 and rests:
            broken += " The decode command needs a llama-bench that supports --delay."
        if "{programs}/llama_server_replies.py" in entry.get("run", ()):
            reason = re.search(rb"llama-server (?:stream|reply|exited) [^\r\n]{1,100}\Z", done.err.rstrip())
            if reason:
                broken = reason[0].decode(errors="replace")
    if done.killed:
        broken = f"The program was stopped after {done.ended - done.started:.3g} seconds, its time limit."
    if changed:
        broken = CHANGED

    markers = 0 if driver and replies == 1 else replies
    if entry.get("benchmark_info") and len(parts) != replies:
        broken = broken or "Wrong number of benchmark iterations or turns."
    elif (engines.llama_passes(entry) or engines.llama_main(entry)) and (extra or len(parts) != replies):
        broken = broken or "The ExecuTorch pass markers, replies or observer reports did not match."
        parts = []
    elif extra and engines.gemma4(entry):
        broken = broken or "The Gemma report, pass markers or output did not match."
    elif extra or ("reply" in entry["reads"] or not answer) and len(parts) > markers:
        broken = broken or "The program printed extra reply markers."
    elif not tests and replies == 1 and not parts and not engines.captured_replies(entry):       # no marker when the program was given no count
        parts = [(0, out, done.err)]
    if driver and start is not None:
        parts = [(start + offset, data, err) for offset, data, err in parts]
        if why := driver.mismatch(parts, spec.get("build")):
            notes.append(why)
            broken = broken or why
    first, passes = reply_roles(entry, replies)[0], []
    for n in range(1, replies + 1):
        if tests and parts:
            one, why = parts[n-1], None
            if done.peak_mb: one["values"]["memory_mb"] = dict(v=done.peak_mb, how="timed")
            if n == replies and (steady := llama_bench.steady(tests[1], tokens, one["values"]["decode_tps"]["v"])):
                one["values"]["memory_steady_mb"] = dict(v=steady, how="timed")
        elif n <= len(parts) and not tests:
            one = read_pass(entry, done, parts[n - 1], texts, n, replies, notes, trial)
            count = one.get("reply_tokens")
            why = problem(one["reply"], count) if answer and one["reply"] is not None else None
            if engines.gemma4(entry):
                if not count or count > tokens: why = f"Expected between 1 and {tokens} reply tokens, got {count}."
                elif "total_ms" not in one["values"]: why = "The Gemma report gave no total time."
            if prompt_tokens is not None:
                why = engines.native_error(one, prompt_tokens, tokens, entry.get("benchmark_info"))
            if replies > 1 and count is None and not why:
                why = "The program gave no reply token count."
        else:
            one = dict(values={}, reply=None)
            why = f"The program gave {len(parts)} of {replies} replies."
        if n > 4:
            one["wanted"] = False
            why = why or "Not counted by plan: it shows whether the speed still rises."
        one.update(n=n, role=first if n == 1 else "later", counts=not (broken or why))
        if not one["counts"]:
            one["why"] = broken or why
        passes.append(one)

    if (chat and not tests and len(parts) == replies and spec.get("program") in ("et_llama_passes", "llama_main")
            and len(entry["programs"]) == 1 and next(iter(entry["programs"])).startswith("mac-")):
        llama_clocks(done, parts, passes, chat, notes)
    length = prompt_tokens + tokens if tests and proof else None
    for one in passes:
        length = one.pop("context_tokens", length)
    if not tests and "context_tokens" in entry["reads"] and "replies" in entry:
        # The program may say how much it reserved before the first question.
        context = {"reads": {"context_tokens": entry["reads"]["context_tokens"]}}
        length = engines.reads(context, log, errors)[1].get("context_tokens", length)
    if not any(p["counts"] for p in passes):
        broken = passes[0]["why"]
    reply = passes[0]["reply"] if replies > 1 else passes[0].pop("reply") or None
    record = dict(passes=passes, reply=reply, broken=broken, notes=notes, exit=done.exit, asked_replies=replies,
                  processor=None if proof is False else cpu, asked_processor=cpu, asked_tokens=tokens, context=length)
    if saved or weights:
        # LiteRT-LM logs to stderr. A reply on stdout can quote a load even without its closing report.
        messages = done.err.decode(errors="replace")
        if saved: record["kept_files"] = kept_files(*saved, messages)
        if weights: record["weight_state"] = weights.state(messages)
    return record

def fetched(entry, platform):
    """The releases of an engine that lie here."""
    home = releases.slot(entry, "", platform).parent.parent
    return sorted({releases.unquote(p.parents[1].name[4:]) for p in home.glob(platform + "*/tag-*/program/.ready") if p.is_file()})

def for_one(words, rid, *without):
    """The options of this command, for one engine alone."""
    kept, taken = ["--runtime", rid], True
    for word in words:
        if word.startswith("--"):
            taken = word.split("=")[0] not in ("--runtime", *without)
        if taken:
            kept.append(word)
    return add.join(kept)

def tellers(entry, platform, builds):
    """Local programs each report their own version. Downloads share a release list."""
    listed = []
    for build in builds:
        engine = engines.on(entry, platform, build)
        if "releases" in entry and engines.COMES.intersection(engine["programs"][platform]):
            listed.append(build)
        else:
            yield (build,), {k: v for k, v in engine.items() if k != "releases"}
    if listed:
        yield tuple(listed), entry

def versions(entry, a, where, platform, builds, catalogs=None):
    source = entry.get("releases")
    spec = entry.get("programs", {}).get(platform, {})
    code = "built_from" in spec
    if platform == "ios-arm64" and a.dry_run:
        return dict.fromkeys(a.release or ["newest"])
    named = not code or a.runtime or a.trial
    if not named and not fetched(entry, platform):
        raise SelectionError(f"To build this program, name --runtime {entry['id']}")
    if code and not (platform == "ios-arm64" and a.plan_only) and (why := releases.cannot_run(spec)): raise SelectionError(why)
    if source and (code or not a.dry_run) and engines.has_sets(spec):
        names = a.release or ["newest"]
        install = named and "newest" in names and not (a.plan_only or a.dry_run) and bool(a.download)
        android = releases.android_driver(spec)
        save = not (a.plan_only or a.dry_run) if android else install
        choices = releases.known(entry, None, platform, builds, dry=not save, tell=say, names=names)
        if android and catalogs is not None: catalogs[entry["id"]] = choices
        try:
            newest = getattr(a, "installed", {}).get(entry["id"])
            if isinstance(newest, Exception): raise newest
            if "newest" in names and not newest:
                newest = releases.first_usable(entry, choices, platform, say, install=False)[0]
                if install and not android and hasattr(a, "to_install"):
                    a.to_install[entry["id"]] = entry, [r for r in choices if r.there]
            picked = [newest if tag == "newest" else releases.requested(choices, tag) for tag in names]
        except ValueError as why:
            raise SelectionError(str(why)) from None
        if not named and any(not releases.holds(entry, spec, releases.slot(entry, r.name, platform) / "program", r.name) for r in picked):
            raise SelectionError(f"To build this program, name --runtime {entry['id']}")
        return {r.name: r.display_day or r.day for r in picked}
    try:
        known = releases.known(entry, None, platform, builds) if not a.dry_run and (source or "version" in entry) else []
    except (ValueError, OSError):
        if source and a.release and set(a.release) <= set(fetched(entry, platform)):
            return dict.fromkeys(a.release)         # what lies here is measured without the network once it is named
        raise
    early = not source or isinstance(source, dict) and source.get("early")
    final = [r for r in known if early or not r.early]
    newest = next((r.name for r in final if r.there), final[0].name if final else None)
    if "newest" in (a.release or ["newest"]) and final and final[0].there is False and newest != final[0].name:
        say(f"{entry['id']}: {final[0].name} does not have all its files for {platform} yet. Using {newest} instead.")
    # A release that is written in two ways is one, and stands in the plan as its publisher writes it.
    found, tags = {read_lists.release_text(r.name): r for r in known}, {}
    for tag in a.release or ["newest"]:
        tag = newest if tag == "newest" else tag
        key = read_lists.release_text(tag)
        if source and tag and not a.dry_run and key not in found and (older := releases.named(entry, tag)):
            found[key] = older
        tags.setdefault(key, found[key].name if key in found else tag)
    tags = list(tags.values())
    if not source and known:        # what a program says of itself is not overridden by a command line
        if not any(releases.same(tag, newest) for tag in tags):
            raise SelectionError(f"{where}: this program says that it is {newest}, not {' or '.join(tags)}. Remove --release")
        tags = [newest]
    if source and not a.dry_run and None in tags:
        raise ValueError(f"{where}: no stable release. Try --release with a tag")
    return {tag: next((r.display_day or r.day for r in found.values() if r.name == tag), None) for tag in tags}

def kind_unsaid(at, engine, settings, draft):
    """The sentence for a draft whose kind nobody says, where the program has to be told it."""
    if draft and "draft_kind" in engine.get("settings", {}) and settings.get("draft_kind") in (None, "", "usual"):
        return (f"{at}: nobody says what kind of draft this is. "
                "Add --fact draft_kind=model (a smaller model) or draft_kind=heads (layers made for this model)")

def thinks(line, told):
    """Whether a model will think first: what it is told, else what it does by itself. None: nobody says."""
    return line.get("thinking", {}).get("itself") if told is None else told

def chat_form(line, told):
    """The text for an engine that adds no template: the form of what the model is told, else of what it does by itself, else the only
    one it has. None: it has no such form."""
    chat, first = line["chat"], thinks(line, told)
    if isinstance(chat, str) or first is None and len(chat) > 1:
        return chat if isinstance(chat, str) else None
    return next(iter(chat.values())) if first is None else chat.get("thinking" if first else "plain")

def chat_condition(book, rid, model, given, values):
    at, line = book.where("models", model), book["models"][model]
    chat = line.get("chat")
    if chat is None:
        raise SelectionError(f'{at}: {rid} reads bare text, and {model} has no chat form. Add "chat" with {{prompt}} where the question goes')
    if isinstance(chat, str):
        if "thinking" in given:
            raise SelectionError(f'{at}: {model} has one chat form. Remove --fact thinking={str(given["thinking"]).lower()}')
        values.pop("thinking", None)
    else:
        told = values.get("thinking")
        if not isinstance(told, (bool, type(None))):
            raise SelectionError(f'{at}: {model} needs true or false. Try --fact thinking=false')
        if chat_form(line, told) is None:
            if (first := thinks(line, told)) is None:
                raise SelectionError(f'{at}: nobody says whether {model} thinks by itself. '
                                     'Add "thinking": {"itself": true} or false to its line, or --fact thinking=false')
            key = "thinking" if first else "plain"
            raise SelectionError(f'{at}: {model} has no chat form for thinking={str(first).lower()}. Add "{key}" to its "chat"')
    return chat

def conditions(book, engine, machine, file, given, need, cores, cpu, replies, defaults, release=None, lacking=frozenset()):
    """Build the comparison conditions, launch settings and chat template. The lacking set lists settings unavailable in this release."""
    rid, facts, usuals = engine["id"], book.get("facts", {}), book.get("usuals", {})
    def no_words(name, value):
        """Report an unsupported setting. If the restriction is release-specific, other releases can still run."""
        fault, what = (SelectionError, f"{rid} {release}") if name in lacking else (ValueError, rid)
        return fault(f"{book.where('runtimes', rid)}: {what} has no setting for {name}" + (f". Remove --fact {name}={value}" if name in given else ""))
    for name, value in file.get("facts", {}).items():
        if str(given.get(name, value)) != str(value):
            raise ValueError(f"{book.where('files', file['id'])}: {name} is {value} in this file. Remove --fact {name}={given[name]}")
    values = {"context": "usual", **defaults, **given, **file.get("facts", {})}
    silent = {k for k, v in defaults.items() if v is None and not k.isupper()} - (given.keys() - lacking)
    known = {k: v for k, v in engine.get("settings", {}).items() if k not in silent}
    values["draft"] = "draft" in file.get("with", {}) if values.get("draft") is None else bool(values["draft"])
    if not values["draft"] or "draft_kind" not in known:
        values.pop("draft_kind", None)      # said for the files that have a draft and the engines that are told it
    settings, threads = {}, values.pop("threads", None)
    placed = any("{threads}" in word for word in engines.arguments_for(engine, cpu))
    if "threads" not in silent and placed:
        settings["threads"] = threads or cores
    elif threads and ("threads" in known or "threads" in given):
        settings["threads"] = threads
    for name in [n for n in values if n not in silent and facts.get(n, {}).get("apart", True) is False and "usual" not in facts[n]]:
        value = values.pop(name)        # a choice with no usual value makes no other kind of number
        if name in known or name not in file.get("facts", {}):      # what a file says of itself is for the engines that have words for it
            settings[name] = value
    if settings.get("rest") == 0:
        del settings["rest"]        # no engine rests by itself, so there is nothing to tell
    if "rest" in settings and not is_rest(settings["rest"]):
        raise ValueError(f"{book.where('runtimes', rid)}: rest is {settings['rest']!r}. Give seconds, at most a day")
    if unknown := next((n for n in settings if n not in known and not (n == "threads" and placed)), None):
        raise no_words(unknown, settings[unknown])
    settings.update({k: values.pop(k) for k in list(values) if k == "before" or k.isupper()})
    for name in known.keys() & facts.keys() - values.keys():
        if facts[name].get("usual", "usual") not in ("usual", None):
            values[name] = facts[name]["usual"]     # told to the program, so that the record needs no belief in its default
    # How the question is put to this model. Nobody asked for it, so an engine that cannot be told runs all the same.
    model = book.get("models", {}).get(file["model"], {})
    by_list = read_lists.told_about_thinking(model, rid, engine.get("runtime")) if "thinking" not in values else None
    if by_list is not None:
        values["thinking"] = by_list
    if "thinking" in known and values.get("thinking") is not None:
        words = engines.words_for(engine, "thinking", values["thinking"])
        # A switch alone says "off" by saying nothing, which is so only for a model that does it by itself. An empty "off" says it for all models.
        if words is None or not words and isinstance(known["thinking"], list) and thinks(model, None) is not values["thinking"]:
            known = {k: v for k, v in known.items() if k != "thinking"}

    def usual(name):
        line = next((usuals[key] for key in itertools.product([name], [rid, engine.get("runtime", rid), "*"], [machine["id"], "*"]) if key in usuals), {})
        found = line.get("usual", facts.get(name, {}).get("usual", "usual"))
        return found if isinstance(found, list) else [found]

    for name, value in values.items():
        if name in known and value != "usual":
            # A switch that has no words for "off" says nothing when it is off.
            if value is not False or isinstance(known[name], dict) or any("{value}" in word for word in known[name]):
                settings[name] = value
        elif name in given and name not in {*BY_HAND, "reply", *file.get("facts", {})} and value not in ("usual", *usual(name), engine.get("fixed", {}).get(name)) or name == "draft" and value and name not in known:
            if name != "thinking":      # that one can be said by the form of the text too
                raise no_words(name, value)
    if "context" in known and "context" not in settings:
        lengths = sorted(n for n in usual("context") if isinstance(n, int))
        if lengths:     # the shortest usual length that holds the prompt and the reply, else one that nobody has listed yet
            settings["context"] = next((n for n in lengths if n >= need), None) or 2 ** math.ceil(math.log2(need))
            if settings["context"] not in lengths:
                values["context"] = settings["context"]
    if settings.get("before"): engines.words_of(settings["before"])      # validate quoting before downloading files
    for name, value in settings.items():        # check unsupported values now and report a missing draft kind after planning
        if name in known and value not in (None, "usual") and (name != "draft_kind" or value) and engines.words_for(engine, name, value) is None:
            raise SelectionError(f"{book.where('runtimes', rid)}: {rid} does not support {name}={value}. Supported values are {', '.join(known[name])}")
    if (told := asked_context(engine, settings)) is not None:       # by the setting, or by words that it always gets
        values["context"] = "usual" if told in ("usual", *usual("context")) else told
    if "context" in given and values["context"] in ("usual", *usual("context")):
        values["context"] = "usual"
    for key in (silent | (defaults.keys() - facts.keys())) - given.keys() - {"draft", "context"}:
        values.pop(key, None)
    if "context" in silent:
        values["context"] = "usual"
    chat = None
    if engines.chat_places(engine, cpu, settings, replies):
        chat = chat_condition(book, rid, file["model"], given, values)
    elif "thinking" in values and "thinking" not in known:
        if by_list is not None:
            del values["thinking"]
        elif values["thinking"] not in usual("thinking"):
            value = str(values["thinking"]).lower()
            asked = f"Remove --fact thinking={value}" if "thinking" in given else f"The line of {file['id']} asks for it"
            lacks = f"words for thinking={value}" if "thinking" in engine.get("settings", {}) else "setting for thinking"
            raise SelectionError(f"{book.where('runtimes', rid)}: {rid} has no {lacks}. {asked}")
    return values, settings, chat

def elsewhere(task):
    """Why this runner cannot measure a task."""
    if not task.get("prompt"):
        return "it has no prompt file"
    if task.get("family") not in (None, "short", "long"):
        return f"it is of the family {task['family']}"

def required_numbers(task):
    return task.get("numbers") or ["decode_tps"]

def unread(engine, task, numbers, replies):
    """Include the estimates and outside clocks that can count on every wanted pass."""
    reads = engine["reads"]
    possible = {k for k in reads if not k.endswith("_tokens")} - {"reply", "first_token", "outside", "prompt_split"} | {"memory_mb", "memory_steady_mb"}
    if "first_token" in reads:
        if {"prompt_tokens", "reply_tokens", "prefill_tps", "decode_tps"} <= reads.keys(): possible.add("ttft_ms")
        else: possible.difference_update(("prefill_tps", "decode_tps"))
    reply = reads.get("reply")
    streamed = reply and not (isinstance(reply, dict) and "json" in reply)
    if replies == 1: possible.add("start_to_end_ms")
    if replies == 1 and streamed: possible.add("start_to_reply_ms")
    if streamed and "reply_tokens" in reads and "decode_tps" not in reads: possible.add("decode_tps")
    if missing := sorted(set(numbers) - possible):
        return f"{engine['id']} cannot measure {task}, it lacks {', '.join(missing)}. Try another --runtime."

def fitting(files, given):
    """What files tell of themselves chooses among them: --fact bits=4. Gives these facts and the files that have them."""
    told = {k for f in files for k in f.get("facts", {})} & given.keys()
    return told, [f for f in files if all(str(f.get("facts", {}).get(k, False if k == "draft" else None)) == str(given[k]) for k in told)]

def can_be_had(f):
    return f["from"].startswith(("hf:", "https:")) or Path(f["from"]).expanduser().exists()

def file_problem(f, platform, listed=None, mark=None):
    if f.get("helper") or listed and listed.get("helper"):
        return f"{f['id']} is a helper file. Choose the model it goes with."
    system = platform.split("-")[0]
    limit = system in ("android", "ios") and add.file_limits().get(system)
    if listed and listed.get("bytes") and (mark or "").startswith("sha256:") and mark == fetch.whole_pin(listed):
        f = dict(f, bytes=listed["bytes"])
    try: size = fetch.weight_size(f, limit)
    except (OSError, ValueError) as exc: return f"{f['id']}: {exc}"
    if limit and size is None: return f"{KINDS[system]} skips {f['id']} because it has unknown size."
    if limit and size > limit: return f"{KINDS[system]} skips files larger than {limit} bytes."

def saved_problem(doc, book, q):
    key = q["file"]
    file = doc["lines"]["files"][key]
    entry = doc["lines"]["runtimes"][q["runtime"]]
    entry = book.get("runtimes", {}).get(q["runtime"], entry)
    if "file_names" in entry and not engines.accepts(entry, file, doc["platform"]):
        return f"{entry['id']} cannot read {Path(file['from']).name}."
    return file_problem(file, doc["platform"], book.get("files", {}).get(key), q["file_mark"])

def file_fits(f, *here, listed=False):
    return (listed or can_be_had(f)) and not read_lists.left_out(f, *here)

def sort_of(f):
    return f["model"], f["kind"], f.get("facts", {}).get("bits"), f.get("with", {}).get("draft")

def no_file(entry, models, book, a=None):
    """Why no listed file fits this program. A nightly rule that names the program passes it on."""
    when = getattr(a, "when", {})
    if "no_file" in entry and any(f["kind"] in entry["kinds"] and (not models or f["model"] in models) for f in book["files"].values()):
        why = f"No listed file can be read with {entry['label']}: {entry['no_file']}."
    else:
        width = " at " + " or ".join(engines.choices(when["bits"])) + " bits" if "bits" in when else ""
        why = f"{entry['id']}: no file for {' or '.join(models) or 'these models'}{width} in {', '.join(entry['kinds'])} format."
    if "runtime" in when: a.notice(why)
    return why

def unassigned(places):
    """A choice for a particular program leaves the usual order elsewhere alone."""
    return all("runtime" in p and p.get("machine", "*") != "*" and not p["machine"].startswith("kind:") for p in places)

def first_of_each(files, *here, listed=False):
    """Which files a run takes that names none, by their ids. here: the machine, its kind, the processor and the program.
    Of each form, width and companion that can be had: every file whose line names this place in `first_on`. Where no line names it,
    the first that was made for this processor alone (`made_for`), then the first without a general assignment, and where all of them are for
    other places, the first of all.
    A file whose line names this place in `beside_on` is taken as well: a new one is measured in turns with what stands there.
    Only a place naming this very program can override made_for."""
    alike = {}
    for f in files:
        if file_fits(f, *here, listed=listed):
            alike.setdefault(sort_of(f), []).append(f)
    taken = set()
    for some in alike.values():
        named = [f for f in some if any(read_lists.is_here(place, *here) for place in f.get("first_on", []))]
        beside = [f for f in some if any(read_lists.is_here(place, *here) for place in f.get("beside_on", []))]
        # By itself a new file takes no place. Where nothing else can be had, it is the first.
        others = [f for f in some if f not in beside] or some
        free = [f for f in others if unassigned(f.get("first_on", []))]
        own = [f for f in free if len({p.get("processor", "*") for p in f.get("made_for", [])} - {"*"}) == 1]      # it fits here, and nowhere else
        taken.update(f["id"] for f in [*(named or own[:1] or free[:1] or others[:1]), *beside])
    return taken

def order(rows, launches):
    """Group by group, so that a stop costs one comparison, and in turns there and back, so that heat is shared."""
    together, at = {}, itertools.count(1)
    for row in rows:
        together.setdefault(row["group"], []).append(row)
    for members in together.values():
        for n in range(launches):
            for row in reversed(members) if n % 2 else members:
                wanted = min(4, row.get("asked", {}).get("replies", 1))
                row["launches"].append(dict(id=f"{row['id']}.{n+1}", at=next(at), passes=wanted))

def fresh(into, name, stamp):
    """Two machines can begin a saved plan on the same day, and their records meet on one page. Without a name of its own such a run always carries its time."""
    folder, at = into / f"{stamp[:10]}-{name}", datetime.fromisoformat(stamp)
    if name != "plan" and not folder.exists(): return folder
    while (timed := folder.with_name(f"{folder.name}-{at:%H%M%S.%f}")).exists(): at += timedelta(microseconds=1)
    return timed

def sets_since(into, when):
    """The sets of this program in a folder that are as new as that. Other programs keep plans beside them."""
    found = []
    for path in sorted(into.glob("*/plan.json")):
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, ValueError):       # a set's plan is there whole or not at all
            continue
        if not isinstance(doc, dict) or doc.get("form") != 2 or "sitting" not in doc:
            continue
        try:
            if datetime.fromisoformat(doc.get("made")) >= when:
                found.append((path.parent, doc))
        except (TypeError, ValueError):
            raise ValueError(f"{path}:1: made is {doc.get('made')!r}, no time like {now()}. Mend it, or move this set away") from None
    return found

def ahead_of(doc):
    """Read the machine prefix before restoring local paths, or return None if every row has its own."""
    own = all("before" in row.get("asked", {}).get("settings", {}) for row in doc.get("rows") or ())
    return None if own else ((doc.get("lines") or {}).get("machine") or {}).get("before") or []

def ready_plan(a, facts, platform, book):
    """A plan that is there already (--plan), or what a stopped sitting and those since still owe (--again)."""
    path = a.again / "plan.json" if a.again else a.plan
    doc = json.loads(path.read_bytes())
    if not is_rest(doc.get("reply_wait", 0)) or type(doc.get("keep_litert", False)) is not bool:
        raise SelectionError(f"{path}:1: give reply_wait in seconds and keep_litert true or false")
    if "start_before" in doc:
        try:
            read_lists.check_start_before(doc["start_before"], KINDS.get(platform.split("-")[0]))
        except ValueError as error:
            raise SelectionError(f"{path}:1: {error}") from None
    words = ahead_of(doc)
    lost = find_again(doc, book)
    # --dry-run starts nothing on a phone, not even adb, so nobody can say which phone it is.
    if doc["platform"] != platform or doc["unit"] != facts.get("unit") and not (a.on and a.dry_run):
        raise ValueError(f"{path.name}:1: different machine. Use the one that the plan was made on")
    # A saved choice cannot turn an implicit run into a request to install a program.
    local = {k:{r.name for r in releases.installed_finals(e, platform)}
             for k,e in doc["lines"]["runtimes"].items() if e.get("optional") and k not in doc.get("named", ())}
    if local:
        def keep(q):
            return q["runtime"] not in local or q["release"] in local[q["runtime"]]
        doc["rows"] = [r for r in doc["rows"] if keep(r["asked"])]
        if not doc["rows"]: return None, None
        doc["base"] = [r["id"] for r in doc["rows"] if r["id"] in doc["base"]]
        for i, (_, launch, _) in enumerate(plan._order(doc["rows"]), 1): launch["at"] = i
    into, name = a.into, "-".join(a.name)
    if a.again:
        into, name = a.again.resolve().parent, name or re.sub(r"^\d{4}-\d\d-\d\d-|-\d{6}(?:\.\d+)?$", "", a.again.name)
        if not (a.dry_run or a.plan_only) and not told(plan.state(a.again))["closed"]:
            if (log := a.again / "events.jsonl").is_symlink() or not log.is_file():
                raise ValueError(f"{log}:1: this is no file of the set, so nothing is written into it. Put the set's own back")
            # This run holds the machine now, so the other one is over.
            told(plan.append(a.again, dict(what="closed", at=now(), how="abandoned")))
        for q in (row["asked"] for row in doc["rows"]):
            # A file that could not be had was asked for by its name. Now it lies here, and the records tell its content.
            q["file_mark"] = fetch.content_of(fetch.planned(doc["lines"]["files"][q["file"]], q["file_mark"]))
        # What an older sitting has says nothing about this request.
        pause = rest(platform, doc.get("rest", a.rest))
        folders = [folder for folder, one in sets_since(into, datetime.fromisoformat(doc["made"]))
                   if one.get("unit") == doc["unit"] and words in (None, ahead_of(one)) and rest(platform, one.get("rest")) == pause]
        # Who asks by hand gets another try, however many there were.
        tries = len(folders) + 1
        old, doc = doc, told(plan.again(doc, folders, tries))
        if "rows" not in doc:
            for group, debt in told(plan.owed(old, folders, tries)).items():
                if debt["state"] != "done":
                    say(f"{group}: {debt['state']}: {debt['why']}")
            print(json.dumps(doc) if a.plan_only else doc["why"])
            return None, None
    if why := next((lost[q[k]] for q in (row["asked"] for row in doc["rows"]) for k in ("file", "runtime") if q[k] in lost), None):
        raise SelectionError(why)
    if a.rest is not None and "rest" in doc and a.rest != doc["rest"]:
        say(f"The plan rests {doc['rest']:g} seconds before a launch. --rest is not used here.")
    a.wait, a.limit = (doc.get(k) if said is None else said for k, said in (("wait", a.wait), ("limit", a.limit)))
    if a.wait is None: a.wait = WAIT
    for k, v in (("wait", a.wait), ("limit", a.limit)):
        if v is not None and (type(v) not in (int, float) or not 0 <= v < math.inf or k == "limit" and not v):
            raise SelectionError(f"{path}:1: {k} is {v!r}. Mend it, or give a number with --{k}")
    stamp = now()
    folder = fresh(into, name or "plan", stamp)
    return folder, dict(doc, sitting=folder.name, made=stamp, wait=a.wait, limit=a.limit)

class SelectionError(ValueError):
    """A command-line choice with a specific remedy."""


class NoSuchReply(SelectionError):
    """Only the program that was just fetched could tell that it does not give the reply that was asked for."""

def selection(a, book, platform):
    runtimes = {k: engines.on(e, platform) for k, e in book.get("runtimes", {}).items()}
    ids = [a.trial] if a.trial else a.runtime
    processors = set(book.get("processors", {})) | {p for e in runtimes.values() for p in engines.processors_of(e)}
    for kind, requested, names, example in (
        ("task", a.task, book.get("tasks", {}), "task {} --prompt FILE"),
        ("model", a.model, book.get("models", {}), 'model {} --label "Example 2B"'),
        ("file", a.file, book.get("files", {}), "file PATH --id {} --model MODEL"),
        ("runtime", ids, runtimes, "runtime ENGINE.json"),
        ("processor", a.processor, processors, "runtime ENGINE.json")):
        for key in dict.fromkeys(requested):
            if key not in names:
                near = difflib.get_close_matches(key, names, 8, cutoff=0)
                why = (f"There is no {kind} {key!r}. The lists have: {', '.join(near) or 'none'}. "
                       f"Add one: {add.ADD} {example.format(add.join([key]))}")
                if kind == "task" and len(requested) > 1:
                    say(why)
                    a.omitted = True
                else: raise SelectionError(why)
    chosen = []
    for key in dict.fromkeys(ids or runtimes):
        at = book.where("runtimes", key)
        if faults := engines.faults_of(read_lists.field_notes("runtimes", book["runtimes"][key], at, {}), at):
            if ids:
                raise SelectionError("\n".join(faults))
            say("\n".join(faults))
        else:
            chosen.append(runtimes[key])
    return chosen

def on_this_chip(entry, platform, build, cpu, chip):
    """(whether this processor of the entry is there, a sentence where there is something to say). Nothing is left out on a guess."""
    own = engines.on(entry, platform, build)
    if why := engines.held(own, platform, cpu):
        return False, f"{entry['id']}: its {cpu} is not measured here, {why}."
    needs = engines.chips(own, cpu)
    if not needs or chip and re.search(needs, chip):
        return True, None
    why = f"{entry['id']}{f' ({build})' if build else ''}: its {cpu} needs a chip like {needs}"
    return (False, f"{why}, and this machine has {chip}.") if chip else (True, f"{why}. Nobody says which chip this machine has, so it is tried.")

def by_matrix(platform, entry, file, task, cpu):
    model = "/".join(file["from"][3:].split("/")[:2]) if file["from"].startswith("hf:") else file["model"]
    # In that program's records the name of an engine ends with its word for the processor, or with none where that is the usual one.
    name = next((n for n, p in entry.get("also", {}).items() if p == cpu and n.startswith(entry["id"])), None)
    word = cpu if name is None else name[len(entry["id"]) + 1:]
    return (f"measured by ./bench matrix {platform.split('-')[0]} {entry['id']} {model} "
            f"{task}{' backend=' + word if word else ''} file={Path(file['from']).name}")

def native_text(count):
    # The engine tokenizes and cuts the shortest catalog text that covers this length.
    sizes = [1024, 2048, 3072, 4096, 7168, 8192, 15360, 16384, 31744, 32768]
    size = next((n for n in sizes if n >= count), sizes[-1])
    text = (ROOT / f"prompts/text/long-context-{size}-gen256.txt").read_bytes().decode("utf-8")
    return "\n".join([text] * math.ceil(2 * count / len(text.split())))


def preview(**choices):
    """Plan a selection from the lists without fetching or measuring."""
    a = argparse.Namespace(dry_run=True, model=[], file=[], runtime=[], processor=[], fact=[], task=[], release=[],
                           trial=None, machine=None, replies=None, launches=None, all_files=False, name=[], into=Path("mine/results"),
                           wait=None, limit=None, rest=None, words=[], omitted=False)
    vars(a).update(choices)
    return a


def machine_of(book, name):
    name = read_lists.machine_id(book, name)
    return book.get("machines", {}).get(name, dict(id=name))


LAUNCH = "reply_wait", "keep_litert", "start_before"


def launch_settings(book, machine, platform, kind=None, trial=False):
    """What the lists ask of every launch on this machine. A plan keeps it outside the row identity used for retries and trials."""
    options = read_lists.platform_settings(book, machine, kind or KINDS.get(platform.split("-")[0]))
    return {k: options[k] for k in LAUNCH if options.get(k) and (k != "start_before" or not trial and not platform.startswith(("android-", "ios-")))}


def file_program(entry, file, tag, count, host=None, folder=None):
    """For a fresh row use the archive when available, otherwise the release rule."""
    rule = engines.file_rule(entry, file)
    if not rule: return entry, count
    if not host and tag and tag is not ...:
        platform = next(iter(entry["programs"]))
        if releases.is_here(entry, tag, platform):
            folder = releases.slot(entry, tag, platform) / "program"
    if host and folder is None: folder = releases.fetch(entry, tag, host)
    engine = engines.for_file(entry, file, tag, several=True if folder else None)
    replies = engine.get("replies", {})
    count = count or replies.get("default", 2)
    several = replies and count > 1 and (folder is None or not releases.program_problem(replies, folder, optional=True))
    if host and (not several or engines.llama_passes(rule)) and (why := releases.program_problem(rule, folder, optional=True)):
        raise ValueError(f"{tag} {why}")
    if several: return engine, count
    return engines.for_file(entry, file, tag, several=False), 1


def ask_replies(q, engine, count):
    if count > 1 and "replies" in engine:
        q["replies"] = count
        q["conditions"].pop("reply", None)
    else:
        q.pop("replies", None)
        q["conditions"]["reply"] = reply_roles(engine, count)[0]
        for name in engine.get("replies", {}).get("only", []):
            q["settings"].pop(name, None)        # the program refuses it without a second reply


def with_replies(row, engine, count):
    q = row["asked"]
    if count == q.get("replies", 1): return row
    q = dict(q, conditions=q["conditions"].copy(), settings=q["settings"].copy())
    ask_replies(q, engine, count)
    return dict(row, asked=q, launches=[dict(l, passes=min(4, count)) for l in row["launches"]])


def common_replies(items):
    """Compare just the first replies when only one release has the several-pass program."""
    def key(q):
        return q["runtime"], q["file"], q["processor"], q["task"], q["settings"].get("build")
    single = {key(r["asked"]) for w, r in items if r["asked"].get("replies", 1) == 1}
    for w, r in items:
        q = r["asked"]
        if q.get("replies", 1) > 1 and key(q) in single:
            engine = engines.for_row(w["lines"], w["platform"], q)
            if engine.get("replies", {}).get("program"):
                r = with_replies(r, engine, 1)
        yield w, r


def check_passes(doc, off, facts=(), lost=()):
    """Check the predicted reply count before saving a sitting or a week order.
    off gets the launches that cannot run. facts: the choices of the command, reply=later among them. lost: files that did not come."""
    roles = [value for key, _, value in (fact.partition("=") for fact in facts) if key == "reply"]
    host, lines, rows = doc["platform"], doc["lines"], doc["rows"]
    changed, refused = False, []
    try:
        for i, row in enumerate(rows):
            q = row["asked"]
            entry = lines["runtimes"][q["runtime"]]
            if "by_file" not in entry or q.get("replies", 1) == 1: continue
            if q["file"] in lost or off and all(l["id"] in off for l in row["launches"]): continue
            file = lines["files"][q["file"]]
            if not engines.llama_passes(engines.file_rule(entry, file) or {}): continue
            try:
                engine, count = file_program(engines.on(entry, host, q["settings"].get("build")), file, q["release"], q["replies"], host)
                if roles and not set(roles).intersection(reply_roles(engine, count)):
                    refused.append(f"{q['runtime']} {q['release']} cannot give {roles[0]!r} for {q['file']}. Remove --fact reply={roles[0]}")
                    raise ValueError(refused[-1])
            except (OSError, ValueError) as error:
                if str(error) not in refused: say(str(error))
                # A full disk here stops no other row. This one meets it again at its own turn.
                if not fetch.shortage(error):
                    off.update({l["id"]: (row["id"], "unavailable", str(error), False) for l in row["launches"]})
                continue
            if count == 1:
                rows[i] = with_replies(row, engine, 1)
                changed = True
    except BaseException:       # a stop by hand too: what was refused is still told, and a closed terminal does not replace the stop
        with contextlib.suppress(OSError):
            for line in dict.fromkeys(refused): say(line)
        raise
    if refused and len(refused) == len(rows): raise NoSuchReply("\n".join(dict.fromkeys(refused)))
    for line in dict.fromkeys(refused): say(line)
    if changed:
        doc["rows"] = [r for _, r in common_replies([(doc, r) for r in rows])]
    return changed


def make_plan(a, facts, platform, book, releases_here=None, machine=None, catalogs=None):
    if catalogs is None: catalogs = {}
    if a.wait is None: a.wait = WAIT
    entries = selection(a, book, platform)
    local = {}
    if not (a.runtime or a.trial) or getattr(a, "installed_only", False):
        for e in entries:
            if not e.get("optional"): continue
            here = {r.name:r.day for r in releases.installed_finals(e, platform)}
            tags = (next(iter(here), None) if t == "newest" else releases.spelled(t, here) for t in a.release or ["newest"])
            local[e["id"]] = {t:here[t] for t in tags if t}
        entries = [e for e in entries if local.get(e["id"], True)]
    machine = machine or machine_of(book, a.machine or facts.get("machine", platform))
    name = machine["id"]
    lines = dict(machine=machine, facts=book.get("facts", {}), runtimes={}, files={}, tasks={})
    phone = platform.startswith(("android-", "ios-"))
    # On Linux a launch for the CPU is tied to these. An engine that counts by itself would see the whole computer.
    linux = platform.startswith("linux-")
    tied = len(places.cores() or ()) if linux else 0
    requested_replies = 1 if a.trial else a.replies or machine.get("replies")
    replies = requested_replies or (2 if phone else 5)
    roles = []
    given, rows, groups, days = {}, [], {}, {}
    for pair in a.fact:
        key, _, value = pair.partition("=")
        if not key or not value and pair != "before=" or key in given or key == "reply" and value in roles:
            raise ValueError(f"run.py:1: invalid fact {pair}. Try --fact name=value")
        if key == "reply":
            roles.append(value)
            continue
        if key == "rest":
            try: value = value if value.isdecimal() else rest(platform, float(value))
            except ValueError: raise ValueError(f"run.py:1: invalid fact {pair}. Give seconds, for example rest=120") from None
        if key == "threads" and not (value.isdecimal() and int(value)):
            raise ValueError(f"run.py:1: invalid fact {pair}. Give a whole number, for example threads=4")
        numeric = key in ("threads", "context", "draft_most", "rest") and str(value).isdecimal()
        given[key] = value if key.isupper() or key == "before" else int(value) if numeric else {"true": True, "false": False}.get(value, value)
    tasks, marks, contents, omitted = lines["tasks"], {}, {}, []
    listed = book.get("tasks") or ({"trial": dict(id="trial", prompt="prompts/text/short-chat.txt")} if a.trial else {})
    fit = next((k for k, t in listed.items() if not elsewhere(t)), None)
    tip = f"Try --task {add.join([fit])}" if fit else f"Add one: {add.ADD} task chat --prompt FILE"
    for key, task in listed.items():
        if a.task and key not in a.task:
            continue
        where = book.where("tasks", key) if book.get("tasks") else "tasks.jsonl:1"
        path = ROOT / (task.get("prompt") or "")
        if (task.get("family") == "native" and any(e.get("native") and platform in e["programs"] for e in entries)
                and task.get("prompt_tokens") and (a.task or not a.trial)):
            tasks[key] = dict(task, text="", answer=False)
        elif why := elsewhere(task):
            omitted.append(f"{where}: {key} is not measured here, {why}. {tip}")
        elif type(task.setdefault("tokens", 128)) is not int or task["tokens"] < 1:
            omitted.append(f"{where}: tokens is {task['tokens']!r}. Give a whole number such as 128. Check {key}.")
        else:
            try:
                text = path.read_bytes().decode("utf-8")
                marks[key] = fetch.mark_of(path)
                tasks[key] = dict(task, text=text)
            except (OSError, ValueError):
                omitted.append(f"{where}: missing prompt at {path} or unreadable text. Set prompt for {key} to a UTF-8 file.")
            if a.trial and tasks:
                break
    if not tasks:
        raise SelectionError("\n".join(omitted) or "No tasks. Add one: python3 next/add.py task chat --prompt FILE")
    if a.task and omitted: a.omitted = True
    if omitted: say("\n".join(omitted))
    if not entries:
        raise SelectionError("No runtimes. Try python3 next/add.py runtime --example")
    choices = [f for f in book.get("files", {}).values() if (not a.file or f["id"] in a.file)
               and (not a.model or f["model"] in a.model)]
    if not choices:
        if a.file:
            f = book["files"][a.file[0]]
            raise SelectionError(f"{f['id']} belongs to {f['model']}, not {' or '.join(a.model)}. Remove --model")
        if a.model and len(entries) == 1:
            raise SelectionError(no_file(entries[0], a.model, book, a))
        raise SelectionError(f"No files for {' or '.join(a.model) or 'any model'}. Try python3 next/add.py file PATH --model {a.model[0] if a.model else 'ID'}")
    skipped, unused, other_kind, untold = [], {}, {}, {}
    def usable(f):
        if (why := file_problem(f, platform)) and why not in skipped:
            skipped.append(why)
            if hasattr(a, "notice"): a.notice(why)
        return not why

    requested = {k: v for k, v in given.items() if k != "build"}
    for entry in entries:
        rid = entry["id"]
        files = [f for f in choices if engines.accepts(entry, f, platform)]
        if not files:
            if "file_names" in entry and any(f["kind"] in entry["kinds"] for f in choices):
                other_kind[rid] = f"{rid}: none of these file names identifies an export for this program. Try another --file."
            elif "no_file" in entry or a.model and not a.file:
                other_kind[rid] = no_file(entry, a.model, book, a)
            else:
                other_kind[rid] = f"{rid} reads {', '.join(entry['kinds'])}, and {choices[0]['id']} is {choices[0]['kind']}. Try another --file"
            continue
        if "programs" in entry and platform not in entry["programs"]:
            skipped.append(f"{rid}: no program for {platform}, only for {', '.join(entry['programs'])}. Try another --runtime")
            continue
        try:
            every = engines.ways(entry, platform, given.get("build"))
        except ValueError as error:
            skipped.append(f"{error}. Remove --fact build={given['build']}")
            continue
        ways = [(p, build) for p, build in every if not a.processor or p in a.processor]
        if not ways:
            unused[rid] = f"{rid} does not use {', '.join(a.processor)}. Try --processor {every[0][0]}"
            continue
        there = {way: on_this_chip(entry, platform, way[1], way[0], machine.get("chip") or facts.get("chip")) for way in every}
        skipped += [why for way in ways if (why := there[way][1])]
        ways = [way for way in ways if there[way][0]]
        if not ways:
            others = [cpu for cpu, build in every if there[cpu, build][0]]
            skipped[-1] += f" Try --processor {others[0]}." if others else " Try another --runtime."
            continue
        if not a.file or a.trial:
            every = len(files)
            told_by_files, files = fitting(files, given)
            if not files:
                if "no_file" in entry:
                    unused[rid] = no_file(entry, a.model, book, a)
                    continue
                skipped.append(f"{rid}: no file with {' and '.join(f'{k}={given[k]}' for k in sorted(told_by_files))}. Try python3 next/add.py list files")
                continue
        files = [f for f in files if usable(f)]
        if not files: continue
        first = {}      # processor -> the files that go first there
        if not a.file:
            if not a.all_files:
                known = {(f["model"], f["kind"]) for f in files if f.get("facts", {}).get("bits")}
                files = [f for f in files if f.get("facts", {}).get("bits") or (f["model"], f["kind"]) not in known]
            elif bare := [f["id"] for f in files if not f.get("facts", {}).get("bits")]:
                say(f"{rid}: nobody has told the bits of {', '.join(bare)}. Such a number is compared with nothing.")
            if not a.all_files or a.trial:
                for f in files:
                    if not can_be_had(f):
                        say(f"{rid}: {f['id']} is not measured: {f['from']} is not there.")
                kind = machine.get("kind") or KINDS[platform.split("-")[0]]
                first = {cpu: ({f["id"] for f in files if file_fits(f, name, kind, cpu, rid)}
                               if a.trial else first_of_each(files, name, kind, cpu, rid)) for cpu, _ in ways}
                words = {p: line.get("label", p) for p, line in book.get("processors", {}).items()}
                for cpu, ids in first.items():
                    there = {sort_of(f) for f in files if f["id"] in ids}
                    for f in files:
                        if can_be_had(f) and sort_of(f) not in there:       # so its own page names it for another processor
                            there.add(sort_of(f))
                            if "no_file" in entry or a.trial: continue
                            places_named = read_lists.made_elsewhere(f, name, kind, cpu, rid)
                            program = "".join(f"--runtime {r} " for r in places_named if r in book["runtimes"])
                            say(f"{f['id']} is not measured on the {words.get(cpu, cpu)}: its page names it for "
                                f"{read_lists.made_for_words(book, places_named)}. Run it there with {program}--file {f['id']}.")
                files = [f for f in files if any(f["id"] in ids for ids in first.values())]
            if len(files) < every and "no_file" not in entry and not a.trial:
                say(f"{rid}: {len(files)} of {every} files. Name others with --file.")
        if not files:
            unused[rid] = no_file(entry, a.model, book, a)
            continue
        if entry.get("runner"):     # another program measures these, so nobody owes them here
            unused[rid] = f"{rid}: measured by ./bench matrix, not here"
            for f, (cpu, _), task in itertools.product(files, ways, tasks.values()) if a.runtime or a.trial else ():
                if f["id"] in first.get(cpu, [f["id"]]):
                    say(by_matrix(platform, entry, f, task["id"], cpu))
            continue
        if roles and "by_file" not in entry:
            eligible = []
            for cpu, build in ways:
                engine = engines.on(entry, platform, build)
                available = reply_roles(engine, replies)
                if any(role in available for role in roles):
                    eligible.append((cpu, build))
                else:
                    mismatch = (f"{book.where('runtimes', rid)}: here {rid} gives the reply {available[0]!r}. "
                                f"Remove --fact reply={roles[0]}")
                    if mismatch not in skipped:
                        skipped.append(mismatch)
            ways = eligible
            if not ways:
                continue
        def proposal(engine, f, cpu, build, task, tag):
            native = task.get("family") == "native" and isinstance(engine.get("native"), dict)
            defaults, count = engines.defaults(engine, machine, cpu, build, f["model"], tag), facts.get("cores", 1)
            # Native modes replace the usual settings. Only supported Android CPU modes inherit the chat rest.
            if task.get("family") == "native" and not (platform == "android-arm64" and cpu == "cpu" and
                                                        replies > 1 and "rest" in engine["settings"]):
                defaults.pop("rest", None)
            if engine.get("llama_bench") and "context" in requested:
                raise SelectionError("llama-bench sets its own context. Remove --fact context.")
            if native and "ynnpack" in requested and cpu != "cpu":
                return
            if cpu == "cpu" and linux:
                own = engines.words_of(given.get("before", defaults.get("before", shlex.join(machine.get("before") or []))))
                if fewer := places.ties(own) and places.left_by(own) or tied:
                    count = fewer
                    if "threads" in engine.get("settings", {}):
                        defaults.setdefault("threads", count)
            # A release-specific null disables a setting. Other null defaults can be overridden with --fact.
            always = engines.defaults(engine, machine, cpu, build, f["model"], ...)
            lacking = {k for k in engine.get("settings", {}) if k not in always and defaults.get(k, "") is None}
            given_here = dict(requested)
            for key in sorted(lacking & requested.keys()):
                if (line := book["facts"].get(key, {})).get("apart", True) is False and "usual" not in line:     # this setting does not distinguish comparison groups
                    if value := given_here.pop(key):
                        untold[key] = f"{book.where('runtimes', rid)}: {rid} {tag} has no setting for {key}"
                        skipped.append(f"{untold[key]}, so the runner skips {key}={value}")
            choice = given.get("build", defaults.pop("build", None))
            if choice not in (None, build) and not (tag is ... and releases.android_driver(engine["programs"][platform])):
                return
            # For an uncounted question, allow one token per two letters plus room for the form.
            need = task["tokens"] + (task.get("prompt_tokens") or len(task["text"]) // 2 + 64)
            if native: need = max(2048, need)
            try:
                cond, settings, chat = conditions(book, engine, machine, f, given_here, need, count, cpu, replies, defaults, tag, lacking)
                if task.get("family") == "native" and cond.get("prompt") == "text" and settings.get("prompt") != "text":
                    raise SelectionError(f"{rid} cannot use text for this task.")
            except SelectionError as error:
                skipped.append(str(error))
                a.omitted = a.omitted or tag is not ...
                return
            put = {k: v for k, v in (("chat", chat), ("thinking", book.get("models", {}).get(f["model"], {}).get("thinking"))) if v is not None}
            if put:
                lines.setdefault("models", {}).setdefault(f["model"], {}).update(put)
            return cond, settings

        # Looking up a release may start a program to ask its version.
        candidates, met = [], False
        driver = releases.android_driver(entry["programs"][platform])
        for f, (cpu, build), task in itertools.product(files, ways, tasks.values()):
            if f["id"] not in first.get(cpu, [f["id"]]):
                continue
            if hasattr(a, "when") and not engines.matches(a.when, dict(bits=f.get("facts", {}).get("bits"), **({} if driver and build is None else {"build": build}))):
                continue
            met = True
            engine = engines.on(entry, platform, build)
            if task.get("family") == "native" and not engine.get("native"): continue
            engine = engines.for_task(engines.for_file(engine, f, ...), task)
            if why := unread(engine, task["id"], task.get("numbers") or ["decode_tps"], replies if "replies" in engine else 1):
                skipped.append(f"{book.where('runtimes', rid)}: {why}")
                continue
            if proposal(engine, f, cpu, build, task, ...):
                candidates.append((f, cpu, build, task))
        if not candidates:
            if not met: unused[rid] = no_file(entry, a.model, book, a)
            continue
        if a.trial:
            smallest, = fetch.smallest([c[0] for c in candidates], book)
            candidates = [(smallest, *c[1:]) for c in candidates if c[0]["id"] == smallest["id"]]
        lines["runtimes"][rid] = engines.for_plan(entry, (c[0] for c in candidates))
        builds = {build: {} for _, _, build, *_ in candidates}
        tags, days[rid] = {}, {}
        for some, teller in tellers(entry, platform, builds):
            try:
                if rid in local:
                    found = local[rid]
                elif releases_here is None:
                    found = versions(teller, a, book.where("runtimes", rid), platform, set(some), catalogs)
                else:
                    found = releases_here.get((rid, some[0]), releases_here[rid])
            except (ValueError, OSError) as error:
                here = ", ".join(fetched(teller, platform))
                skipped.append(f"{rid}: {error}. " + (f"Here without the network, named with --release: {here}. " if here else "")
                               + f"Try python3 next/run.py {for_one(a.words, rid, *['--release'] * isinstance(error, SelectionError))}")
                a.omitted = a.omitted or not isinstance(error, SelectionError)
                continue
            tags.update(dict.fromkeys(some, found))
            days[rid].update(found)
        if not tags: continue
        for build, extra in builds.items():
            spec = engines.on(entry, platform, build)["programs"][platform]
            path = Path(spec["program"]).expanduser().absolute()
            if not (engines.COMES.intersection(spec) or a.dry_run) and path.is_file():
                # A program of one's own may have no release: its content tells it apart.
                extra["program_mark"] = releases.mark(path, path.parent, True)
        libraries = {r.name:r.packages for r in catalogs.get(rid, ()) if r.there} if driver else {}
        for (f, cpu, build, task), tag in ((one, tag) for one in candidates for tag in tags.get(one[2], ())):
            extra = builds[build]
            if driver and build is None and tag is not ...:
                key = read_lists.release_text(tag)
                build = driver.build(libraries.get(key) or driver.packages(key, book.get("packages", {})))
                if build and build in builds: continue  # The explicitly listed program has its own row.
                if hasattr(a, "when") and not engines.matches(a.when, dict(build=build)): continue
            engine, count = file_program(engines.on(entry, platform, build), f, tag, requested_replies)
            engine = engines.for_task(engine, task)
            count = count or replies
            if roles and "by_file" in entry and not set(roles).intersection(reply_roles(engine, count)):
                skipped.append(f"{rid} {tag} cannot give {roles[0]!r} for {f['id']}. Remove --fact reply={roles[0]}")
                continue
            if not (pair := proposal(engine, f, cpu, build, task, tag)):
                continue
            cond, settings = pair
            if not f.get("mark") and not a.dry_run and Path(f["from"]).expanduser().exists():
                f = dict(f, mark=fetch.mark_of(Path(f["from"]).expanduser(), kind=f["kind"]))
            lines["files"][f["id"]] = f
            if f["id"] not in contents:     # a name says where a file is, a digest which content is meant
                contents[f["id"]] = f.get("mark") if a.dry_run else fetch.content_of(f)
            if build is not None:       # which of a release's programs: the plan, the fetching and --again go by it
                settings["build"] = build
            mark = marks.get(task["id"])
            if task.get("family") == "native":
                # Rows of one task may ask for text or for the engine's own tokens.
                if settings.get("prompt") == "text" and not task["text"]:
                    task["text"] = native_text(task["prompt_tokens"])
                text = task["text"] if settings.get("prompt") == "text" else ""
                mark = "sha256:" + sha256(text.encode()).hexdigest()
            asked = dict(runtime=rid, release=tag, file=f["id"], file_mark=contents[f["id"]], model=f["model"],
                         task=task["id"], prompt_mark=mark, tokens=task["tokens"],
                         processor=cpu, conditions=cond.copy(), settings=settings, **extra)
            # A first reply runs in turn with the first of a longer launch.
            key = json.dumps([f["model"], task["id"], cpu, read_lists.column_of(book, cond, rid, name).id])
            if (task.get("family") == "native" and isinstance(engine["native"], dict)
                    and not (a.trial or a.replies or "replies" in machine or phone)):
                count = 5 if engine.get("llama_bench") and cpu == "gpu" else 4
            ask_replies(asked, engine, count)
            rows.append(dict(id=f"r{len(rows)+1}", asked=asked, group=groups.setdefault(key, f"g{len(groups)+1}"),
                             wants=dict(numbers=required_numbers(task), answer=task.get("answer", True) and "reply" in engine.get("reads", {"reply": 0})), launches=[]))
    if not rows:
        raise SelectionError("\n".join(dict.fromkeys([*skipped, *unused.values()]))      # each engine that reads one of the files, else what one reads
                             or next(reversed([*other_kind.values()]), "No build fits these defaults. Name one with --fact build=NAME."))
    if "draft_kind" in given and not any("draft_kind" in r["asked"]["settings"] for r in rows):
        raise SelectionError(f"No file here has a draft that an engine is told the kind of. Remove --fact draft_kind={given['draft_kind']}")
    for key, why in untold.items():
        if not any(key in r["asked"]["settings"] for r in rows):
            raise SelectionError(f"{why}. Remove --fact {key}={given[key]}")
    for reason in dict.fromkeys(skipped):
        say(reason)
    # Report requested choices missing from the plan and mark the run as incomplete.
    offered = dict.fromkeys(role for q in (row["asked"] for row in rows)
                            for role in roles_in(engines.for_row(lines, platform, q), q))
    for role in roles:
        if role not in offered:
            say(f"No engine here gives the reply {role!r}. They give: {', '.join(offered)}")
            a.omitted = True
    def why_not(kind, key):
        if kind == "runtime":
            return {**other_kind, **unused}.get(key) or not any(key in why for why in skipped) and \
                f"{key} is not measured: no build of it fits these defaults. Name one with --fact build=NAME."
        if kind == "processor":
            return f"{key} is not measured: no engine here uses it for these files."
        if kind == "task":      # one that no list has or that cannot be read was told above
            return key in tasks and not any(key in why for why in skipped) and f"{key} is not measured: no combination matches the other options."
        of_it = [f for f in book["files"].values() if f["id" if kind == "file" else "model"] == key]
        if kind == "file" and a.model and of_it[0]["model"] not in a.model:
            return f"{key} is not measured: it belongs to {of_it[0]['model']}."
        if len(entries) == 1 and "no_file" in entries[0]:
            return f"{key}: " + no_file(entries[0], [key], book)
        read = any(engines.accepts(entry, f, platform) for entry in entries for f in of_it)
        if kind == "model" and not read:
            return f"{key} is not measured: no engine here reads it, no file in a supported format."
        return f"{key} is not measured: " + ("no combination matches the other options." if read else "no engine here reads it.")
    for tag in dict.fromkeys(a.release):
        if tag != "newest" and not any(releases.same(tag, row["asked"]["release"] or "") for row in rows):
            say(f"{tag} is not measured: no program here is that release.")
            a.omitted = True
    for kind in ("runtime", "file", "model", "processor", "task"):
        for key in dict.fromkeys(() if a.trial else getattr(a, kind)):
            if key not in {row["asked"][kind] for row in rows}:
                a.omitted = True
                if why := why_not(kind, key):
                    say(why)
    rows = rows[:1] if a.trial else rows
    order(rows, 1 if a.trial else a.launches or machine.get("launches", 3))
    for table in ("files", "runtimes"):
        lines[table + "_at"] = {k: book.where(table, k) for k in lines[table]}
    stamp = now()
    label = re.sub(r"[^\w.-]+", "-", "-".join(a.name)) or stamp[11:26].replace(":", "")
    folder = fresh(a.into, label, stamp)
    launch = launch_settings(book, name, platform, machine.get("kind"), a.trial)
    if releases_here is None and not local and (a.runtime or a.trial) and any(x.get("optional") for x in entries):
        launch["named"] = [a.trial] if a.trial else a.runtime
    doc = dict(form=2, sitting=folder.name, made=stamp, why="compare", machine=name, rows=rows, base=[],
               lines=lines, platform=platform, unit=facts.get("unit"), wait=a.wait, limit=a.limit, rest=rest(platform, a.rest, machine), days=days, **launch)
    if not hasattr(a, "when"):     # The night list chooses its pairs after planning the individual releases.
        doc["rows"] = [r for _, r in common_replies([(doc, r) for r in rows])]
    return folder, plan.for_machine(doc)

def costs(items, sizes, most):
    for path, (url, size) in items.items():
        if path not in sizes:
            if size is None and url and most != math.inf:
                size = fetch.look(url, head=True)
            sizes[path] = size - fetch.offset_of(path, size) if url and type(size) is int else size
        if url and most != math.inf and (type(sizes[path]) is not int or sizes[path] < 0):
            raise ValueError(f"{path.name} has unknown size. Allow it with --download inf.")
    return {path: sizes[path] if type(sizes[path]) is int else 0 for path in items}

PASSING = "bench-sitting-"

def left_behind():
    """A run that was killed leaves its passing folder with prepared weights as large as the model, and nobody else takes them away.
    Only such a folder goes: it has our name and our lock file, the lock is free, and it is more than an hour old."""
    for old in Path(gettempdir()).glob(PASSING + "*"):
        held = old / "in-use"
        try:
            if old.is_symlink() or held.is_symlink() or not held.is_file() or time.time() - held.stat().st_mtime < 3600: continue
            with places.locked(held, wait=False): pass
        except (OSError, ValueError): continue
        with contextlib.suppress(OSError):      # Windows keeps a file that a program still holds. All others go, and the lock file last, so the next start finds the folder again
            for part in set(old.iterdir()) - {held}:
                if part.is_dir() and not part.is_symlink(): shutil.rmtree(part, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError): part.unlink()
            if set(old.iterdir()) <= {held}: shutil.rmtree(old, ignore_errors=True)

@contextlib.contextmanager
def passing(dry=False):
    """What one run of measurements passes to its programs and throws away at its end."""
    if not dry: left_behind()
    with TemporaryDirectory(prefix=PASSING) as tmp, places.locked(Path(tmp) / "in-use", wait=False): yield tmp

def kept_space(doc, size_of, off=()):
    """All the different folders that survive from one launch to the next."""
    folders = {}
    lines = doc["lines"]
    for row in doc["rows"]:
        if off and all(l["id"] in off for l in row["launches"]): continue
        q = row["asked"]
        if not engines.launch_timing(doc, q).keep: continue
        entry = engines.on(lines["runtimes"][q["runtime"]], doc["platform"], q["settings"].get("build"))
        words = engines.for_task(entry, lines["tasks"][q["task"]])["run"]
        if "{cache}" not in words: words = [*words, "--cache-dir", "{cache}"]
        key = json.dumps([q["release"], q.get("file_mark") or q["file"], q["processor"], q["task"], words, q["settings"]], sort_keys=True)
        if key not in folders: folders[key] = size_of(q["file"])
    return sum(folders.values())

def prepare(lines, todo, files, details, platform):
    result = {}
    for key, file in files.items():
        try:
            paths = fetch.fetch(file, told=say, details=details)
            info = fetch.describe(file["from"], paths["file"], file)
            if why := file_problem(info, platform): raise ValueError(why)
            draft = fetch.describe(file["with"]["draft"], paths["draft"], {}) if "draft" in paths else None
            result[key] = paths, info, draft, fetch.stamps(paths, file.get("kind"))
        except (ValueError, OSError) as error:
            if fetch.shortage(error): raise
            result[key] = f"{lines['files_at'][key]}: {error}"
            if "python3 next/" not in result[key]:      # a command ends its line, so that it can be pasted
                result[key] += "." if isinstance(error, fetch.Exhausted) else f". Try python3 next/fetch.py {add.join([key])}"
    for _, _, q in todo:
        # A name or a revision said where the file is. From here on the plan says which content was measured.
        if isinstance(item := result.get(q["file"]), tuple) and not (q["file_mark"] or "").startswith("sha256:"):
            q["file_mark"] = item[1]["mark"]
    return result

def wait_for(place, a, launch=True):
    if seconds := getattr(a, "pause", 0):
        say(f"Resting for {seconds:g} seconds until {time.strftime('%H:%M:%S', time.localtime(time.time() + seconds))}.")
        time.sleep(seconds)
        a.pause = 0
    return ready(place, a.wait, vars(a).setdefault("waited", {}), say, time, launch)

def asked_context(entry, settings):
    """The length that the program was told, by its setting or by words that it always gets. None: nobody told it one."""
    size = settings.get("context")
    return size if size is not None and engines.words_for(entry, "context", size) else entry.get("fixed", {}).get("context")

def resolve_preview(doc, q):
    """Fill the driver and release left open by an offline preview before starting it."""
    rid, tag, host = q["runtime"], q["release"], doc["platform"]
    entry = doc["lines"]["runtimes"][rid]
    entry = engines.on(entry, host, q["settings"].get("build"))
    spec = entry.get("programs", {}).get(host, {})
    if not (driver := engines.android_driver(spec)) or tag and spec.get("build"): return
    choices = releases.available(entry, host, dry=False, names=[tag or "newest"])
    r = releases.requested(choices, tag) if tag else releases.first_usable(entry, choices, host, say, install=False)[0]
    q["settings"]["build"] = driver.build(r.packages)
    q["release"] = r.name
    doc["days"][rid][r.name] = r.day


def inside(folder):
    """Return no snapshot if any part of the folder cannot be read."""
    files, pending = {}, [folder]
    try:
        while pending:
            path = pending.pop()
            s = path.lstat()
            if stat.S_ISDIR(s.st_mode):
                with os.scandir(path) as entries:
                    pending.extend(Path(entry.path) for entry in entries)
            elif path == folder or not stat.S_ISREG(s.st_mode) or not os.access(path, os.R_OK):
                return None
            else:
                files[path] = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) if s.st_size else None
    except OSError:
        return None
    return files


def kept_files(before, after, log):
    if before is None or after is None or before.keys() - after.keys() or not all(after.values()):
        return "unknown"
    if before != after:
        # On a Mac each start gives LiteRT-LM's saved GPU program a new change time, the last of the five, also when it only reads the file.
        # The time of writing is no proof either: it can stay the same when a file is written through a map. So the log has to say it.
        if before.keys() != after.keys() or any(before[p][:4] != after[p][:4] for p in after) or not engines.all_from_saved(log):
            return "made"
    # XNNPack names the file it loaded. Other caches have no such message.
    if "xnnpack weight cache" in log.lower() or any(p.suffix.lower() == ".xnnpack_cache" for p in after):
        from scripts.cpu_weights import evidence
        before, after = ({p: v for p, v in files.items() if p.suffix.lower() == ".xnnpack_cache"} for files in (before, after))
        if evidence(before, after, log) != "loaded":
            return "unknown"
    return "read" if after else "none"


def cannot_load(entry, spec, folder, tag, done, log, record):
    """In one sentence what the program says of a model that it cannot load, with the version of the package that loads it. None for every other end.
    log: what it wrote to stderr, without replies. A program that gave a reply or a number has loaded the model, whatever it says then."""
    if "cannot_load" not in entry or not done.exit or done.killed or record["reply"]: return None
    if any(p.get("reply") or p["values"].keys() & {"prefill_tps", "decode_tps", "ttft_ms"} for p in record["passes"]): return None
    said = re.search(entry["cannot_load"], log.decode("utf-8", "replace"))
    if not said: return None
    name, version = entry["id"], tag
    with contextlib.suppress(OSError, ValueError):
        if len(packages := engines.packages(spec)) > 1: name, version = packages[-1], releases.installed(spec, folder)[packages[-1]] or tag
    return f"{' '.join(filter(None, (name, version)))} cannot load this model: {' '.join(said[0].split()).rstrip('.')}."


def complete(record, task):
    """A single good reply can leave the launch unbroken even when another reply failed."""
    needed = required_numbers(task)
    return not record["broken"] and all(
        p["counts"] is True and all(plan.valid_number(p, name) for name in needed)
        for p in record["passes"] if p.get("wanted", True))


def preparation(q, entry, start, event, check=None):
    """Report a short start separately from the launch whose numbers count, and return what is wrong with it and its messages. check says what is wrong with one that has to come before every launch."""
    began = now()
    try:
        with sign_of_life():
            done = start()
    except (OSError, ValueError) as error:
        if not check: raise
        code, problem, err = -1, f"could not run ({error})", b""
    else:
        code, err = done.exit, done.err
        try:
            problem = (f"was stopped after {done.ended - done.started:.3g} seconds, its time limit" if done.killed
                       else f"ended with code {code}" if code
                       else check(done) if check
                       else f"did not say that it ran on {q['processor']}"
                       if engines.ran_on(entry, q["processor"], done.out, done.err) is False else None)
        except (ValueError, LookupError, TypeError) as error:
            if not check: raise
            problem = f"could not be read ({error})"        # the launch after it still runs, and says so
    event("prepared", began=began, exit=code, how="broken" if problem else "ok",
          **(dict(purpose="start_before") if check else {}))
    return problem, err


def previous_start(last, started, expected, mode):
    """All three places return start and end times from time.monotonic()."""
    if last is None: return {}
    ended, fields = last
    seconds = started - ended
    result = dict(started_before=dict(fields, seconds=round(seconds, 1)))
    if last is expected and 0 <= seconds <= 120:
        result["start_before"] = mode
    return result


def launch(place, doc, q, inputs, prompt_file, a, begin, get_ready, left_out=None):
    if not a.dry_run: resolve_preview(doc, q)
    lines, platform = doc["lines"], doc["platform"]
    rid, tag, cpu = q["runtime"], q["release"], q["processor"]
    task, file = lines["tasks"][q["task"]], lines["files"][q["file"]]
    entry = engines.for_row(lines, platform, q)
    if entry.get("runner"):
        raise ValueError(by_matrix(platform, entry, file, q["task"], cpu))
    if isinstance(inputs, str):
        raise ValueError(inputs)
    spec = entry["programs"][platform]
    native = task.get("family") == "native"
    if native:
        if q["settings"].get("prompt") != "text":
            task = dict(task, text="")
        elif not task["text"]:
            raise ValueError("This plan has no prompt text. Make a new plan")
    entry = engines.for_task(entry, task)
    bench = entry.get("llama_bench")
    own = not engines.COMES.intersection(spec)
    path = Path(spec["program"].replace("{release}", tag or "")).expanduser().absolute()
    if bench and not own: path = path.with_name(bench["program"])
    folder, program = path.parent, path
    tokens = min(int(task.get("tokens", 128)), 16 if a.trial else math.inf)
    replies = q.get("replies", 1)
    settings = {k: v for k, v in q["settings"].items() if k in entry.get("settings", {}) or k.isupper()}
    slots = engines.chat_places(entry, cpu, settings, replies)
    chat = None
    questions = {"prompt_file": prompt_file}
    line = lines.get("models", {}).get(q["model"], {})
    if slots:
        chat = chat_form(line, q["conditions"].get("thinking")).replace("{prompt}", task["text"])
        digest = sha256(chat.encode("utf-8")).hexdigest()
        if "chat_file" in slots:
            questions["chat_file"] = prompt_file.with_name(f"{prompt_file.stem}-{digest}.txt")
    paths = {"file": file["from"], **file.get("with", {}), **questions}
    timing = engines.launch_timing(doc, q, entry)
    keep = timing.keep
    if keep and "{cache}" not in entry["run"]:
        entry = dict(entry, run=[*entry["run"], "--cache-dir", "{cache}"])
    prepares = keep or engines.prepares(entry, cpu) or "{cache}" in entry["run"] and cpu == "cpu"
    here = not own and platform == releases.platform_here()
    if not a.dry_run:
        if not own:
            if ("built_from" in spec and not (a.runtime or a.trial or a.plan or a.again)
                    and not releases.holds(entry, spec, releases.slot(entry, tag, platform) / "program", tag)):
                raise SelectionError(f"To build this program, name --runtime {rid}")
            if entry.get("optional") and rid not in doc.get("named", ()):
                folder = releases.slot(entry, tag, platform) / "program"
            else:
                folder = releases.fetch(entry, tag, platform)
                if here and not a.trial and releases.damaged(folder): releases.fetch(entry, tag, platform)
            path = releases.program_of(entry, folder, platform)
            if bench: path = path.with_name(bench["program"])
        program_mark = None if a.trial and platform != "ios-arm64" else releases.mark(path, folder, own)
        if q.get("program_mark") and program_mark not in (None, q["program_mark"]):
            raise ValueError(f"{path} is not the program that this plan was made for. Make a new plan, without --plan and --again")
        local, info, draft, stamps = inputs
        if not fetch.same(stamps):
            raise ValueError(f"{lines['files_at'][q['file']]}: {CHANGED} Start again when nothing writes to it")
        prompt_file.write_bytes(task["text"].encode("utf-8"))
        if "chat_file" in questions:
            questions["chat_file"].write_bytes(chat.encode("utf-8"))
        prompt_mark = None if a.trial else fetch.mark_of(prompt_file)
        if platform == "ios-arm64":
            paths = place.stage(path, local, prompt_file, program_mark, a.make_room_on_iphone, place.keep_free_gb)
            program = path.name
        else:
            # Of a folder a phone gets the files that were counted and measured, and nothing that lies beside them.
            parts = {k: [f for f in stamps if Path(p) in f.parents] for k, p in local.items()}
            paths = {k: place.put(p, only=parts[k]) if parts.get(k) else place.put(p) for k, p in dict(local, **questions).items()}
            folder, program = put_program(place, folder, path, a.on, own)
        if a.on and platform != "ios-arm64":
            reserve = prepares or cpu not in entry.get("processors", {})
            paths.update({k: place.apart(paths[k], program, reserve) for k in local})
            # Only the words used in this launch tell us which helpers the phone needs.
            paths["programs"] = functools.cache(place.put)
    values = dict(paths, program=program, platform=platform, release=tag or "", tokens=tokens, replies=replies,
                  threads=q["settings"].get("threads", 1), prompt=task["text"], prompt_tokens=task.get("prompt_tokens"))
    if keep:
        # A folder for each way to run. It goes away with the set. After a start that was cut the next one gets a new folder.
        words = json.dumps([tag, q["file_mark"] or q["file"], cpu, q["task"], entry["run"], q["settings"]], sort_keys=True)
        beside = str(prompt_file.parent / sha256(words.encode()).hexdigest())
        cuts = next(n for n in itertools.count() if not Path(f"{beside}.cut{n}").exists())
        cache = values["cache"] = Path(f"{beside}-{cuts}")
        if not a.dry_run:
            fetch._room(cache, 0 if cache.exists() else info["bytes"])      # the files can be as large as the model
            cache.mkdir(exist_ok=True)
    elif "{cache}" in entry["run"]:
        key = sha256(str((tag, q["file_mark"], settings.get("prompt"))).encode()).hexdigest()
        values["cache"] = prompt_file.parent / key if cpu == "cpu" else ":nocache"
        if not a.dry_run and cpu == "cpu": values["cache"].mkdir(exist_ok=True)
    if chat is not None:
        values["chat"] = chat
    first = engines.words_of(q["settings"]["before"]) if "before" in q["settings"] else lines["machine"].get("before") or []
    # A CPU affinity command can appear in the prefix or in the engine command itself.
    place.ahead = len(first) + next((n for n, word in enumerate(engines.arguments_for(entry, cpu)) if "{program}" in word or "{python}" in word), 0)
    delay, extra = timing.requested, timing.extra
    measured = settings
    if extra:
        # Only the measured command gets the extra seconds. The recorded rest still describes the row.
        if "rest" not in entry.get("settings", {}):
            entry = dict(entry, settings={**entry.get("settings", {}), "rest": ["--rest", "{value}"]})
        measured = dict(settings, rest=timing.rest + extra)
    if bench:
        measured = {k: v for k, v in measured.items() if k != "rest"}     # --delay belongs to the decode command alone
    command, env = engines.command(entry, folder, values, measured, cpu)
    command = first + command
    if bench:
        command, decode = llama_bench.commands(command, task["prompt_tokens"], tokens, replies, platform == "android-arm64", timing.rest)
    if a.dry_run or a.trial:
        print(json.dumps(command, ensure_ascii=False), flush=True)
        if bench: print(json.dumps(decode, ensure_ascii=False), flush=True)
    if a.dry_run:
        return
    pauses = timing.pauses
    limit = (doc["limit"] or 60 + info["bytes"] / 5e7 + replies * (2 * tokens + len(task["text"]) / 20)) + pauses
    def start_program(argv, environment, seconds, counted=False):
        done = place.start(argv, environment, str(folder), seconds)
        a.last_start = done.ended, dict(runtime=rid, release=tag, file=q["file"], counted=counted)
        return done

    def short(few=None, seconds=limit - pauses):
        once, around = engines.command(entry, folder, few or engines.one_token(values), settings, cpu)
        if bench:
            once = llama_bench.prefill(once, task["prompt_tokens"], 1)
        return start_program(first + once, around, seconds)

    def too_little(done):
        """What keeps this start from standing for one of the same program with a single token."""
        if bench:
            try:
                llama_bench.samples(done, (task["prompt_tokens"], 0, 0), 1, entry["processors"][cpu]["device"])
            except ValueError as error:
                return str(error)
            return
        record = measure(entry, cpu, done, 1, [], False, question=task["text"], chat=chat, answer=False)
        reply = record["passes"][0]
        count = reply.get("reply_tokens") or 0
        if record["processor"] is None:
            return f"did not say that it ran on {cpu}"
        if not reply["counts"]:
            return f"does not count: {reply['why'].rstrip('.')}"
        if count < 1:
            return "did not say that it wrote a token"
        if count >= tokens:
            return f"wrote {count} tokens instead of one"

    mode = doc.get("start_before") if not a.trial else None
    if mode:        # A start before every launch that hangs must not take the time of a whole launch.
        prompt = len(task["text"]) / 20 + (task["prompt_tokens"] / 50 if native else 0)
        quick = min(limit - pauses, 60 + info["bytes"] / 5e7 + 2 + prompt)
    def settle():
        """Wait for the next start. One that is not counted needs little rest: the full one stands between it and the launch."""
        if mode: a.pause = min(getattr(a, "pause", 0), BRIEF)
        return wait_for(place, a)

    fresh = platform == "ios-arm64" and place.fresh and not a.trial
    if fresh: a.pause = min(getattr(a, "pause", 0), BRIEF)
    before, waits = settle()
    notes = []
    def pair(counted=False):
        runs = [start_program(command, env, limit - pauses, counted)]
        if not runs[0].exit and not runs[0].killed:
            a.pause = 0 if pauses else doc["rest"]    # --delay precedes even the first decode
            _, extra = wait_for(place, a, False)     # still the same launch
            waits.extend(extra)
            runs.append(start_program(decode, env, limit, counted))
        return runs

    if fresh:
        # Two releases in turns install the app before each launch, so this is once for an installation, not once for a set.
        # It asks for one whole reply: with a single token the app has no speed to report.
        def answer():
            try: return short(dict(values, replies=1))
            except RuntimeError as error:
                if "is warm. Let it cool." not in str(error): raise
            a.pause = doc["rest"]       # the launch before it left the phone warm, perhaps in an earlier run
            wait_for(place, a)
            return short(dict(values, replies=1))
        try:
            new = get_ready(limit - pauses, entry, answer, place.installation)
        except Exception:
            begin(limit, pauses)        # a start that fails here spends a try, like the launch it was made for
            raise
        if new:
            place.state()       # what that start left behind, or it would stand in this launch's record
            before, waits = wait_for(place, a)
        notes.append("The first reply after an install can be slow. The app was started before this launch for a reply that does not count.")
    if bench and cpu == "gpu" and platform.startswith("windows-") and not a.trial:
        def prepare_driver():
            runs = pair()
            if not runs[-1].exit and not runs[-1].killed:
                llama_bench.passes(entry, cpu, runs, task["prompt_tokens"], tokens, replies, settings.get("threads"))
            return runs[-1]
        if get_ready(limit * 2, entry, prepare_driver):
            before, waits = settle()
        notes.append("The first pair of tests builds the driver cache and does not count.")
    elif prepares and not a.trial:
        files = tuple(place.copy_of(paths[k]) for k in local) if platform == "android-arm64" else (cuts,) if keep else ()
        if get_ready(limit - pauses, entry, short, files):
            if keep: fetch._room(cache, 0)
            before, waits = settle()
        notes.append("Before the first of these launches the program was started once with this file, for one token and without a clock.")
    if delay and not extra:
        notes.append(f"This program cannot wait {delay:g} seconds between replies. It ran without the requested wait.")
    if not native and (said := read_lists.told_about_thinking(line, rid, entry.get("runtime"))) is not None and "thinking" not in q["conditions"]:
        notes.append(f'The list of models says "thinking": {json.dumps(said)}, and this program has no words for it.')
    if own and tag and "version" not in entry:
        notes.append(f"The release {tag} was given by hand. The entry of {rid} has no version to ask the program for.")
    crowded = 0
    while True:
        expected, problem = None, None
        if mode:
            problem = get_ready(quick, entry, functools.partial(short, seconds=quick), check=too_little)
            if problem: problem = f"The start before this launch {problem}."
            else: expected = a.last_start
            before, waits = wait_for(place, a)
        kept = inside(cache) if keep else None
        weights = None
        if not a.trial and rid == "litert-lm" and "cache" in values and cpu == "cpu" and platform.startswith("windows-"):
            from scripts import cpu_weights
            weights = cpu_weights.Launch(values["cache"])
        start = now()
        begin(limit, pauses)
        previous, tests, told = getattr(a, "last_start", None), None, command
        with sign_of_life():
            if bench:
                tests = pair(counted=True)
                done = tests[0]
                if len(tests) == 2:
                    done = llama_bench.together(*tests)
                    told = [*command, "&&", *decode]
            else:
                done = start_program(command, env, limit, counted=True)
        if keep and (done.exit or done.killed): Path(f"{beside}.cut{cuts}").touch()
        a.ended, a.reading, a.stopped = None, None, None
        ended = now()
        try:
            if platform == "android-arm64" and "week" in doc:
                # Keep the wait out of the launch time used to plan tomorrow.
                after, a.reading = place.after_launch()
                if a.reading:
                    a.ended = ended
                    notes.append(a.reading)
            else:
                after = place.state()
        except KeyboardInterrupt as error:
            if a.trial:
                raise
            # The launch is complete. Save it, then stop.
            after, a.ended, a.stopped = {}, ended, error
        except (RuntimeError, ValueError) as error:
            if platform != "android-arm64":
                raise
            phone.notice(f"Could not read the phone after the launch. {error}", stdout=False)
            after = {}
        record = measure(entry, cpu, done, tokens, waits + notes + [problem] * bool(problem), a.trial, changed=not fetch.same(stamps),
                         question=task["text"], chat=chat, answer=task.get("answer", True), replies=replies, rests=pauses,
                         prompt_tokens=task["prompt_tokens"] if native else None, tests=tests, threads=settings.get("threads"),
                         saved=(kept, inside(cache)) if keep else None, weights=weights, platform=platform)
        record.update(previous_start(previous, done.started, expected, mode))
        weight_state = record.pop("weight_state", None)
        # Only a successful start that built files can take the place of preparation, once per folder.
        note = None
        if record.get("kept_files") == "made":
            built = Path(f"{cache}.built")
            if not (built.exists() or a.stopped or not complete(record, task) or weights and weight_state not in ("built", "loaded")):
                built.touch()
                note = "The start before this one still built files for this model. It is left out."
        if note is None and getattr(a, "wait", 0) and not a.stopped and not record["broken"] and (crowd := too_busy(place, done)):
            # One rule for every runtime: two more tries, then the launch stays as one that does not count. --wait 0 asks for no such care.
            if a.trial: notes.append(crowd)
            elif crowded == CROWDED:
                record["broken"] = f"{crowd} So did the {CROWDED} launches before it."
                for p in record["passes"]: p.update(counts=False, why=record["broken"])
                record["crowded"] = True        # for the event: no fault of the program
            else:
                crowded += 1
                note = f"{crowd} It is left out."
        if note is None:
            break
        if left_out: left_out(start, note)
        notes.append(note)
        a.last_start = a.last_start[0], dict(a.last_start[1], counted=False)
        a.pause = doc["rest"]
        before, waits = settle()
    if doc.get("reply_wait"):
        record["reply_wait"] = extra
    elif platform == "ios-arm64":
        record["reply_wait"] = 0        # said here, because records of an earlier app, with 0.2 seconds, say nothing
    fixed = {k: v for k, v in {**entry.get("fixed", {}), **q["settings"]}.items() if k not in q["conditions"]}
    failure = None
    if weights and weight_state != "loaded":
        failure = "The program did not load an unchanged CPU weight cache."
    if entry.get("benchmark_info") and "ynnpack" in settings:
        took = re.search(rb"(?m)^(?:VERBOSE: |INFO: )?Replacing [1-9]\d*(?: out of [1-9]\d*)? node\(s\) with delegate "
                         rb"\(YNNPackDelegate\) node, yielding [1-9]\d* partitions? for subgraph \d+\b", done.out + b"\n" + done.err)
        fixed["ynnpack"] = "on" if took else "off"
        if (settings["ynnpack"] == "1") != bool(took):
            failure = "The CPU kernels did not match the YNNPACK setting."
    if failure:
        record["broken"] = record["broken"] or failure
        for p in record["passes"]: p.update(counts=False, why=record["broken"])
    if q["conditions"]["draft"]:
        draft = dict(draft or {}, mode="on", **({"most": fixed.pop("draft_most")} if "draft_most" in fixed else {}))
    # How it was measured, in words that stay the same from release to release.
    told_length = asked_context(entry, settings)
    name = "llama-bench" if bench else engines.program_name(entry, path)
    packages = engines.packages(spec)
    counted = engines.counted_by(entry, spec) or name
    way = {"runner": "next/run.py", "program": name, "release file": "a path" if own else " + ".join(releases.names_of(spec, "{release}")) if "archive" in spec else "a package",
           "prompt version": task.get("version") or "original"}
    if chat is not None:
        way["chat_mark"] = "sha256:" + digest
    if replies > 1:
        way["replies"] = entry["replies"]["anew"]
        if keep and not native:
            way["replies"] = "Each question starts a new conversation. The engine keeps its files on disk."
    if "sampler" in fixed:
        way["sampler"] = fixed["sampler"]
    if replies > 1:
        fixed.setdefault("rest", 0)
    beside = {} if done.gpu_others is None else {"gpu_others": done.gpu_others}
    if "busy" in before or "busy" in after:
        beside["machine_threads"] = os.cpu_count()      # `busy` is a share of all of them
    during = {}
    if done.clock_limit is not None:
        before["clock_limit"], during["clock_limit"] = done.clock_limit        # of the cores that the program could use. The wait looks at every group
    if done.busy is not None:
        during["busy"] = done.busy
        beside["machine_threads"] = os.cpu_count()
    if done.ran_on: during["cores"], during["all_cores"] = done.ran_on
    if clock := clock_range(done.clock_mhz): during["clock_mhz"] = clock
    if done.cards: during["cards"] = done.cards
    if during: beside["during"] = during
    versions = tag or ""
    if releases.android_driver(spec): versions += " " + spec["build"]
    record.update(start=start, state=dict(before=before, after=after, **beside), command=told,
                  model=q["model"], task=q["task"], prompt=task.get("version") or "original", prompt_mark=prompt_mark,
                  runtime=entry.get("runtime", rid), program=counted, program_mark=program_mark, builds=[program_mark], program_from="path" if own else "release",
                  release=tag, order=list(map(int, re.findall(r"\d+", versions))) or None,
                  release_day=datetime.fromtimestamp(path.stat().st_mtime).date().isoformat() if own else doc["days"][rid].get(tag),
                  file=info, draft=draft if q["conditions"]["draft"] else None,
                  conditions=q["conditions"], settings=fixed, way=way,
                  asked_context=told_length, context=record["context"] or told_length)     # a program may reserve more than it is asked for
    if "built_from" in spec:
        if len(packages) > 1:
            record["packages"], record["commits"] = releases.swift_installation(spec, folder)
        if platform != "ios-arm64":
            # The build and the cache check both require this target. The Mac running it may lack xcrun.
            record["MACOSX_DEPLOYMENT_TARGET"] = (spec["built_from"]["macos"] if releases.mlx_swift(spec)
                                                 else releases.macos_target(path))
        repeat = ["python3", "next/run.py", "--runtime", rid, "--release", tag, "--file", q["file"],
                  "--task", q["task"], "--processor", cpu, "--replies", str(replies)]
        facts = [f"{k}={str(v).lower() if isinstance(v,bool) else v}" for k,v in q["settings"].items() if v is not None]
        if platform == "ios-arm64": repeat += ["--on", "IPHONE"]
        if facts: repeat += ["--fact", *facts]
        record["repeat"] = repeat
    elif len(packages) > 1:
        record["packages"] = releases.installed(spec, folder)
    if here and not record["broken"]: releases.worked(folder)
    if why := cannot_load(entry, spec, folder, tag, done, engines.messages(entry, done.out, done.err, [], task["text"], chat)[1], record):
        record["cannot_load"] = why     # for the run alone: it is no field of a record
    return record, done

def column_message(column, book):
    text = "column: " + column.label
    if column.listed:
        return text
    text += ". No list has it, so it is compared with nothing."
    for k, v in column.facts.items():
        if v is None:
            return text + f" Give a value for {k} first."
        if k not in book.get("facts", {}):
            return text + f" Add the fact first: {add.ADD} fact {add.join([k])} --usual VALUE"
    args = " ".join("--fact " + add.join([f"{k}={v}"]) for k, v in column.facts.items())
    return f"{text} Give it a line: {add.ADD} column {json.dumps(column.label, ensure_ascii=False)} {args}"

def until(limit):
    return f"{math.ceil(limit / 60)} minutes" if limit > 60 else f"{limit:g} seconds"

def processor_of(q):
    build = q["settings"].get("build")
    return q["processor"] + (f" ({build})" if build else "")

def again_line(book, row):
    """One line that measures a row of the page again, or None where this program cannot make the same kind of number.
    row: the kind of its machine, its processor, model, task and conditions."""
    said = {k: v for k, v in row["conditions"].items() if (k, v) != ("context", "usual")}
    role = said.pop("reply", "later")
    if elsewhere(book.get("tasks", {}).get(row["task"], {})):
        return None
    asked = [engines.on(e, platform, build) for e in book.get("runtimes", {}).values() if e.get("run")
             for platform in e.get("programs", {}) if KINDS.get(platform.split("-")[0]) == row["kind"]
             for cpu, build in engines.ways(e, platform) if cpu == row["processor"]]
    kinds = {kind for e in asked for kind in e["kinds"]}
    by_files, fit = fitting([f for f in book.get("files", {}).values() if f["model"] == row["model"] and f["kind"] in kinds], said)
    asked = [e for e in asked if any(engines.accepts(e, f) for f in fit)]
    able = dict.fromkeys(e["id"] for e in asked if said.keys() - by_files <= e.get("settings", {}).keys()
                         and role in reply_roles(e, 2))
    if role != "first" or any(e.get("warm_up") for e in asked):
        said["reply"] = role
    if not able or None in said.values():
        return None
    facts = [f"{k}={str(said[k]).lower() if isinstance(said[k], bool) else said[k]}" for k in dict.fromkeys([*book.get("facts", {}), *sorted(said)]) if k in said]
    args = ["--on", "SERIAL"] if row["kind"] == "Android" else ["--on", "IPHONE"] if row["kind"] == "iPhone" else []
    if len(able) < len({e["id"] for e in asked}):
        args.extend(["--runtime", *able])
    if role == "later" and book.get("machines", {}).get(row.get("machine"), {}).get("replies") == 1:
        args.extend(["--replies", "2"])
    args.extend(["--model", row["model"], "--processor", row["processor"], "--task", row["task"]])
    return "python3 next/run.py " + add.join(args + (["--fact", *facts] if facts else []))

@contextlib.contextmanager
def sign_of_life():
    """One line every minute while a program runs. A silent launch looks like one that hangs."""
    over = threading.Event()
    def tell():
        for minutes in itertools.count(1):
            if over.wait(MINUTE):
                return
            say(f"  still running after {minutes} min")
    teller = threading.Thread(target=tell, daemon=True)
    teller.start()
    try:
        yield
    finally:
        over.set()
        teller.join()

def speeds(q, records, empty):
    # Each launch has one vote, even when some of its replies failed.
    first, later = [], []
    for record in records:
        rates = [p["values"]["decode_tps"]["v"] if p["counts"] and "decode_tps" in p["values"] else None
                 for p in record["passes"]]
        if rates[0]:
            first.append(rates[0])
        if rest := list(filter(None, rates[1:])):
            later.append(median(rest))
    if q.get("replies", 1) == 1:
        return f"{median(first):g} tokens/s" if first else empty
    speed = f"{median(later):.1f} tokens/s" if later else "no later speed"
    return speed + (f", first reply {median(first):.1f}" if first else ", no first speed")

def summary(folder, doc, state):
    for row in doc["rows"]:
        q, result = row["asked"], state["rows"][row["id"]]
        paths = (folder / f"{launch['at']:04d}.json" for launch in row["launches"])
        records = (json.loads(path.read_text(encoding="utf-8")) for path in paths if path.exists())
        print(q["runtime"], q["release"] or "-", q["file"], processor_of(q), f"{q['task']}: {speeds(q, records, 'no speed')}, {result['good']} of {result['asked']} replies good"
              + ("" if result["state"] == "whole" else ": " + result["why"]))
    at, here = folder.parent.absolute(), Path.cwd()
    print("Make the table: python3 next/make.py", add.join(["--records", (at.relative_to(here) if here in at.parents else at).as_posix(), "--out", "mine/page"]))

def preparation_error(err, paths, serial, platform):
    """Keep the last nonempty line only if the entire line can be published."""
    if platform == "ios-arm64" or not err: return ""
    last = next((s.strip() for s in reversed(err.decode("utf-8", "replace").splitlines()) if s.strip()), "")
    if not last: return ""
    try:
        from next.tools import night
        line = no_places(last, paths)
        node = night.platform.node().split(".")[0]
        names = [*places.local_names(), node, serial, str(Path.home())]
        if any(s and s.casefold() in line.casefold() for s in names): return ""
        # Even a machine name shared with a model was checked above.
        if any(rx.search(line) for _, rx in night.checks([node])): return ""
        if re.search(r"(?i)https?://|\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:[a-f\d]{0,4}:){3,}[a-f\d:]+|::[a-f\d]", line): return ""
        return line[-300:]
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""       # A missing privacy check leaves the original explanation alone.

def execute(a, place, installed=None):
    facts, book = place.facts(), read_lists.read()
    a.to_install, a.installed = {}, installed or {}
    for note in itertools.chain(book.faults, read_lists.mine_notes(book)):
        say(note)
    folder, doc = (ready_plan(a, facts, place.platform, book) if a.again or a.plan
                   else make_plan(a, facts, place.platform, book))
    if doc is None:
        return 0
    if a.plan_only:
        print(json.dumps(for_others(doc), ensure_ascii=False))
        return 0
    if not a.dry_run and place.platform.startswith("linux-") and (part := places.share()) is not None and part < 1:
        raise SelectionError(f"This container or service gets the time of {part:g} of a core, so a speed would be that of its limit. Give it whole cores")
    lines = doc["lines"]
    files, sizes, missing, details, columns = {}, {}, {}, {}, {}
    paths = handed_over(lines)
    chip = lines["machine"].get("chip") or facts.get("chip")
    off = {}        # what a plan asks for in vain: {launch: (row, code, sentence, whether it can never run here)}
    for row in doc["rows"]:
        q = row["asked"]
        unsettled = None
        if not a.dry_run and (a.again or a.plan):
            try:
                resolve_preview(doc, q)
            except (ValueError, OSError) as error:
                if fetch.shortage(error): raise
                unsettled = "unavailable", f"{lines['runtimes_at'][q['runtime']]}: {q['runtime']}: {error}", False
        rid, key, build = q["runtime"], q["file"], q["settings"].get("build")
        entry = lines["runtimes"][rid]
        there, why = on_this_chip(entry, place.platform, build, q["processor"], chip)
        entry = engines.for_row(lines, place.platform, q)
        left = None if there else ("chip", why, True)
        if (a.plan or a.again) and (why := saved_problem(doc, book, q)):
            left = "unavailable", f"{key}: {why}", False
        elif there and (why := kind_unsaid(lines["files_at"][key], entry, q["settings"], q["conditions"].get("draft"))):
            left = "draft_kind", why, False
        elif there and (a.plan or a.again) and not entry.get("runner") and (why := unread(entry, q["task"], row["wants"]["numbers"], q.get("replies", 1))):
            left = "numbers", f"{lines['runtimes_at'][rid]}: {why}", True
        left = unsettled or left
        if not (left or a.dry_run or entry.get("runner")):
            try:
                where = f"{lines['runtimes_at'][rid]}: {rid}"
                program = {} if entry.get("optional") and rid not in doc.get("named", ()) else costs(
                    releases.needed(entry, q["release"], place.platform), sizes, a.download)
                if key not in files:
                    where = f"{lines['files_at'][key]}: {key}"
                    file = fetch.planned(lines["files"][key], q["file_mark"])
                    missing.update(costs(fetch.needed(file, details), sizes, a.download))
                    files[key] = file
                missing.update(program)
            except (ValueError, OSError) as error:
                if fetch.shortage(error): raise
                left = "unavailable", f"{where}: {error}", False
        if left:
            off.update({l["id"]: (row["id"], *left) for l in row["launches"]})
            continue
        columns[row["launches"][-1]["at"]] = [read_lists.column_of(book, dict(q["conditions"], reply=role), rid, doc["machine"]) for role in roles_in(entry, q)]
    def launches():
        return [(l["at"], l["id"], r["asked"]) for r in doc["rows"] for l in r["launches"]]
    todo = launches()
    if off: say("\n".join(dict.fromkeys(why for _, _, why, _ in off.values())))
    if todo and len(off) == len(todo) and not (a.again or a.plan) and all(what != "unavailable" for _, what, *_ in off.values()):
        return 2
    budget = None if a.download == math.inf else fetch.Allowance(a.download, sizes)
    if not a.dry_run:
        todo.sort()
        size, unsaid = sum(missing.values()), sum(type(sizes[path]) is not int for path in missing)
        say(f"To fetch: {len(missing) - unsaid} files, {size / 1e9:g} GB" + (f", plus {unsaid} with unknown size" if unsaid else ""))
        if budget and (size > budget.left or unsaid and not a.download):
            raise SelectionError(f"That is more than {a.download:g} GB. Name a --model or a --file, or allow it with --download {max(1, math.ceil(size / 1e9))}")
    # Only try pip once the known downloads fit. An older release can have different defaults.
    changed = False
    for rid, (entry, choices) in a.to_install.items():
        if not any(q["runtime"] == rid and q["release"] == choices[0].name and key not in off for _, key, q in todo):
            continue
        try: a.installed[rid] = releases.first_usable(entry, choices, place.platform, say)[0]
        except (ValueError, OSError) as error: a.installed[rid] = error
        changed |= a.installed[rid] != choices[0]
    if changed: return execute(a, place, a.installed)
    persistent, finished = False, 0
    script = Path(__file__).resolve()
    script = script.relative_to(Path.cwd()) if Path.cwd() in script.parents else script
    folder = folder.relative_to(Path.cwd()) if Path.cwd() in folder.parents else folder
    retry = "Measure what is owed: python3 " + add.join([script.as_posix(), "--again", str(folder)])
    if a.on:
        retry += " --on " + add.join([a.on])
    if a.download != DOWNLOAD:
        retry += f" --download {a.download:g}"

    def event(what, at=None, **fields):
        if persistent:
            if place.platform == "ios-arm64" and fields.get("code") == "unavailable":
                # Signing and device errors can name people. Only the terminal gets the details.
                fields["why"] = "Could not start the iPhone run. See the message on the Mac."
            told(plan.append(folder, dict(what=what, at=at or now(), **no_places(fields, paths))))

    # The phone names a release by the whole upload, including files outside the program mark.
    @functools.lru_cache(None)
    def phone_program(rid, tag, build):
        entry = engines.on(lines["runtimes"][rid], place.platform, build)
        spec = entry["programs"][place.platform]
        path = Path(spec["program"].replace("{release}", tag or "")).expanduser()
        if not engines.COMES.intersection(spec):
            return "sha256:" + phone.digest(path)
        folder = path.parent if path.is_absolute() else releases.slot(entry, tag, place.platform) / "program"
        if folder.is_dir():
            return "sha256:" + phone.program_files(folder)[2]

    pause = doc["rest"] = rest(place.platform, doc.get("rest", a.rest))
    if a.on and not a.trial:
        a.pause = pause         # its files are read or written right before the first launch
    how, code, busy = "stopped", int(a.omitted), 0
    silent = False
    space = None
    token = fetch.allowance.set(budget)
    temporary = fetch.sitting.set(None)
    try:
        try:
            inputs = {} if a.dry_run else prepare(lines, todo, files, details, place.platform)
            if not (a.dry_run or a.again or "week" in doc) and check_passes(doc, off, a.fact):
                todo = sorted(launches())
        except NoSuchReply:     # as when the program was here before the plan: no folder of results
            persistent = None
            raise
        finally:
            if not (a.dry_run or a.trial or persistent is None):
                told(plan.make(folder, for_others(doc)))
                persistent = True
        ready, a.last_start, loaded = {}, None, set()
        with passing(a.dry_run) as tmp:
            fetch.sitting.set(Path(tmp))
            # Downloads are finished. Check all folders together before even the first program starts.
            if not a.dry_run:
                def weight(key):
                    return inputs[key][1]["bytes"] if isinstance(inputs.get(key), tuple) else 0
                if kept := kept_space(doc, weight, off):
                    fetch._room(Path(tmp) / "sitting", kept)
            for n, (at, key, q) in enumerate(todo):
                prefix = f"{at} of {len(todo)}  {q['runtime']}  {q['file']}  {processor_of(q)}  "
                if key in off:
                    row, what, why, never = off[key]
                    event("left-out", launch=key, code=what, why=why, never=never)
                    code = 1
                    continue
                def begin(limit, pauses):
                    event("began", launch=key)
                    say(prefix + "started, at most " + until(limit) + (f", including {pauses:g} seconds of rest between replies" if pauses else ""))
                def left_out(start, why):
                    event("prepared", launch=key, began=start, exit=0, how="ok", why=why)
                    say(prefix + why)
                def removed(digest, size):
                    event("removed", launch=key, digest=digest, bytes=size)
                    say(f"Removed from the iPhone: {place.known.get(digest, digest)}, {size} bytes")      # its name is for this computer's own log alone
                detail = ""
                def get_ready(limit, entry, start, files=(), check=None):
                    """Once in a set for each file, program and way to run it, or with check before every launch. It is no launch: nothing of it is a number."""
                    nonlocal detail
                    report = functools.partial(event, launch=key)
                    if check:
                        say(prefix + "one short start before measurement, at most " + until(limit))
                        issue, _ = preparation(q, entry, start, report, check)
                        a.pause = pause
                        return issue
                    what = (q["file"], q["runtime"], q["release"], q["processor"], tuple(entry["run"]), json.dumps(q["settings"], sort_keys=True),
                            q["task"] if doc.get("keep_litert") and "--cache-dir" in entry["run"] else None)
                    previous, problem, detail = ready.get(what, (None, None, ""))
                    if new := files != previous:
                        say(prefix + "gets ready once, at most " + until(limit))
                        problem, err = preparation(q, entry, start, report)
                        a.pause = pause
                        detail = preparation_error(err, paths, a.on, place.platform) if problem else ""
                        ready[what] = files, problem, detail
                    if problem:
                        raise ValueError(f"The start that gets this program ready {problem}")
                    return new
                try:
                    question = Path(tmp) / ("question-%d.txt" % (list(doc["lines"]["tasks"]).index(q["task"]) + 1))       # one file for all its launches
                    place.processor = q["processor"]
                    if place.platform == "ios-arm64":
                        if a.make_room_on_iphone: place.on_removed = removed
                        # An order can be older than the list. What stays free on the phone today is for the list to say.
                        # The line of then can have had this phone among its other names; the phone can have a line of its own by now.
                        own = read_lists.machine_id(book, facts.get("machine"))
                        known = own in book["machines"] and facts.get("machine") in doc["lines"]["machine"].get("also", ())
                        place.keep_free_gb = machine_of(book, own if known else doc["machine"]).get("keep_free_gb")
                    if place.platform == "android-arm64" and not a.dry_run:
                        later = [r for _, launch_id, r in todo[n + 1:] if launch_id not in off]
                        marks = {r.get(k) for r in later for k in ("file_mark", "prompt_mark")}
                        for r in later:
                            with contextlib.suppress(OSError, ValueError, KeyError):
                                marks.add(phone_program(r["runtime"], r["release"], r["settings"].get("build")))
                        marks.update(info["mark"] for r in later if isinstance(item := inputs.get(r["file"]), tuple)
                                     for info in item[1:3] if info)
                        place.later = {mark[7:23] for mark in marks if mark and mark.startswith("sha256:")}
                    result = launch(place, doc, q, inputs.get(q["file"]), question, a, begin, get_ready, left_out)
                except (OSError, ValueError, KeyError, re.error, phone.Refused) as error:
                    if fetch.shortage(error): raise
                    if place.platform == "android-arm64" and not a.dry_run:
                        place.left_out()
                        if not a.trial:
                            a.pause = pause     # the rest before this launch was used up, and the next one copies its files
                    where = doc["lines"]["runtimes_at"][q["runtime"]]
                    why = str(error) if re.search(r":\d+:", str(error)) else f"{where}: {error}. Try --try {q['runtime']}"
                    if detail: why += "\n" + detail
                    never = str(error).startswith("measured by")
                    if isinstance(error, (phone.NoRoom, phone.Refused)):
                        a.omitted = True
                        if isinstance(error, phone.Refused):
                            why, never = error.reason, True
                        elif not phone.nightly():
                            why = f"{q['model']} ({q['file']}, {q['runtime']}, {q['processor']}, {q['task']}) {error}"
                        else:
                            size = inputs[q["file"]][1]["bytes"]
                            why = f"{q['model']} ({q['file']}, {size} bytes): {why}"
                            never = "week" in doc     # A person can retry after freeing space. A weekly order must end.
                        row = next(r for r in doc["rows"] if r["asked"] is q)
                        off.update({l["id"]: (row["id"], "unavailable", why, never) for l in row["launches"]})
                    event("left-out", launch=key, code="unavailable", why=why, never=never)
                    say(prefix + why)
                    code = 1
                    continue
                if a.dry_run:
                    for column in columns.get(at, []):
                        print(column_message(column, book))
                    continue
                record, done = result
                a.pause, state, crowd = pause, record["state"], record.pop("crowded", False)
                of = lambda asked: (asked["runtime"], asked["release"], asked["file"])
                cannot = record.pop("cannot_load", None)
                if any(p["counts"] for p in record["passes"]): loaded.add(of(q))
                if of(q) in loaded: cannot = None       # it did load the model before: this is another fault
                if cannot:
                    # Nothing else of this file can run with this release, whatever the question is. What is left of it is not started.
                    record["broken"] = cannot
                    for p in record["passes"]: p["why"] = cannot
                    alike = [row for row in doc["rows"] if of(row["asked"]) == of(q)]
                    off.update({l["id"]: (row["id"], "cannot_load", cannot, True) for row in alike for l in row["launches"]})
                    if "week" not in doc: a.omitted = True      # a night goes on and names it. A person is told by the exit code too
                busy += any(state[k].get("others") for k in ("before", "after"))
                places.forget(place, a.waited, state["after"])
                if done.samples and (steady := next((p["values"]["memory_steady_mb"] for p in reversed(record["passes"]) if "memory_steady_mb" in p["values"]), None)):
                    for one in record["passes"]: one["values"]["memory_steady_mb"] = steady
                if done.cores: record["settings"]["cores"] = done.cores
                if done.note: record["notes"].append(done.note)
                speed = speeds(q, [record], "No decode speed.")
                # A trial asks for a few tokens only: too few to say more of its reply. And some tasks want no answer.
                task = doc["lines"]["tasks"][q["task"]]
                beside = []
                if not a.trial and task.get("answer", True):
                    beside = [remark(p.get("reply", record["reply"]) or "", task.get("says")) for p in record["passes"] if p["counts"]]
                stem = f"{at:04d}"
                words = "" if a.trial else f" Its words: {folder / stem}.err.txt and .out.txt"
                say(prefix + (record["broken"] + words if record["broken"] else ", ".join(dict.fromkeys(filter(None, [speed, *beside])))))
                if a.trial:
                    for note in filter(None, record["notes"] + [record["broken"]]):
                        print(note)
                    wants = doc["rows"][0]["wants"]["numbers"]
                    return int(a.omitted or bool(record["broken"]) or any(k not in record["passes"][-1]["values"] for k in wants))
                record.update(form=1, id=doc["sitting"] + "/" + stem, set=doc["sitting"], launch=key,
                              machine=doc["machine"], maker_name=facts.get("machine"), unit=doc["unit"],
                              chip=chip, system=facts.get("system"), kind=KINDS.get(place.platform.split("-")[0]), purpose="cell")
                if match := read_lists.package_release(book, record):
                    record["order"] = match["order"]
                record["way"]["system"] = record["system"]
                path = folder / (stem + ".json")
                save_record(path, record, done, a.on, paths)
                event("ended", at=a.ended, launch=key, exit=done.exit,
                      how="cannot_load" if cannot else "crowded" if crowd else "broken" if record["broken"] else "ok",
                      records=[path.name], **(dict(why=cannot or a.reading) if cannot or a.reading else {}))
                finished += 1
                if a.stopped:
                    raise a.stopped
                if a.reading == phone.SILENT:
                    silent = True
                    if n + 1 == len(todo): how = "done"
                    return 1
        how = "done"
    except (OSError, fetch.NoRoom) as error:
        space = fetch.shortage(error)
        if not space: raise
        say(space)
        return 1
    except RuntimeError as error:
        if not getattr(error, "retry", True): retry = ""
        raise
    finally:
        fetch.sitting.reset(temporary)
        fetch.allowance.reset(token)
        if how == "done":
            event("closed", how=how, busy_timeout=a.wait == WAIT and a.waited.get("busy_timeout", False))
        elif space:
            event("closed", how=how, space=True, why=space)
        else:
            event("closed", how=how, **(dict(why=phone.SILENT) if silent else {}))
        if place.platform == "ios-arm64" and getattr(place, "removed", 0):
            say(f"iPhone removed {place.removed} {'file' if place.removed == 1 else 'files'} ({place.removed_bytes} bytes)")
        if silent:
            say(phone.SILENT)
        elif persistent and how == "stopped":
            say(f"Stopped. {finished} of {len(todo)} launches are in {folder}. {retry}".rstrip())
    if not persistent:
        return code
    for column in {c.id: c for some in columns.values() for c in some if not c.listed}.values():
        say(column_message(column, book))
    state = told(plan.state(folder))
    # What can never run here is owed to nobody. A file that nobody described is owed, but the same plan would leave it out again.
    incomplete = {key for key, r in state["rows"].items() if r["state"] != "whole"} - {row for row, *_, never in off.values() if never}
    if incomplete - {row for row, *_ in off.values()} and any(d["state"] == "owed" for d in told(plan.owed(doc, [folder])).values()):
        say(retry)
    summary(folder, doc, state)
    if busy:
        args = ["--plan", str(folder / "plan.json"), *(["--on", a.on] if a.on else [])] if a.again else a.words
        print(f"Other programs kept the machine busy before or after {busy} of {finished} launches. Measure again with python3 " + add.join([script.as_posix(), *args]))
    return int(a.omitted or bool(incomplete))

def is_rest(value):
    return type(value) in (int, float) and 0 <= value <= 86400

def rest(platform, option=None, machine=None):
    seconds = 120 if platform.startswith(("android-", "ios-")) else 0 if platform.startswith("linux-") else 30
    value = option if option is not None else (machine or {}).get("rest", seconds)
    if not is_rest(value): raise ValueError("Invalid rest. Give seconds, at most a day, for example --rest 30")
    return value

def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False, usage="python3 next/run.py [options]", description=__doc__,
                                     epilog="Example: python3 next/run.py --file example --processor cpu --dry-run")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--again", type=Path, metavar="FOLDER", help="repeat owed groups in full in a new sibling of this results folder")
    mode.add_argument("--plan", type=Path, metavar="FILE", help="run a saved plan JSON file in a new set instead of planning from lists")
    mode.add_argument("--try", dest="trial", metavar="ENGINE", help="one short launch, show readings and save nothing")
    parser.add_argument("--machine", help="machine id (default: match the maker's name)")
    parser.add_argument("--on", metavar="SERIAL", help="phone serial (default: this computer)")
    parser.add_argument("--make-room-on-iphone", action="store_true", help="only for an iPhone plan started by the nightly clock")
    for key, help_text in dict(model="model ids (default: all)", runtime="engine ids (default: all)", file="file ids (default: first per kind, width and companion)",
                               processor="processor names (default: all supported)", task="task ids (default: all)",
                               fact="NAME=VALUE conditions (default: usual values)", release="release tags (default: newest)",
                               name="words for the result folder (default: time for a fresh run)").items():
        parser.add_argument("--" + key, action="extend", nargs="+", default=[], help=help_text)
    parser.add_argument("--replies", type=int, metavar="N", help="replies per start where supported (default: machine choice, else 5 on a computer or 2 on a phone)")
    parser.add_argument("--launches", type=int, help="starts per row (default: machine choice or 3)")
    parser.add_argument("--wait", type=float, metavar="MINUTES", help="wait for heat or work in minutes (default: 5, 0 starts at once)")
    parser.add_argument("--rest", type=float, metavar="SECONDS", help="rest between launches (default: phone 120, Mac and Windows 30, Linux 0)")
    parser.add_argument("--limit", type=float, metavar="SECONDS", help="stop each launch after this many seconds (default: from file and task sizes)")
    parser.add_argument("--download", type=float, default=DOWNLOAD, metavar="GB", help="fetch at most this much (default: 100). Use inf for no limit, also for files of unknown size")
    parser.add_argument("--into", type=Path, metavar="FOLDER", help="parent of new result sets (default: mine/results, ignored with --again)")
    parser.add_argument("--all-files", action="store_true", help="take every copy, not only the first of each width")
    parser.add_argument("--dry-run", action="store_true", help="show commands and columns without launching")
    parser.add_argument("--plan-only", action="store_true", help="print the plan as JSON without measuring")
    parser.add_argument("--installed-only", action="store_true", help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    if a.make_room_on_iphone and not (a.on and a.plan and os.getenv("BENCH_WEEK_RUN")):
        parser.error("Use --make-room-on-iphone with clock.py on")
    a.words, a.waited, a.omitted = sys.argv[1:] if argv is None else argv, {}, False
    if a.replies is not None and a.replies < 1:
        parser.error("run.py:1: --replies must be positive. Try --replies 2")
    if (a.launches is not None and a.launches < 1 or a.wait is not None and not 0 <= a.wait < math.inf or not a.download >= 0
            or a.rest is not None and not is_rest(a.rest) or a.limit is not None and not 0 < a.limit < math.inf):
        parser.error("run.py:1: invalid number. Try --launches 3 --wait 5 --rest 30 --limit 60")
    place = Here()
    try:
        if (mine := os.getenv("BENCH_MINE")) is not None and not Path(mine).is_dir():
            raise SelectionError(f"BENCH_MINE {mine} is not a folder. Set it to your lists folder.")
        if a.into and not (a.again or a.dry_run) and a.into.exists() and not a.into.is_dir():
            raise SelectionError(f"--into {a.into} needs a folder. Check the path.")
        a.into = a.into or Path("mine/results")
        if a.on:
            import iphone
            if a.dry_run:
                place.platform = iphone.PLATFORM if iphone.looks_like_iphone(a.on) else "android-arm64"
        with releases.one_run(), hold(None if a.dry_run or a.plan_only else a.on or "here"):
            try:
                if a.on and not a.dry_run:
                    place = iphone.phone(a.on, a.plan_only)
                return execute(a, place)
            finally:
                place.release()
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, ImportError, RuntimeError) as error:
        message = str(error)
        if not isinstance(error, (read_lists.BrokenList, SelectionError)) and not re.search(r":\d+\b", message):
            message = f"run.py:1: {error}. Try python3 next/run.py --help"
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
