#!/usr/bin/env python3
"""Count right answers for one model or fill the gaps beside the speeds on the results page."""
import argparse
from collections import Counter
import concurrent.futures
import contextlib
import http.client
import importlib.util
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time

import answer_check
import answer_plans
import bench_common
import compare
import compare_screen
import measured_files
import model_bits
import model_files
import model_list
import public_files
import right_answers
import school_maths as maths

sys.path.insert(0, str(Path(__file__).resolve().parent / "history_page"))
import asked
import names


def selected(args):
    _, model, known = compare.resolve_model(args.model)
    if said := asked.not_asked(model["name"]):
        raise ValueError(f"{model['name']} is {said['why']}. {said['says']} ({said['page']}). The list of such models is {right_answers.NOT_ASKED}")
    platform = "mac" if args.device == compare.DEVICE else args.device
    files = compare.select_files(model, known, args.set, {}, platform)
    if platform == "mac":
        extra, _ = compare.compare_extra.select(model, known, args.set, {}, files, compare.size_limit(None, None))
        files += extra
    return [dict(f, model=model["name"]) for f in files
            if not args.runtime or f["runtime"] in args.runtime]


def page_lines(results=None):
    import records
    import standings
    folder = records.read(results or compare.ROOT / "results")
    # The Linux queue gets a summary and the new week, without the older raw folders.
    absent = None if results else bench_common.left_out_records(records.ROOT)
    if (results or absent) and records.add_from_summary(folder, absent) is None:
        raise ValueError(f"no summary of the missing records here: {bench_common.GET_ALL_RECORDS}")
    lines = standings.build_lines(folder)
    last, _, _ = standings.last_run(folder, lines)
    standings.mark_standing(lines)
    standings.mark_newest(lines, last)
    yield from table_lines(standings.build_rows(lines, last), standings.build_pairs(lines, last))


def table_lines(*tables):
    """The numbers in front, then each file that waits for its right answers and the MLX file it is held against."""
    import standings
    for row in itertools.chain.from_iterable(rows for table in tables for rows in table.values()):
        if shown := standings.now(row):
            yield from shown["cells"].values()
        for *pair, questions in waiting_files(row):
            yield from (dict(line, waits=questions) for line in pair if questions)


def waiting_files(row):
    """[(a file that cannot lead by its right answers yet, the MLX file it is held against, how many questions both need)] of one row of the tables:
    all of them where MLX's file has too few right of the first 300, and 0 where it has too few of all."""
    import render_leaderboard as judge
    waits_for = judge.NOT_COUNTED, judge.TOO_FEW
    held = [line for waits in row["waiting"].values() for line, *_, why in waits if why in waits_for]
    # Where none of a runtime's files can lead, none of them is named as faster than the one in front.
    for line in (*row["cells"].values(), *row["older"]):
        point = (line["stands"] or line)["current"]
        if line["runtime"] not in row["eligible"] and point["decode_tps"] and judge.by_number(point["engine"]) \
                and judge._lighter_file(line["arm"], point["a"], judge.size_class(point["a"])) in waits_for \
                and not judge._file_reasons(row["platform"], row["task"], line["arm"], {0: point["a"]}, ())[0]:
            held.append(line["stands"] or line)
    found = []
    for line in held:
        a = line["current"]["a"]
        _, sha, repo, revision = mlx = judge.mlx_file(a, judge.size_class(a))
        count = judge.mlx_count(mlx)
        questions = maths.COUNT if not count or count["right"][:maths.COUNT].count("1") >= right_answers.FEW else \
            maths.ALL if not right_answers.is_full(count) or count["right"].count("1") >= right_answers.FEW else 0
        found.append((line, dict(line, arm="mlx-swift", repo=repo, file=revision, current=dict(line["current"], sha256=sha, rows=[])), questions))
    return found


def stored_sizes():
    data = json.loads(Path(bench_common.ARTIFACT_BYTES_JSON).read_text())
    entries = data["artifacts"] + data["contents"] + list(measured_files.load_record().values())
    return {f["sha256"]: f["bytes"] for f in entries if f.get("sha256") and f.get("bytes")}


