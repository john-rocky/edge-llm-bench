"""May one side of a page be called faster than the other?

Only the launches without a profiler are asked, and scripts/render_leaderboard.py answers, as for every table of this
repository (order, not_ranked; methodology/fairness-rules.md same-state-rule). A profile makes one such launch a side, which is
never enough; `--controls` makes more, in turns that change direction.
"""
import datetime
import re

import build_summary
import render_leaderboard as board

METRIC = {"decode": "decode_tps", "prefill": "prefill_tps"}


def started(text):
    """What the phone's script wrote before a launch: {"epoch", "ceilings": {first CPU of a cluster: allowed / highest clock,
    None = the phone did not let it be read}}."""
    line = re.search(r"^STATE before epoch=(\d+)(.*)$", text, re.M)
    if not line:
        return None
    clocks = re.findall(r"policy(\d+)=(\S+)/(\S+)", line.group(2))
    return {"epoch": int(line.group(1)),
            "ceilings": {int(cpu): int(now) / int(top) if now.isdigit() and top.isdigit() else None for cpu, now, top in clocks}}


def drop(start, mask):
    """How far below its highest clock a CPU the engine may use was held at the start, in percent; None = not recorded."""
    ceilings = start["ceilings"]
    first = sorted(ceilings)
    allowed = int(mask, 16) if mask and mask != "none" else ~0
    used = [cpu for cpu, after in zip(first, first[1:] + [64]) if any(allowed >> n & 1 for n in range(cpu, after))]
    held = [ceilings[cpu] for cpu in used]
    return 100 * (1 - min(held)) if held and None not in held else None


def rows(side, launches, device, lab):
    """The side's launches without a profiler as rows of the summary, one a round. What is not recorded stays empty, and the
    rule takes it as not held."""
    rounds = {}
    for leg in launches:
        if leg["kind"] == "control" and leg["side"] == side["key"] and leg["speeds"] and leg.get("started"):
            rounds.setdefault(leg.get("round", 0), []).append(leg)
    out = []
    for legs in rounds.values():
        speed = {phase: s for leg in legs for phase, s in leg["speeds"].items()}
        fell = [drop(leg["started"], leg.get("mask")) for leg in legs]
        known = "" if None in fell else max(fell)
        mask = legs[0].get("mask") or ""
        cores, threads = build_summary.cpu_setup_of({"runtime": side["arm"], "device": {"systemName": "Android"}, "conditions": {
            "cpuSetupForm": 1, "cpuAffinity": mask if mask in ("", "none") else f"taskset {mask}", "launches": [{"engineCommand": leg.get("command")} for leg in legs]}})
        out.append({"platform": "android", "runtime": side["arm"], "engine_version": side["engine"], "model_id": side["modelId"],
                    "model_file": side["file"], "quantization": "", "task": side["task"], "campaign": "this profile", "cold_run": "True",
                    "context_tokens": str(side.get("context") or ""),
                    "device": f"{device} (DDP {lab})" if lab else device,
                    "timestamp": datetime.datetime.fromtimestamp(min(leg["started"]["epoch"] for leg in legs), datetime.timezone.utc).isoformat(),
                    "decode_tps": speed.get("decode", {}).get("tps") or "", "prefill_tps": speed.get("prefill", {}).get("tps") or "", "ttft_ms": "",
                    "gen_tokens": speed.get("decode", {}).get("tokens") or "", "prompt_tokens": speed.get("prefill", {}).get("tokens") or "",
                    "mem_footprint_median_mb": "", "mem_resident_median_mb": "", "cpu_cap_start_drop_pct": known, "cpu_cap_drop_pct": known,
                    "cpu_mask": cores, "cpu_threads": threads,
                    "cpu_capped": "" if known == "" else "true" if known > 0 else "false"})
    return out


def between(one, other, launches, phase, device="", lab=None):
    """The sentence on the speeds of two sides in one phase, or "" where one of them has none."""
    speeds = [s["speeds"]["control"].get(phase, {}).get("tps") for s in (one, other)]
    if None in speeds:
        return ""
    told = f"{other['label']} {speeds[1]:.1f}, {one['label']} {speeds[0]:.1f} tokens a second"
    if one["task"] != other["task"]:
        return f"{told}. No order: two different tasks."
    found = [rows(s, launches, device, lab) for s in (one, other)]
    if not all(found):
        return f"{told}. No order: one launch a side, and what it started from is not recorded."
    line = [(s["arm"], board.arm_row(r)) for s, r in zip((one, other), found)]
    if not all(a["n"] for _, a in line):
        return f"{told}. No order: the phone held its clocks down too far for a side's launches to count."
    asked = ("android", one["task"], *line, METRIC[phase])
    got = board.order(*asked)
    # the rule knows a file's bits by its name in a list; two builds on one file need no list
    one_file = one.get("modelSha256") and one["modelSha256"] == other.get("modelSha256")
    if not got:
        why = [w for w in board.not_ranked(*asked) if not (one_file and w.startswith("the model files "))]
        return f"{told}. No order: {'; '.join(why) or 'too near each other'}."
    own = "" if one_file or got[1] == board.SAME_BITS else ", each with its own file of the model"
    return f"{told}: {(one, other)[got[0]]['label']} is faster{own} (medians of {len(found[0])} and {len(found[1])} launches in turns)."
