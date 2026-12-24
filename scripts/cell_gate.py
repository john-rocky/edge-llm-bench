#!/usr/bin/env python3
"""Post-capture gate for one cell: SHORT / DEAD / DEGENERATE / HOT / SPREAD / COLLAPSE / FELL / LEVEL / OK.

Automates the two flags the protocol already defines, instead of leaving them
to the operator's eye between cells (fairness cold-warm-split thermal guard;
spread-rule, same 5% bar as render_leaderboard):

  SHORT <n>        fewer records than --runs (crash/timeout — do NOT retry
                   here; failed-runs-stay owns that path)
  DEAD <n>         a judged record has no decode number (missing key or 0) —
                   the run completed as a record but not as a measurement
                   (audited 2026-08-27: zero-decode runs silently passed and
                   vanished from the spread list)
  DEGENERATE <n>   a judged record's reply repeats itself up to its end, by
                   the one rule for stored replies (stored_reply.repeats),
                   over the whole reply: the record's own copy or the text or
                   log file it names. Where a record keeps the first 200
                   characters alone, a loop that begins after them is not
                   seen; the check of the sitting counts such records
                   (reply-not-kept-whole).
                   Never retried — a re-run reproduces it. The tables keep the
                   number of such a reply with the reason beside it, in no
                   order, so its timing has to be as sound as any other's:
                   this word comes last, when no other one is said. A reply of
                   broken characters gets no number there: the Core AI
                   Qwen3-0.6B macOS-26-era export decoded
                   "[nodeelehandlinghandling…" at 148 tok/s on the phone
                   (2026-08-26) and 1127 tok/s on the Mac (2026-09-08), and
                   both passed every other check.
  HOT <states>     an initialThermalState outside --ok-thermal
  SPREAD <pct>     warm decode (max-min)/median exceeded --spread-flag
  COLLAPSE <pct>   cold-only capture (Android regime has no warm runs, so
                   SPREAD can never fire) with the contended-device
                   signature: the slowest cold decode under half the median
                   (measured 2026-08-27 Pixel: 0.3-1.4 tok/s junk beside
                   22-26 clean in one session) OR the median under half the
                   fastest run (2026-09-09 Pixel 8a: 4.9 then 1.6 / 1.4 —
                   two slow runs move the median itself, and the
                   slowest/median test read 87%). <pct> is the lower of the
                   two ratios. The bar is 50%, not --spread-flag: Android
                   cold trials legitimately spread 15-30% and a 5% bar would
                   flag every capture. --no-spread puts the warm runs under
                   this bar too, in place of SPREAD (the Android runner's
                   CPU cells).
  FELL <n> <pct>   only with --history (earlier records of this phone, runtime and
                   model file, any task): n of the judged runs replied at a
                   small share of what the same file does on the same phone
                   (fell(), below); <pct> = the lowest share. COLLAPSE cannot
                   see a capture whose runs all fell: Gemma 4 E4B, llama.cpp
                   b11721, Pixel 11 Pro, 1K text, 2026-10-27 and 2026-11-13,
                   0.4-1.2 tok/s in all six launches, 11-12 in the short chat.
                   A row with a fallen launch gets no order and says so.
  LEVEL <pct>      only with --previous (the quarantined capture this retry
                   replaces): the retry's judged median under half the
                   median of the previous capture's un-collapsed runs (those
                   at or above half its fastest). A block re-run that is
                   uniformly slow passes every within-capture test
                   (2026-09-08 Pixel 8a: 1.3 / 0.9 / 1.3 after 5.2 / 5.3 /
                   2.5, slowest/median 69%) and stood at 26% of the cell's
                   previous week; this is the cross-capture check the
                   within-capture rules cannot make. <pct> = retry median /
                   reference x 100. Same basis as the retry (warm runs when
                   the regime has them, else cold). Judged before HOT, SPREAD
                   and COLLAPSE are said: those three let the number stand, and
                   a retry at a tenth of the level must not read only HOT.
  OK

Input: schema-v1 records — --jsonl <cell.jsonl> (mac runner) or positional
per-run .json files (iPhone device-jsonl pulls). Only the newest --runs
records are judged: a retried cell is judged on its retry, not its history.

--basis cold (the Android runner, for a context-prompt LiteRT cell): one
launch of litert_lm_advanced_main --num_iterations=2 writes two records,
iteration 1 cold and iteration 2 warm, so the newest --runs records were 1.5
launches and the warm SPREAD test ran on two values. With --basis cold only
the coldRun records are read — one per launch, the newest --runs of them —
and so are the --previous records: SHORT / DEAD / DEGENERATE / HOT / COLLAPSE
/ LEVEL are judged on them, and the warm iterations are not judged (no
SPREAD). Android's headline regime is cold (docs/dashboard-recurring-job-v1.md
§4, render_dashboard.REGIME); the warm iteration is information. The default
--basis auto reads every record, as before (Mac and iPhone callers).

--basis counted (the Android runner, for a text cell whose launch makes two
passes; same-state-rule): only the records of the pass that counts are read
(conditions.iterationIndex = conditions.countedPass), one per launch. They are
judged as --basis cold judges its own, SPREAD left out: each comes from a
launch of its own, and Android launches spread 15-30 %.

Runners act on the verdict by quarantining the flagged capture (mac:
<cell>.jsonl.attempt1, outside build_summary's *.jsonl glob; iPhone:
device-jsonl-flagged/; Android: <run>.json.attempt1) and re-running ONCE. The
flagged capture always stays on disk in raw — replaced wholesale, never mixed
run-by-run (no-cherry-pick). A runner judging the retry passes the quarantined
records as --previous so LEVEL can fire; a LEVEL retry stands, flagged.
The Android runner also passes the records of the cell's last weekly sitting
(same phone, same engine version), for the first capture as for the retry, so
that a capture that is slow from its first run on is measured again.
Exit: 0 = OK, 1 = flagged.
"""
import argparse
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stored_reply  # noqa: E402

