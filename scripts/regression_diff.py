#!/usr/bin/env python3
"""Two sets of GSM8K scores side by side: did the accuracy of a model file fall with a new engine version?

  budget-mode-rule   a budget/mode mismatch (max_tokens, thinking) is NOT a comparison —
           such pairs are marked NOT-COMPARABLE, never scored.

Pairs join on the tag of the report.

  # fresh regression captures vs the published rows with the same tags
  python3 scripts/regression_diff.py quality --candidate-dir results/quality/regression/<dir>

  # explicit pair of published tags
  python3 scripts/regression_diff.py quality \\
      --baseline-tag litertlm-gemma4-e2b-wna8o8-measured \\
      --candidate-tag litert-gemma4-e2b-v0150-off

Exit code 1 iff a pair's verdict is REGRESSION (loop/CI-usable). Reads results/summary/quality.csv,
regenerating the summary first via build_summary.py (--no-rebuild to skip).

Speed and memory have one rule, that of ./bench digest: ./bench regress measures and compares, and
  ./bench digest --subject <runtime> --run <folder of results/raw> --baseline engine:<version> --print
compares what is stored.
"""
import argparse
import csv
import glob
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "results", "summary")
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def rebuild_summary():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import build_summary
    build_summary.main([])  # its own arguments, never this command's


def load_csv(name):
    with open(os.path.join(SUMMARY, name)) as fh:
        return list(csv.DictReader(fh))


# ---------------- quality ----------------

def quality_row_by_tag(rows, tag, exclude_regression):
    hits = [r for r in rows if r["tag"] == tag]
    if exclude_regression:
        hits = [r for r in hits if "/regression/" not in r["source"]]
    return hits


def compare_quality_pair(base, cand, threshold_pts):
    """One verdict line for a (baseline row, candidate row) pair from quality.csv."""
    problems, cautions = [], []
    if base["max_tokens"] != cand["max_tokens"]:
        problems.append(f"max_tokens {base['max_tokens']} vs {cand['max_tokens']} (budget-mode-rule)")
    # thinking blocks only when BOTH sides recorded it and they differ; pre-v1 reports
    # never recorded it (the tag suffix carried the mode), so absence is noted, not fatal
    bt, ct = base.get("thinking") or "", cand.get("thinking") or ""
    if bt and ct and bt != ct:
        problems.append(f"thinking {bt} vs {ct} (budget-mode-rule)")
    elif bt != ct:
        cautions.append("thinking unrecorded on one side (pre-v1 report)")
    if problems:
        return "NOT-COMPARABLE", "; ".join(problems)
    b_acc, c_acc = float(base["acc"]), float(cand["acc"])
    b_n, c_n = int(base["n"]), int(cand["n"])
    delta = (c_acc - b_acc) * 100
    # binomial sd of the baseline accuracy at the candidate's n — the yardstick for
    # whether a delta is noise (n=100 at 90% => ~3 points)
    sd = 100 * math.sqrt(max(b_acc * (1 - b_acc), 1e-9) / max(c_n, 1))
    note = f"{b_acc*100:.1f} -> {c_acc*100:.1f} ({delta:+.1f} pts, ~1sd={sd:.1f})"
    if cautions:
        note += "  [" + "; ".join(cautions) + "]"
    if b_n != c_n:
        note += f"  [n {b_n} vs {c_n} — protocol pins n; verdict withheld]"
        return "NOT-COMPARABLE", note
    if delta < -threshold_pts:
        return "REGRESSION", note
    if delta > threshold_pts:
        return "IMPROVED", note
    return "OK", note


RECORDS = []  # machine verdicts, written by --json-out


def record(mode, verdict, label, note, **extra):
    RECORDS.append({"mode": mode, "verdict": verdict, "cell": label,
                    "note": note, **extra})


