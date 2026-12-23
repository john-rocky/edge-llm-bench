"""What a walk writes for a person: BISECT.md (every step with its numbers) and, when a commit was found, DRAFT.md, a
short text for the maintainers of the code. Both are made from bisect.json alone. Nothing is ever sent.
"""
import math
import os

from . import builds, judge, launches, sources, walk

UNDECIDED = "Not decided yet: scripts/changed.py has not called this change. The numbers here are those of these sessions."
PLACE = {"litert_lm": "LiteRT-LM", "litert": "LiteRT"}
WORDS = {"prefill": "prompt speed", "decode": "reply speed"}
HEAD = {"commit": "The change was found", "merge": "The change was found, a merge of several commits",
        "narrowed": "Narrowed, not found", "candidate": "One commit is left, and it was not shown to be the cause", "not-reproduced": "No drop was found", "run-state": "Not a slower build: the runs differed",
        "parts": "No one commit holds the drop", "own-build": "Not the version: our own build", "undecided": "Not decided", "waiting": "Waiting for the next session",
        "stopped": "Stopped"}


def name_of(line):
    return PLACE.get(line, line)


def link(line, sha):
    repo = sources.REPOS.get(line)
    return f"https://github.com/{repo}/commit/{sha}" if repo else sha


def pc(d):
    return f"{judge.pct(d):+.1f} %"


def table(step):
    """One line per build: its launches in the order they ran, and its level in the session."""
    rows = ["| build | launches, tok/s (place in the order) | level |", "|---|---|---|"]
    for arm in step["key"]["arms"]:
        got = [f"{x['value']:.1f} ({x['n']})" if x["value"] else f"none ({x['n']})" for x in step["launches"]
               if x["arm"] == arm and x["kind"] == "m"]
        rows.append(f"| {arm} | {', '.join(got)} | {(step.get('levels') or {}).get(arm, '')} |")
    return rows


def step_text(step):
    out = [f"### {step['n']}. {step['question']}", ""]
    if step.get("launches"):
        out += table(step) + [""]
        where = f"Device {step.get('device') or 'not named'}, session `{step['session']}`"
        out += [where + (f", noise of a launch {100 * (math.exp(math.sqrt(step['noise'][0])) - 1):.1f} %" if step.get("noise") else "") + "."]
        out += [f"- {w}" for _, w in step.get("unlike", ())] + [f"- {w}" for w in step.get("remarks", ())]
    if step.get("pins"):
        out += ["| library | older | newer | read from |", "|---|---|---|---|"]
        out += [f"| {n} | {(a or 'unknown')[:12]} | {(b or 'unknown')[:12]} | {fb if fa == fb else fa + '; ' + fb} |"
                for n, (a, b, fa, fb) in step["pins"].items()] + [""]
    return out + ["", f"**{step.get('answer', 'no answer yet')}**", ""]


def bisect_md(state):
    case, res = state["case"], state["result"]
    out = [f"# {HEAD.get(res['status'], res['status'])}: {WORDS[case['metric']]}, {case['good']} -> {case['bad']}", "", res["words"] + ".", "",
           f"Row: `{case['row']}` ({case['rowSource']}). Pass {case['pass']} of each launch counts. "
           f"The alert said {pc(case['drop']) if case.get('drop') else 'no number'}. Differences are read inside one session only.", ""]
    if not case.get("decided"):
        out += [UNDECIDED, ""]
    if res["status"] == "waiting":
        out += [f"Next session, on one device in turns: {', '.join(f'`{x}`' for x in res['needs'])}.", ""]
    for head, rows in (("Ruled out", [f"{a}: {b}" for a, b in state["ruledOut"]]), ("Smaller parts of the drop", state.get("parts", [])), ("Open", state["open"]),
                       ("Notes", state["notes"]),
                       ("Versions left out of the search", [f"{a}: {b}" for a, b in state.get("offTheWay", {}).items()])):
        if rows:
            out += [f"## {head}", ""] + [f"- {r}" for r in rows] + [""]
    stand = {k: v["note"] for k, v in state["builds"].items() if v.get("note")}
    if stand:
        out += ["## Stand-ins", ""] + [f"- `{k}`: {v}" for k, v in stand.items()] + [""]
    out += ["## Steps", ""]
    for step in state["steps"]:
        out += step_text(step)
    made = {k: v for k, v in state["builds"].items() if v["result"] in ("built", "failed")}
    if made:
        out += ["## Builds made", "", "| build | result | compiler | seconds |", "|---|---|---|---|"]
        out += [f"| {k} | {v['result']}{': ' + v['why'] if v.get('why') else ''} | {v.get('clang') or ''} | {v.get('seconds', '')} |"
                for k, v in made.items()] + [""]
    return "\n".join(out)


