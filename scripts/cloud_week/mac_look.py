"""A new release on this Mac between two weeks. Only a published program can start a look."""

import contextlib
import copy
import functools
import json
import os
from pathlib import Path
import re
import shutil
import uuid

import bench_setup
import first_look
import mac_beside
import mac_changes
import mac_host_busy
import mac_program
import quiet_mac
from release import same_row
import this_mac
from this_mac import TAGS, launches, newest

TASKS = (first_look.TASK, "long-context-1024-gen256", "short-chat")


def pins():
    """The program the week will run, even before setup has fetched it."""
    if os.environ.get("YS_BIN"):
        return mac_program.versions(mac_program.find(this_mac.ROOT).pins)
    version, release, _ = mac_program.released_archive(this_mac.ROOT)
    return {"litert-lm": version, "llama.cpp": release["engines"]["llama.cpp"]["version"]}


def weekly_results(results):
    """A measured pair ends a look. Only a program that ran alone can become the pin."""
    measured, last = set(), None
    for _, doc in this_mac.weeks(results):
        if not doc["admitted"]:
            continue
        choice = doc["mac"].get("release", {})
        last = doc if choice.get("mode") == "alone" and not choice.get("fallback") else None
        for job in doc["jobs"]:
            rows = {same_row(line["row"]) for line in job["launches"] if line["state"] == "measured"}
            measured.update(tag for row, tag in rows if tag and (row, "") in rows)
    return measured, last


def due(latest, past, now):
    """One look at a time. A second night keeps its place until it can start."""
    for runtime, tag in sorted(latest.items(), key=lambda entry: entry[1] not in past):
        look = past.get(tag, {})
        if look.get("finished"):
            continue
        if now >= look.get("after", 0):
            return runtime, tag
        break
    return None


def pairs(items, runtime, hours, speed, tag, only=None):
    """A pair is one job. Take the week's exclusions before keeping just this runtime's files."""
    rows = [(row, item) for item in items for row in item.rows if row.split()[1] == runtime
            and "beside" not in this_mac.options(row) and (only is None or row in only)]
    left, chosen, full = hours * 3600, [], False
    for task in TASKS:
        for row, item in rows:
            if row.split()[3] != task:
                continue
            twin = this_mac.twin(row, tag)
            if not twin and not item.why_not(row):
                continue
            pair = copy.copy(item)
            pair.base, pair.rows, pair.out = row, [row, twin] if twin else [row], item.out.copy()
            pair.files = [f for f in item.files if f["runtime"] == runtime and f["model_id"] == row.split()[2]]
            if pair.why_not(row):
                pair.files = []
            else:
                cost = pair.minutes() * 60 * speed
                full = full or cost > left
                if full:
                    pair.out[runtime] = f"the whole pair does not fit in the {hours:g} hours of this look"
                    pair.files = []
                else:
                    left -= cost
            chosen.append(pair)
    return chosen


