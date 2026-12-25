"""Measure an open fall with the older LiteRT-LM beside the Android pin in spare time."""
import datetime
import json
import os
import sys
import tempfile

import beside_failures
import changed
import hold_eta
import regression_watch as watch
import repeat_moved as repeat
import switches
from render_dashboard import arm_of
from validate_cells import parse_exclude_on, parse_line, twin_of

LIMITS = (60 * 60, 30 * 60)      # seconds for one sitting, then for two together
STATE = "older-beside.json"
EXHAUSTED = "asked twice, no answer"


def enabled(dj):
    try:
        return switches.read(dj.SWITCH).values["older_beside"]
    except ValueError:
        return False


def evening(dj, schedule, key, dev, args, start, runs):
    if not enabled(dj):
        return []
    try:
        return plan(dj, schedule, key, dev, args, start, runs)
    except Exception as e:  # noqa: BLE001 — optional work must leave the week intact
        dj.log(f"older beside: no sends: {type(e).__name__}: {e}")
        return []


def firing(dj, schedule, args):
    if not enabled(dj):
        return True
    try:
        with dj.line_lock(os.path.join(dj.LOG_DIR, f"older-{args.only}"), wait_s=0):
            return night(dj, schedule, args)
    except Exception as e:  # noqa: BLE001 — the week keeps its exit code
        dj.log(f"older beside: stopped: {type(e).__name__}: {e}")
        return False


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def lists(dj, schedule, key):
    """The lists a phone can run, including those resting during the temporary plan."""
    seen = set()
    for at in (datetime.datetime.min, datetime.datetime.max):
        dev = dj.schedule_at(schedule, at)["devices"][key]
        for entry in dj.tagged_lists(dev).values():
            path = entry["cells"]
            if path not in seen:
                seen.add(path)
                catalog = dj.entry_catalog(dev, path)
                with open(os.path.join(dj.ROOT, path), encoding="utf-8") as fh:
                    for line in fh:
                        if line.split()[:2] == ["android", "litert-lm"]:
                            yield path, catalog, line


def find(f, key, lines):
    for path, catalog, line in lines:
        text = line.partition("#")[0].strip()
        plat, rt, model, task, opts = parse_line(text)
        if plat != "android" or rt != "litert-lm" or "beside" in opts or "exclude" in opts:
            continue
        if "exclude-on" in opts and key in parse_exclude_on(opts["exclude-on"]):
            continue
        arm = arm_of(plat, rt, {"backend": "cpu", **opts})
        if (arm, model, task, os.path.basename(opts.get("file", "")), opts.get("context-tokens", f["context"])) == row(f):
            return path, catalog, text, opts


def row(f):
    return f["arm"], f["model_id"], f["task"], f["file"], f["context"]


def due(f, found, pins, builds):
    """The repeat runner calls the pinned line old and the beside line new, whichever was released first."""
    import pair
    path, catalog, text, opts = found
    old, pin = f["older"]["engine"], pins["android_pins"]["litert-lm"]
    if not old.startswith("v") or not pair.tag_order(old) or pair.tag_order(old) >= pair.tag_order(pin):
        return None
    build = old
    if opts.get("engine-build", "").endswith("-pregpu") and "pregpu" in builds.get(old, {}):
        build += "-pregpu"
    if build not in pins["litert-lm"] or not builds.get(old, {}).get("pregpu" if build != old else "standard"):
        return None
    words = [w for w in text.split() if not w.startswith(("runs=", "anchor="))]
    if opts.get("engine-build", "").split("-")[0] != pin:
        words = [w for w in words if not w.startswith("engine-build=")]
    words.append(f"runs={max(changed.MIN_RUNS, int(opts.get('runs', repeat.RUNS)))}")
    beside = twin_of(" ".join(w for w in words if not w.startswith("engine-build=")), {"engine-build": build, "beside": old})
    return repeat.Due(f["id"], f["model_id"], path, catalog, beside, " ".join(words), 0,
                      f"{old} beside {pin}", -abs(f["change_pct"]), pin)


def reason(f, dev):
    import pair
    if dev.get("platform") != "android":
        return {"mac": "the Mac", "iphone": "iPhone"}.get(dev.get("platform"), "rented or lab phone")
    if not f["arm"].startswith("litert-lm-"):
        return f["arm"]
    if f.get("alone") and abs(f["alone"]["value"] - f["older"]["value"]) <= 0.05 * f["older"]["value"]:
        return "back within 5 %"
    if not f.get("file") or f["file"] == "not on record" or not pair.SHA.fullmatch((f.get("sha256") or {}).get("newer") or ""):
        return "model file not on record"
    return ""


