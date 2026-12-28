"""One weekly Android campaign per turns group on a phone attached by USB."""
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time

import settings
import android
import bench_setup as setup
from bench_common import atomic_write, matches_prompt
import files
import release
import run_campaign
import run_cell
import side_build_fetch
import session
from store import read_doc, write_doc

DEVICE = settings.THIS_PHONE
ROOT = Path(settings.ROOT)
MODELS = f"{run_cell.DEV_DIR}/models"
AGAIN = "./bench setup android"
DISK = "the files would leave less than a tenth of the phone's storage free"
LOST = "The phone stopped answering, check the USB cable and allow debugging."
ERRORS = (setup.Stop, files.NoFile, OSError, subprocess.SubprocessError, SystemExit)


def serial_of(ctx):
    return setup.choose_phone(ctx.settings[DEVICE]["serial"], "./bench cloud-week", private=True)


def shell(serial, command):
    code, text = setup.adb(serial, "shell", command, timeout=30)
    if code:
        raise setup.Stop(LOST)
    return text


def room(serial):
    """Bytes available to the bench after keeping a tenth of /data free."""
    for line in reversed(shell(serial, "df -k /data").splitlines()):
        fields = line.split()
        if len(fields) >= 4 and fields[1].isdigit() and fields[3].isdigit():
            return (int(fields[3]) - (int(fields[1]) + 9) // 10) * 1024
    raise setup.Stop("Could not read the phone's free storage.")


def probe(serial):
    """Use the attached phone even when its model has never been in a list."""
    model = shell(serial, "getprop ro.product.model")
    chip = shell(serial, "getprop ro.soc.model") or shell(serial, "getprop ro.board.platform")
    gpu = shell(serial, "dumpsys SurfaceFlinger | grep -i GLES || true")
    memory = re.search(r"MemTotal:\s+(\d+)", shell(serial, "cat /proc/meminfo"))
    if not model or not memory:
        raise setup.Stop("Could not read the phone's model and memory.")
    return {"model": model, "chip": chip, "gpu": "adreno" if "adreno" in gpu.lower() else "other",
            "memory": int(memory[1]) * 1024, "room": room(serial)}


def key(row):
    return row.split()[2], release.options(row)["file"]


def sizes(entries):
    return sum(e["bytes"] + e.get("tokenizer", {}).get("bytes", 0) for e in entries)


def groups(rows):
    out = {}
    for row in rows:
        out.setdefault(release.options(row).get("turns") or release.label_of(row), []).append(row)
    return out


def select(rows, listed, unread, phone, limits, first, skips):
    """Keep the rows that fit, and keep each pair together."""
    parts, used = [], set()
    for name, group in groups(rows).items():
        entries, gone = {}, {}
        for row in group:
            repo, file = k = key(row)
            entry = listed.get(repo, {}).get(file)
            if not entry:
                gone[row] = str(unread.get(k) or android.REASONS["executorch-model-not-on-this-host"])
            elif phone["gpu"] == "other" and row.split()[1] == "llama.cpp" and release.options(row).get("backend") == "gpu":
                gone[row] = android.REASONS["llama.cpp-opencl-needs-an-adreno-gpu"]
            elif entry["bytes"] > phone["memory"] * limits["memory_share"]:
                gone[row] = f"{file} is too large for this phone's memory"
            else:
                entries[k] = entry
        pairs = {release.options(r).get("pair") for r in gone} - {None}
        for row in group:
            if release.options(row).get("pair") in pairs:
                gone.setdefault(row, android.HALF)
        keep = [r for r in group if r not in gone]
        needed = {key(r) for r in keep}
        size = sizes(entries[k] for k in needed)
        why = ""
        if first and not {"litert-lm", "llama.cpp"} <= {r.split()[1] for r in keep}:
            why = "the first comparison needs both runtimes"
        elif size > phone["room"]:
            why = DISK
        elif sizes(listed[repo][file] for repo, file in used | needed) > limits["disk_gb"] * 1e9:
            why = "the model files would pass disk_gb"
        if why:
            gone.update(dict.fromkeys(keep, why))
        skips.extend({"row": r, "reason": reason} for r, reason in gone.items())
        if keep and not why:
            parts.append({"name": name, "rows": keep, "bytes": size})
            used.update(needed)
            if first:
                break
    return parts


def partial(why):
    return {"state": "partial", "line": f"partial, {why}", "why": why, "folders": []}


def plan(ctx, *, downloading=False):
    """Plan with the live limits. Without a cable a dry run still shows the list."""
    path, limits = ctx.settings["lists"][DEVICE], ctx.settings[DEVICE]
    if not ctx.dry_run and not downloading and settings.end_time(limits, time.time(), ctx.scheduled) is None:
        return partial(f"this phone measures from {limits['start']} to {limits['end_by']} only")
    note = ""
    try:
        serial = serial_of(ctx)
        phone = probe(serial)
    except setup.Stop as exc:
        if not (ctx.dry_run or downloading):
            return partial(str(exc))
        note = f"No phone is attached or available. {exc}"
        phone = {"model": "", "chip": "", "gpu": "", "memory": float("inf"), "room": float("inf")}
    state = f"state/{ctx.run}/plan-{DEVICE}.json"
    save = not (ctx.dry_run or downloading)
    if save and (old := read_doc(ctx.store, state)):
        return old if old["model"] == phone["model"] else partial("attach the phone that began this week")
    rows, later = android.requested_rows(ctx, path)
    names = set(map(release.label_of, rows))
    notes = [r for r in android.rows_of(path, ctx.settings["executorch"], notes=True) if release.label_of(r) in names and android.requested(ctx, r)]
    rows, extra, beside, lost, skips = release.prepare(rows, ctx, run_cell.ANDROID_BIN_DIR, attached=phone)
    skips += [{"row": r, "reason": release.options(r)["exclude"].replace("-", " ")} for r in notes]
    listed, unread = android.listed_files(path, rows)
    if phone["model"] and sizes(e for files in listed.values() for e in files.values()) > phone["room"]:
        try:
            phone["room"] += sum(held(serial, name, listed, k) for name, k in dict(models(rows)).items())
        except ERRORS:
            if save:
                return partial(LOST)
    parts = select(rows, listed, unread, phone, limits, ctx.first, skips)
    planned = {"device_name": " ".join(filter(None, (phone["model"], phone["chip"]))), "model": phone["model"],
               "parts": parts, "skips": skips, "beside": beside, "extra_pins": extra, "listed": listed,
               "less": ctx.less, "lost": lost, "note": note, "pins": session.pins_now(ctx.store.now()),
               "list": {"file": Path(path).name, "sha256": run_cell.sha256_file(path), "later": later, **ctx.older}}
    if save:
        write_doc(ctx.store, state, planned)
    return planned


def show(planned):
    """Name every row and the reason for each omission."""
    print(f"\n{DEVICE}  {planned['device_name'] or planned['note']}")
    for part in planned["parts"]:
        print(f"  {part['name']}  {part['bytes'] / 1e9:.2f} GB")
        for row in part["rows"]:
            print(f"    {row}")
    for skip in planned["skips"]:
        print(f"  left out: {skip['row']} ({skip['reason']})")
    if planned["list"]["later"]:
        print("  further down the list: " + ", ".join(planned["list"]["later"]))


def download(entry, keep):
    """The list names the exact content. Check it before letting the runner push it."""
    folder = Path.home() / ".cache/edge-llm-bench/this-phone"
    folder.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
        raise files.NoFile(f"{entry['file']} has no valid sha256 in the list")
    target = folder / entry["sha256"]
    keep()
    if not target.is_file() or run_cell.sha256_file(target) != entry["sha256"]:
        source = files.HubFile(entry, entry["bytes"], keep)
        with atomic_write(target, "wb") as out:
            while data := source.read(1024 * 1024):
                out.write(data)
            if source.at != entry["bytes"] or source.sha256.hexdigest() != entry["sha256"]:
                raise files.NoFile(f"{entry['file']} differs from the file in the list")
    return str(target)


def inputs(planned, part, keep):
    """Local files for one campaign, including the tokenizer of a published ExecuTorch export."""
    result = {}
    for repo, file in dict.fromkeys(map(key, part["rows"])):
        entry = {"repo": repo, "file": file, **planned["listed"][repo][file]}
        entry["local"] = download(entry, keep)
        if token := entry.get("tokenizer"):
            local = download({"repo": entry["repo"], "revision": entry["revision"], **token}, keep)
            entry["tokenizer"] = {**token, "local": local}
        result.setdefault(repo, {})[file] = entry
    return result


def programs(ctx, planned):
    """The pinned setup builds and the builds with folders of their own."""
    normal = {(b.engine, b.label): b for b in setup.android_builds(ROOT, AGAIN)}
    builds, sides = {}, {}
    for part in planned["parts"]:
        for row in part["rows"]:
            _, runtime, model, task, opts = release.parse_line(row)
            opts.update(run_cell.phone_settings.row_options(runtime, opts, planned["model"]))
            tool = run_cell.tool_in_own_folder(runtime, model, task, opts)
            label = opts.get("engine-build") or run_cell.load_pins()["android_pins"][runtime]
            k = runtime, label
            if k in normal:
                builds[k] = normal[k]
            elif tool:
                build = run_cell.side_build(tool)
                if build not in sides:
                    release.fetch(run_cell.ANDROID_BIN_DIR, runtime, label, ctx.index, ctx.log)
                    pins = run_cell.load_pins()
                    if why := side_build_fetch.check_programs(build, pins, (), ctx.index):
                        raise setup.Stop(f"{label} in {build.local} is not the published build ({why}), move it aside and run ./bench cloud-week again.")
                    sides[build] = {}
                sides[build][row] = tool
    return list(builds.values()), sides


def fetch_all(ctx):
    """Fill the computer's cache by day, without installing anything on the phone."""
    try:
        planned = plan(ctx, downloading=True)
        with tempfile.TemporaryDirectory() as scratch, android.extra_pins(planned["extra_pins"], scratch):
            builds, sides = programs(ctx, planned)
            missing = {tool for build, rows in sides.items()
                       for tool in run_cell.missing_programs(build, run_cell.load_pins()) if tool in rows.values()}
            with setup.staging(Path(run_cell.ANDROID_BIN_DIR)) as stage:
                for build in builds:
                    setup.host_folder(ROOT, build, stage, AGAIN)
            for part in planned["parts"]:
                inputs(planned, part, ctx.keep)
        return planned["lost"] + [f"{tool} is missing" for tool in sorted(missing)]
    except ERRORS as exc:
        return [str(exc)]


def install(ctx, planned, serial, check_space):
    """Check all side builds before changing even a flat build."""
    builds, sides = programs(ctx, planned)
    missing, unavailable = [], {}
    for side, rows in sides.items():
        copies = run_cell.side_build_files(side, run_cell.load_pins())
        names = {c.path[len(side.path) + 1:]: c for c in copies}
        found = setup.phone_files(serial, side.path, names)
        if any((names[n].sha or run_cell.sha256_file(names[n].local)) != sha for n, sha in found.items()):
            raise setup.Stop(f"Another build is in {side.path}, move it aside with adb shell mv {side.path} {side.path}.saved.")
        absent = {c.path for n, c in names.items() if n not in found and not c.local}
        unavailable.update({row: tool for row, tool in rows.items() if tool in absent})
        send = [c.local for n, c in names.items() if n not in found and c.local]
        if send:
            missing.append((side, sum(map(os.path.getsize, send))))
    setup.install_android(ROOT, serial, builds, AGAIN, weekly=True, bin_dir=Path(run_cell.ANDROID_BIN_DIR), check_space=check_space)
    for side, size in missing:
        check_space(size)
        run_cell.push_side_build(side, serial)
    return unavailable


def models(rows):
    for row in rows:
        repo, file = key(row)
        yield run_cell.device_name(repo, row.split()[1], file), (repo, file)


def held(serial, name, listed, k):
    """Count only a file the runner verified and whose marker still agrees with it."""
    entry = listed.get(k[0], {}).get(k[1])
    if not entry or not re.fullmatch(r"[a-zA-Z0-9._+-]+", name):
        return 0
    stat, marker = run_cell.device_file_state(f"{MODELS}/{name}", serial)
    return stat[0] if run_cell.copy_state(stat, marker, entry["sha256"]) == run_cell.HELD else 0


def earlier(folder, model):
    """A later week can reuse or remove a finished model from an earlier one."""
    for path in folder.parent.glob("*-this-phone-android/SESSION.json"):
        if path.parent != folder:
            doc = json.loads(path.read_text())
            if doc.get("device_identifier") == model and doc.get("device") == DEVICE:
                yield from doc["jobs"]


def make_room(serial, listed, done, needed, rows=()):
    """Remove only checked copies from finished models, and only while short of room."""
    if room(serial) >= needed:
        return
    keep = dict(models(rows))
    needed -= sum(held(serial, name, listed, k) for name, k in keep.items())
    for job in done:
        for name, k in dict(models(job["rows"])).items():
            if room(serial) >= needed:
                return
            if name not in keep and held(serial, name, listed, k):
                file = shlex.quote(name)
                if name.endswith(".pte"):
                    token, _ = run_cell.executorch_device_paths(file, "")
                    shell(serial, f"rm -f {MODELS}/{token}")
                shell(serial, f"rm -f {MODELS}/{file} {MODELS}/{file}.sha256 {MODELS}/{file}_* "
                              f"{run_cell.DEV_DIR}/markers/{file}.*.cachebuilt {run_cell.ENGINES_DIR}/*/models/{file}_*cache*")
    if room(serial) < needed:
        raise setup.Stop(DISK)


def progress(ctx, path, at, serial):
    """The runner's steps since byte AT for the person who waits: the copy, the row, the round. The numbers are in the results."""
    with path.open("rb") as log:
        log.seek(at)
        new = log.read()
    whole = new[:new.rfind(b"\n") + 1]
    for line in whole.decode(errors="replace").replace(serial, "<phone>").splitlines():
        if line.startswith(("=== ", "pushing ", "--- round")):
            line = re.sub("^pushing [0-9a-f]{64}", "a model file goes to the phone", line)
            ctx.log("  " + re.sub(r" \((\d\d:\d\d:\d\d|publish every round)\)$", "", line.strip("=- ")))
    return at + len(whole)


def campaign(ctx, serial, lock, folder, scratch, until):
    """Keep the week's lease and end the whole process group when the night ends."""
    command = [sys.executable, "-u", run_campaign.__file__, str(scratch / "list.cells"),
               "--week-files", str(scratch / "files.json"), "--lock-fd", str(lock.fileno())]
    env = dict(os.environ, BENCH_ANDROID_SERIAL=serial, CAMPAIGN=folder.name, BENCH_RAW_ROOT=str(scratch),
               BENCH_SESSION_DEADLINE=str(until), GATE_RETRY="0")
    env.pop("ROUNDS", None)
    told = 0
    with (scratch / "runner.log").open("w") as log:
        proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                pass_fds=(lock.fileno(),), env=env)
        try:
            while proc.poll() is None:
                check_time(ctx, until)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=min(5, max(0, until - time.time())))
                told = progress(ctx, scratch / "runner.log", told, serial)
        finally:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                proc.wait()
            text = (scratch / "runner.log").read_text(errors="replace").replace(serial, "<phone>")
            with (folder / "runner.log").open("a") as out:
                out.write(text)
    if proc.returncode:
        reason = next((why for why in ("the phone is still too hot", "the battery is low and not charging") if why in text),
                      "the campaign was cut short, see runner.log")
        raise setup.Stop(reason)