def older_file(line, runtime, sha, sizes):
    """Some speeds are for a public revision that has left the weekly list."""
    pin = public_files.load(public_files.TABLE)[0].get(sha)
    if not pin or pin["grade"] != "1" or runtime not in ("llama.cpp", "litert-lm"):
        return None
    point = line["current"]
    size = sizes.get(sha) or bench_common.size_by_sha256(sha)
    if not size:
        size = next((int(r["model_bytes"]) for r in point["rows"] if r.get("model_bytes")), None)
    if not size:
        entry = bench_common.artifact_entry(line["arm"], point["model_id"], line["platform"], line["file"],
                                            point["captured"], sha256=sha)
        size = entry and entry.get("bytes")
    if not size and names.model_size(line["model"]) >= 1e9:
        return None
    return dict(runtime=runtime, sha256=sha, repo=pin["repository"], file=pin["file"], revision=pin["revision"],
                shards=1, suffix="__" + sha[:12], approximate=not size, bytes=size or int(names.model_size(line["model"]) * 1e9))


def on_main(repo):
    """{file: sha256} that a repository of the Hub gives within QUICK seconds, or None where it does not show that."""
    try:
        return {name: str(f["sha256"]) for name, f in model_bits.hub_files(repo, patient=False)[1].items()}
    except OSError as exc:
        if not model_bits.lasting(exc):
            raise       # the Hub or the network, not this repository
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def replaced(files):
    """The contents that their repository has replaced or removed since: who fetches the file today gets another one. MLX folders are not looked at."""
    files = [f for f in files if f["runtime"] in ("llama.cpp", "litert-lm")]
    silent = threading.Event()

    def ask(repo):
        if silent.is_set():
            return None
        try:
            return on_main(repo)
        except (OSError, http.client.HTTPException):
            silent.set()        # an order is not worth waiting for every repository in turn

    repos = sorted({f["repo"] for f in files})
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        today = dict(zip(repos, pool.map(ask, repos)))
    out = set()
    for f in files:
        there = today[f["repo"]]
        if there is None or f["sha256"] in there.values():
            continue
        try:
            parts = {Path(name).name: there[name] for name in model_bits.shard_names(f["file"], there)}
        except (KeyError, ValueError):
            out.add(f["sha256"])        # the file is gone, or a part of it
            continue
        # A repository that asks for a login shows no sums.
        if all(re.fullmatch("[0-9a-f]{64}", sha) for sha in parts.values()) and model_bits.content_key(parts) != f["sha256"]:
            out.add(f["sha256"])
    return out


def content_of(f):
    """(runtime, content) of a file of the model list, as contents() has it for a speed."""
    return f["runtime"], model_list.mlx_content(f["repo"], f["sha256"], f.get("revision", "")) if f["runtime"] == "mlx-swift" else f["sha256"]


def contents(line):
    """{(runtime, content): sha256} of the files that a speed ran."""
    rt, found = asked._runtime(line), {}
    for sha in sorted(asked.contents_of(line)):
        content = asked.content_key(line, sha)
        found.setdefault((rt, content) if content is not None else (rt, line["repo"].lower(), sha), sha)
    return found


def counted(line, questions):
    """Has the file of a speed a count of that many questions?"""
    count = asked.count(line)
    return bool(count) and (questions == maths.COUNT or asked.is_full(count["record"]))


def missing(lines, models, include_counted=False, questions=maths.COUNT, ask_hub=True):
    """(the files to count, is a count missing at all). First each file that waits and the MLX file it is held against (table_lines), the smaller model first.
    Then the others: the one whose count fills the most cells of the page, of equal ones the smaller file. The runtime does not matter. With ask_hub the files that
    their repositories have replaced since come after all of these.
    A file with "questions" needs that many, whatever the others are asked. No file of a model in models/not-asked.tsv is among them."""
    by_content = {key: f for model in models for f in model["files"] if (key := content_of(f))[1] is not None}
    files, sizes = {}, stored_sizes()
    waits, cells = {}, Counter()
    unavailable, not_asked = set(), {}
    for line in lines:
        if not line["current"]["decode_tps"]:
            continue
        rt = asked._runtime(line)
        if asked.not_asked(line["model"]):
            not_asked.setdefault(line["model"], set()).update(contents(line) or {(rt, line["repo"], line["file"])})
            continue
        if not include_counted and counted(line, max(questions, line.get("waits", 0))):
            continue
        for key, sha in contents(line).items():
            if line.get("waits"):
                waits[key] = max(waits.get(key, 0), line["waits"])
            else:
                cells[key] += 1
            earlier = files.get(key)
            if earlier and not earlier.get("approximate"):
                continue
            f = by_content.get(key) or older_file(line, rt, sha, sizes)
            if earlier:
                if f and not f.get("approximate"):
                    earlier.update(bytes=f["bytes"], approximate=False)
            elif f:
                unavailable.discard(key)
                files[key] = dict(f, ref=model_list.ref_of(f), model=line["model"])
            else:
                unavailable.add(key)
    for key in files.keys() & waits.keys():
        if waits[key] == maths.ALL and not include_counted:
            files[key]["questions"] = maths.ALL
    for rt, n in sorted(Counter(key[0] for key in unavailable).items()):
        why = "no public download with a known size" if rt in answer_check.ASK else "no program here asks these files questions"
        if rt in answer_check.CPU_ASK:
            why = "only pinned CPU exports can be asked with --file-plan"
        print(f"{rt}: {n} left out: {why}")
    for model, left_out in sorted(not_asked.items()):
        print(f"{model}: {len(left_out)} left out: {asked.not_asked(model)['why']} ({right_answers.NOT_ASKED})")
    late = replaced(files.values()) if ask_hub else set()
    if late:
        print(f"{len(late)} files come last: their repositories give another file today")

    def turn(key):
        f = files[key]
        turns = (0, names.model_size(f["model"]), f["model"], f["bytes"]) if key in waits else (1, -cells[key], f["bytes"], f["ref"])
        return f["sha256"] in late, *turns
    return [files[key] for key in sorted(files, key=turn)], bool(files or unavailable)


