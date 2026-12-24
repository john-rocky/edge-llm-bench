#!/usr/bin/env python3
"""withdraw — take a published session out of every table, with the reason, and back again.

  ./bench withdraw SESSION --why "one sentence"     # SESSION: a folder of results/raw, by its name or its path
  ./bench withdraw SESSION --why "..." --sitting    # with the other folders of the same device and day
  ./bench withdraw SESSION --undo                   # take it back

For a person at a terminal: it shows what will change and asks for the session's name. Without a terminal it only shows.
A session is the smallest unit: single rows cannot be withdrawn. Nothing is deleted: every record stays where it is.

It changes one file, the session's SESSION.json: "admitted": false, and
  "withdrawn": {"day": "2026-12-24", "why": "...", "before": {"admitted": true}}
A folder without that file gets one with these two alone. No record and no log is touched. The page, the weekly job and the
regression watch read "admitted"; the page says why where no other session has the number. results/summary marks the runs as
"withdrawn" (run_flags) when it is built next, so what reads it alone counts them no more either. A session of this week that is
taken out makes its list due again; a lab session, which is paid for each time, waits for its next turn. --undo puts back what
"before" says. A session that is only for the spread by chance ("spread_only", scripts/list_copy.py) is in no table to begin with:
taken out, it does not count for the spread either.

One commit on top of origin/main, made without the working tree and pushed at once, with the checks of a post: the session check
finds nothing new but that the session is not admitted, and the repository's hooks read the reason, which is public. It waits
while a timing run uses this computer (mac_timing_lock in ops/local-paths.json) and pushes nothing in the hours of no_push there.

Exit codes: 0 done, or shown without a terminal; 1 refused, nothing changed; 2 usage.
"""
import argparse
import datetime
import difflib
import getpass
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_post as dp  # noqa: E402
import release_road  # noqa: E402
import switches  # noqa: E402

RAW = "results/raw"
MAIN = f"refs/remotes/origin/{dp.PUSH_BRANCH}"
TRIES = 3
SHOWN = 8       # the other folders of a day that are named; a Mac has seventy on some days
# what the session check says of every session that is taken out
EXPECTED = {"not-admitted"}


class Refused(Exception):
    """Nothing was changed; the words say why."""


def say(words):
    print(words, flush=True)


def git(top, *args, **more):
    rc, out = dp.git(top, *args, **more)
    if rc:
        raise Refused(f"git {args[0]} failed: {dp.short(out, 200)}")
    return out


def read(top, tip, name):
    """The session's SESSION.json on main -> its text, "" where the folder has none."""
    path = f"{RAW}/{name}/SESSION.json"
    return git(top, "show", f"{tip}:{path}") if git(top, "ls-tree", tip, "--", path) else ""


def written(doc, like):
    """DOC as the text LIKE is written, so that a change shows only what it changes."""
    for indent in (1, 2, 4):
        for ascii_only in (True, False):
            for end in ("", "\n"):
                if like and json.dumps(json.loads(like), indent=indent, ensure_ascii=ascii_only) + end == like:
                    return json.dumps(doc, indent=indent, ensure_ascii=ascii_only) + end
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def session_of(text, name):
    try:
        doc = json.loads(text or "{}")
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        raise Refused(f"{name}: its SESSION.json is not a JSON object")
    return doc


def out_text(text, name, why, day):
    """SESSION.json of a session that is taken out."""
    doc = session_of(text, name)
    if gone := doc.get("withdrawn"):
        raise Refused(f"{name} was withdrawn on {gone.get('day')} already: {gone.get('why')}")
    spread = doc.get("spread_only")
    if doc.get("admitted", True) is not True and not spread:
        raise Refused(f"{name} is in no table anyway: {doc.get('reason') or doc.get('verdict') or 'it was not admitted'}")
    before = {"admitted": doc["admitted"]} if "admitted" in doc else {} if text else {"file": False}
    if spread:      # empty, not gone: --undo gives every name its place back
        doc["spread_only"], before["spread_only"] = "", spread
    return written({**doc, "admitted": False, "withdrawn": {"day": day, "why": why, "before": before}}, text)


def back_text(text, name):
    """SESSION.json as it was before; None: there was none."""
    doc = session_of(text, name)
    gone = doc.pop("withdrawn", None)
    if not isinstance(gone, dict) or not isinstance(gone.get("before"), dict):
        raise Refused(f"{name} was not withdrawn, so there is nothing to take back")
    if gone["before"].get("file") is False:
        return None
    if "admitted" in gone["before"]:
        doc["admitted"] = gone["before"]["admitted"]
    else:
        doc.pop("admitted", None)
    if "spread_only" in gone["before"]:
        doc["spread_only"] = gone["before"]["spread_only"]
    return written(doc, text)


def reason(words):
    """The reason as it is written and shown: one public sentence without a full stop, since the day follows it."""
    why = " ".join((words or "").split()).rstrip(".")
    if not 10 <= len(why) <= 300:
        raise Refused("--why is one sentence of 10 to 300 characters")
    if dp.substitute(why, dp.name_forms(getpass.getuser()) + dp.device_forms())[0] != why or re.search(r"/(Users|home)/", why):
        raise Refused("--why holds a name or an id of this computer or of a phone")
    if (plain := dp.public_text(why)) != why:
        raise Refused(f"--why has a word that only this repository uses; in plain words: {plain}")
    return why