class PairSession(this_mac.Session):
    """Use the week's model checks and a single runner for both lines. Only a whole, quiet pair counts."""

    def __init__(self, look, program, *args, **named):
        super().__init__(*args, **named)
        self.session["look"] = look
        self.gave = True  # the week already ran this pin, even when a trial fails tonight
        this_mac.write_json(self.folder / "beside_pairs.json", {"schema": 1, "pairs": []})
        self.tag, self.program = look["tag"], json.dumps(program)
        self.session["engines"].setdefault(look["runtime"], []).append(self.tag)

    def all_files(self):
        return self.captures() | set((self.folder / "beside").glob("*.jsonl"))

    def reading(self, event, gpu):
        """The runner waits at both ends, so even a short launch has readings of its own."""
        if event == b"B":
            self.before = self.all_files()
            self.start, self.seen = quiet_mac.wait(self.mac, self.limits, self.rest, self.need, self.until, self.say, self.tell)
            return
        now = self.mac.read()
        end = now._replace(gpu={**gpu, **now.gpu})
        why = quiet_mac.disturbed(self.start, end, self.limits, named=False)
        files = self.all_files() - self.before
        if not files or not all(this_mac.whole(f) for f in files):
            why.append(this_mac.TORN)
        else:
            if this_mac.low_power(files):
                why.append("Low Power Mode was on")
            for file in files:
                mac_host_busy.merge_conditions(file, {"busyCoresBeforeLaunch": round(self.seen.cores, 3),
                                                      "macLook": self.tag})
        self.log.append({"row": self.row, "pair": self.attempt, "launch": len(self.log) + 1,
                         "before": quiet_mac.record(self.seen, self.start),
                         "during": quiet_mac.record(quiet_mac.load(self.start, end), end),
                         "disturbed": why, "capture": [str(f.relative_to(self.folder)) for f in files]})
        self.discard.extend(why)

    def too_long(self, item):
        return ""       # the pairs of a look were chosen to fit, and a cut loses one pair, not a model

    def model(self, item, job, anchor, catalog):
        before = self.all_files()
        try:
            super().model(item, job, anchor, catalog)
        finally:
            fresh = self.all_files() - before
            if job["state"] == "complete":
                job["captures"] = sorted(str(f.relative_to(self.folder)) for f in fresh)
            else:
                this_mac.set_aside(fresh, "cut")
                reject_incomplete(self.folder)
            self.save()
        # The same two programs would be refused for every model that follows.
        if any(line.get("refusal") in ("other-protocol", "other-version", "damaged", "other-code", "other-flavor")
               for line in job["launches"]):
            raise quiet_mac.TimeUp(job["reason"])

    def measure(self, row, env, need, twin, seconds):
        """A cut or disturbance costs a try of the whole pair."""
        self.row, self.need = row, need
        self.rest = int(this_mac.options(row).get("cooldown", this_mac.REST))
        self.say(twin)
        for attempt in range(1, this_mac.TRIES + 1):
            self.attempt, self.discard = attempt, []
            before = self.all_files()
            log = self.folder / "runner.log"
            offset = log.stat().st_size if log.exists() else 0
            left = max(1, int(self.until - self.mac.clock()))
            self.run_rows(row, twin, dict(env, BENCH_MAC_LOOK=self.program, BENCH_BESIDE_SECONDS=str(left)))
            fresh = self.all_files() - before
            suffix = this_mac.second_suffix(twin)
            pinned = next((f for f in fresh if f.parent == self.folder and not f.stem.endswith(suffix)), None)
            pair = self.pair(twin, pinned)
            other = self.folder / pair["capture"] if pair.get("counts") else None
            line = {"launches": attempt, "disturbed": attempt - 1}
            if not self.discard and other in fresh:
                return [(dict(line, row=r, state="measured", slug=pinned.stem), f) for r, f in ((row, pinned), (twin, other))]
            word, detail, _ = self.refusal(twin, pinned)
            reason = "; ".join(dict.fromkeys(self.discard)) or (self.last_words(offset) if word == "missing" else detail)
            retry = self.discard or word in ("pinned-line", "launch-failed")
            this_mac.set_aside(fresh, "disturbed" if self.discard else "cut")
            reject_incomplete(self.folder)
            if not retry or attempt == this_mac.TRIES:
                return [(dict(line, row=r, state="failed", reason=reason, refusal=word), None) for r in (row, twin)]
            self.say(f"  set aside: {reason}")


def reject_incomplete(folder):
    """A cut between writing the pair and closing its job must leave no counted pair."""
    path = folder / "beside_pairs.json"
    data = mac_beside.read_json(path, {})
    for pair in data.get("pairs", []):
        if pair.get("counts") and not (folder / pair["capture"]).exists():
            pair.update(counts=False, reason="set-aside", detail="the whole pair was set aside")
    if data:
        this_mac.write_json(path, data)


def on_this_disk(ctx):
    """Are the records kept in a folder of this computer? Then SESSION.json has to outlive a power cut."""
    return isinstance(getattr(ctx, "store", None), this_mac.Folder)


def sit(ctx, mac, until, items, catalog, path, look, program, chosen=None):
    """Each night and each return after a cut has a folder of its own."""
    folder = this_mac.new_folder(Path(ctx.results) / "raw", mac.clock(), ctx.settings["name"], "-look")
    limits = quiet_mac.rules(ctx.settings["this-mac"].get("quiet", {}), mac.cores)
    driver = functools.partial(PairSession, look, program)
    chosen = chosen or {"pace": 1, "release": {"mode": "pinned", "tag": ""}}
    this_mac.sit(ctx, mac, limits, until, items, "", catalog, path, folder, chosen, driver, local=on_this_disk(ctx))
    return folder


def named(text):
    """Only these two runtimes have a program that can be downloaded."""
    runtime, _, tag = text.partition("=")
    if runtime not in TAGS or not re.fullmatch(TAGS[runtime], tag):
        raise ValueError("--release takes litert-lm=v0.22.0 or llama.cpp=b99999")
    return runtime, tag