def wanted_lines(args):
    """The lines of the results page, with --runtime those of the named programs."""
    results = compare.ROOT / "results"
    summary = args.inventory and not any((results / "raw").glob("*"))
    lines = page_lines(results) if summary else page_lines()
    return (line for line in lines if not args.runtime or asked._runtime(line) in args.runtime)


def installed(runtime):
    if runtime == "mlx-vlm":
        return importlib.util.find_spec("mlx_vlm")
    if runtime in answer_check.CPU_ASK:
        return importlib.util.find_spec("executorch.runtime" if runtime == "executorch" else "onnxruntime_genai")
    if runtime == "llama.cpp":
        return shutil.which(os.environ.get("LLAMA_SERVER", "llama-server"))
    return importlib.util.find_spec("mlx_lm" if runtime == "mlx-swift" else "litert_lm")


def nowhere(file, missing=True):
    """Why no computer can count this file, or None."""
    if file["runtime"] not in maths.ASK:
        return "no program here asks this file questions"
    if missing and file["runtime"] == "litert-lm" and model_files.TARGETED.search(file["file"]):
        return "this file is for a different processor or program"
    return None


def waiting(*tables):
    """{(program, file, its content): is every count that it waits for in the list} of the tables' files that wait for their right answers.
    None: MLX's file has too few right answers of all questions, and nothing is left to count."""
    with contextlib.redirect_stdout(io.StringIO()):
        files, _ = missing(table_lines(*tables), model_list.load()["models"], ask_hub=False)
    listed, found = {content_of(f) for f in files if not nowhere(f)}, {}
    for row in itertools.chain.from_iterable(rows for table in tables for rows in table.values()):
        for *pair, questions in waiting_files(row):
            need = [set(contents(line)) for line in pair if not counted(line, questions)]
            found[pair[0]["runtime"], pair[0]["file"] or pair[0]["repo"], " / ".join(sorted(asked.contents_of(pair[0])))] = \
                bool(need) and all(one and one <= listed for one in need) if questions else None
    return found


def begins(*tables):
    """The first file of the list of files to count, in the order without the Hub, where it is not one of those that wait or of the MLX files they are held against, else ""."""
    with contextlib.redirect_stdout(io.StringIO()):
        files, _ = missing(table_lines(*tables), model_list.load()["models"], ask_hub=False)
    first = {key for row in itertools.chain.from_iterable(rows for table in tables for rows in table.values()) for *pair, questions in waiting_files(row)
             if questions for line in pair if not counted(line, questions) for key in contents(line)}
    return model_list.ref_of(files[0]) if first & set(map(content_of, files)) and content_of(files[0]) not in first else ""


def by_the_table(*tables):
    """[files in the list of files to count although their model is not asked], [files in front of the other models that have no count, that anybody
    can get and that the list lacks]."""
    models = model_list.load()["models"]
    with contextlib.redirect_stdout(io.StringIO()):
        listed = {content_of(f) for f in missing(table_lines(*tables), models, ask_hub=False)[0]}
    of = {content_of(f): (model["name"], f) for model in models for f in model["files"]}
    front = {key for line in table_lines(*tables) if line["current"]["decode_tps"] and not asked.count(line) for key in contents(line)}
    return tuple(sorted(model_list.ref_of(of[key][1]) for key in keys if key in of and bool(asked.not_asked(of[key][0])) is wrong)
                 for keys, wrong in ((listed, True), (front - listed, False)))