def find(top, asked, names):
    """The folder of results/raw on main that ASKED names."""
    name = os.path.basename(os.path.normpath(asked))
    if name in names:
        return name
    if os.path.isdir(os.path.join(top, RAW, name)):
        raise Refused(f"{name} is in this checkout and not on main: it is not published, so nothing has to be withdrawn")
    near = difflib.get_close_matches(name, names, 3, 0.8)
    raise Refused(f"no session {name} on main" + (f"; close to it: {', '.join(near)}" if near else ""))


def sitting_of(top, tip, name, names):
    """The other folders on main of the same device and day."""
    head, sep, _ = name.partition("-dashboard-v1-")
    key = session_of(read(top, tip, name), name).get("device_key")
    if not sep or not key:
        return []
    return [n for n in names if n != name and n.startswith(f"{head}{sep}{key}-")
            and session_of(read(top, tip, n), n).get("device_key") == key]


def check(top, tip, name, text):
    """What the session check finds in the folder with TEXT as its SESSION.json -> {(rule, detail)}."""
    with tempfile.TemporaryDirectory(prefix="withdraw-") as tmp:
        packed = subprocess.run(["git", "-C", top, "archive", tip, f"{RAW}/{name}"], capture_output=True, env=dp.git_env())
        if packed.returncode:
            raise Refused(f"git archive failed: {dp.short(packed.stderr.decode(errors='replace'), 200)}")
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as tar:
            tar.extractall(tmp)
        path, said = os.path.join(tmp, RAW, name), os.path.join(tmp, "said.json")
        with open(f"{path}/SESSION.json", "w", encoding="utf-8") as fh:
            fh.write(text)
        ran = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "session_check.py"), path, "--no-text-screen", "--json", said],
                             capture_output=True, text=True)
        try:
            with open(said) as fh:
                return {(f["rule"], f["detail"]) for f in json.load(fh)["dirs"][0]["findings"]}
        except (OSError, ValueError, LookupError):
            raise Refused(f"the session check did not finish: {dp.short(ran.stderr or ran.stdout, 200)}") from None


def new_findings(top, tip, name, before, after):
    """What the session check finds only after a session was taken out, without what it has to find. A folder without a SESSION.json is
    judged by other rules than one with it, so nothing is compared there. --undo is not judged: it puts back what was published."""
    if not before:
        return []
    old = check(top, tip, name, before)
    return sorted(f"{rule}: {detail}" for rule, detail in check(top, tip, name, after) - old if rule not in EXPECTED)


def message(files, why, undo):
    names = list(files)
    first = names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"
    those = "".join(f"- {n}\n" for n in names)
    if undo:
        return f"Session {first} counts again\n\nIt had been withdrawn: {why}.\n\n{those}"
    return (f"Withdraw session {first}\n\nThe reason: {why}.\nIts records stay as they are and count in no table.\n"
            f"`./bench withdraw <session> --undo` takes this back.\n\n{those}")


