#!/usr/bin/env python3
"""Where does a row's time go?

  ./bench profile <row> [--beside <engine version | runtime | row>] [--ddp <lab device id> | --serial <adb serial>]
  ./bench profile results/raw/<campaign>/app-path-android/<record>.json --beside v0.20.2
  ./bench profile <file>.cells [--campaign NAME] [--max-num-tokens A,B,C]     # the Android rows of a cells file: LiteRT-LM, and llama.cpp on the CPU
  ./bench profile --page <folder of an earlier run>  # the page again from what that run left; a lab run that was cut
                                                     # off on this side is fetched first

What it can say depends on where the row ran:
  Android  LiteRT-LM (CPU, GPU): per operation and per function. llama.cpp (CPU): per function
  Linux    llama.cpp: per function. LiteRT-LM: per library only, its Linux package has no function names. This user has to be
           allowed to record with perf, which many systems leave to root: ./bench doctor says whether you are
  Mac      not yet: the command says so and starts nothing

<row> is a record file, or words of a row as results/summary/device-runs.csv has them. The row runs again on
the same kind of device: once as it was, then under a sampling profiler, then, for LiteRT-LM on Android, with the engine's
own timers. The result is one HTML file, <out>/profile.html: prompt and decode apart, per operation and per function, beside
the speed without a profiler. With --beside a second build, runtime or row runs too, and the differences are listed, largest
first.

A run with a profiler on is not a speed result. It is stored in a folder of its own with conditions.profiling = true, and
scripts/build_summary.py leaves such records out. docs/profiling-subcommand-design.md says what each engine can tell and how it is read.
Exit: 0 the page is complete, 1 something is missing in it (the page says what), 2 nothing to run, 3 the phone is taken.
"""
import argparse
import contextlib
import datetime
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rows as rows_mod  # noqa: E402
from rows import ROOT  # noqa: E402


class PhoneTaken(Exception):
    pass


def device_minutes(text):
    """--max-minutes. A minute and a half go for files on and off, and a lab takes no session longer than three hours."""
    minutes = float(text)
    if not 3 <= minutes <= 180:
        raise argparse.ArgumentTypeError(f"{text}: 3 to 180 minutes")
    return minutes