def retire(past, pinned, latest, measured=()):
    """End an older look. Remove only downloads this command made, leaving hand builds and shared archives alone."""
    lines, keep, drop = [], set(), set()
    for tag, look in past.items():
        runtime = mac_program.runtime_of_tag(tag)
        newer = latest.get(runtime)
        if tag in measured:
            why = "the week measured it beside the pinned program"
        elif mac_program.version_key(pinned.get(runtime, "")) >= mac_program.version_key(tag):
            why = "the pin has caught up"
        elif newer and mac_program.version_key(newer) > mac_program.version_key(tag):
            why = f"{newer} has taken its place"
        else:
            keep.add(look.get("folder"))
            continue
        if not look.get("finished") and not look.get("prepared"):
            lines.append(f"The look at {tag} ends here because {why}.")
        look["finished"] = True
        if look.get("folder"):
            drop.add(look["folder"])
    for name in drop - keep:
        path = mac_program.beside_root(this_mac.ROOT) / name
        if path.name == name and name != ".." and not path.is_symlink() and (path / ".cloud-look").is_file():
            shutil.rmtree(path)
    return lines


def download(items, ctx, dry):
    """Check each file once, including when several tasks take the same model."""
    seen = set()
    for item in items:
        row = item.rows[0]
        if dry:
            why = item.why_not(row)
            text = why or f"{launches(row)} launches, about {item.minutes():.1f} minutes"
            print(f"  {row}: {text}")
        if not item.files or item.files[0]["ref"] in seen:
            continue
        seen.add(item.files[0]["ref"])
        absent = this_mac.compare.missing_models(item.files, None)
        reason = this_mac.away(absent, ctx.log) or this_mac.disk_short(item, absent)
        if dry:
            print(f"  {sum(f['bytes'] for f in absent) / 1e9:.1f} GB to download" + (f", {reason}" if reason else ""))
        elif reason or (reason := this_mac.fetch(absent, ctx.log)):
            raise bench_setup.Stop(reason)


def failed(look, why):
    """Changing free space and temporary paths must not start a fresh set of tries."""
    reason = str(why).splitlines()[0].split(". ")[0].rstrip(".")
    kind = ("disk" if "disk" in reason.lower() or getattr(why, "errno", None) in bench_setup.FULL else
            "checksum" if re.search("sha.?256|checksum|digest", reason, re.I) else "download")
    tries = look.setdefault("failures", {})
    tries[kind] = tries.get(kind, 0) + 1
    look["finished"] = tries[kind] >= first_look.TRIES
    end = "waits for a new release or --release" if look["finished"] else "will try once more"
    return f"The look at {look['tag']} on this Mac {end} because {reason}."


def measure(ctx, look, items, path, catalog, program, mac, until, chosen, save):
    """A cut leaves the night open. The next start reads the finished jobs before starting another pair."""
    raw = Path(ctx.results) / "raw"
    this_mac.close_ended(raw, local=on_this_disk(ctx))
    before = this_mac.sessions(raw, ctx.run)
    left = this_mac.still_open(items, before)
    if left or not before:
        with contextlib.ExitStack() as held:
            this_mac.timing_window(held, ctx.date)
            if look.pop("prepared", False):
                save()
            sit(ctx, mac, until, left, catalog, path,
                {k: look[k] for k in ("runtime", "tag", "night")}, program, chosen)
    sessions = this_mac.sessions(raw, ctx.run)
    now = mac_changes.measured(sessions)
    earlier = mac_changes.measured(this_mac.sessions(raw, look["first"])) if "first" in look else {}
    text, again = mac_changes.report(look["runtime"], look["tag"], look["night"], now, earlier, sessions[-1][0])
    numbers = any(r["speeds"] for r in now.values())
    repeat = bool(again) or (not numbers and look["night"] == 1)
    if not numbers:
        why = next((r["reason"] for r in now.values() if r["reason"]), "no pair fits this list and its hours")
        end = "a second night will try again" if repeat else "the look ends here"
        text = f"{mac_beside.LABEL[look['runtime']]} {look['tag']} on this Mac gave no number ({why}), so {end}."
    if repeat:
        look.update(first=ctx.run, night=2, only=again or None, after=first_look.second_night(ctx.store.now()))
    else:
        look.update(finished=True)
    return (0 if numbers else 4), text, [str(f) for f, _ in sessions]