def commit(top, tip, files, words):
    """One commit on TIP with these SESSION.json, None = removed. No branch and no file of the checkout moves."""
    with tempfile.TemporaryDirectory(prefix="withdraw-") as tmp:
        index, note, new = (os.path.join(tmp, n) for n in ("index", "message", "file"))
        git(top, "read-tree", tip, index=index)
        for name, text in files.items():
            path = f"{RAW}/{name}/SESSION.json"
            if text is None:
                git(top, "update-index", "--force-remove", "--", path, index=index)
                continue
            with open(new, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            blob = git(top, "hash-object", "-w", "--no-filters", new).strip()
            git(top, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", index=index)
        with open(note, "w", encoding="utf-8") as fh:
            fh.write(words)
        sha, why = dp.make_index_commit(top, index, tip, note)
    if not sha:
        raise Refused(why)
    changed = git(top, "diff-tree", "-r", "--no-commit-id", "--name-only", sha).split()
    if changed != sorted(f"{RAW}/{n}/SESSION.json" for n in files):
        raise Refused(f"the commit would change other files: {', '.join(changed[:5]) or 'none'}")
    return sha


def due_again(doc):
    """Whether it is a list of this week, which the job then measures again. A lab session is not: it is paid for each time."""
    started = dp.parse_time(doc.get("started"))
    if not started or not doc.get("device_key") or doc.get("phase") == "anchor" or doc.get("platform") == "ddp":
        return False
    today = datetime.date.today()
    return started.date() >= today - datetime.timedelta(days=today.weekday())


def what_follows(top, docs, undo):
    """What happens by itself afterwards, in sentences."""
    host, why = dp.page_host(top)
    page = (f"The page builds itself again, within about {max(1, -(-host['gap'] // 3600))} hours." if host else
            f"The page: {why}." if why else "The page changes with its next build: this computer has no job of its own for it.")
    lists = []
    if not undo and any(map(due_again, docs)):
        lists.append("Its list is due again at the device's next turn, once this checkout has the change (the next post brings it).")
    if not undo and any(doc.get("platform") == "ddp" for doc in docs):
        lists.append("A lab session is paid for each time: nothing repeats it by itself before its next turn.")
    return [page, *lists]


def show(top, tip, docs, why, day, others, undo):
    """What will change, for the person who decides."""
    for name, doc in docs.items():
        files = git(top, "ls-tree", "-r", "--name-only", tip, "--", f"{RAW}/{name}").split("\n")
        records = [p for p in files if p.endswith((".json", ".jsonl")) and not p.endswith(("/SESSION.json", "/text_screen.json"))]
        say(f"{name}: {doc.get('device_display') or 'no device named'}, {doc.get('started') or 'no time named'}, "
            f"{doc.get('cells') or 'no list named'}, {len(records)} files with records")
    if undo:
        say(f"\nIt will count again. It was withdrawn for this reason: {why} ({day})")
    else:
        say("\nThe records stay. The page, the weekly job and the regression watch count them no more; results/summary marks them when "
            "it is built next.")
        say(f"This reason will be public, on GitHub and on the page:\n    withdrawn: {why} ({day})")
    if others:
        more = f"\n    and {len(others) - SHOWN} more" if len(others) > SHOWN else ""
        say("\nOf the same device and day, and not touched" + ("" if undo else " (--sitting takes them too)") + ":\n    "
            + "\n    ".join(others[:SHOWN]) + more)


def chosen(top, tip, name, others, args):
    """{folder: its SESSION.json on main} of the session asked for and, with --sitting, of the others that this can change."""
    texts = {name: read(top, tip, name)}
    for n in others if args.sitting else ():
        text = read(top, tip, n)
        doc = session_of(text, n)
        if doc.get("withdrawn") if args.undo else not doc.get("withdrawn") and (doc.get("admitted", True) is True or doc.get("spread_only")):
            texts[n] = text
    return texts


def change(top, args):
    switch = os.path.join(top, switches.SWITCH_REL)
    if not dp.load_switch(switch)["push_bench"]:
        raise Refused(f"this checkout does not push: {switches.why_off(switch, 'push_bench')}")
    road = release_road.Road(top)
    why, day = None if args.undo else reason(args.why), datetime.date.today().isoformat()
    agreed = None       # what the person said yes to: {folder: its SESSION.json as it will be}
    for _ in range(TRIES):
        road.quiet_hours()
        road.gap()
        rc, out = dp.fetch_main(top)
        if rc:
            raise Refused(f"main could not be read: {dp.short(out, 200)}")
        tip = dp.rev(top, MAIN)
        names = [p.rsplit("/", 1)[-1] for p in git(top, "ls-tree", "-d", "--name-only", tip, f"{RAW}/").split("\n") if p]
        name = find(top, args.session, names)
        others = sitting_of(top, tip, name, names)
        texts = chosen(top, tip, name, others, args)
        docs = {n: session_of(t, n) for n, t in texts.items()}
        files = {n: back_text(t, n) if args.undo else out_text(t, n, why, day) for n, t in texts.items()}
        if args.undo:
            why, day = docs[name]["withdrawn"].get("why"), docs[name]["withdrawn"].get("day")
        if files != agreed:
            if agreed is not None:
                say("\nMain moved meanwhile, and this is different now:")
            for n in () if args.undo else files:
                if found := new_findings(top, tip, n, texts[n], files[n]):
                    raise Refused(f"the session check finds something new in {n}: {'; '.join(found[:3])}")
            show(top, tip, docs, why, day, [n for n in others if n not in files], args.undo)
            if not sys.stdin.isatty():
                say("\nNothing was changed: this command wants a person at a terminal.")
                return 0
            if input(f"\nType the session's name to go on ({name}): ").strip() != name:
                raise Refused("another name was typed")
            agreed = files
            continue        # the person may have taken an hour: main, the hours and the timing run are looked at again
        sha = commit(top, tip, files, message(files, why, args.undo))
        status = dp.push(top, sha, {sha}, True, "bench")
        if status.startswith("pushed"):
            say(f"\nDone, {status}.")
            for line in what_follows(top, docs.values(), args.undo):
                say(line)
            return 0
        if dp.fetch_main(top)[0] or dp.rev(top, MAIN) == tip:
            raise Refused(status)
    raise Refused(f"main moved {TRIES - 1} times meanwhile")


def main(argv=None, top=ROOT):
    ap = argparse.ArgumentParser(prog="./bench withdraw", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="a folder of results/raw, by its name or its path")
    ap.add_argument("--why", metavar="SENTENCE", help="the reason: one public sentence")
    ap.add_argument("--sitting", action="store_true", help="with the other folders of the same device and day")
    ap.add_argument("--undo", action="store_true", help="take a withdrawal back")
    args = ap.parse_args(argv)
    if bool(args.why) == args.undo:
        ap.error("--why SENTENCE to withdraw a session, or --undo to take that back")
    try:
        return change(top, args)
    except (Refused, dp.Usage, release_road.Held, release_road.Waits) as e:
        say(f"\nNothing was changed: {e}")
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\nNothing was changed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
