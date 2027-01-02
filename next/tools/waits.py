"""Should a finished set wait before its numbers go on the page?

waits.py VIEW.json FOLDER [--alone | --why [EARLIER]] [--json]

VIEW.json is the page's own data, FOLDER the set. Its reply speed is laid beside the page's latest number of the same row, program, file, release
and build, each kind of reply (the first one of a launch, the later ones) beside its own kind, measured with the same conditions, context length
and threads. More than 20 % away: it waits. Where the page has no such number, it says so, and nothing is said about the speed.
A set of a kind that the page has not got from that machine yet (its task, or its program) waits too, because nothing can be laid beside it.
first_of_kind.py beside this file asks what can be asked of such a set.
A set without a pause between the replies, of which the page has no number without one, waits only when it is more than 20 % slower than one
with a pause: it should be at least as fast.
A set with a garbled reply (three words or more twice in a row, "on on the box in in room 9 is is") waits whatever its speed is.

It ends with 0 when the set waits, with 7 when it may go, with 3 when the page itself is not as this expects (then it says nothing about the
set). Any other end means that it could not be told. It prints why.
--why: instead of 0 it ends with 5 when the set waits for nothing but being the first of its kind, and with 6 when it waits for nothing but
reply speeds far from the page.
EARLIER: a folder of the same rows that was as far away another day. A speed within 10 % of that one is no accident and is told, and the set does
not wait for it, unless it is of the same night or the page got a number in between. It ends with 4 when the two differ too.
--alone: the set was planned with one program. Then every row needs a number of that program and file on the page, measured with the same pause,
and its reply speed stays within 20 % of the latest. Where the row has numbers of another runtime, it also waits for a change, up or down, that is
larger than the swing of the set's own launches (at least 2 %): nothing was measured beside it, and the change would move it against the others.
--json: prints {"waits": [...], "words": "..."} instead of the words alone. The reasons are far, first, garbled, nothing measured and alone.

The speed of reading the question is printed too, but nothing waits for it: it moves more from day to day.
This file stands alone: it can be taken out of the repository and run by itself. next/tools/door.py asks it about each set that the page has not got."""
import json, re, statistics as st, sys
from datetime import datetime, timedelta
from pathlib import Path
LIMIT, TWICE, LOOK = .2, .1, {"decode_tps": "decode", "prefill_tps": "prefill"}
value = lambda n, k: ((n.get("values") or {}).get(k) or {}).get("v")
plain = lambda text: str(text or "").lstrip("v")      # one release is written with and without the v
order = lambda text: [int(x) for x in re.findall(r"\d+", plain(text))]
def pause(n):      # a pause between replies makes llama.cpp up to a quarter slower on a Mac, so a number with one is not laid beside a number without. The page marks the ones whose command does not say it
    text = n.get("command") or ""
    found = re.search(r"--rest[ =]([\d.]+)", text if isinstance(text, str) else " ".join(map(str, text)))
    return bool(n.get("paused") or found and float(found[1]))
DOUBLE = re.compile(r"(?<![^\W_])([^\W\d_]+)(?=[ \t]+\1(?![^\W_]|-))", re.I)      # wider than the words of next/replies.py, because here a person reads what it finds: "on on-device models" is no such word
def garbled(d):      # every record is read, also one of a launch that failed: {row: [(record, what it says twice, the reply, the record's name)]}
    rows = {}
    for p in sorted(d.glob("[0-9]*.json")):
        rec = json.loads(p.read_text("utf-8"))
        for text in [rec.get("reply"), *(x.get("reply") for x in rec.get("passes") or [])]:
            if isinstance(text, str) and len(found := [m[1] for m in DOUBLE.finditer(text)]) > 2:
                rows.setdefault(f"{rec.get('runtime')} {rec.get('model')} {rec.get('task')}", []).append((rec, " ".join(f"{w} {w}" for w in found[:3]), text, p.name)); break
    return rows
def who(n):      # the page and a record write one runtime for the programs that count their releases apart
    word = (n.get("program") or n["runtime"]).split()[0]
    if n["runtime"] == "mlx": return "mlx-swift" if "swift" in word else "mlx-lm"
    return word.replace("-ep-", "-").removesuffix("-cpu") if n["runtime"] == "onnxruntime-genai" else n["runtime"]