def night(ctx, look, save, fetch, last):
    """Set up only inside the week's lock, with the same power and sleep rules as a week."""
    chosen, path, _, items, catalog = this_mac.list_for(ctx, look=True)
    runtime, tag = look["runtime"], look["tag"]
    selected = pairs(items, runtime, chosen["hours"], chosen["pace"], tag, look.get("only"))
    if ctx.dry_run:
        folder, _, archive = this_mac.second_program(runtime, tag, False, ctx.index)
        size = 0 if folder.exists() else archive["bytes"]
        print(f"this-mac: a look at {look['runtime']} {look['tag']}, {archive['name']} ({size} bytes to download)")
        download(selected, ctx, True)
        return 0, "", []
    mac = quiet_mac.Mac()
    if not fetch and (why := this_mac.not_now(chosen, mac)):
        raise this_mac.NotNow(why)
    until = min(this_mac.end_time(chosen, mac.clock(), os.environ.get(this_mac.SCHEDULED) == "1") or mac.clock(),
                mac.clock() + chosen["hours"] * 3600)
    with this_mac.awake(), this_mac.program():
        if last:
            chosen["release"] = last["mac"]["release"]
            chosen["index"] = this_mac.index_path(ctx.results, last["run"])
            index = mac_beside.read_json(chosen["index"], ctx.index)
            chosen["program"], _, _ = this_mac.second_program("litert-lm", chosen["release"]["tag"], True, index)
        folder, published, _ = this_mac.second_program(runtime, tag, True, ctx.index, look)
        program = str(folder), published
        save()
        if fetch:
            download(selected, ctx, False)
            return 0, "", []
        return measure(ctx, look, selected, path, catalog, program, mac, until, chosen, save)


def state(s):
    """A series on this Mac has its own folder, even when the week has a bucket."""
    return Path(s["results"]) / "state" / f"mac-{s['name']}"


def run(week, context, room, manual=None, fetch=False):
    """The state belongs to this Mac, including when a bucket holds the claims of the phones."""
    path = state(week.s) / "looks.json"

    def save():
        path.parent.mkdir(parents=True, exist_ok=True)
        this_mac.write_json(path, past)

    with contextlib.nullcontext() if week.dry_run else this_mac.alone():
        past = mac_beside.read_json(path, {})
        measured, last = weekly_results(week.s["results"])
        pinned = {k: v[0] for k, v in last["engines"].items() if v} if last else pins()
        latest = {} if week.index.get("older") else newest(week.index, pinned)
        lines = []
        if past and not week.dry_run:
            active = [look for look in past.values() if not look.get("finished")]
            lines = retire(past, pinned, latest, measured)
            if any(look.get("finished") for look in active):
                save()
        available = {runtime: tag for runtime, tag in latest.items() if tag not in measured}
        ask = named(manual) if manual else due(available, past, week.store.now()) if room else None
        if manual and (ask[1] in measured or ask[1] == pinned.get(ask[0])):
            if not lines:
                return 0, f"the week already runs {ask[1]}"
            ask = None
        if not ask and not lines:
            return None
        code, folders = 0, []
        week.run = "m" + uuid.uuid4().hex[:12]
        if ask:
            runtime, tag = ask
            if manual:
                past.pop(tag, None)
            look = past.setdefault(tag, {"runtime": runtime, "tag": tag, "night": 1, "prepared": True})
            week.run = look.setdefault("run", week.run)
            ctx = context(week, this_mac.DEVICE)
            try:
                bench_setup.check_mac("./bench cloud-week")
                code, text, folders = night(ctx, look, save, fetch, last)
                if text:
                    lines.append(text)
            except this_mac.PROGRAM_ERRORS as exc:
                if week.dry_run:
                    raise ValueError(str(exc)) from exc
                code = 4
                lines.append(failed(look, exc))
            if week.dry_run:
                return code, "dry run"
            if not fetch or code:
                look.pop("run", None)
                save()
        if folders:
            week.pages(folders)
            if week.unmade:
                lines.append(f"Could not make {', '.join(week.unmade)}. See log/{week.run}.txt.")
                code = code or 1
        if lines:
            target = path.parents[2] / "log" / f"{week.run}-news-this-mac.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(lines) + "\n")
            week.tell(this_mac.DEVICE, str(target))
            return code or int(week.untold), lines[0].splitlines()[0]
        return code, "everything is here"
