"""Run a list of launches (legs.py) on an Android phone: attached over adb, or one phone of a device lab.

Both routes push the same files, run the same script (why_unit.sh) and bring back the same folder.
"""
import contextlib
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import types

import legs as legs_mod
import rows as rows_mod
from rows import ROOT

import run_cell
import run_ddp

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = os.path.join(HERE, "why_unit.sh")
LEGS_DEVICE = f"{legs_mod.DEVICE_ROOT}/legs.tsv"
# what the lab bills for a phone beyond the script's own time: files on, files off
AROUND_S = 90


def names_of(device):
    """Every name of the phone behind a record's or a phone's own identifier: the identifier without the lab's pool, the pages' name for it,
    and the catalog's name of the pool. Not the model number's stem: one phone's regions can have different chips."""
    pool = re.search(r"\s*\(DDP ([^)]*)\)$", device)
    plain = device[:pool.start()] if pool else device
    shown = {name for key, name in rows_mod.DEVICE_DISPLAY.items() if re.sub(r"\s*\(DDP [^)]*\)$", "", key) == plain}
    catalog = run_ddp.load_json(run_ddp.DEVICES)
    return [plain] + sorted({re.sub(r"\s*\(DDP [^)]*\)$", "", name) for name in shown} | ({catalog[pool[1]]["display"]} if pool and pool[1] in catalog else set()))


def lab_phone(name):
    """The catalog's entry of a lab phone, or CannotProfile with the ones there are."""
    try:
        return run_ddp.device_entry(name)
    except SystemExit as e:
        raise legs_mod.CannotProfile(str(e).replace("--device", "--ddp", 1)) from None


def same_phone(record, args):
    """The page is about the row's phone: a run on another one is refused. A lab phone is what the catalog says, an attached one what it says."""
    here = [lab_phone(args.ddp)["display"]] if args.ddp else names_of(adb(["shell", "getprop ro.product.model"], args.serial).strip())
    row = names_of(record["device"]["modelIdentifier"])
    if not set(here) & set(row):
        raise legs_mod.CannotProfile(f"this row was measured on a {row[-1]}, and {'lab phone ' + args.ddp if args.ddp else 'the attached phone'} is a {here[-1]}. "
                                     "A profile needs a row of the same phone: ./bench matrix measures one")


def mask_of(record, otherwise):
    """The cores the row's engine was held to, "" for none, as the record says (conditions.cpuAffinity); `otherwise` where it does not."""
    said = record.get("conditions", {}).get("cpuAffinity") or ""
    mask = re.fullmatch(r"taskset ([0-9a-fA-F]+)", said)
    return mask[1] if mask else "" if said == "none" else otherwise


def budgets():
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv"), encoding="utf-8") as fh:
        return dict(line.strip().split("\t") for line in fh if line.strip())