def measure(ctx, planned, part, folder, serial, lock, until):
    """The runner writes into a private folder. Only a whole model goes into the results."""
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        (scratch / "list.cells").write_text("\n".join(part["rows"]) + "\n")
        (scratch / "files.json").write_text(json.dumps(inputs(planned, part, lambda: check_time(ctx, until))))
        check_time(ctx, until)
        campaign(ctx, serial, lock, folder, scratch, until)
        captures = scratch / folder.name / "app-path-android"
        missing = []
        for cell in run_campaign.parse_cells(scratch / "list.cells")[1]:
            paths = run_campaign.cell_records(cell, str(captures))
            runs = [(p, json.loads(Path(p).read_text())) for p in paths]
            why = android.no_number([(p, r) for p, r in runs if matches_prompt(cell["opts"], r)])
            if why is None:
                why = "the runner printed no speed for the counted pass, see runner.log"
            if why:
                missing.append({"row": cell["row"], "reason": why})
        out = folder / "app-path-android"
        out.mkdir(exist_ok=True)
        with atomic_write(folder / ".pending", "w") as log:
            json.dump({"name": part["name"], "files": [p.name for p in captures.iterdir() if p.suffix != ".txt"]}, log)
        for file in captures.iterdir():
            if file.suffix == ".txt":
                with (out / file.name).open("a") as log:
                    log.write(file.read_text().replace(serial, "<phone>"))
            else:
                with atomic_write(out / file.name, "wb") as target:
                    target.write(file.read_bytes() if file.suffix == ".json" else file.read_bytes().replace(serial.encode(), b"<phone>"))
        return {"name": part["name"], "rows": part["rows"], "state": "complete", "missing": missing}


