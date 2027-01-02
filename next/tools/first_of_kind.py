"""May the first set of its kind go to the page, although nothing like it is there to lay it beside (waits.py: "the first of its kind")?

first_of_kind.py VIEW.json FOLDER [FILES.jsonl]

It asks what a reader asks, and every answer must be good:
1 each planned launch ended well and gave its records, and each row has a reply speed;
2 each record names the model, question, release and file of the plan and ended with 0; each reply has words in it, no unreadable signs, and is not one piece said again and again; it ran on the processor that was asked, with a file that is not made for another one, and the phone was not warm;
3 the launches of one row lie within SWING of their middle, in the reply speed and in the speed of reading the question from the second reply on;
4 the program uses as many threads as the page's newest number of it on that machine, where both say it;
5 the reply speed is one that this machine can have: beside the same file with other questions (SAME), or, for a file that the page has not got, beside the other models of the same program there, by size (SIZE: speed x bytes, three models or more; FILES.jsonl is the list next/lists/files.jsonl);
6 the time to the first text, the speed of reading and the length of the question fit together (FIRST: 0.99 to 1.35 in 1,137 replies, and SLOW_START for ONNX Runtime), both speeds agree with the clock outside where the record has it (CLOCK), and the memory lies near the same file's or, by size, the other models' (ROOM).
A program that the page has not got on that machine has nothing of the kind: a person reads it.

It ends with 0 when it found nothing wrong, with 3 when something is for a person to read, and with anything else when it could not be told. One line says why.
SAME and SIZE hold 93 and 90 of 100 of the page's own numbers of 2027-01-02 (1,815 and 662 of them), each laid beside the others in the same way. A wrong limit sends a good set to a person; it lets nothing through that the other questions stop.
This file stands alone: it can be taken out of the repository and run by itself."""
import json, re, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path
SWING, SAME, SIZE, FIRST, ROOM = .25, (.55, 1.6), (.4, 2.25), (.9, 1.5), ((.45, 6), (.15, 8.6))
SLOW_START, CLOCK = 12, (.85, 1.05)      # ONNX Runtime's first text comes up to 9.6 times later than its reading speed says; and a reply speed beside the one that our own clock saw from outside (0.89 to 1.00 in 924 replies)
def value(n, k): return ((n.get("values") or {}).get(k) or {}).get("v")
def speed(n): return value(n, "decode_tps")
def threads(x): return (x.get("settings") or {}).get("threads")
def made_here(place, rec, a):      # as is_here of next/read_lists.py
    runtime = place.get("runtime", a["runtime"])
    return place.get("machine", "*") in ("*", rec["machine"], f"kind:{rec.get('kind')}") and place.get("processor", "*") in ("*", a["processor"]) and a["runtime"] in ([runtime] if isinstance(runtime, str) else runtime)
def reply(p):
    text = p.get("reply")
    if not isinstance(text, str): return None      # a task that keeps no text says nothing here
    words, many = re.findall(r"\w+", text), p.get("reply_tokens") or 0
    if not words: return "a reply without a word"
    if many > 8 and len(words) < many / 12: return f"{many:g} tokens, {len(words)} words"
    if sum(c == "\ufffd" or c < " " and c not in "\n\t\r" for c in text) > max(2, len(text) * .02): return "unreadable signs"
    if len(words) >= 12 and len(set(three := list(zip(words, words[1:], words[2:])))) < len(three) / 2: return "it says the same again and again"
    if len(words) >= 40 and (most := Counter(zip(words, words[1:], words[2:])).most_common(1)[0][1]) > len(words) / 9: return f"one piece {most} times"