def shown_by(state):
    """The step that shows the found commit, the one with it taken out -> (the last such session or None, how many)."""
    want = (state["result"].get("takeOut") or {}).get("arms")
    hits = [s for s in state["steps"] if s.get("launches") and want and set(want) <= set(s["key"]["arms"]) and s.get("diffs")]
    hits = [s for s in hits if s["question"] == hits[-1]["question"]]
    return (hits[-1] if hits else None), len(hits)


def build_lines(state):
    """How somebody without this repo builds the slow version and the one without the commit."""
    res, case = state["result"], state["case"]
    line, sha = res["line"], res["point"]["sha"]
    table_ = next(s["pins"] for s in state["steps"] if s.get("pins"))
    version = case["bad"].removesuffix("-pregpu")
    out = [f"git clone https://github.com/{sources.LITERT_LM} && cd LiteRT-LM && git checkout {version} && git lfs pull"]
    flags = "--config=android_arm64 --enable_platform_specific_config"
    target = "//runtime/engine:litert_lm_advanced_main"
    if line == "litert_lm":
        return out + [f"bazelisk build {flags} {target}   # with the change", f"git revert --no-edit {'-m 1 ' if res.get('inside') else ''}{sha}",
                      f"bazelisk build {flags} {target}   # without the change"]
    pin = table_[line][1]
    return out + [f"git clone https://github.com/{sources.REPOS[line]} ../{line} && git -C ../{line} checkout {pin}",
                  f"bazelisk build {flags} --override_repository={line}=$PWD/../{line} {target}   # with the change",
                  f"git -C ../{line} revert --no-edit {'-m 1 ' if res.get('inside') else ''}{sha}",
                  f"bazelisk build {flags} --override_repository={line}=$PWD/../{line} {target}   # without the change"]


def draft_md(state):
    case, res = state["case"], state["result"]
    point, line, (step, sessions) = res["point"], res["line"], shown_by(state)
    drop, opts = res["drop"], dict(p.partition("=")[::2] for p in case["row"].split()[4:])
    short, what = point["sha"][:9], WORDS[case["metric"]]
    of = f"{case['backend'].upper()} {what} of {case['model'].split('/')[-1]}"
    head = (f"{name_of(line)} {short} lowers the {of}" if case.get("decided") else
            f"{name_of(line)} {short}: the {of} is {abs(judge.pct(drop)):.0f} % lower in these sessions, not decided yet")
    out = ["<!-- A draft for a person to read, check and rewrite. scripts/engine_bisect.py never sends it. -->", f"# {head}", ""]
    out += [] if case.get("decided") else [UNDECIDED, ""]
    out += [f"{case['model']} (`{opts.get('file', '')}`) on {step['device'] if step else 'the device'}, {case['backend'].upper()} backend: LiteRT-LM {case['bad']} "
           f"has {abs(judge.pct(drop)):.0f} % less {what} than {case['good']}, both {'built one way and ' if state.get('oneWay') else ''}launched in turns on one device.", "",
           f"The change is [{short}]({link(line, point['sha'])}) of {name_of(line)}, {point['date']}, \"{point['subject']}\"."]
    f = res["takeOut"]["facts"]
    out += [f"{case['bad']} built with that one commit taken out is {100 * (math.exp(f['midHigh']) - 1):.0f} % faster than {case['bad']} as it is "
            f"(margin {100 * f['midHighMargin']:.0f}), and {pc(f['lowMid'])} against {case['good']} (margin {100 * f['lowMidMargin']:.0f})."]
    if res["takeOut"].get("first"):
        out += [f"A session before it said the same: {100 * (math.exp(res['takeOut']['first']['midHigh']) - 1):.0f} % faster."]
    if res["takeOut"]["word"] == "both":
        out += [f"So it holds about {100 * res['takeOut']['share']:.0f} % of the drop. The rest comes from something else"
                + (": " + "; ".join(state["parts"]) if state.get("parts") else ", which was not looked for") + "."]
    if len(res.get("inside") or ()) > 1:
        out += [f"It is a merge of {len(res['inside'])} commits; which of them it is was not separated."]
    if step:
        out += ["", "## Numbers", "", "One session on one device, the builds in turns"
                + (f" (the last of {sessions}; the percentages above come from all of them):" if sessions > 1 else ":"), ""] + table(step)
    stand = [v["note"] for k, v in state["builds"].items() if v.get("note") and step and k in step["key"]["arms"]]
    out += [""] + [f"Note: {n}" for n in stand]
    out += ["", "## How to repeat it", "", "```bash"] + build_lines(state)
    ctx = f" --max_num_tokens={opts['context-tokens']}" if opts.get("context-tokens") else ""
    out += [f"# on the phone, each build in a folder of its own with its own copy of the model; the first launch writes the caches",
            f"LD_LIBRARY_PATH=. ./litert_lm_advanced_main --backend={case['backend']} --model_path=$PWD/{opts.get('file', 'model.litertlm')} "
            f"--input_prompt_file=prompt.txt{ctx} --async=false --benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0", "```",
            f"The prompt is prompts/text/{case['task']}.txt of the bench.", "", "## Ruled out", ""]
    out += [f"- {a}: {b}" for a, b in state["ruledOut"]] or ["- nothing"]
    out += ["", "## Not known", ""] + ([f"- {o}" for o in state["open"]] or ["- other devices and models were not measured"]) + [""]
    return "\n".join(out)