def finish_copy(folder, jobs):
    """Discard a cut copy unless the session already includes the whole model."""
    path = folder / ".pending"
    if path.exists():
        pending = json.loads(path.read_text())
        if pending["name"] not in {job["name"] for job in jobs}:
            for name in pending["files"]:
                (folder / "app-path-android" / Path(name).name).unlink(missing_ok=True)
        path.unlink()


def save(ctx, folder, planned, started, jobs, reason):
    """SESSION.json also marks the last whole model after a cut."""
    remaining = planned["parts"][len(jobs):]
    missing = [row for job in jobs for row in job["missing"]]
    pending = [{"row": r, "reason": reason} for part in remaining for r in part["rows"]]
    records = [json.loads(p.read_text()) for p in (folder / "app-path-android").glob("*.json")]
    count = sum(len(job["rows"]) for job in jobs) - len(missing)
    state = "partial" if remaining else "failed" if not count else "partial" if missing or planned["lost"] else "complete"
    without = planned["skips"] + missing + pending
    doc = {"schema": session.SCHEMA, "bench_commit": session.bench_commit(), "pins": planned["pins"], "run": ctx.run,
           "device": DEVICE, "device_name": planned["device_name"], "device_identifier": planned["model"],
           "platform": "android", "campaign": folder.name, "started": started, "ended": session.iso(ctx.store.now()),
           "state": state, "engines": session.engines_of(records), "list": planned["list"], "beside": planned["beside"],
           "jobs": jobs, "rows_planned": count + len(without), "rows_with_records": count, "records": len(records),
           "rows_without_number": without, "changed": None, **session.less_of(planned["less"])}
    session.write(folder, doc)
    finish_copy(folder, jobs)
    why = reason or next((r["reason"] for r in without), "")
    line = f"{state}, " + (reason or session.row_counts(count, doc["rows_planned"], len(missing), len(planned["skips"])))
    return {"state": state, "line": line, "why": why, "open": bool(remaining), "folders": [str(folder)],
            "lost": planned["lost"], "silent": len(missing), "open_rows": len(pending)}