def options(argv):
    ap = argparse.ArgumentParser(prog="bench profile", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("row", nargs="*", help="a record file, the folder of a comparison, words of the row's name, or a .cells file")
    ap.add_argument("--beside", action="append", default=[], metavar="VERSION|RUNTIME|MODEL FILE|ROW",
                    help="profile this too and show the difference, largest first (may be given again)")
    ap.add_argument("--dry-run", action="store_true", help="print what would run; no phone, no network")
    ap.add_argument("--page", metavar="FOLDER", help="make the page again from an earlier run's folder")
    ap.add_argument("--out", metavar="FOLDER", help="where the run is kept (default: results/raw/<date>-profile-<row>)")
    ap.add_argument("--model-file", action="append", metavar="PATH", help="the row's model file; again for each --beside")
    ap.add_argument("--cool", type=int, default=20, help="seconds of rest before each launch")
    ap.add_argument("--limit", type=int, default=150, help="seconds a launch may take")
    ap.add_argument("--freq", type=int, default=400, help="samples a second and thread")
    android = ap.add_argument_group("Android")
    android.add_argument("--serial", default=os.environ.get("BENCH_ANDROID_SERIAL"), help="the attached phone, when there is more than one")
    android.add_argument("--ddp", metavar="DEVICE_ID", help="run on a phone of a device lab (android/ddp/devices.json); billed")
    android.add_argument("--project", help="with --ddp: the Cloud project that pays (default: $BENCH_CLOUD_PROJECT)")
    android.add_argument("--bucket", help="with --ddp: gs://<bucket> (default: $BENCH_CLOUD_BUCKET, else gs://<project>-devicerun)")
    android.add_argument("--controls", type=int, default=1, metavar="N",
                         help="launches without a profiler a side, in turns. One side of a --beside is called faster only from "
                              "these, and that takes at least 2 on a phone's CPU and 3 on its GPU (default 1: no order)")
    android.add_argument("--max-minutes", type=device_minutes, default=15, help="device minutes at most, 3 to 180 (default 15)")
    android.add_argument("--bin-dir", default=os.environ.get("BENCH_ANDROID_BIN_DIR") or os.path.join(ROOT, "android", "bin"))
    android.add_argument("--endpoint", default="https://devicerun.googleapis.com/v1alpha", help=argparse.SUPPRESS)
    android.add_argument("--poll-seconds", type=int, default=30, help=argparse.SUPPRESS)
    cells = ap.add_argument_group("a cells file")
    cells.add_argument("--campaign", help="results/raw/<campaign>-android (default: <date>-profile)")
    cells.add_argument("--max-num-tokens", metavar="A,B,C", help="context sizes to run each row at")
    cells.add_argument("--allow-large-context", action="store_true", help="allow context sizes above 8192 on a phone")
    ap.add_argument("--yardstick", action="append", metavar="PATH", help="Mac: the runner's build; again for each --beside")
    return ap, ap.parse_args(argv)


def slug(text):
    return re.sub(r"[^A-Za-z0-9.]+", "-", text).strip("-").lower()


def make_page(out):
    import report
    result = report.build(out)
    print(result["headline"])
    for line in result["notes"]:
        print("-", line)
    print("page:", os.path.join(out, "profile.html"), flush=True)
    import where
    with open(os.path.join(out, "row.json"), encoding="utf-8") as fh:
        row = json.load(fh)
    print("\n".join(where.lines(row["record"], rows_mod.of_today(row["record"], row["stored"]))), flush=True)
    return result


def lab_account(args, run_ddp):
    """Fills in the Cloud project and the bucket -> the line that says who pays. A lab session is billed: without a project nothing is
    asked of the lab."""
    try:
        pays = run_ddp.billing.who_pays(args)
    except run_ddp.billing.NotNamed as why:
        raise rows_mod.CannotProfile(str(why)) from None
    if not args.dry_run:
        run_ddp.billing.hide_names(args)
    return pays


def page_again(args):
    """--page: from the files of an earlier run, or one sentence on why there is nothing to make it from."""
    if not os.path.isdir(args.page):
        raise rows_mod.CannotProfile(f"{args.page}: no such folder")
    if not all(os.path.isfile(os.path.join(args.page, name)) for name in ("legs.json", "row.json")):
        names = os.listdir(args.page)
        pairs = any(name.endswith("_prof.log") for name in names)
        table = f"{os.path.join(args.page, 'PROFILE.md')} has their table" if "PROFILE.md" in names else f"python3 scripts/profile/profile_report.py {args.page} makes their table"
        raise rows_mod.CannotProfile(f"{args.page}: " + (f"pairs from before 2026-12-23, which have no page; {table}" if pairs
                                                         else "no run of ./bench profile is in it (legs.json and row.json)"))
    if not any(os.path.exists(os.path.join(args.page, *path)) for path in (("phone",), ("ddp", "operation-create-1.json"))):
        raise rows_mod.CannotProfile(f"{args.page}: no launch ran for it; run the row again")
    if os.path.isfile(os.path.join(args.page, "ddp", "operation-create-1.json")) and not os.path.isdir(os.path.join(args.page, "phone")):
        import phone
        import legs
        lab_account(args, legs.run_ddp)
        phone.finish_lab(args.page, args)
    return make_page(args.page)


@contextlib.contextmanager
def phone_lock(args):
    """The one-driver-a-phone lock of android/bench/run_campaign.py. Nothing to hold for a lab phone or a dry run."""
    if args.ddp or args.dry_run:
        yield
        return
    import phone
    with phone.lock(args) as free:
        if not free:
            raise PhoneTaken(f"another driver is on phone {args.serial}")
        yield


def start_folder(out, name, record, stored, lab):
    """The run's folder with row.json. A try that ended before its first launch (an upload that failed) leaves one that is used again."""
    import legs
    ddp = os.path.join(out, "ddp")
    asked, error, answered = (os.path.join(ddp, f) for f in ("creates.json", "error-1.json", "operation-create-1.json"))
    if os.path.exists(out):
        if not os.path.isdir(out) or set(os.listdir(out)) - {"row.json", "legs.json", "legs.tsv", "ddp"} or os.path.exists(answered):
            raise FileExistsError(f"{out} exists. --out <folder> names another, --page {out} makes its page again")
        if "1" in (legs.run_ddp.sent_sessions(out) or {}):       # it takes a session out again that the lab refused, and no other
            raise FileExistsError(f"{out}: the lab was asked for a session from here and did not say that it has none, so one may have run and "
                                  "been billed. The Cloud project lists its sessions; --out <folder> starts another")
        for left in (asked, error):
            if os.path.exists(left):
                os.remove(left)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "row.json"), "w", encoding="utf-8") as fh:
        json.dump({"name": name, "record": record, "stored": stored, "ddp": lab}, fh, indent=1)