def program_for(file):
    """A downloaded folder can tell us its type even when the inventory didn't."""
    if file["runtime"] == "mlx-swift":
        kind = file.get("model_type")
        if source := file.get("source_directory"):
            kind = answer_check.mlx_type(Path(source) / file["file"])
        if kind in answer_check.VLM_TYPES:
            return "mlx-vlm"
    return file["runtime"]


def core_ai_unavailable(file, args):
    if args.device != compare.DEVICE:
        return "Core AI needs a Mac"
    if not args.file_plan:
        return "use --plan-for and --missing --file-plan for a Core AI bundle"
    if args.backend != file["backend"]:
        return f"this Core AI export requires --backend {file['backend']}"
    try:
        answer_check.core_ai_program(args)
    except ValueError as exc:
        return str(exc)
    return None


def unavailable(file, args, *, probe=True):
    """With probe off, check a different computer without looking for programs here."""
    rt = file["runtime"]
    if why := nowhere(file, args.missing):
        return why
    package = program_for(file)
    if rt == "core-ai":
        if why := core_ai_unavailable(file, args):
            return why
    elif package == "mlx-vlm" and args.backend not in (None, "gpu"):
        return "mlx-vlm requires --backend gpu"
    elif args.backend == "npu":
        return "--backend npu is for Core AI only"
    if rt == "mlx-swift" and args.device == "windows":
        return "MLX is not supported on Windows"
    if rt in answer_check.CPU_ASK and (args.device != "linux-cpu" or args.backend == "gpu"):
        return f"{rt} needs a Linux x86-64 CPU"
    if file["bytes"] > args.max_gb * 1e9:
        return f"larger than --max-gb {args.max_gb:g}"
    if not probe:
        return None
    try:
        compare.require_memory([file])
    except ValueError as exc:
        return str(exc)
    if rt == "core-ai" or installed(package):
        return None
    if package == "mlx-vlm":
        return "mlx-vlm is missing (environment.lock.json)"
    if rt in answer_check.CPU_ASK:
        return f"{rt} is missing"
    if args.device == "linux-cpu" and rt != "mlx-swift":
        import linux_engines
        asset = linux_engines.releases()[rt]
        if not linux_engines.missing([asset]) and (rt != "litert-lm" or sys.version_info >= linux_engines.LITERT_PYTHON):
            file["asset"] = asset
            return None
    package = {"llama.cpp": "llama-server", "litert-lm": "litert-lm-api", "mlx-swift": "mlx-lm"}[rt]
    return f"{package} is missing (docs/right-answers.md)"


def backend_for(runtime, backend):
    return backend or ("gpu" if runtime == "mlx-swift" else "cpu")