def own_model(side, given=None, around=()):
    """The local copy of the very file the row ran, or None. A newer file of the same name is not that file. around: files that the
    row's comparison used, wherever they lie (rows.compared_files)."""
    if side.get("modelPath"):          # --beside names the file itself
        return side["modelPath"]
    if given:
        found = [os.path.expanduser(given)]
        if not os.path.isfile(found[0]):
            raise legs_mod.CannotProfile(f"--model-file {given}: no such file")
    else:
        cache = os.environ.get("HF_HUB_CACHE") or os.path.join(os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")), "hub")
        found = [path for path in around if os.path.isfile(path)]
        for repo in dict.fromkeys(r for r in (side.get("repo"), side["modelId"]) if r):    # a catalog id may name more than the repository
            found += glob.glob(os.path.join(glob.escape(cache), f"models--{glob.escape(repo.replace('/', '--'))}", "snapshots", "*", "**", glob.escape(side["file"])),
                               recursive=True)
    want = side["modelSha256"]
    for path in sorted({os.path.realpath(p) for p in found}):
        if side["modelBytes"] and os.path.getsize(path) != side["modelBytes"]:
            continue
        if not want or os.path.basename(path) == want or run_ddp.sha256_file(path) == want:
            return path
    if given:
        raise legs_mod.CannotProfile(f"--model-file {given}: not the file the row ran (its sha256 is {want})")
    return None


def prepare(sides, args, pins, mask):
    """(files to push, launches). Names the sides' model paths on the phone on the way."""
    push = {}

    def add(entry):
        old = push.setdefault(entry["device"], entry)
        if old["sha256"] != entry["sha256"]:
            raise legs_mod.CannotProfile(f"two different files for {entry['device']}")

    given = dict(zip((s["key"] for s in sides), args.model_file or []))
    missing = []
    for side in sides:
        try:
            for entry in legs_mod.engine_files(side, args.bin_dir, pins):
                add(entry)
        except legs_mod.NoBuild as e:       # said for every side at once
            missing.append(str(e))
    if missing:
        raise legs_mod.CannotProfile("\n".join(missing))
    for side in sides:
        name = f"{side['modelId'].replace('/', '_')}_{side['file']}"
        local = own_model(side, given.get(side["key"]), getattr(args, "around", ()))
        sha = side["modelSha256"] = side["modelSha256"] or (run_ddp.sha256_file(local) if local else None)
        if not sha:
            raise legs_mod.CannotProfile(f"{side['label']}: the row does not say which model file it ran; give it with --model-file")
        # two sides may run two files of one name
        side["modelDevice"] = f"{run_cell.DEV_DIR}/models/{name}"
        if push.get(side["modelDevice"], {"sha256": sha})["sha256"] != sha:
            side["modelDevice"] = f"{legs_mod.DEVICE_ROOT}/models-{side['key']}/{name}"
        add({"kind": "model", "name": name, "local": local, "bytes": os.path.getsize(local) if local else side["modelBytes"],
             "sha256": sha, "device": side["modelDevice"],
             "object": f"{run_ddp.INPUTS}/models/{sha}/{os.path.basename(side['file'])}"})    # as `bench matrix --ddp` names it: one upload for both
        prompt = os.path.join(ROOT, "prompts", "text", f"{side['task']}.txt")
        if not side["task"].startswith("native-benchmark-"):
            add(plain_entry(prompt, f"{run_cell.DEV_DIR}/prompts/{side['task']}.txt", "prompts"))
    launches = legs_mod.make(sides, mask, args.cool, args.limit, {k: int(v) for k, v in budgets().items() if v.isdigit()},
                             controls=args.controls)
    return list(push.values()), launches


def plain_entry(path, device, kind):
    sha = run_ddp.sha256_file(path)
    name = os.path.basename(path)
    return {"kind": kind, "name": name, "local": path, "bytes": os.path.getsize(path), "sha256": sha, "device": device,
            "object": f"{run_ddp.INPUTS}/{kind}/{sha}/{name}"}


def lab_job(device_id, name, push, legs_file, seconds, freq):
    unit = plain_entry(UNIT, "", "wrapper")
    push = push + [plain_entry(legs_file, LEGS_DEVICE, "why-legs")]
    if len(push) > 50:
        raise legs_mod.CannotProfile(f"{len(push)} files to push; a lab job takes 50. Leave out a --beside")
    return {"index": 1, "displayName": run_ddp.display_name(name), "wrapper": unit, "push": push, "deviceId": device_id,
            "executionTimeout": seconds,
            "labels": {"harness": "edge-llm-bench", "campaign": run_ddp.label_value(name)},
            "args": [f"--output_dir={run_ddp.OUTPUT_DIR}", f"--legs={LEGS_DEVICE}", f"--budget={seconds - AROUND_S}", f"--freq={freq}"]}


def run_lab(job, out, args):
    """One billed session with one job. Returns the folder with the phone's files."""
    name = job["displayName"]
    bucket = args.bucket
    request = run_ddp.request_body(name, [job], bucket)
    plan = {"jobs": [job], "sessions": [{"index": 1, "displayName": name, "jobs": [job], "request": request}]}
    os.makedirs(os.path.join(out, "ddp"), exist_ok=True)
    run_ddp.store(os.path.join(out, "ddp", "request-1.json"), request, args)
    # one listing for all files; only what is missing goes through the step that asks for each
    files = {f"{bucket}/{f['object']}": f for f in run_ddp.uploads(plan)}
    there = set(run_ddp.gcloud(["storage", "ls"] + list(files), check=False).stdout.split())
    missing = [f for url, f in files.items() if url not in there]
    if missing:
        run_ddp.ensure_uploaded({"jobs": [{"push": missing[1:], "wrapper": missing[0]}]}, bucket)
    options = types.SimpleNamespace(endpoint=args.endpoint, project=args.project, bucket=bucket, poll_seconds=args.poll_seconds)
    run_ddp.run_session(plan["sessions"][0], out, options)
    return gather(os.path.join(out, "ddp"), out)


def finish_lab(out, args):
    """The files of a session whose first command was cut off (the lab goes on without it). The stored documents name the Cloud
    project and the bucket $PROJECT and $BUCKET (scrub.nameless): the lab is asked by the real names."""
    def stored(name):
        with open(os.path.join(out, "ddp", name), encoding="utf-8") as fh:
            text = fh.read()
        return json.loads(text.replace("$PROJECT", args.project).replace("$BUCKET", args.bucket.removeprefix("gs://").split("/")[0]))
    operation = stored("operation-create-1.json")["name"]
    session = {"index": 1, "request": stored("request-1.json")}
    options = types.SimpleNamespace(endpoint=args.endpoint, project=args.project, bucket=args.bucket, poll_seconds=args.poll_seconds)
    run_ddp.run_session(session, out, options, operation)
    return gather(os.path.join(out, "ddp"), out)


def gather(pulled, out):
    """The unit's files, wherever the lab put them, in <out>/phone/."""
    found = glob.glob(os.path.join(pulled, "**", "progress.txt"), recursive=True)
    if not found:
        raise SystemExit(f"{pulled}: the job left no progress.txt; its own report is in {pulled}/session-1.json")
    phone = os.path.join(out, "phone")
    os.makedirs(phone, exist_ok=True)
    for path in glob.glob(os.path.join(os.path.dirname(found[0]), "*")):
        if os.path.isfile(path):
            shutil.copy2(path, phone)
    return phone


def adb(args, serial, **kw):
    return run_cell.adb(args, serial, **kw)


@contextlib.contextmanager
def lock(args):
    """run_campaign's lock, one driver a phone: whether it was free. Fills in args.serial."""
    if not shutil.which("adb"):
        raise legs_mod.CannotProfile(run_cell.NO_ADB)
    args.serial = args.serial or subprocess.run(["adb", "get-serialno"], capture_output=True, text=True).stdout.strip()
    if not args.serial or args.serial == "unknown":
        raise legs_mod.CannotProfile("no phone, or more than one: `adb devices` lists them, --serial <serial> picks one")
    with open(f"/tmp/edge-llm-bench-android-{args.serial}.lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def run_attached(push, legs_file, serial, out, seconds, freq):
    """The same on a phone on the cable. Engines and caches go to a folder of their own, which is removed at the end;
    a model stays, as after every other command."""
    device_out = f"{legs_mod.DEVICE_ROOT}/out"
    adb(["shell", f"rm -rf {legs_mod.DEVICE_ROOT}; mkdir -p {device_out} {run_cell.DEV_DIR}/models {run_cell.DEV_DIR}/prompts"], serial)
    try:
        for f in push:
            if not f["local"]:
                if run_cell.device_sha256(f["device"], serial) == f["sha256"]:
                    continue
                raise legs_mod.CannotProfile(f"{f['name']} (sha256 {f['sha256']}) is neither on this computer nor on the phone: --model-file <path>")
            adb(["shell", f"mkdir -p {os.path.dirname(f['device'])}"], serial)
            run_cell.push_verified(f["local"], f["device"], serial, f["sha256"])
        for local, device in ((UNIT, f"{legs_mod.DEVICE_ROOT}/why_unit.sh"), (legs_file, LEGS_DEVICE)):
            adb(["push", local, device], serial)
        adb(["shell", f"sh {legs_mod.DEVICE_ROOT}/why_unit.sh --output_dir={device_out} --legs={LEGS_DEVICE} "
                      f"--budget={seconds} --freq={freq}"], serial, timeout=seconds + 300, retries=1)
        phone = os.path.join(out, "phone")
        os.makedirs(phone, exist_ok=True)
        adb(["pull", f"{device_out}/.", phone], serial)
        return phone
    finally:
        adb(["shell", f"rm -rf {legs_mod.DEVICE_ROOT}"], serial)


def describe(push, launches):
    lines = [f"{f['kind']:8} {(f['bytes'] or 0) / 1e6:9.1f} MB  {f['device']}" for f in push]
    return "\n".join(lines + [f"{leg['name']:28} {leg['command']}" for leg in launches])


def save_legs(launches, sides, out):
    path = os.path.join(out, "legs.tsv")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(legs_mod.tsv(launches))
    with open(os.path.join(out, "legs.json"), "w", encoding="utf-8") as fh:
        json.dump({"sides": [{k: v for k, v in s.items() if k != "commands"} for s in sides], "legs": launches}, fh, indent=1)
    return path