FELL_SAME_TASK = 0.30       # fell(): the bar against the same task's launches
FELL_OTHER_TASK = 0.15      # fell(): the bar against the file's other tasks (healthy long inputs reply at 0.23-2.5 times a short one)
OK_THERMAL = "nominal"      # the default --ok-thermal (comma list); compare.py reads the same value


def degenerate(reply):
    """Whether a reply repeats itself up to its end: the one rule for stored replies. Hand over all of it: the first 200
    characters of a stuck reply look healthy most of the time."""
    return stored_reply.repeats(reply or "")


def reply_of(rec):
    """The reply the run of a record from load_records printed. A text to one question: as much of it as the record or a file
    beside it keeps. Any other record: its outputSample, since its log holds no reply to read."""
    if str(rec.get("task") or "").startswith(stored_reply.TASKS):
        return stored_reply.stored(rec["readFrom"], rec)[1]
    return rec.get("outputSample")


def load_records(jsonl, files):
    """Schema-v1 records from one .jsonl or positional .json files, oldest first; readFrom = the file each stands in, beside
    which its reply may lie."""
    recs = []
    if jsonl:
        with open(jsonl) as fh:
            recs = [dict(json.loads(ln), readFrom=jsonl) for ln in fh if ln.strip()]
    else:
        for f in files:
            with open(f) as fh:
                recs.append(dict(json.load(fh), readFrom=f))
    recs.sort(key=lambda d: d.get("timestamp") or "")
    return recs


def cold_only(recs):
    """The coldRun records, order kept (--basis cold)."""
    return [r for r in recs if r.get("metrics", {}).get("coldRun")]


def counted_only(recs):
    """The records of each launch's counted pass, order kept (--basis counted)."""
    return [r for r in recs for c in [r.get("conditions") or {}]
            if c.get("countedPass") and c.get("iterationIndex") == c["countedPass"]]