def check_time(ctx, until):
    """Downloads and pushes must leave time for the measurement too."""
    ctx.keep()
    if time.time() >= until or ctx.stopped():
        raise setup.Stop("the hours are over or the run was stopped")


def run(ctx, planned):
    """The campaign lock covers setup, transfers and every turn. No phone setting needs to change."""
    limits, now = ctx.settings[DEVICE], time.time()
    until = settings.end_time(limits, now, ctx.scheduled)
    if not until:
        return partial("outside the scheduled hours")
    until = min(until, now + limits["hours"] * 3600)
    folder = Path(ctx.folder("android"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "SESSION.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    started, jobs = old.get("started", session.iso(now)), old.get("jobs", [])
    rows = [r for part in planned["parts"] for r in part["rows"]] + [s["row"] for s in planned["skips"]]
    (folder / "list.cells").write_text("".join(r + "\n" for r in rows))
    if not planned["parts"]:
        return save(ctx, folder, planned, started, jobs, "")
    done = list(earlier(folder, planned["model"]))
    serial = ""
    try:
        serial = serial_of(ctx)
        with setup.phone_lock(serial, {}) as lock, tempfile.TemporaryDirectory() as work, \
                android.extra_pins(planned["extra_pins"], work), android.gpu_memory_read(ctx.settings["gpu_memory"]):
            finish_copy(folder, jobs)
            if run_campaign.low_battery(serial):
                raise setup.Stop("the battery is low and not charging")
            run_campaign.wait_nominal(None, serial=serial, until=until)
            if shell(serial, "getprop ro.product.model") != planned["model"]:
                raise setup.Stop("attach the phone that began this week")
            def space(n, rows=()):
                check_time(ctx, until)
                make_room(serial, planned["listed"], done + jobs, n, rows)

            unavailable = install(ctx, planned, serial, space)
            for part in planned["parts"][len(jobs):]:
                gone = {r: unavailable[r] for r in part["rows"] if r in unavailable}
                pins = {release.same_row(r)[0]: tool for r, tool in gone.items() if "beside" not in release.options(r)}
                for row in part["rows"]:
                    identity, beside = release.same_row(row)
                    if beside and identity in pins:
                        gone.setdefault(row, pins[identity])
                rows = [row for row in part["rows"] if row not in gone]
                job = {"name": part["name"], "state": "complete", "missing": []}
                if rows:
                    space(sizes(planned["listed"][repo][file] for repo, file in set(map(key, rows))), rows)
                    job = measure(ctx, planned, dict(part, rows=rows), folder, serial, lock, until)
                job["rows"] = part["rows"]
                job["missing"].extend({"row": row, "reason": f"{tool} is missing"} for row, tool in gone.items())
                jobs.append(job)
                answer = save(ctx, folder, planned, started, jobs, "waiting for the next model" if len(jobs) < len(planned["parts"]) else "")
                if not answer["open"]:
                    return answer
    except ERRORS as exc:
        finish_copy(folder, jobs)
        why = LOST if isinstance(exc, subprocess.SubprocessError) else (str(exc).splitlines() or [LOST])[0]
        if serial:
            why = why.replace(serial, "<phone>")
        return save(ctx, folder, planned, started, jobs, why)
    except BaseException:
        finish_copy(folder, jobs)
        save(ctx, folder, planned, started, jobs, "the run was stopped")
        raise
    return save(ctx, folder, planned, started, jobs, "")