def on_phone(record, stored, name, args, all_rows, out):
    import phone
    import legs
    pins = legs.run_cell.load_pins()
    sides = legs.sides_for(record, args.beside, all_rows, pins)
    if args.ddp or not args.dry_run:
        phone.same_phone(record, args)
    mask = legs.run_ddp.device_entry(args.ddp)["cpuMask"] if args.ddp else legs.run_cell.CPU_MASK
    push, launches = phone.prepare(sides, args, pins, mask)
    seconds = int(args.max_minutes * 60)
    if len(sides) > 1:
        print(" beside ".join(s["label"] for s in sides))
    print(phone.describe(push, launches), flush=True)
    if args.dry_run:
        print(f"{len(launches)} launches; at most {args.max_minutes:g} device minutes; would be kept in {out}")
        return None
    start_folder(out, name, record, stored, args.ddp)
    legs_file = phone.save_legs(launches, sides, out)
    if args.ddp:
        print(f"This starts one billed session on lab phone {args.ddp}: at most {args.max_minutes:g} device minutes, "
              f"Cloud project {args.project}, files in {args.bucket}.", flush=True)
        phone.run_lab(phone.lab_job(args.ddp, os.path.basename(out), push, legs_file, seconds, args.freq), out, args)
    else:
        phone.run_attached(push, legs_file, args.serial, out, seconds, args.freq)
    return make_page(out)


def on_this_computer(record, stored, name, args, all_rows, out):
    import host
    sides = host.sides_for(record, args.beside, all_rows)
    if not args.dry_run:
        host.check(sides)
        start_folder(out, name, record, stored, None)
    host.main(sides, args, out)
    return None if args.dry_run else make_page(out)


def default_folder(record):
    device, model = rows_mod.device_name(record["device"]["modelIdentifier"]), os.path.basename(record["model"]["id"])
    return os.path.join(ROOT, "results", "raw", f"{datetime.date.today().isoformat()}-profile-{slug(device)}-{slug(record['runtime'])}-{slug(model)}")


def next_folder(folder):
    """The folder, or the first of <folder>-2, -3, ... when a finished run is in it: the same row runs again the same day, with a new model
    file for example. One without a page is not stepped over: start_folder says what is in it."""
    n, free = 1, folder
    while os.path.isfile(os.path.join(free, "profile.html")):
        n += 1
        free = f"{folder}-{n}"
    return free


def profile_row(name, args, all_rows, out=None):
    """One row by name or record file -> report.build's result, or None after a dry run."""
    record, stored = rows_mod.record_of(name, all_rows)
    out = os.path.abspath(out or args.out or next_folder(default_folder(record)))
    beside = [(rows_mod.ARM.match(text) and rows_mod.in_same_folder(name, record, text)) or text for text in args.beside]
    args = argparse.Namespace(**dict(vars(args), beside=beside, around=rows_mod.compared_files([name, *beside])))
    print(f"The row: {rows_mod.name_of_record(record)}", flush=True)
    run = on_phone if record.get("device", {}).get("systemName") == "Android" else on_this_computer
    return run(record, stored, name, args, all_rows, out)


def tool_missing(tool):
    """Said before anything is made: a folder left by a run that could not start would refuse the next one."""
    need = ("install the Google Cloud CLI and sign in" if tool == "gcloud" else
            "a phone on a USB cable needs it; --ddp <device> uses a phone of a device lab instead")
    print(f"error: {tool} is not on the PATH: {need}. Nothing was run.", file=sys.stderr)
    return 2


NOTHING_RAN = "Dry run: nothing was run and no page was made."


def main(argv=None):
    ap, args = options(argv)
    if args.serial:
        os.environ["BENCH_ANDROID_SERIAL"] = args.serial  # the runner of a cells file reads it when it is imported
    if not args.row and not args.page:
        ap.error("which row? words of its name, its record file, or a .cells file")
    import host
    import legs
    try:
        if args.page:
            return 0 if page_again(args)["complete"] else 1
        if args.row[0].endswith(".cells"):
            if len(args.row) > 1 or args.beside or args.ddp or args.out:
                ap.error("a cells file goes alone: --beside, --ddp and --out belong to one row")
            import cells
            if not args.dry_run and not shutil.which("adb"):
                return tool_missing("adb")
            with phone_lock(args):
                code = cells.main(args.row[0], args, lambda path, out: profile_row(path, args, rows_mod.load(), out))
            if args.dry_run and not code:
                print(NOTHING_RAN)
            return code
        name = " ".join(args.row)
        if os.path.isdir(os.path.expanduser(name)):
            import profile_next
            name, beside, chosen = profile_next.row_in(os.path.expanduser(name))
            args.beside = args.beside or beside
            print(chosen)
        android = rows_mod.record_of(name)[0].get("device", {}).get("systemName") == "Android"
        if android and args.ddp:
            print(lab_account(args, legs.run_ddp), flush=True)
            if args.dry_run:
                legs.run_ddp.before_paid_job.dry_run()
        tool = "gcloud" if args.ddp else "adb"
        if android and not args.dry_run and not shutil.which(tool):
            return tool_missing(tool)
        with phone_lock(args) if android else contextlib.nullcontext():
            result = profile_row(name, args, rows_mod.load())
        if args.dry_run and result is None:
            print(NOTHING_RAN)
        return 0 if result is None or result["complete"] else 1
    except (rows_mod.NoRow, legs.CannotProfile, host.CannotProfile, FileExistsError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except PhoneTaken as e:
        print(f"error: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