def decodes(recs, warm_only):
    return [m["decodeTokensPerSecond"] for r in recs for m in [r.get("metrics", {})]
            if m.get("decodeTokensPerSecond") and (not warm_only or not m.get("coldRun"))]


def upper_quarter(values):
    v = sorted(values)
    return v[min(len(v) - 1, int(0.75 * len(v)))]


def fell(reply, same_task, other_tasks=()):
    """The share of its reference a fallen launch replied at, or None for a launch that did not fall.

    A launch fell when its reply ran under FELL_SAME_TASK of the upper quarter of the other launches of
    the same phone, runtime, model file, task and context, or under FELL_OTHER_TASK of the upper quarter
    of one of the file's other tasks. same_task: reply speeds; other_tasks: one list of speeds a task.
    Hand over this sitting's launches and earlier ones, never later ones: a release that replies eight
    times as fast (LiteRT-LM v0.19.0 to v0.21.0, Qwen3 0.6B, Galaxy S26) would turn every row before it
    into a fall. The upper quarter, not the median: in some sittings most launches fell. A list of one
    value is no reference."""
    shares = [(reply / upper_quarter(v), bar)
              for v, bar in [(same_task, FELL_SAME_TASK)] + [(o, FELL_OTHER_TASK) for o in other_tasks]
              if len(v) >= 2]
    low = [share for share, bar in shares if share < bar]
    return min(low) if low else None


def fell_key(r):
    """The phone, runtime and model file a launch is compared within, and its task and context. Not the engine build: the build
    has to go in here before anybody passes --history with a newer release beside the pinned one, or a release that is slow
    counts as one whose launches fell."""
    model = r.get("model") or {}
    who = ((r.get("device") or {}).get("modelIdentifier"), r.get("runtime"), model.get("id"),
           model.get("file") or model.get("primaryFile"))
    return who, (r.get("task"), (r.get("conditions") or {}).get("contextTokens"))


def fallen_runs(recs, history):
    """fell() for each record of a capture: against its other records and the `history` records from
    before the capture began. A warm pass and a cold one are never compared."""
    begin = min((r.get("timestamp") or "") for r in recs)
    pool = list(recs) + [h for h in history if (h.get("timestamp") or "") < begin]
    out = []
    for r in recs:
        who, cell = fell_key(r)
        cold = bool(r["metrics"].get("coldRun"))
        by_task = {}
        for h in pool:
            m = h.get("metrics") or {}
            if h is r or fell_key(h)[0] != who or bool(m.get("coldRun")) != cold:
                continue
            if m.get("decodeTokensPerSecond"):
                by_task.setdefault(fell_key(h)[1], []).append(m["decodeTokensPerSecond"])
        out.append(fell(r["metrics"]["decodeTokensPerSecond"], by_task.pop(cell, []), by_task.values()))
    return out


