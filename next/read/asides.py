"""Annotate legacy summary records before the reader joins their counted passes.

Pass the full CSV (including rejected sessions), in its original pass order.
Pass selection, defaults for new records and the view policy live elsewhere.
"""
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

# The scripts of the benchmark lie beside next/, or in the checkout that BENCH_SOURCE names.
try:
    import render_leaderboard as board
except ModuleNotFoundError as error:
    if error.name != "render_leaderboard":
        raise
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if not (scripts / "render_leaderboard.py").is_file():
        scripts = Path(os.environ.get("BENCH_SOURCE", "")) / "scripts"
    sys.path.insert(0, str(scripts))
    import render_leaderboard as board

from bench_common import of_sessions_that_count
from build_summary import as_csv_row, picks_its_cores
from validate_cells import sampler_of


# The reader currently constructs this string inline in next.read.one().
# An attempt suffix belongs to the ID, a JSON extension does not.
_EXTENSION = re.compile(r'\.(?:ndjson|jsonl?)(?=\.[^./]+$|$)')


def record_id(root, source, key=""):
    return _EXTENSION.sub("", below(root, source)) + ("#" + str(key) if key else "")


def cell(r):
    """Coarse cell for prompt coexistence, across releases, files and programs."""
    arm = board.plain_arm(r["runtime"])
    return (r["device"], board.place(r["platform"], arm),
            board.form_model(r["model_id"], r["model_file"]),
            r["task"], board.runtime_name(arm))


def sitting(r):
    """Keep the alternatives that latest_session would discard apart."""
    return (r["campaign"] or r["timestamp"][:10], r["platform"], r["device"],
            r["runtime"], r["model_id"], r["model_file"], r.get("model_sha256"),
            r["task"], r["engine_version"], r.get("context_tokens"),
            board.program(r), board._run_way(r), sampler_of(r),
            board.text_prompt(r), board.prompt_clock.ONE_ENGINE in r["harness_stamp"],
            board._later_pass_due([r]), r.get("beside"))


def _needs_pool(rows):
    """Skip a sitting median when no pass can supply any of its warnings."""
    first = rows[0]
    plat, arm = first["platform"], first["runtime"]
    if board._disturbed(plat, arm, first):
        return True
    for r in rows:
        if ("reply-fell-" in r.get("run_flags", "") or board._load_unread(r)
                or r.get("beside_gpu_pct")):
            return True
        # The median of positive readings within the two ratio limits is
        # also within them. A numbered launch can use the last wall
        # rate with the median decode rate, so check those separately.
        wall = board.fnum(r.get("decode_tps_wall"))
        if wall and wall > 0:
            value = board.fnum(board.prompt_clock.one_clock(r).get("decode_tps"))
            if value and value > 0 and board.reply_clocks_apart({"reply_clocks":value / wall}):
                return True
    if any(r.get("counted_pass") and r.get("decode_tps_wall") for r in rows):
        return True
    return False


def _set_words(rows):
    # Let arm_row choose passes and clocks. In particular, the ratio is a
    # median after one_clock and the test for a fall uses the measured pool.
    # A missing clock cannot supply a ratio. The historical float parser
    # accepts negative readings, which cannot represent valid speeds.
    if any(r.get("decode_tps_wall") and
           min(board.fnum(r.get(k)) or 0 for k in ("decode_tps", "decode_tps_wall")) < 0
           for r in rows):
        rows = [dict(r, decode_tps_wall="") if any((board.fnum(r.get(k)) or 0) < 0
                for k in ("decode_tps", "decode_tps_wall")) else r for r in rows]
    a = board.arm_row(rows, include_cpu_capped=True)
    plat, arm = rows[0]["platform"], rows[0]["runtime"]
    if a["reply_fell_n"]:
        yield "reply speed fell"
    if board.reply_clocks_apart(a):
        yield "two clocks disagree"
    if board._disturbed(plat, arm, a):
        yield "other programs ran beside it"
    if board.gpu_shared(plat, arm, a):
        yield f"another program used the GPU for {a['beside_gpu']:.0f}% of the time"