def look(view, d, size, made=()):
    numbers, why = view["numbers"], []
    plan = json.loads((d / "plan.json").read_text("utf-8"))
    ended = {e["launch"]: e for l in (d / "events.jsonl").read_text("utf-8").splitlines() if l.strip() and (e := json.loads(l)).get("what") == "ended"}
    if not plan["rows"]: return ["no row was planned"]
    for r in plan["rows"]:
        a = r["asked"]; name = f"{a['runtime']} {a.get('release') or ''} {a['model']} {a['processor']} {a['task']}"; speeds, rec, reads, room, late = [], None, [], [], []
        m = dict(made).get(a["file_mark"])
        if not r.get("launches"): why.append(f"{name}: no start was planned")
        for l in r.get("launches", []):
            e = ended.get(l["id"])
            if not e or e.get("how") != "ok" or not e.get("records"): why.append(f"{name}: a start without records"); continue
            for f in e["records"]:
                rec = json.loads((d / f).read_text("utf-8")); counted = [p for p in rec["passes"] if p.get("counts")]; v = [x for p in counted if (x := speed(p))]
                if v: speeds.append(st.median(v))
                else: why.append(f"{name}: a start without a reply speed")
                if m and not any(made_here(p, rec, a) for p in m): why.append(f"{name}: the file is made for {json.dumps(m)}")
                if (r.get("wants") or {}).get("answer") and not isinstance(rec.get("reply"), str): why.append(f"{name}: a start without its reply")
                why += [f"{name}: {x}" for p in [*counted, {"reply": rec.get("reply")}] if (x := reply(p))]
                for p in counted:
                    first, read, long = value(p, "ttft_ms"), value(p, "prefill_tps"), p.get("prompt_tokens")
                    out, many = p.get("outside") or {}, p.get("reply_tokens") or 0; began, ended_at = out.get("first_text_ms") or 0, out.get("last_text_ms") or 0
                    if many > 8 and ended_at > began > 0 and speed(p) and not CLOCK[0] <= speed(p) / ((many - 1) / (ended_at - began) * 1000) <= CLOCK[1]: why.append(f"{name}: {speed(p):.1f} a second, and our own clock saw {(many - 1) / (ended_at - began) * 1000:.1f}")
                    if first and began: late.append((began - first) / (300 + began / 10))
                    if first and read and long and not FIRST[0] <= first / 1000 * read / long <= (SLOW_START if a["runtime"].startswith("onnxruntime") else FIRST[1]): why.append(f"{name}: the first text came after {first:.0f} ms, {long:g} tokens were read at {read:.0f} a second")
                    if x := value(p, "memory_mb"): room.append(x)
                plain = lambda x: str(x or "").lstrip("v")
                if other := [k for k, x, y in (("model", rec.get("model"), a["model"]), ("question", rec.get("task"), a["task"]), ("release", plain(rec.get("release")), plain(a.get("release"))), ("file", (rec.get("file") or {}).get("mark"), a["file_mark"]), ("exit code", rec.get("exit"), 0), ("state", rec.get("broken") or None, None)) if x != y]: why.append(f"{name}: a record has another {', '.join(other)} than the plan")
                if rec.get("processor") != a["processor"]: why.append(f"{name}: a start does not say that it ran there")
                why += [f"{name}: the phone was warm. {x}" for when in ("before", "after") if (x := ((rec.get("state") or {}).get(when) or {}).get("warm"))]
                if v := [x for p in counted if p.get("role") == "later" and (x := value(p, "prefill_tps"))]: reads.append(st.median(v))
        if not speeds: why.append(f"{name}: no reply speed"); continue
        if late and not -.1 <= st.median(late) <= 1: why.append(f"{name}: the first text is told at another time than our own clock saw it")
        mid = st.median(speeds); program = rec.get("runtime") or a["runtime"]
        if max(abs(x / mid - 1) for x in speeds) > SWING: why.append(f"{name}: starts from {min(speeds):.1f} to {max(speeds):.1f}")
        if reads and max(abs(x / st.median(reads) - 1) for x in reads) > SWING: why.append(f"{name}: the prompt is read at {min(reads):.1f} to {max(reads):.1f}")
        beside = [(x["model"], n) for x in view["rows"] if (x["machine"], x["processor"]) == (rec["machine"], a["processor"]) for c in x["cells"].values() for i in c.get("all", [])
                  if (n := numbers.get(str(i))) and n["runtime"] == program and n.get("session") != rec.get("set") and speed(n)]
        said = [n for _, n in beside if threads(n)]
        if said and threads(a) and threads(max(said, key=lambda n: n["day"])) != threads(a): why.append(f"{name}: {threads(a)} threads, the page has it with {threads(max(said, key=lambda n: n['day']))}")
        here = [speed(n) for _, n in beside if n["file"].get("mark") == a["file_mark"]]
        if here:
            ratio = mid / st.median(here)
            there = [x for _, n in beside if n["file"].get("mark") == a["file_mark"] and (x := value(n, "memory_mb"))]
            if room and there and not ROOM[0][0] <= st.median(room) / st.median(there) <= ROOM[0][1]: why.append(f"{name}: {st.median(room):.0f} MB, the same file has {st.median(there):.0f} with other questions")
            if not SAME[0] <= ratio <= SAME[1]: why.append(f"{name}: {mid:.1f}, the same file has {st.median(here):.1f} with other questions")
            continue
        others, rooms = defaultdict(list), defaultdict(list)
        for model, n in beside:
            if model != a["model"] and (b := size.get(n["file"].get("mark"))): others[model].append(speed(n) * b); rooms[model] += [x / b for x in [value(n, "memory_mb")] if x]
        ours = size.get(a["file_mark"])
        if len(others) < 3 or not ours: why.append(f"{name}: nothing on the page to judge its speed by"); continue
        guess = st.median(map(st.median, others.values())) / ours
        rooms = [st.median(x) for x in rooms.values() if x]
        if room and len(rooms) > 2 and not ROOM[1][0] <= st.median(room) / st.median(rooms) / ours <= ROOM[1][1]: why.append(f"{name}: {st.median(room):.0f} MB, by its size about {st.median(rooms) * ours:.0f}")
        if not SIZE[0] <= mid / guess <= SIZE[1]: why.append(f"{name}: {mid:.1f}, by its size about {guess:.1f}")
    return why
def main(args):
    view = json.loads(Path(args[0]).read_text("utf-8"))
    files = [json.loads(l) for l in Path(args[2]).read_text("utf-8").splitlines() if l.strip() and not l.startswith("#")] if len(args) > 2 else []
    why = look(view, Path(args[1]), {f["mark"]: f["bytes"] for f in files if f.get("mark") and f.get("bytes")}, {f["mark"]: f["made_for"] for f in files if f.get("mark") and f.get("made_for")}); print("; ".join(dict.fromkeys(why)).replace("\n", " ")); return 3 if why else 0
if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__); sys.exit(2)
    try: code = main(sys.argv[1:])
    except Exception as e: print(f"{type(e).__name__}: {e}".replace("\n", " ")); code = 4
    sys.exit(code)