def write(state, folder):
    with open(os.path.join(folder, "BISECT.md"), "w", encoding="utf-8") as fh:
        fh.write(builds.public(bisect_md(state)))
    draft = os.path.join(folder, "DRAFT.md")
    if state["result"]["status"] in ("commit", "merge"):
        with open(draft, "w", encoding="utf-8") as fh:
            fh.write(builds.public(draft_md(state)))
    elif os.path.isfile(draft):
        os.remove(draft)


def money(route, args, say=print):
    """What a search on a cloud phone costs, said before its first session: one session, the most of one, and the limit of the search."""
    launches_ = 2 + 4 * args.turns
    minutes = round((launches_ * route.leg() + 300) / 60)
    usual, most = minutes * route.price, route.worst({"executionTimeout": route.longest(launches_, route.leg())})
    say(f"billed to your Cloud project: a session of two builds takes about {minutes} minutes of the phone, about {usual:.2f} dollars at Google's "
        f"list price of {route.price:g} dollars a minute, and never more than {most:.2f}")
    if most > route.max_dollars:
        return say(f"no session starts: the limit of {route.max_dollars:g} dollars (--max-dollars) is below that")
    say(f"the search stops before it costs more than {route.max_dollars:g} dollars (--max-dollars), about {int((route.max_dollars - most) / usual) + 1} sessions like this one")


