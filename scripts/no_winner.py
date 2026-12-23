"""Which comparisons will name no faster engine, said before anything is measured.

A report calls an engine faster only under its rules (compare_starts.py, render_leaderboard.py). Some of them are decided by
the files, the program or the command, so the answer is known before the first run. This is the one place that knows it, for
every path: the list of models, --dry-run, --fetch and the first lines of a run.

    found = no_winner.beforehand("mac", files, program=path)     # [] = nothing is known against it
    for line in no_winner.lines(found, "For another model: ./bench compare --list"):
        print(line)

    No faster engine will be named for this: <why>. <what to type instead>
"""
from collections import namedtuple

import compare_extra
import compare_screen
import compare_starts
import mac_program
import model_bits
import render_leaderboard
import run_mac_matrix

LITERT, NAMES = "litert-lm", compare_screen.NAMES
# of: the part of the comparison it is about, "" = all of it. why: the reason. instead: what gives a verdict, where the reason
# itself says it; the caller knows the other files and sets
Unnamed = namedtuple("Unnamed", "of why instead", defaults=("",))
NEEDED = 1024 + 256  # tokens: what the engines' own benchmark reads and writes, so the shortest context it fits into


def heavy(file):
    """Does running the file heat the machine? By the weights read from it, as render_leaderboard._heavy, else by its size."""
    groups = (file.get("bits") or {}).get("groups") or {}
    if groups and all("weights" in group for group in groups.values()):
        return sum(group["weights"] * group["bpw"] / 8 for group in groups.values()) >= render_leaderboard.HEAVY
    return (file.get("bytes") or 0) >= render_leaderboard.HEAVY


def on_cpu(file):
    return compare_extra.on_cpu(run_mac_matrix.arm_of(file["runtime"], file.get("backend")))


def experts_apart(one, other):
    """A mixture of experts with weights of more than one width in one of two files of the same bits (render_leaderboard._step_bits)."""
    bits = [file.get("bits") or {} for file in (one, other)]
    if not all("groups" in entry and "read_from" in entry for entry in bits) or model_bits.differences(*bits):
        return False
    return None in map(render_leaderboard._step_bits, bits)


# On a Mac: (the part it is about, why, does it hold for LiteRT-LM's file and another one)
MAC = (
    ("", "a model file of 12 GB or more heats the Mac, and the engines do not take turns here", lambda one, other: heavy(one) or heavy(other)),
    ("", "one of them runs on the CPU and the other on the GPU", lambda one, other: on_cpu(one) != on_cpu(other)),
    ("writing the answer", "the model is a mixture of experts with weights of more than one width, and how many bits a step reads is not known",
     experts_apart),
)


def beforehand(platform, files=(), *, starts=compare_starts.STARTS, program=None):
    """[Unnamed] of a comparison: what is known before it runs. One about all of it stands alone.

    platform: "mac", "linux-cpu", "windows", "android" or "ios". files: the files it would run, each with "runtime" and, where
    known, "bits" and "bytes"; LiteRT-LM's with "fixed_context", the length it was made for (litertlm_context.fixed).
    starts: how often each engine starts for a task. program: the Mac's benchmark program (mac_program.find)."""
    if starts < compare_starts.STARTS:
        return [Unnamed("", "each engine starts once for a task, and one start does not show who is faster",
                        f"Without --quick each engine starts {compare_starts.STARTS} times.")]
    if platform == "android":  # render_leaderboard.pass_state: the two are not timed in the same state
        return [Unnamed("", "this command cannot do that on an Android phone yet, where llama.cpp makes a run to warm up first and LiteRT-LM "
                            "does not", "The report shows both speeds.")]
    mine = next((file for file in files if file["runtime"] == LITERT), None)
    others = [file for file in files if file["runtime"] != LITERT]
    named = [file for file in files if file.get("name")]     # two files of one engine are a pair too
    if len(named) == len(files) == 2:
        mine, others = named[0], named[1:]
    if files and platform == "mac" and mine is None and not named:
        return [Unnamed("", "the report sets LiteRT-LM against each other engine, and it has no file with these bits")]
    if mine and (fixed := mine.get("fixed_context")) and fixed < NEEDED and platform == "linux-cpu":
        return [Unnamed("", f"LiteRT-LM's file is made for {fixed:,} tokens and the benchmark needs {NEEDED:,}")]
    found = []
    if platform == "mac":
        for part, why, holds in MAC:
            pairs = [other for other in others if mine and holds(mine, other)]
            if pairs and len(pairs) == len(others) and not part:
                return [Unnamed("", why)]
            if pairs:
                names = "" if len(pairs) == len(others) else f"LiteRT-LM and {' or '.join(NAMES[file['runtime']] for file in pairs)}"
                found.append(Unnamed(" of ".join(filter(None, (part, names))) if part else names, why))
        engines = {file["runtime"] for file in files}       # two files of LiteRT-LM are both loaded again, so they can be compared
        if program and (not files or {LITERT} < engines) and mac_program.keeps_the_model(program) is False:
            found.append(Unnamed("the engines' own benchmark", "in it this version of the benchmark program loads LiteRT-LM's model "
                                 "again for every run, and the other engines keep theirs", "The long text decides it."))
    return found


def lines(found, instead=""):
    """One sentence for each, and what to type to get a verdict: the reason's own words, else the caller's where the reason is about
    all of the comparison."""
    return [" ".join(filter(None, (f"No faster engine will be named for {one.of or 'this'}: {one.why}.",
                                   one.instead or ("" if one.of else instead)))) for one in found]