def same(x, y): return x is None or y is None or str(x) == str(y)      # what one of the two does not say stops no comparison
def like(n, rec, role):      # is the page's number one of this kind of reply, and were both asked in the same way?
    a, b = ({k: v for k, v in (x.get("conditions") or {}).items() if v and k not in ("reply", "context")} for x in (n, rec))
    ours = rec.get("context") or (rec.get("conditions") or {}).get("context")
    return (n.get("conditions") or {}).get("reply", "later") == role and a == b and same(n.get("context"), None if ours == "usual" else ours) and \
        same((n.get("settings") or {}).get("threads"), (rec.get("settings") or {}).get("threads"))
def replies(d, r, ended):      # the last record of a row, and the middle of each launch by kind of reply
    a, now, rec = r["asked"], {}, None
    for name in [name for l in r.get("launches", []) for name in ended.get(l["id"], [])]:
        rec = json.loads((d / name).read_text("utf-8"))
        for role in dict.fromkeys(p.get("role", "later") for p in rec["passes"] if p.get("counts")):
            for k in LOOK:
                if v := [value(p, k) for p in rec["passes"] if p.get("counts") and p.get("role", "later") == role and value(p, k)]: now.setdefault(role, {}).setdefault(k, []).append(st.median(v))
    return a, now, rec
def read(d):
    log = d / "events.jsonl"
    events = [json.loads(l) for l in (log.read_text("utf-8") if log.is_file() else "").splitlines() if l.strip()]
    return json.loads((d / "plan.json").read_text("utf-8")), events, {e["launch"]: e["records"] for e in events if e.get("what") == "ended" and e.get("how") == "ok"}
def evening(rec):      # as the page counts days: a night belongs to the evening before it
    try: return (datetime.fromisoformat(rec["start"].replace("Z", "+00:00")) - timedelta(hours=12)).date().isoformat()
    except (AttributeError, KeyError, TypeError, ValueError): return ""
def one(a): return a["runtime"], plain(a.get("release")), a["model"], a["processor"], a["task"], a.get("file_mark"), (a.get("settings") or {}).get("build")
def speeds(d):
    """The reply speeds of a set by row and kind of reply: {(row, kind): (speed, evening, (machine, with a pause))}"""
    plan, _, ended = read(d)
    found = {}
    for r in plan["rows"]:
        a, now, rec = replies(d, r, ended)
        for role, turns in now.items():
            if turns.get("decode_tps"): found[one(a), role] = st.median(turns["decode_tps"]), evening(rec), (rec.get("machine"), pause(rec))
    return found
class Page:
    """The page's data, looked through once for all the sets that are laid beside it."""
    def __init__(self, view):
        numbers = self.numbers = view["numbers"]
        for n in numbers.values(): who(n), n["release"], n["file"].get("mark"), n["day"], n["values"].get("decode_tps"), n["conditions"]["reply"]
        self.rows = {}
        for x in view["rows"]:
            x["condition"], x["cells"].values()
            self.rows.setdefault((x["machine"], x["model"], x["task"], x["processor"]), []).append(x)
        self.kinds = {(x["machine"], x["task"]) for x in view["rows"] if any(cell.get("all") for cell in x["cells"].values())}
        self.kinds |= {(x["machine"], who(numbers[str(i)])) for x in view["rows"] for cell in x["cells"].values() for i in cell.get("all", []) if str(i) in numbers}
    def of(self, machine, model, task, processor):
        return {str(i): self.numbers[str(i)] for x in self.rows.get((machine, model, task, processor), []) for cell in x["cells"].values() for i in cell.get("all", []) if str(i) in self.numbers}.values()
class Answer:
    """What was found. garbled = rows with such a reply, alone = words of --alone, far = the rows whose reply speed is far away, differ = those of them
    that are not as EARLIER either, passed = the page has a number of a later evening than one of them"""
    def __init__(self):
        self.garbled, self.words, self.far, self.differ = {}, [], set(), set()
        self.nothing = self.first = self.alone = self.passed = False
    def text(self):
        return "; ".join(dict.fromkeys([*(f"{row}: a garbled reply in {len(x)} starts ({x[0][3]}: {x[0][1]})" for row, x in self.garbled.items()), *self.words]))
    def waits(self):
        return [word for word, is_so in (("nothing measured", self.nothing), ("garbled", self.garbled), ("alone", self.alone), ("first", self.first), ("far", self.far)) if is_so]