def queue(dj, schedule, key, falls, state):
    """One request per row and older build. The same launches can answer several metrics."""
    devices = schedule["devices"]
    names = {name: k for k, d in devices.items() for name in (d.get("identifier"), d.get("display")) if name}
    todo, closed = {}, []
    lines = pins = None
    for f in sorted(falls, key=lambda x: -abs(x["change_pct"])):
        if state.get(f["id"], {}).get("done"):
            continue
        who = f.get("device_key") or names.get(f["device"], f["device"])
        dev = devices.get(who, {})
        if who != key and dev.get("platform") == "android":
            continue
        why = reason(f, dev)
        if not why:
            if pins is None:
                pins = load(os.path.join(dj.ROOT, "android", "engine-pins.json"))
                index = load(os.path.join(dj.ROOT, "releases", "index.json"), {})
                builds = index.get("latest", {}).get("android-arm64", {})
            cell = f.get("cell")
            if cell:
                path = cell["list"]
                found = find(f, key, [(path, dj.entry_catalog(dev, path), cell["row"])])
            else:
                if lines is None:
                    lines = list(lists(dj, schedule, key))
                found = find(f, key, lines)
            d = due(f, found, pins, builds) if found else None
            if d:
                todo.setdefault((row(f), f["older"]["engine"]), (d, []))[1].append(f)
                continue
            why = "older build unavailable" if found else "no matching row in the phone's lists"
        closed.append(([f], why))
    return list(todo.values()), closed


def history():
    """Use exactly the page's counted launches, including its choice between first and later replies."""
    before = sys.path[:]
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "history_page"))
        import news
        import records
        import standings
        return news, records, standings
    finally:
        sys.path[:] = before


def points(dj, campaign, rows):
    _, records, standings = history()
    folder = records.Folder(os.path.join(dj.ROOT, "results"))
    out = []
    for version in sorted({r["engine_version"] for r in rows}):
        group = []
        for r in rows:
            if r["engine_version"] != version:
                continue
            path = os.path.join(dj.ROOT, r["source"])
            record = records.read_json(path) or {}
            details = records._details(folder, path, record, "")
            if not record:
                details["_sha256"] = r.get("model_sha256", "")
            group.append(dict(r, **details))
        if not repeat.one(group, "_sha256"):
            return []
        out.append(dict(standings.make_point(campaign, version, group), night=0))
    return out


def answer(f, pin, measured):
    """One sitting, never the two nights of the original fall."""
    import pair
    news, _, _ = history()
    old, metric = f["older"]["engine"], f["metric"]
    for a, b in watch.measured_beside(measured, old, pin, metric):
        if not pair.SHA.fullmatch(a["sha256"]) or a["sha256"] != b["sha256"]:
            continue
        a, b = news._answers(a, b, metric)
        left, right = news._side(a, metric), news._side(b, metric)
        n = min(left["n"], right["n"])
        if n < changed.MIN_RUNS or not left["median"] or not right["median"]:
            continue
        found = changed.verdict([(min(a["began"], b["began"]), left, right)], "android", news._where(b, metric),
                                first=metric in news.SPEEDS and bool(news.answer_of(b)))
        word = {1: "higher", -1: "lower", 0: "no clear difference"}[found["sign"]]
        note = changed.words(found)
        return (f"On the present model file ({b['sha256'][:12]}), {pin} against {old}, in turns, {n} starts each: "
                f"{metric} {right['median']:.4g} against {left['median']:.4g}, {word}" + (f" ({note})" if note else ""))
    return ""