def _record_words(r, mixed):
    # A cap can have both effects. Asking with and without the exception
    # keeps unrelated failures out of the second category.
    if board._ceiling_fell([r], include_cpu_capped=True):
        yield "clock ceiling fell"
    if board._counts(r, True) and not board._counts(r):
        yield "phone held back from the start"
    way = board._mlx_way(r)[0]
    if board._ran_older_way([r]) or way == 2:
        yield "older way of measuring"
    elif way == 1:          # MLX without its model's variable. That one names the path of the steps with one token, so the prompt went as today.
        yield "older way of measuring the reply"
    if board._of_two_versions([r]):
        yield "comparison set"
    # methodology/engine-settings.tsv calls it a trial where somebody chose LiteRT-LM's library for the CPU: by default the engine does, by the model file.
    by_hand = {"".join(s.split()).lower() for s in r.get("run_settings", "").split(";")}
    library = board.engine_of(r["runtime"]) == "litert-lm" and by_hand & {"ynnpack=on", "ynnpack=off"}
    if way == 3 or sampler_of(r) == "top1" or "sampler=top-1" in by_hand or library:
        yield "trial setting"
    mode = board.of_package(r)
    # of_package returns "" for every other runtime too. Restrict the
    # local-build inference to the Windows family in _our_build, including
    # processors where that separate comparison rule has no margin.
    if not mode and r["platform"] == "windows" and board.engine_of(r["runtime"]) == "litert-lm":
        yield "not the published package"
    if mode == "off":
        yield "cache switched off"
    if mixed and not board.text_prompt(r):
        yield "filled prompt"
    if board.one_token_prompt(r["task"], r["runtime"], r, "prefill_tps"):
        yield "one repeated token"
    yield from _of_the_reply(r)
    if not of_sessions_that_count([r]):
        yield "set refused by its own check"


def _of_the_reply(r):
    """Return legacy warnings for repetition, irrelevant answers or a language mismatch, without counts."""
    flags = board.run_flags
    said = {flags.SAME.get(f, f) for f in (*flags.row_flags(r), *(r.get("text_check") or "").partition("MARKED:")[2].split(","))}
    yield from (flags.SAID[f] for f in flags.TOLD if f in said)
    yield from (f"the reply is in {name}, to an English question" for f, name in flags.LANGUAGE.items() if f in said)
    yield from (text for f, text in flags.NOTES.items() if f in said)


def _facts(r):
    return {"cooled": True} if board._cooled_alone([r]) else {}


# Required subscriptions in arm_row on summaries from before these columns.
_EMPTY = dict.fromkeys(("campaign platform timestamp runtime engine_version engine_artifact "
                        "model_id model_file quantization task harness_stamp decode_tps "
                        "prefill_tps ttft_ms device os_version thermal_initial thermal_final "
                        "source source_record first_ever text_check run_flags").split(), "")


if __package__:
    from .summary import Rows, below, standalone
else:
    from summary import Rows, below, standalone


@standalone
def of_records(root, rows):
    """Return sparse {reader ID: {asides: [...], conditions: {...}}}.

    The caller supplies one summary row per pass. Pool-dependent warnings
    belong to the sitting. Other annotations stay local to each record, so
    an excluded launch cannot donate a clock fall to a counted one.
    """
    root = Path(root).resolve()
    groups, prompts, experts = defaultdict(list), defaultdict(set), set()
    for row in rows:
        if row.get("form") in (1, "1"):
            continue
        # device_row can also come straight from an in-memory rebuild.
        r = row if isinstance(rows, Rows) else {**_EMPTY, "cold_run": "True", **as_csv_row(row)}
        groups[sitting(r)].append(r)
        for pool in (cell(r), (sitting(r)[0], cell(r))):
            prompts[pool].add(board.text_prompt(r))
        if board.expert_text_prompt(r):
            experts.add(cell(r))

    result = {}
    for runs in groups.values():
        pool = cell(runs[0])
        mixed = len(prompts[pool if pool in experts else (sitting(runs[0])[0], pool)]) == 2
        shared = list(_set_words(runs)) if not isinstance(rows, Rows) or _needs_pool(runs) else ()
        for r in runs:
            words = [*_record_words(r, mixed), *shared]
            facts = _facts(r)
            if not words and not facts:
                continue
            key = record_id(root, r["source"], r["source_record"])
            entry = result.setdefault(key, {"asides": [], "conditions": {}})
            # One source record may have several embedded passes.
            for word in words:
                if word not in entry["asides"]:
                    entry["asides"].append(word)
            entry["conditions"].update(facts)
    return result