def ask(page, d, earlier=None, alone=False):
    """earlier = the speeds() of the set of another day"""
    plan, events, ended = read(d)
    answer = Answer()
    found = answer.words
    if plan["rows"] and not events:
        answer.nothing = True; found.append("nothing in it says what was measured"); return answer
    answer.garbled = garbled(d)
    for r in plan["rows"]:
        a, now, rec = replies(d, r, ended)
        if not rec: continue
        rec.setdefault("runtime", a["runtime"]); rec.setdefault("conditions", a["conditions"])
        new = [what for what in (a["task"], who(rec)) if (rec["machine"], what) not in page.kinds]
        for what in new:
            answer.first, text = True, f"the first of its kind on this machine ({what})"
            if text not in found: found.append(text)
        build = (rec.get("settings") or {}).get("build") or (a.get("settings") or {}).get("build")
        there = page.of(rec["machine"], a["model"], a["task"], a["processor"])
        mine = [n for n in there if who(n) == who(rec) and n["file"].get("mark") == a["file_mark"] and n.get("session") != rec.get("set") and (not build or (n.get("settings") or {}).get("build") in (None, build))]
        main = "later" if "later" in now else next(iter(now), None)      # the reply that the page shows first
        if alone:
            k, turns = "decode_tps", now.get(main, {}).get("decode_tps")
            have = [n for n in mine if like(n, rec, main) and value(n, k) and pause(n) == pause(rec)]
            newest = max((order(n["release"]) for n in have), default=None)      # the page shows the newest release, also when an older one was measured after it
            have = [n for n in have if plain(n["release"]) == plain(a["release"])] or [n for n in have if order(n["release"]) == newest]
            text = f"{a['runtime']} alone, and the page has no number of this row, program and file"
            if have and turns:
                last = max(have, key=lambda n: n["day"]); was, is_ = value(last, k), st.median(turns); swing = max(.02, (max(turns) - min(turns)) / is_)
                text = f"{a['runtime']} alone, decode {was:.1f} ({last['release']}) -> {is_:.1f} ({(is_ / was - 1) * 100:+.0f} %)"
                beside = any(n["runtime"] != rec["runtime"] and like(dict(n, context=None, settings=None), rec, main) for n in there)
                if abs(is_ / was - 1) <= (min(LIMIT, swing) if beside else LIMIT): text = ""
            if text: answer.alone = True; found.append(text)
        for role, turns in now.items():
            these = [n for n in mine if plain(n["release"]) == plain(a["release"]) and like(n, rec, role)]
            kind = "" if role == "later" else f"{role} reply, "
            if role == main and not new and not any(value(n, "decode_tps") for n in these):
                found.append(f"{a['runtime']} {a['release']} {kind}nothing like it on the page yet")
            for k, word in LOOK.items():
                have = [n for n in these if value(n, k) and pause(n) == pause(rec)]
                slower = not have and not pause(rec)
                if slower: have = [n for n in these if value(n, k)]
                if not have or not turns.get(k): continue
                was, is_ = value(max(have, key=lambda n: n["day"]), k), st.median(turns[k])
                if (1 - is_ / was if slower else abs(is_ / was - 1)) <= LIMIT: continue
                other, day = (earlier or {}).get((one(a), role), (None, ""))[:2] if k == "decode_tps" else (None, "")
                # Two of one night are no two days. And where the page got a number on that day or later, these two are not one after the other.
                if day and (evening(rec) <= day or max(n["day"] for n in have) >= day): other = None
                again = other and abs(is_ / other - 1) <= TWICE
                if k == "decode_tps" and not again:
                    answer.far.add((one(a), role)); answer.differ |= {(one(a), role)} if other else set(); answer.passed |= "" < evening(rec) < max(n["day"] for n in have)
                found.append(f"{a['runtime']} {a['release']} {kind}{word} {was:.1f} -> {is_:.1f} ({(is_ / was - 1) * 100:+.0f} %{', the page has it with a pause' if slower else ''}{f', another day {other:.1f}' if other else ''})")
    return answer
def main(args):
    as_json = "--json" in args
    args = [x for x in args if x != "--json"]
    d, asked = Path(args[1]), args[2:]
    earlier = speeds(Path(asked[1])) if "--why" in asked and len(asked) > 1 else None
    try: page = Page(json.loads(Path(args[0]).read_text("utf-8")))
    except Exception as e:
        print(f"{type(e).__name__}: {e}"); return 3
    x = ask(page, d, earlier, "--alone" in asked)
    print(json.dumps(dict(waits=x.waits(), words=x.text()), ensure_ascii=False) if as_json else x.text())
    if x.nothing or x.garbled or x.alone or "--why" not in asked: return 0 if x.waits() else 7
    return 7 if not x.far and not x.first else 0 if x.far and x.first else 5 if x.first else 4 if x.differ else 6
if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__); sys.exit(2)
    sys.exit(main(sys.argv[1:]))