def result(dj, d, f, sessions, campaign=""):
    """Read an existing pair too, even if the entry names an intermediate version."""
    old, pin = f["older"]["engine"], d.release
    mine = {}
    for name, rows in sessions.items():
        mine[os.path.basename(name)] = [r for r in rows if repeat.same_file("android", f["model_id"], f["file"], r["model_file"])
                                        and (not f["context"] or r["context_tokens"] == f["context"])]
    for name, rows in reversed(list(mine.items())):
        if campaign and name != os.path.basename(campaign):
            continue
        both = [r for r in rows if r["engine_version"] in (old, pin)]
        if len({r["engine_version"] for r in both}) != 2:
            continue
        measured = points(dj, name, both)
        if not measured:
            continue
        sha = measured[0]["sha256"]
        if not campaign and pin == f["newer"]["engine"] and sha != f["sha256"]["newer"]:
            continue
        text = answer(f, pin, measured)
        if text:
            if f["sha256"]["older"] != f["sha256"]["newer"] and f["sha256"]["older"] != "not on record":
                text += f", the model file changed on {f['newer']['day']}"
            if sha != f["sha256"]["newer"]:
                text += f", the model file changed on {measured[0]['captured']}"
            systems = [repeat.system_of(dj, mine.get(f[x]["sitting"], [])) for x in ("older", "newer")]
            patches = list(dict.fromkeys(s[1] for s in systems + [repeat.system_of(dj, both)] if s))
            if len(patches) > 1:
                text += ". Phone security patch changed from " + " to ".join(patches)
            elif any("security patch" in why.lower() for why in f.get("why", [])):
                text += ". The original runs differed in phone security patch"
            return text
    if campaign:
        failures = beside_failures.failed(os.path.join(dj.ROOT, campaign))
        for (arm, model, task, tag, file, context), counts in failures.items():
            if (arm, model, task, tag) == (f["arm"], f["model_id"], f["task"], old) and counts["did not start"] and (
                    not file or file == f["file"]) and (not context or not f["context"] or context == f["context"]):
                return f"{old} did not start with the present model file"
    return ""


def saved(dj):
    return {e["id"]: e for e in watch.load_state(dj.LOG_DIR, STATE)}


def finish(dj, key, closed, campaign="", began=None):
    """The input may outlive an answer, and several phones may read the same ineligible entry."""
    if not closed:
        return
    with watch.state_lock(dj.LOG_DIR):
        state = saved(dj)
        for group, words in closed:
            who = group[0].get("device_key") or key
            ids = [f["id"] for f in group if not state.get(f["id"], {}).get("done")]
            if not ids:
                continue
            now = dj.datetime.datetime.now()
            dj.ledger(dict(started=watch.now_text(began or now), ended=watch.now_text(now), device=f"older-{who}",
                           campaign=campaign, verdict="OLDER", reason=dj.one_line(words + " — " + ", ".join(ids), 2000),
                           exit=0, minutes=round((now - (began or now)).total_seconds() / 60, 1), attempt=state.get(ids[0], {}).get("tries", 0)))
            for i in ids:
                state.setdefault(i, {"id": i})["done"] = True
        watch.save_state(dj.LOG_DIR, STATE, list(state.values()))


def reserve(dj, key, date, group, seconds, change=1):
    """Charge a try before taking the phone. A killed job leaves its charge in place."""
    with watch.state_lock(dj.LOG_DIR):
        state = saved(dj)
        tries = max(state.get(f["id"], {}).get("tries", 0) for f in group) + change
        for f in group:
            e = state.setdefault(f["id"], {"id": f["id"]})
            e["tries"] = tries
            e.update(night=date if change >= 0 else "", key=key, seconds=seconds if f is group[0] else 0)
        watch.save_state(dj.LOG_DIR, STATE, list(state.values()))
        return tries


def room(took):
    return LIMITS[len(took)] - sum(took) if len(took) < len(LIMITS) else 0


def choices(dj, schedule, key, dev, args, start, evening):
    data = load(os.path.join(dj.LOG_DIR, "open-falls.json"), {})
    if data.get("schema") != "bench-open-falls.v1":
        return
    date, state = dj.night_of(start), saved(dj)
    todo, closed = queue(dj, getattr(args, "older_schedule", schedule), key, data["falls"], state)
    if not evening:
        finish(dj, key, closed)
    if not todo:
        return
    sessions = repeat.sessions_of(dj, dev, dj.load_rows(), dj.load_admission())
    took = [e["seconds"] for e in state.values() if e.get("key") == key and e["night"] == date and e["seconds"]]
    lengths = hold_eta.history(dj.LOG_DIR, key)
    with tempfile.TemporaryDirectory(prefix="older-") as folder:
        for d, group in todo:
            pending, closed = [], []
            for f in group:
                words = result(dj, d, f, sessions.get(row(f)[:3], {}))
                if words or state.get(f["id"], {}).get("tries", 0) >= repeat.TRIES:
                    closed.append(([f], words or EXHAUSTED))
                else:
                    pending.append(f)
            if closed and not evening:
                finish(dj, key, closed)
            if pending and all(state.get(f["id"], {}).get("night") != date for f in group):
                d = d._replace(id=pending[0]["id"])
                seconds, path = repeat.seconds_of(dj, schedule, key, dev, args, [d], LIMITS[0] / 60, folder, lengths)
                seconds += hold_eta.GATE_RESERVE_S
                if seconds > LIMITS[0]:
                    if not evening:
                        finish(dj, key, [(pending, f"needs {seconds / 60:.1f} minutes, over the {LIMITS[0] // 60} minute limit")])
                elif seconds <= room(took):
                    yield d, pending, seconds, path, took