def outlook(case, registry, src, route, args, say=print):
    """What the whole walk may take, said before its first session: the questions left, the sessions, the phone's minutes and
    the builds. A made-up phone with 3 % noise needed 10 to 14 sessions, so the upper end holds a third for repeats."""
    from . import routes
    w = walk.Walk(case, registry, src, routes.Nothing(route.name), None, None, args.max_sessions, args.max_builds, args.turns, say)
    good, bad = w.version(case["good"]), w.version(case["bad"])
    if not good.get("commit") or not bad.get("commit"):
        return say("  what the walk may take is not known: the commit of a version is not on record")
    diff = builds.recipe_differences(good, bad, case["backend"])
    say("  our own build: " + ("nothing to ask, both were made alike" if diff == [] else "; ".join(diff) if diff else "a compiler is not on record")
        + ("" if diff == [] else " -> one session of one source built both ways, or two builds and one session"))
    try:
        moved = w.pins(good, bad)
        way = w.on_the_way(good, bad)
        say(f"  releases on the way: {', '.join(way)}")
        unread = [n for n in walk.LIBRARIES[case["backend"]] if not all(w.libs_of(f)[n]["commit"] for f in (good, bad))]
        if unread:
            say(f"  {', '.join(unread)}: its commits could not be read, so this plan leaves its steps out")
        tries = 0
        if case.get("operator"):
            w.suspects(good, bad, moved)
            for name, hits in w.state.get("touching", {}).items():
                for p in hits:
                    say(f"    {name} {p['sha'][:9]} {p['date']} {p['subject'][:80]}")
            tries = walk.SUSPECTS
            say(f"  the ones the releases leave are taken out of {case['bad']} one by one when they are {tries} or fewer: "
                "one build and one session each")
        longest = max([len(src.line(n, *moved[n])) for n in walk.LIBRARIES[case["backend"]] if n in moved]
                      + [len(src.line("litert_lm", good["commit"], bad["commit"]))]) - 1
    except sources.Unknown as exc:
        return say(f"  what the walk may take is not known, not readable: {exc}")
    halves, gaps = math.ceil(math.log2(max(longest, 1))), max(len(way) - 1, 1)
    shorter = math.floor(math.log2(max(longest / gaps, 1)))
    say(f"  the longest line of commits has {longest}: {shorter} to {halves} steps of one build and one session each")
    asked = 1 + (diff != []) + math.ceil(math.log2(gaps)) + 1 + 2  # the drop, our build, the releases, the library, the proof twice
    low, high = asked + (0 if tries else shorter), math.ceil(4 * (asked + halves + tries) / 3)
    made = (3 + (0 if tries else shorter), 4 + halves + tries)
    text = f"expected: {low} to {high} sessions and {made[0]} to {made[1]} builds of about {builds.BUILD_MINUTES} minutes or more"
    row = getattr(route, "row", None)
    if row:
        each = round((3 + 6 * args.turns) * route.leg() / 60) + 5
        text += (f"; a session of three builds takes about {each} minutes of the phone, so {low * each} to {high * each} minutes in all"
                 + (f" (billed, {low * each * route.price:.0f} to {high * each * route.price:.0f} dollars)" if isinstance(route, routes.Ddp) else "") + f". A launch: {row.read()['estimate']['basis']}")
    say(text)
    if row and isinstance(route, routes.Ddp) and high * each * route.price > route.max_dollars:
        say(f"that can pass the limit of {route.max_dollars:g} dollars (--max-dollars): the search stops before a session that could take its cost past it, "
            "and says what it has cost")
    if high > args.max_sessions or made[1] > args.max_builds:
        say(f"the limits are --max-sessions {args.max_sessions} and --max-builds {args.max_builds}: a walk that reaches one stops there, and "
            "the same command with a higher one goes on")


def takes(case, route, args):
    """What a session with the two versions takes of an attached phone, said before the first one starts."""
    from . import routes
    launches_ = len(routes.legs_of(judge.turns([case["good"], case["bad"]], args.turns)))
    return (f"a session of {case['good']} and {case['bad']} in turns: {launches_} launches, about {round(launches_ * route.leg() / 60) + 5} minutes. It takes the phone "
            f"{route.key}: until it ends no other run of this bench gets it, and the phone stays on the cable. Ctrl-C stops the session and gives the phone back")


def dry_run(case, registry, src, route, args, folder):
    """The first session and what may follow: no build, no device, nothing billed. Public source files are read (and kept in
    the tool's cache) to name the commits; what cannot be read is said."""
    from . import routes
    print(f"{case['metric']}, {case['good']} -> {case['bad']}, row: {case['row']}  ({case['rowSource']})")
    print(f"route {route.name}; it would be kept in {folder.replace(os.path.expanduser('~'), '~')}")
    w = walk.Walk(case, registry, src, routes.Nothing(route.name) if not route.replay else route, None, None, args.max_sessions,
                  args.max_builds, args.turns, print)
    res = w.run()
    if res["status"] == "stopped":
        raise walk.Halt(res["stop"], res["words"])
    if route.replay:
        return 0
    if res["status"] == "waiting" and isinstance(route, routes.Ddp):
        # the request without the engines at hand: names from the registry, sizes of what is on this disk
        arms = [w.facts[x] for x in res["needs"]]
        files = {a["label"]: (a.get("folder") or "", {builds.TOOL: a["tool"] or "?", **registry.pins[a["label"]].get("so_files", {})}) for a in arms}
        p = route.plan(arms, judge.turns(res["needs"], args.turns), False, case["name"], files)
        job = p["jobs"][0]
        print(f"  one job on one {route.device} unit: {p['launches']} launches, about {p['minutes']} minutes of the device (billed), "
              f"{len(job['push'])} files")
        for a in job["args"]:
            print(f"    {a}")
    if isinstance(route, routes.Adb):
        print(f"  {takes(case, route, args)}")
    if not case.get("decided") and not case.get("go"):
        print("not decided yet: a build or a billed session starts when scripts/changed.py has called the change, or with --go")
    print("then:")
    outlook(case, registry, src, route, args)
    return 0