def program(file, directory, backend, nightly=None):
    rt = file["runtime"]
    server = installed(rt) if rt == "llama.cpp" else None
    if "asset" in file:
        import linux_engines
        path, _ = linux_engines.install(rt, file["asset"], directory)
        if rt == "llama.cpp":
            server = str(path)
        else:
            sys.path.insert(0, str(path))
    return argparse.Namespace(engine=maths.engine(program_for(file), server, nightly), nightly=nightly, backend=backend_for(rt, backend),
                              threads=min(8, max(4, (os.cpu_count() or 8) // 2)), llama_server=server, trust_remote_code=False)


def questions_for(file, args):
    return file.get("questions", args.questions)


# Kinds of model that were asked both ways on one computer, with as many right answers as chance lets differ. A file of
# another kind is asked one question at a time.
TOGETHER = {"llama.cpp": ("gemma4", "lfm2", "lfm3", "qwen3", "qwen35"), "mlx-swift": ("gemma4", "lfm2", "llama", "qwen3", "qwen3_5")}


def kind(runtime, path):
    """The kind of a model in its file's own word, with " experts" behind a mixture of experts."""
    if runtime == "mlx-swift":
        config = json.loads((path / "config.json").read_text(encoding="utf-8"))
        text = config.get("text_config") or config
        name, experts = config["model_type"], [text.get(x) for x in ("num_experts", "num_local_experts", "n_routed_experts")]
    else:
        with model_bits.local_files([path]) as (file,):
            _, facts = model_bits.gguf_facts(model_bits.Cursor(file))
        name = facts["general.architecture"]
        experts = [facts.get(name + ".expert_count")]
    return name + (" experts" if any(experts) else "")


def together(file, args):
    """How many questions this file is asked at a time."""
    if not getattr(args, "together", False) or file["runtime"] not in TOGETHER:
        return 1
    if program_for(file) == "mlx-vlm":
        return 1
    kinds = args.kinds.split(",") if args.kinds else TOGETHER[file["runtime"]]
    source = file.get("source_directory")
    try:
        if source and kind(file["runtime"], Path(source) / file["file"]) not in kinds:
            return 1
    except Exception:  # what is wrong with the file is said when its turn comes
        return 1
    return maths.TOGETHER


def saved_replies(file, args):
    """The replies that earlier calls saved, and how many questions were asked at a time."""
    def saved(n):
        path = maths.progress_path(file, args.out, n)
        if not path.is_file():
            return []
        key = maths.reply_identity(file, backend_for(file["runtime"], args.backend), n)
        return maths.previous(path, key, report=False)

    at_a_time = together(file, args)
    # The kind of a file that is not here yet is not known. Replies asked one by one then say how it goes on.
    ways = (at_a_time, 1) if at_a_time > 1 and not file.get("source_directory") else (at_a_time,)
    return max(((saved(n), n) for n in ways), key=lambda found: len(found[0]))


def time_needed(file, args):
    rows, at_a_time = saved_replies(file, args)
    return maths.estimate(file, rows, questions_for(file, args), at_a_time)


def plan(files, args):
    compiled = model_list.compiled_ids()
    skipped = Counter()
    for f in files:
        f["model_id"] = model_list.catalog_id(f, compiled)
        why = unavailable(f, args)
        if why:
            if args.missing:
                skipped[why] += 1
            else:
                print(f"{f['runtime']}: {f['ref']} left out: {why}")
            continue
        source = compare.source_of(f)
        if source:
            f["source_directory"] = source
        download = "already here" if f.get("source_directory") else "download needed"
        f["estimate"] = time_needed(f, args)
        minutes = math.ceil(f["estimate"] / 60)
        program_name = compare_screen.NAMES.get(f["runtime"], f["runtime"])
        size_note = " (estimated size)" if f.get("approximate") else ""
        print(f"{f['model']}, {program_name}: {compare_screen.name_of(f)}{size_note}, {f['sha256'][:12]}, "
              f"{download}, " + (f"all {maths.ALL:,} questions, " if f.get("questions") == maths.ALL else "") + f"about {minutes} min", flush=True)
        yield f
    for why, n in skipped.items():
        print(f"{n} left out: {why}")


def measure(f, args, setup, pairs, deadline):
    if f["runtime"] == "core-ai":
        setup.core_ai_program = args.core_ai_program
    if f["runtime"] == "executorch":
        setup.tokenizer_directory = f["tokenizer_directory"]
    if f.get("approximate"):
        if "source_directory" in f:
            f["bytes"] = (f["source_directory"] / f["file"]).stat().st_size
        else:
            _, available = model_bits.hub_files(f["repo"], f["revision"])
            f["bytes"] = available[f["file"]]["size"]
        if why := unavailable(f, args):
            raise ValueError(why)
        if args.missing and not args.file_plan:
            if time.monotonic() >= deadline:
                raise maths.OutOfTime
        elif len(pairs) != maths.ALL and time.monotonic() + time_needed(f, args) > deadline:
            raise maths.OutOfTime
    if "source_directory" not in f:
        compare.fetch_missing([f], args, compare_screen.Screen(), again=args.again)
    source = compare.source_of(f)
    path = source / f["file"]
    setup.together = together(dict(f, source_directory=source), args)
    if args.together and setup.together == 1:
        print(f"{f['ref']}: one question at a time (docs/right-answers.md)", flush=True)
    # The page can name the whole MLX folder. The original single-file counts name its weight file.
    if not args.missing and f["runtime"] == "mlx-swift" and (path / "model.safetensors").is_file():
        weight = answer_check.sha256(path / "model.safetensors")
        folder = model_list.mlx_content(f["repo"], f["sha256"], f.get("revision", ""))
        if folder and folder == model_list.mlx_content(f["repo"], weight):
            f["weight_sha"] = weight
    setup.out = args.out
    setup.results = getattr(args, "results", maths.RESULTS)
    setup.keep_empty = bool(args.file_plan)
    setup.fill_missing = args.missing and not args.file_plan
    setup.stopping = getattr(args, "stopping", None)
    return maths.measure(f, path, setup, pairs, deadline)


def summary(model, record):
    right = record["right"]
    label = f"{model}, {' '.join(asked.version(record))}, {record['backend'].upper()}"
    note = "" if len(right) in maths.COUNTS else f" (short run, fewer than {maths.COUNT} questions)"
    replies = "reply" if record["cut"] == 1 else "replies"
    print(f"{label}: {right.count('1'):,} of {len(right):,} right, {record['cut']} {replies} cut{note}", flush=True)


def differences(records, earlier=()):
    """Each new count beside every other one of its model. earlier: those of this run that were compared already."""
    for a, b in itertools.combinations([*earlier, *records], 2):
        if b in earlier:
            continue
        label = f"{a['ref']} ({a['sha256'][:12]}) vs {b['ref']} ({b['sha256'][:12]})"
        n = asked.comparison_count(a["right"], b["right"])
        first, second, p, words = asked.gap(a["right"], b["right"])
        if p >= asked.RARE:
            words = asked.no_difference(first, second, n)
        room = asked.room_words(a, b, ("the first", "the second"), n)
        print(f"{label}: of {n:,} questions, {first} right only in the first, {second} only in the second, p = {p:.4g} — {words}{room and '; ' + room}")


def pairs_to_ask(file, args, deadline):
    pairs = maths.questions(questions_for(file, args))
    if args.missing and not args.file_plan:
        left_seconds = deadline - time.monotonic()
        if left_seconds <= 0 or left_seconds < min(1800, file["estimate"]) and not saved_replies(file, args)[0]:
            raise maths.OutOfTime
    elif len(pairs) != maths.ALL and time.monotonic() + file["estimate"] > deadline:
        raise maths.OutOfTime
    return pairs


def run(files, args, deadline, directory, history=None):
    programs, left, counts = {}, [], {}
    done = 0
    failed = timed_out = False
    for model, group in itertools.groupby(files, lambda f: f["model"]):
        records = []
        for f in group:
            rt = None
            try:
                pairs = pairs_to_ask(f, args, deadline)
                rt = program_for(f)
                if rt not in programs:
                    programs[rt] = program(f, directory, args.backend, args.nightly)
                if history and history.blocked(f, programs[rt].engine):
                    continue
                result = measure(f, args, programs[rt], pairs, deadline)
            except maths.OutOfTime:
                timed_out = True
                left.append(f["ref"] + " (" + f["sha256"][:12] + ")")
            except Exception as exc:
                failed = True
                if history and not isinstance(exc, maths.AlreadyCounting):
                    history.failed(f, programs[rt].engine if rt in programs else f.get("asset", {}).get("tag"), exc)
                print(f"{f['ref']}: {type(exc).__name__}: {exc}", file=sys.stderr)
                left.append(f["ref"] + " (" + f["sha256"][:12] + ")")
            else:
                if history:
                    history.completed(f)
                summary(model, result)
                records.append(result)
                done += 1
        if args.questions in maths.COUNTS:
            differences(records, counts.get(model, ()))
            counts.setdefault(model, []).extend(records)
    if done:
        asked.counted.cache_clear()
    return outcome(done, timed_out, failed, left, deadline)


def outcome(done, timed_out, failed, left, deadline):
    if timed_out:
        print("Time limit reached." if time.monotonic() >= deadline else "Too little time left to start or continue a count.")
    if left:
        print("Left to ask:\n  " + "\n  ".join(left))
    if failed:
        return 1 if done else 2
    return 0


def arguments(argv):
    parser = argparse.ArgumentParser(prog="./bench answers", description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("model", nargs="?")
    mode.add_argument("--missing", action="store_true")
    mode.add_argument("--plan-for", nargs=2, metavar=("MARK", "FOLDER"), help="print a verified local Core AI or MLX plan as JSON")
    parser.add_argument("--set", choices=model_files.SETS, default="w4")
    parser.add_argument("--runtime", action="append", choices=model_files.RUNTIMES + model_files.EXTRA_RUNTIMES + ("onnxruntime-genai",))
    parser.add_argument("--backend", choices=("cpu", "gpu", "npu"))
    parser.add_argument("--core-ai-program", type=Path, help="path to Core AI replies (default: CORE_AI_PROGRAM)")
    parser.add_argument("--questions", type=lambda text: maths.ALL if text == "all" else int(text),
                        default=maths.COUNT, help="300 (default), all (1319), or a shorter trial")
    parser.add_argument("--out", type=Path, default=compare.ROOT / ".dashboard/answers",
                        help="work files and short runs (default: .dashboard/answers)")
    schedule = parser.add_mutually_exclusive_group()
    schedule.add_argument("--install-schedule", action="store_true", help="on a Mac, run --missing each night at 01:00")
    schedule.add_argument("--remove-schedule", action="store_true", help="remove the Mac schedule for counts")
    parser.add_argument("--together", action="store_true",
                        help=f"MLX and llama.cpp answer {maths.TOGETHER} questions at a time (docs/right-answers.md)")
    parser.add_argument("--kinds", help="with --together, the kinds of model asked so, such as gemma4,qwen3")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--inventory", type=Path, help="write the eligible --missing files as JSON")
    parser.add_argument("--include-counted", action="store_true", help="include published files in the inventory")
    parser.add_argument("--file-plan", type=Path, help="ask one inventory entry from a verified local directory")
    parser.add_argument("--nightly", help="installed LiteRT-LM nightly version for a one-file plan")
    parser.add_argument("--results", type=Path, default=maths.RESULTS, help="folder for full records")
    parser.add_argument("--hours", type=float, help="time for --missing or all questions, in hours")
    parser.add_argument("--max-gb", type=float, help="largest file for --missing, in GB")
    args = parser.parse_args(argv)
    args.again = shlex.join(["./bench", "answers", *(sys.argv[1:] if argv is None else argv)])
    return validate_arguments(parser, args)


def validate_arguments(parser, args):
    if (args.install_schedule or args.remove_schedule) and (not args.missing or args.dry_run or sys.platform != "darwin"):
        parser.error("use the schedule with --missing on a Mac, without --dry-run")
    if (args.inventory or args.file_plan) and not args.missing:
        parser.error("--inventory and --file-plan require --missing")
    if args.inventory and (args.file_plan or args.install_schedule or args.remove_schedule):
        parser.error("use --inventory on its own with --missing")
    if args.file_plan and (args.install_schedule or args.remove_schedule):
        parser.error("use --file-plan without the schedule")
    if args.nightly and (not args.file_plan or args.results.resolve() == maths.RESULTS.resolve()):
        parser.error("--nightly requires --file-plan and a separate --results folder")
    if args.kinds and not args.together:
        parser.error("--kinds goes with --together")
    if args.include_counted and not args.inventory:
        parser.error("--include-counted requires --inventory")
    if args.missing and args.questions == maths.ALL and not (args.file_plan or args.inventory):
        parser.exit(2, "--missing by itself asks 300 questions.\n")
    if not 1 <= args.questions <= maths.COUNT and args.questions != maths.ALL:
        parser.error("give 1 to 300 questions for a model, or all (1319)")
    if args.missing and args.questions not in maths.COUNTS:
        parser.error("--missing requires 300 questions")
    if args.hours is not None and (not (args.missing or args.questions == maths.ALL)
                                   or not math.isfinite(args.hours) or args.hours < 0):
        parser.error("--hours takes a non-negative number with --missing or all questions")
    if args.max_gb is not None and (not args.missing or not math.isfinite(args.max_gb) or args.max_gb < 0):
        parser.error("--max-gb takes a non-negative number with --missing")
    if any(folder.resolve() in (args.out.resolve(), *args.out.resolve().parents)
           for folder in (maths.RESULTS, args.results)):
        parser.error("keep work files outside results/school-maths")
    if args.max_gb is None:
        args.max_gb = math.inf
    args.device = compare.this_computer()
    return args


def verify_plan(f, raise_io=False):
    folder = f["source_directory"]
    if f["runtime"] in ("mlx-swift", "core-ai") and ("local" in f or "weight_sha" in f):
        return False
    if f["runtime"] == "core-ai":
        pin = answer_plans.core_pin(maths.ROOT, f["sha256"])
        return bool(pin and all(f.get(k) == v for k, v in pin.items()) and f["file"] == ""
                    and not {"asset", "approximate"}.intersection(f)
                    and answer_check.graph_key(folder) == f["sha256"]
                    and answer_check.folder_key(folder) == f.get("bundle_sha256"))
    if f["runtime"] not in answer_check.CPU_ASK:
        return compare.verified_source(f, folder, raise_io=raise_io)
    pin = next((p for p in right_answers.cpu_files(maths.ROOT) if p["sha256"] == f["sha256"]), None)
    if not pin or any(f[k] != pin[k] for k in ("runtime", "repo", "revision", "file", "bytes")):
        return False
    if f["runtime"] == "executorch":
        tok = Path(f["tokenizer_directory"])
        if f["tokenizer"] != pin["tokenizer"] or any(answer_check.sha256(tok / name) != sha
                                                     for name, sha in pin["tokenizer"]["files"].items()):
            raise ValueError("tokenizer does not match the export")
    return (f["ref"] == model_list.ref_of(pin) and "local" not in f and "weight_sha" not in f
            and answer_check.content_key(folder / f["file"], f["runtime"]) == f["sha256"])


def schedule(args):
    from cloud_week.schedule import LaunchAgent
    command = [str(compare.ROOT / "bench"), "answers", "--missing", "--out", str(args.out.absolute())]
    command += ["--together"] * args.together + (["--kinds", args.kinds] if args.kinds else [])
    for option, value in (("--hours", args.hours), ("--max-gb", args.max_gb), ("--backend", args.backend)):
        if value not in (None, math.inf):
            command += [option, str(value)]
    for runtime in args.runtime or ():
        command += ["--runtime", runtime]
    agent = LaunchAgent(command)
    if args.remove_schedule:
        print("Schedule removed." if agent.remove() else "There was no schedule.")
    else:
        notes = agent.install(None, 1, 0)
        print(f"Counts start every night at 01:00. Read {agent.log}.", *notes, sep="\n")
    return 0


class BadDownload(ValueError):
    pass


def file_plan(args, *, raise_io=False):
    """Check a local copy before handing it to the asker."""
    f = json.loads(args.file_plan.read_text(encoding="utf-8"))
    if f["runtime"] == "core-ai" and not args.backend:
        args.backend = f["backend"]
    if args.nightly and f["runtime"] != "litert-lm":
        raise ValueError("--nightly is for LiteRT-LM")
    # the table can have the model since the plan was made, and the model another name
    if other := asked.not_asked(f["model"]) or asked.not_asked(names.model_name(f["repo"], f["file"] or "")):
        raise ValueError(f"{f['model']}: {other['why']} ({right_answers.NOT_ASKED})")
    if f["file"] and (Path(f["file"]).is_absolute() or ".." in Path(f["file"]).parts):
        raise ValueError("model path escapes its folder")
    if why := unavailable(f, args):
        raise ValueError(why)
    if args.dry_run:
        return f
    f["source_directory"] = Path(f["source_directory"])
    if not verify_plan(f, raise_io):
        raise BadDownload("model contents do not match the plan")
    f["estimate"] = time_needed(f, args)
    return f


def run_plan(args, deadline):
    f = file_plan(args)
    if args.dry_run:
        return 0
    with tempfile.TemporaryDirectory() as temp:
        stopped = False

        def finish_reply(*_):
            nonlocal stopped
            stopped = True

        signal.signal(signal.SIGTERM, finish_reply)
        args.stopping = lambda: stopped
        return run([f], args, deadline, Path(temp))


def inventory(args):
    with contextlib.redirect_stdout(sys.stderr):
        models = [*model_list.load()["models"], {"files": list(right_answers.cpu_files(maths.ROOT))}]
        files, _ = missing(wanted_lines(args), models, args.include_counted, args.questions)
        try:
            compiled = model_list.compiled_ids()
        except FileNotFoundError:     # The app's catalog is optional for local plans.
            compiled = {}
        eligible = [dict(f, model_id=model_list.catalog_id(f, compiled), seconds=maths.estimate(f, [], questions_for(f, args)))
                    for f in files if not unavailable(f, args)]
    args.inventory.write_text(json.dumps(eligible) + "\n", encoding="utf-8")
    return 0


def main(argv=None):
    args = arguments(argv)
    deadline = time.monotonic() + args.hours * 3600 if args.hours is not None else math.inf

    def stop(*_):
        raise KeyboardInterrupt

    old = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, stop)
        if args.install_schedule or args.remove_schedule:
            return schedule(args)
        if args.plan_for:
            print(json.dumps(answer_plans.make(maths.ROOT, *args.plan_for)))
            return 0
        if not args.device:
            raise ValueError("this computer is not one that compare can measure")
        if args.file_plan:
            return run_plan(args, deadline)
        if args.inventory:
            return inventory(args)
        return run_selected(args, deadline)
    except (ValueError, KeyError, OSError) as exc:
        print(f"answers: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("answers: stopped. Run the same command to continue.", file=sys.stderr)
        return 130
    finally:
        signal.signal(signal.SIGTERM, old)


def run_selected(args, deadline):
    if args.missing:
        asked.counted.cache_clear()
        files, any_missing = missing(wanted_lines(args), model_list.load()["models"])
        if not any_missing:
            print("No counts missing.")
            return 0
    else:
        files = selected(args)
    ready = list(plan(files, args))
    if not ready:
        if args.missing:
            print("No missing count can run here.")
            return 0
        raise ValueError("no selected file can run here")
    if args.dry_run:
        return 0
    with tempfile.TemporaryDirectory() as temp:
        return run(ready, args, deadline, Path(temp))


if __name__ == "__main__":
    sys.exit(main())
