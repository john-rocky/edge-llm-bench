#!/usr/bin/env python3
"""The Mac's lists that are to be measured once more this week, after missing files, an old program or a hold.

  python3 scripts/weekly_mac/once_more.py YYYY-MM-DD      # today; one line "<part tag><tab><cells file><tab><row>; <row>" for each

A sitting leaves out the rows whose model files are not here (docs/weekly-mac.md, "Rows left out"), and the week counts the
list as measured. This program reads the week's sessions and names a list when its one admitted session of the week left rows
out and a sitting would leave none of them out now: their files are here, or it may fetch what is missing itself (a download that
broke off the first time). It is asked as the sitting itself asks (scripts/prefetch_models.py --look, with the limit of
BENCH_PREFETCH_MAX_FETCH). Not on the day of that session, whose folder has the day's name; not after another admitted session,
whatever that left out; not after two tries, admitted or not (part.sh writes each into once-more.tsv beside WEEKLY_MAC_LOG: one
that stops at the download leaves no session); and not a rung whose part was measured whole.

A rung whose session left rows out because the program did not know an option of theirs (program-too-old) is named too, once the
program that a sitting would start now knows it (dashboard_job.program_came). The same rules hold, but one try ends it, whatever
came of it, and one that lacks files too waits until every row can run. A part without rungs needs none of this: the job calls it open again, and gives its second sitting a folder of its own.

Nothing is downloaded and nothing is queued here: stack.sh does, behind the week's own lists, and part.sh asks again before it
measures.
"""
import contextlib
import datetime
import glob
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIES = 2       # a week, for one list
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def left_out(folder):
    """The rows a session did not start for want of their files, as its list has them (bench_matrix_mac.sh, mac_cells)."""
    try:
        with open(os.path.join(folder, "SKIPPED.txt"), encoding="utf-8", errors="replace") as fh:
            return [f"mac {m[1]}" for m in (re.match(r"CELL_NO_FILE mac (.+?) \| ", ln) for ln in fh) if m]
    except OSError:
        return []


def for_the_program(session):
    """The rows a session left out because its program did not know their option."""
    import not_run
    return [d["row"] for d in not_run.of(session, not_run.TOO_OLD) if d.get("row")]


def newer_program(session):
    """Whether the program that is here now knows the option."""
    import dashboard_job    # only here: it takes seconds
    return dashboard_job.program_came(session)


def sessions(today):
    """{cells file: [(ended, admitted, its rows left out, SESSION.json, folder)]} of the sessions of the week of `today`, in their order."""
    monday, out = today - datetime.timedelta(days=today.weekday()), {}
    for f in glob.glob(os.path.join(ROOT, "results", "raw", "*-dashboard-v1-m4max-*-mac", "SESSION.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            day = datetime.date.fromisoformat(str(d.get("ended"))[:10])
        except (AttributeError, OSError, ValueError):
            continue
        if monday <= day <= today:
            out.setdefault(d.get("cells"), []).append((str(d["ended"]), d.get("admitted") is True, left_out(os.path.dirname(f)), d, Path(f).parent))
    return {cells: sorted(got, key=lambda s: s[:2]) for cells, got in out.items()}


def tried(today):
    """{cells file: [the days it was tried once more in the week of `today`]}, by the record of part.sh."""
    monday, out = today - datetime.timedelta(days=today.weekday()), {}
    try:
        with open(os.path.join(os.path.dirname(os.environ.get("WEEKLY_MAC_LOG") or "."), "once-more.tsv"), encoding="utf-8") as fh:
            for at, _, cells in (ln.rstrip("\n").partition("\t") for ln in fh):
                if f"{monday}" <= at[:10] <= f"{today}":
                    out.setdefault(cells, []).append(at[:10])
    except FileNotFoundError:
        pass
    return out


def ready(rows, catalog):
    """Whether a sitting would start every one of these rows now."""
    import prefetch_models
    said = io.StringIO()
    with tempfile.TemporaryDirectory() as top, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(said):
        cells, lacks = os.path.join(top, "rows.cells"), os.path.join(top, "lacks")
        with open(cells, "w", encoding="utf-8") as fh:
            fh.writelines(f"{row}\n" for row in rows)
        rc = prefetch_models.main([cells, "--look", "--left-out", lacks, *(["--extra-catalog", catalog] if catalog else [])])
        short = os.path.exists(lacks) and os.path.getsize(lacks)
    if rc not in (0, 3):        # 3: a file is not here, or the disk has no room
        print(said.getvalue().strip(), file=sys.stderr)
    return rc == 0 and not short


def repeatable_hold(folder, tag, today):
    rules = set()
    for path in (folder, folder.with_name(folder.name.removesuffix("-mac") + "-anchor-mac")):
        if (review := path / "REVIEW.md").is_file():
            import dashboard_post as post
            with review.open(encoding="utf-8", errors="replace") as fh:
                if fh.readline().strip() != post.REVIEW_MARK:
                    return
                rules.update(line.split("|")[2].strip(" `") for line in fh if line.startswith(("| HOLD |", "| FAIL |")))
    if rules and rules.issubset(post.held.REPEAT) and not post.rev(ROOT, f"HEAD:{folder.relative_to(ROOT)}/SESSION.json"):
        archive = Path(os.environ.get("WEEKLY_MAC_LOG") or ".").parent / "held"
        monday = today - datetime.timedelta(days=today.weekday())
        if not any(f"{monday:%Y%m%d}" <= p.name[:8] <= f"{today:%Y%m%d}" for p in archive.glob(f"????????-????-{tag}") if p.is_dir()):
            return ", ".join(sorted(rules))


def main(argv):
    today = datetime.date.fromisoformat(argv[0])
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        dev = json.load(fh)["devices"]["m4max"]
    week, tries = sessions(today), tried(today)
    for part in [*(dev.get("parts") or []), *(dev.get("monthly") or [])]:
        for cells in part.get("rungs") or [part["cells"]]:
            got = week.get(cells) or []
            if part.get("rungs") and any(s[1] for s in week.get(part["cells"]) or []):
                continue        # its part was measured whole
            first = next((n for n, s in enumerate(got) if s[1]), len(got))
            later, days = got[first + 1:], tries.get(cells, [])     # tries of a hand count too
            if first == len(got) or any(s[1] for s in later) or max(len(later), len(days)) >= TRIES or f"{today}" in (got[-1][0][:10], *days):
                continue
            tag = Path(cells).stem.removeprefix("m4max-") if part.get("rungs") else part["tag"]
            rows = got[first][2]
            old = for_the_program(got[first][3]) if part.get("rungs") else []
            if old and (later or days or not newer_program(got[first][3])):
                continue
            if (rows or old) and (not rows or ready(rows, part.get("extra_catalog") or (dev.get("env") or {}).get("BENCH_EXTRA_CATALOG"))):
                print(f"{part['tag']}\t{cells}\t{'; '.join([*rows, *old])}")
            elif rules := repeatable_hold(got[first][4], tag, today):
                print(f"{part['tag']}\t{cells}\theld by the post for {rules}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