def plan(dj, schedule, key, dev, args, start, runs):
    deadline = dj.release_deadline(dev, start)
    if dev["platform"] != "android" or not dev.get("serial") or not deadline or dj.behind():
        return []
    left = (deadline - start).total_seconds() - dj.night_seconds(runs, dj.night_plan(runs, dev, start))
    out = []
    for d, group, seconds, trial, took in choices(dj, schedule, key, dev, args, start, True):
        if seconds <= left:
            name = f"{key}-older-{len(took)}"
            path = repeat.write_list(dj, schedule, name, dev, start.date().isoformat(), [d])
            # Files brought just for this sitting must give way to a weekly run tomorrow.
            coming = {c.prefix for c, _ in dj.PhoneNow(dev).lacks(path) or []}
            if coming and not args.dry_run:
                with repeat.state(dj, key) as mine:
                    mine["brought"] = sorted(set(mine["brought"]) | coming)
            out.append((dj.Part(path, 0.0, name, dj.REPEAT), seconds))
            left -= seconds
            took.append(seconds)
    return out


def night(dj, schedule, args):
    key, start = args.only, dj.datetime.datetime.now()
    dev = schedule["devices"][key]
    date = dj.night_of(start)
    deadline = dj.release_deadline(dev, getattr(args, "started_at", None) or start, getattr(args, "release_by", None))
    if dev["platform"] != "android" or not dev.get("serial") or not deadline or dj.behind() or dj.outside_window(dev, start):
        return True
    if not getattr(args, "release_by", None) and dj.late_firing(schedule, key, dev, start.astimezone(), key):
        return True
    nxt = dj.next_firing(dj.slot_times(schedule, key), start.astimezone())
    if nxt and nxt.replace(tzinfo=None) < deadline and repeat.week_open(dj, schedule, key, dev, start):
        deadline = nxt.replace(tzinfo=None) - datetime.timedelta(seconds=hold_eta.GATE_RESERVE_S)
    for d, group, seconds, path, took in choices(dj, schedule, key, dev, args, start, False):
        now = dj.datetime.datetime.now()
        if seconds > (deadline - now).total_seconds():
            continue
        if dj.android_state(dev["serial"]) != "device":
            return False
        dj.use_adb_server(dev["serial"], key)
        info = {}
        dj.note_builds(info, dj.android_side_builds_missing(dev["serial"], [path], dev=dev), dev)
        minutes = room(took) / 60
        trial = repeat.sitting_args(args, path, [d], minutes)
        trial.beside_out, trial.beside_used = dj.beside_out_before(key), dj.beside_used(key)
        phone = dj.PhoneNow(dev)
        st = dj.part_state(schedule, key, dev, trial, info, dj.Part(path, 0.0, "older", dj.REPEAT), phone=phone, now=now)
        if st.word == dj.NO_BUILD and info["beside_missing"].get(path):
            finish(dj, key, [(group, "older build unavailable: " + st.why)])
            continue
        # No sends in the sitting. None from lacks means the inventory could not be read.
        if st.word != dj.RUNS or phone.lacks(path) != [] or phone.lacks(schedule["anchors"]) != []:
            continue
        now = dj.datetime.datetime.now()
        end = min(deadline, now + datetime.timedelta(seconds=room(took)))
        if seconds > (end - now).total_seconds():
            continue
        tries = reserve(dj, key, date, group, seconds)
        code, why, camp, began, _, _, gave = repeat.sit(dj, schedule, key, dev, args, [d], minutes, start.date().isoformat(),
                                                        f"{end:%H:%M}", list_key=f"{key}-older-{len(took)}")
        if not began or gave:
            reserve(dj, key, date, group, seconds, -1)
            return code == dj.EXIT_OK
        elapsed = (dj.datetime.datetime.now() - now).total_seconds()
        if elapsed > seconds:
            reserve(dj, key, date, group, elapsed, 0)
        took.append(max(seconds, elapsed))
        rows = repeat.sessions_of(dj, dev, dj.load_rows(), dj.load_admission())
        closed = []
        for f in group:
            words = result(dj, d, f, rows.get(row(f)[:3], {}), camp)
            if words or tries >= repeat.TRIES:
                closed.append(([f], words or EXHAUSTED))
        finish(dj, key, closed, camp, now)
        if code != dj.EXIT_OK:
            dj.log(f"older beside: {why}")
            return False
    return True