def reference_level(previous, warm_basis):
    """Median of the previous capture's un-collapsed runs (at or above half
    its fastest) on the retry's basis, or None when nothing is judgeable."""
    vals = decodes(previous, warm_basis) or (decodes(previous, False) if warm_basis else [])
    if not vals:
        return None
    top = max(vals)
    return statistics.median([v for v in vals if v >= top / 2])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, required=True)
    ap.add_argument("--spread-flag", type=float, default=5.0)
    ap.add_argument("--ok-thermal", default=OK_THERMAL,
                    help="comma list; empty/missing states always pass")
    ap.add_argument("--jsonl")
    ap.add_argument("--previous", nargs="*", default=[],
                    help="records of the quarantined capture this retry replaces "
                         "(.json files, or one .jsonl); enables LEVEL")
    ap.add_argument("--history", nargs="*", default=[],
                    help="earlier records of the same phone, runtime and model file, any task "
                         "(.json files, or one .jsonl); enables FELL")
    ap.add_argument("--basis", choices=("auto", "cold", "counted"), default="auto",
                    help="cold = judge only the coldRun records (one per two-iteration "
                         "launch; the Android runner's context-prompt cells); counted = only the "
                         "records of the pass that counts (its launches of two passes)")
    ap.add_argument("--no-spread", action="store_true",
                    help="judge warm runs by COLLAPSE's 50%% bar, never by --spread-flag (a phone's CPU cells: "
                         "the clock alone spreads their launches by 15 to 30 %%)")
    ap.add_argument("files", nargs="*")
    a = ap.parse_args()

    try:
        recs = load_records(a.jsonl, a.files)
    except (OSError, json.JSONDecodeError) as e:
        print(f"SHORT 0 ({e.__class__.__name__})")
        return 1
    judged = {"auto": list, "cold": cold_only, "counted": counted_only}[a.basis]
    recs = judged(recs)
    recs = recs[-a.runs:]
    if len(recs) < a.runs:
        print(f"SHORT {len(recs)}")
        return 1

    dead = sum(1 for r in recs
               if not r.get("metrics", {}).get("decodeTokensPerSecond"))
    if dead:
        print(f"DEAD {dead}")
        return 1

    loops = sum(degenerate(reply_of(r)) for r in recs)

    flagged = ""    # said after LEVEL: a re-run far under what it replaces is not only hot or uneven
    ok = set(a.ok_thermal.split(",")) | {"", None}
    states = [r.get("metrics", {}).get("initialThermalState") for r in recs]
    if any(s not in ok for s in states):
        flagged = "HOT " + ",".join(str(s) for s in states)

    warm = [m["decodeTokensPerSecond"] for r in recs
            for m in [r.get("metrics", {})]
            if not m.get("coldRun") and a.basis != "counted" and not a.no_spread]
    if len(warm) > 1:
        med = statistics.median(warm)
        spread = (max(warm) - min(warm)) / med * 100 if med else 0.0
        if spread > a.spread_flag:
            flagged = flagged or f"SPREAD {spread:.1f}"
    if not warm:
        cold = [r["metrics"]["decodeTokensPerSecond"] for r in recs]
        if len(cold) > 1:
            med = statistics.median(cold)
            if med:
                # slowest under half the median, or the median under half the
                # fastest: the same signature seen from either side
                low = min(min(cold) / med, med / max(cold))
                if low < 0.5:
                    flagged = flagged or f"COLLAPSE {low * 100:.0f}"
    if a.history:
        one = len(a.history) == 1 and a.history[0].endswith(".jsonl")
        try:
            history = load_records(a.history[0] if one else None, [] if one else a.history)
        except (OSError, json.JSONDecodeError) as e:
            print(f"HISTORY_ERROR {e.__class__.__name__}")  # an unread history is no pass
            return 1
        low = [s for s in fallen_runs(recs, history) if s is not None]
        if low:
            flagged = flagged or f"FELL {len(low)} {min(low) * 100:.0f}"
    if a.previous:
        # a retry judged on its own runs passes when it is uniformly slow;
        # its level is judged once, here, on the capture it replaces
        try:
            previous = load_records(a.previous[0] if len(a.previous) == 1 and
                                    a.previous[0].endswith(".jsonl") else None,
                                    a.previous if not (len(a.previous) == 1 and
                                                       a.previous[0].endswith(".jsonl")) else [])
        except (OSError, json.JSONDecodeError):
            previous = []
        previous = judged(previous)
        ref = reference_level(previous, bool(warm))
        cur = warm if warm else [r["metrics"]["decodeTokensPerSecond"] for r in recs]
        if ref and cur:
            cur_med = statistics.median(cur)
            if cur_med < ref / 2:
                print(f"LEVEL {cur_med / ref * 100:.0f}")
                return 1
    flagged = flagged or (f"DEGENERATE {loops}" if loops else "")
    print(flagged or "OK")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