def run_quality(args):
    rows = load_csv("quality.csv")
    pairs = []
    if args.candidate_dir:
        cdir = os.path.relpath(os.path.abspath(args.candidate_dir), ROOT)
        cand_rows = [r for r in rows if r["source"].startswith(cdir + os.sep)
                     or os.path.dirname(r["source"]) == cdir]
        if not cand_rows:
            # candidate dir may hold reports newer than the last summary build —
            # read them directly (they are schema-v1, written by parity_gsm8k.py)
            for f in sorted(glob.glob(os.path.join(args.candidate_dir, "gsm8k_*.json"))):
                d = json.load(open(f))
                cand_rows.append({
                    "source": os.path.relpath(f, ROOT), "tag": d.get("tag"),
                    "n": str(d.get("n")), "correct": str(d.get("correct")),
                    "acc": str(d.get("acc")), "max_tokens": str(d.get("max_tokens")),
                    "thinking": str(d.get("conditions", {}).get("thinking", "")),
                    "engine_version": d.get("engineVersion") or "",
                })
        if not cand_rows:
            print(f"no candidate reports under {args.candidate_dir}", file=sys.stderr)
            return 2
        for c in cand_rows:
            bases = quality_row_by_tag(rows, c["tag"], exclude_regression=True)
            bases = [b for b in bases if b["source"] != c["source"]]
            pairs.append((bases[-1] if bases else None, c))
    else:
        if not (args.baseline_tag and args.candidate_tag):
            print("quality mode needs --candidate-dir or --baseline-tag/--candidate-tag",
                  file=sys.stderr)
            return 2
        b = quality_row_by_tag(rows, args.baseline_tag, exclude_regression=False)
        c = quality_row_by_tag(rows, args.candidate_tag, exclude_regression=False)
        if not b or not c:
            print(f"tag not found: {args.baseline_tag if not b else args.candidate_tag}",
                  file=sys.stderr)
            return 2
        pairs.append((b[-1], c[-1]))

    worst = 0
    print("\n== quality (GSM8K) ==")
    for base, cand in pairs:
        if base is None:
            print(f"NO-BASELINE      {cand['tag']}  (no published row with this tag)")
            record("quality", "NO-BASELINE", cand["tag"], "no published row with this tag")
            continue
        verdict, note = compare_quality_pair(base, cand, args.threshold_points)
        eng = ""
        if cand.get("engine_version") or base.get("engine_version"):
            eng = f"  [{base.get('engine_version') or 'pre-stamp'} -> " \
                  f"{cand.get('engine_version') or 'pre-stamp'}]"
        print(f"{verdict:16} {cand['tag']}  {note}{eng}")
        record("quality", verdict, cand["tag"], note,
               metric="gsm8k_acc",
               base_acc=base.get("acc"), cand_acc=cand.get("acc"),
               base_n=base.get("n"), cand_n=cand.get("n"),
               base_engine=base.get("engine_version") or None,
               cand_engine=cand.get("engine_version") or None,
               model_id=cand.get("model_id") or None)
        if verdict == "REGRESSION":
            worst = 1
    return worst


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["quality"])
    ap.add_argument("--candidate-dir", help="quality: dir of fresh gsm8k_*.json reports")
    ap.add_argument("--baseline-tag")
    ap.add_argument("--candidate-tag")
    ap.add_argument("--threshold-points", type=float, default=3.0,
                    help="quality: accuracy delta (points) treated as real (default 3 ~ 1sd at n=100)")
    ap.add_argument("--no-rebuild", action="store_true",
                    help="skip regenerating results/summary/ first")
    ap.add_argument("--json-out", help="write the verdicts for a program")
    if sys.argv[1:2] == ["device"]:
        ap.error("speed and memory have one rule, that of ./bench digest: "
                 "./bench digest --subject <runtime> --run <folder of results/raw> --baseline engine:<version> --print")
    args = ap.parse_args()
    if not args.no_rebuild:
        rebuild_summary()
    rc = run_quality(args)
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        payload = {"mode": args.mode, "baseline": args.baseline_tag,
                   "candidate": args.candidate_tag or args.candidate_dir,
                   "thresholds": {"points": args.threshold_points},
                   "exit_code": rc, "verdicts": RECORDS}
        json.dump(payload, open(args.json_out, "w"), indent=2)
        print(f"\nwrote {args.json_out} ({len(RECORDS)} verdicts)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
