#!/usr/bin/env python3
"""Read one attempt's jobs on stdin. Exit 0 to retry or 3 to leave the run alone.

--retry ATTEMPT RUN_ID reads the jobs and requests the retry on GitHub.
--since YYYY-MM-DD lists failed steps on main pushes. Sign in with gh auth login.
--week prints just the last seven days for the morning report.
"""
import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import datetime
import html
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

WEEK = datetime.timedelta(days=7)
ROOT = Path(__file__).resolve().parents[1]
INCOMPLETE = "Incomplete evidence. No retry."
ATTEMPTS = 6        # in all, for a job that never got a runner: each waits a quarter of an hour for one
RECORDS = "Add weekly measurements", "Record counts of right answers"      # pushes of records alone, named as in the data pipeline's concurrency


def named(item):
    return isinstance(item.get("name"), str) and bool(item["name"].strip())


def unassigned(job):
    return (job.get("steps") == [] and "runner_name" in job
            and job["runner_name"] in (None, "") and job.get("runner_id") in (None, 0))


def decide(attempt, page):
    jobs = page.get("jobs") if isinstance(page, dict) else None
    if (not isinstance(jobs, list) or not jobs or type(page.get("total_count")) is not int
            or len(jobs) != page["total_count"]):
        return 3, INCOMPLETE

    failed = cancelled = False
    ids = set()
    for job in jobs:
        if (not isinstance(job, dict) or job.get("status") != "completed"
                or type(job.get("id")) is not int or job["id"] in ids
                or "run_attempt" in job and (type(job["run_attempt"]) is not int or str(job["run_attempt"]) != attempt)):
            return 3, INCOMPLETE
        ids.add(job["id"])
        conclusion, steps = job.get("conclusion"), job.get("steps")
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            return 3, INCOMPLETE
        if conclusion == "timed_out" or any(s.get("conclusion") == "timed_out" for s in steps):
            return 3, "A job or step timed out. No retry."
        if any(s.get("status") != "completed" or
               s.get("conclusion") not in ("failure", "success", "skipped") for s in steps):
            return 3, INCOMPLETE
        red = [s for s in steps if s["conclusion"] == "failure"]
        if bool(red) != (conclusion == "failure") or not all(map(named, red)):
            return 3, INCOMPLETE
        if conclusion in ("success", "skipped"):
            if conclusion == "skipped" and any(s["conclusion"] != "skipped" for s in steps):
                return 3, INCOMPLETE
            continue
        if not named(job):
            return 3, INCOMPLETE
        if conclusion == "failure":
            failed = True
        elif conclusion == "cancelled":
            if not unassigned(job):
                return 3, "A cancelled job may have started. No retry."
            cancelled = True
        else:
            return 3, INCOMPLETE

    if failed and os.environ.get("ONLY_NO_RUNNER") == "true":
        return 3, "A job failed. No retry."
    if attempt not in map(str, range(1, ATTEMPTS)) or failed and attempt != "1":
        return 3, "This run has no retry left."
    if failed:
        return 0, "Retry the failed jobs once."
    if cancelled:
        return 0, "Retry jobs that never got a runner."
    return 3, "All jobs passed or were skipped."


def problems(jobs):
    for job in jobs:
        if not isinstance(job, dict) or job.get("conclusion") in ("success", "skipped"):
            continue
        steps = job["steps"] if isinstance(job.get("steps"), list) else []
        names = [s["name"] if named(s) else "(unnamed step)" for s in steps
                 if isinstance(s, dict) and s.get("conclusion") in ("failure", "timed_out")]
        yield job, job["name"] if named(job) else "(unnamed job)", job.get("conclusion"), names


def describe(name, result, steps):
    return f"{name} ({result}) — " + (", ".join(steps) or "no failed step reported")


def summary(jobs, reason, attempt, run_id):
    if not os.environ.get("GITHUB_STEP_SUMMARY"):
        return
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        title = "First attempt" if attempt == "1" else f"Attempt {attempt}"
        print(f"### {title}\n\n{reason}\n", file=out)
        for _, *problem in problems(jobs):
            print(f"<pre>{html.escape(describe(*problem))}</pre>", file=out)
        if run_id:
            print(f"\n[First attempt](https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}/attempts/1)", file=out)
        since = (datetime.datetime.now(datetime.timezone.utc) - WEEK).date()
        print(f"\nSign in with `gh auth login`. Run `python3 scripts/ask_again.py --since {since}`.", file=out)


def get(path):
    return json.loads(subprocess.check_output(["gh", "api", path], text=True, timeout=30))


def jobs_page(run, attempt, jobs):
    """Keep earlier names even when a later request fails or the totals change."""
    path = f"{run}/attempts/{attempt}/jobs?per_page=100"
    page = get(path) if run else json.load(sys.stdin)
    total = page.get("total_count") if isinstance(page, dict) else None
    number = 1
    while isinstance(page, dict) and isinstance(page.get("jobs"), list):
        jobs.extend(page["jobs"])
        if type(page.get("total_count")) is not int or page["total_count"] != total:
            return None
        if not run or number * 100 >= total:
            return {"total_count": total, "jobs": jobs}
        number += 1
        page = get(f"{path}&page={number}")
    return None


def title(run):
    return (run.get("head_commit") or {}).get("message")


def overtaken(run, runs):
    """Whether the run of a later push checks what this one would have. That of records alone may leave out the tests that need a Mac,
    so it stands in for another one of records only."""
    return any(r["id"] > run["id"] and (title(run) in RECORDS or title(r) not in RECORDS) for r in runs)


def later_runs(run):
    """The newest runs of pushes to main. An empty list when they cannot be read: then the run is asked for again."""
    try:
        runs = get(f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/{run['workflow_id']}/runs?branch=main&event=push&per_page=100")["workflow_runs"]
        return [r for r in runs if type(r["id"]) is int and title(r)]
    except (OSError, ValueError, LookupError, TypeError, AttributeError, subprocess.SubprocessError):
        return []


def retry(attempt, run_id=None):
    run = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}" if run_id else None
    jobs = []
    try:
        page = jobs_page(run, attempt, jobs)
        code, reason = decide(attempt, page)
        if run and not code:
            event = os.environ.get("RUN_CONCLUSION")
            current = get(run)
            if (not isinstance(current, dict) or type(current.get("id")) is not int or str(current["id"]) != run_id
                    or type(current.get("run_attempt")) is not int
                    or any("run_id" in j and (type(j["run_id"]) is not int or j["run_id"] != current["id"]) for j in jobs)):
                code, reason = 3, INCOMPLETE
            elif current.get("status") != "completed" or current["run_attempt"] != int(attempt):
                code, reason = 3, "The attempt changed or is still running. No retry."
            elif (event not in ("failure", "cancelled") or current.get("conclusion") != event
                  or event == "cancelled" and any(j["conclusion"] == "failure" for j in jobs)):
                code, reason = 3, "The run does not confirm the failure. No retry."
            elif event == "cancelled" and overtaken(current, later_runs(current)):
                code, reason = 3, "The run of a later push checks the same. No retry."
    except (OSError, ValueError, subprocess.SubprocessError):
        code, reason = 3, INCOMPLETE
    try:
        if run and not code:
            subprocess.run(["gh", "api", "--method", "POST", f"{run}/rerun-failed-jobs"], check=True, timeout=30)
    finally:
        summary(jobs, reason, attempt, run_id)
        print(reason)
    return code


def api(path, key, missing=None):
    pages = json.loads(subprocess.check_output(
        ["gh", "api", "repos/{owner}/{repo}/actions/" + path, "--paginate", "--slurp"], text=True, timeout=12, stderr=subprocess.PIPE))
    if not isinstance(pages, list) or not pages:
        raise ValueError("GitHub sent no pages")
    items = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get(key), list) or type(page.get("total_count")) is not int:
            raise ValueError(f"GitHub sent no {key} or total")
        items.extend(page[key])
    # At the search limit runs_since repeats the query in smaller pieces.
    if key == "workflow_runs" and len(items) >= 1000:
        return items
    valid = [item for item in items if isinstance(item, dict) and type(item.get("id")) is int]
    distinct = len({item["id"] for item in valid})
    if distinct != len(items) or any(page["total_count"] != distinct for page in pages):
        if key == "jobs" or missing is None:
            raise ValueError(f"GitHub did not show all {key} with distinct ids")
        missing.append(f"Incomplete GitHub run pages: {distinct} distinct run ids in {len(items)} entries, "
                       f"reported total {pages[0]['total_count']}.")
        return valid
    return items


def runs_since(start, today=None, missing=None):
    # Filtered searches stop at 1,000 runs, even with pagination. Split busy
    # periods, taking care not to count the boundary day twice.
    end = today or datetime.datetime.now(datetime.timezone.utc).date()
    while end >= start:
        first = max(start, end - datetime.timedelta(days=6))
        runs = list(api("workflows/data-pipeline.yml/runs?branch=main&event=push"
                        f"&created={first}..{end}&per_page=100", "workflow_runs", missing))
        if len(runs) >= 1000:
            # One request per day when the full week reaches the limit.
            for day in range((end - first).days + 1):
                date = end - datetime.timedelta(days=day)
                daily = list(api("workflows/data-pipeline.yml/runs?branch=main&event=push"
                                 f"&created={date}&per_page=100", "workflow_runs", missing))
                if len(daily) >= 1000:
                    raise ValueError(f"{date} reached the GitHub search limit")
                yield from daily
        else:
            yield from runs
        end = first - datetime.timedelta(days=1)


def test_paths():
    """Look up today's titles first, then older ones from the local history."""
    table = ".github/tests.tsv"
    log = subprocess.run(["git", "log", "--format=", "-p", "--", table], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    titles = {}
    old = (line[1:] for line in log.stdout.splitlines() if line.startswith(("+", "-")))
    for line in [*(ROOT / table).read_text(encoding="utf-8").splitlines(), *old]:
        fields = line.split("\t")
        if len(fields) != 4 or fields[0] == "none" or line.startswith("#"):
            continue
        command = shlex.split(fields[2])
        for program, path in zip(command, command[1:]):
            if program in ("python", "bash"):
                titles.setdefault(fields[3], path)
                break
    return titles


def outcomes(jobs, titles):
    """Test paths survive a rename. Other steps belong to their job."""
    results = collections.defaultdict(set)
    for job in jobs:
        for step in job.get("steps") or []:
            if not named(step):
                continue
            name = step["name"]
            key = titles.get(name) or f"{job['name']} — {name}"
            results[key].add(step.get("conclusion"))
    return results


def second_result(results, key):
    if len(results) == 1:
        return "without a retry"
    second = results[1].get(key, set())
    if second == {"success"}:
        return "passed on second try"
    if second.intersection(("failure", "timed_out")):
        return "failed on second try"
    return "with no second result"


def report(start, cutoff=None, today=None):
    """Count first failures once per run, even across pages and attempts."""
    titles = test_paths()
    runs, missing = {}, []
    pushes = list(runs_since(start, today, missing))
    for run in pushes:
        if run["run_attempt"] == 1 and run.get("conclusion") in ("success", "skipped"):
            continue
        when = datetime.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if cutoff is not None and when < cutoff:
            continue
        previous = runs.get(run["id"])
        if previous is None or previous[1]["run_attempt"] < run["run_attempt"]:
            runs[run["id"]] = (when, run)

    counts, details, waited = collections.defaultdict(list), [], collections.defaultdict(list)

    def asked(run):
        answers, results, errors = [], [], []
        for n in range(1, run["run_attempt"] + 1):
            try:
                jobs = list(api(f'runs/{run["id"]}/attempts/{n}/jobs?per_page=100', "jobs"))
                if not jobs and run.get("conclusion") == "cancelled":
                    return None         # it waited, and the run of a later push took its place
                if not jobs:
                    raise ValueError("no jobs")
                result = outcomes(jobs, titles)
            except Exception as error:
                errors.append(f"Run {run['id']}, attempt {n} — not looked at: {' '.join(str(error).split())}")
                jobs, result = [], {}  # keep attempt numbers even across a gap
            answers.append(jobs)
            results.append(result)
        if not answers:
            errors.append(f"Run {run['id']} — not looked at: no attempts")
        # Stopped for a later push. A test that had failed is still said: GitHub calls its job cancelled when that was not at its end.
        # So is a single job that waited for a machine: GitHub may have had none.
        ends = {part.get("conclusion") for jobs in answers for job in jobs for part in (job, *(job.get("steps") or []))}
        if (run.get("conclusion") == "cancelled" and not errors and overtaken(run, pushes) and not {"failure", "timed_out"} & ends
                and [unassigned(job) for job in answers[-1] if job.get("conclusion") == "cancelled"] not in ([], [True])):
            return None
        return answers, results, errors

    wanted = [run for _, run in runs.values()]
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(asked, wanted))
    for (when, run), reply in zip(runs.values(), replies):
        if reply is None:
            details.append(f'{run["created_at"]} run {run["id"]} → not needed, the run of a later push checks the same')
            continue
        answers, results, errors = reply
        attempts, label = run["run_attempt"], f'Run {run["id"]}'
        state = run.get("conclusion") or "unfinished"
        if run.get("status", "completed") != "completed":
            state = f"unfinished ({run['status']})"
        details.append(f'{run["created_at"]} run {run["id"]} ({attempts} attempts) → {state}')
        if state not in ("success", "failure"):
            missing.append(f"{label} — {state}.")
        missing.extend(errors)
        if state == "failure" and answers and answers[-1] and all(j.get("conclusion") in ("success", "skipped") for j in answers[-1]):
            missing.append(f"{label} — GitHub reported no failed job for the failed run.")
        seen = set()
        for attempt, jobs in enumerate(answers, 1):
            for job, name, result, steps in problems(jobs):
                details.append(f"  attempt {attempt}  {describe(name, result, steps)}")
                if result in ("failure", "timed_out") and (not steps or "(unnamed step)" in steps):
                    missing.append(f"{label}, {name} — GitHub did not name every failed step.")
                if result == "cancelled" and unassigned(job):
                    if attempt == attempts and state != "success":
                        waited[name].append(run["id"])
                elif result in ("cancelled", "timed_out") and result != state:
                    missing.append(f"{label}, {name} — {result} on attempt {attempt}.")
            if any(not j.get("conclusion") or j.get("status", "completed") != "completed"
                   or any(not s.get("conclusion") or s.get("status", "completed") != "completed"
                          for s in j.get("steps") or []) for j in jobs):
                missing.append(f"{label} — unfinished jobs or steps on attempt {attempt}.")
            for key, outcomes_here in results[attempt - 1].items():
                if key not in seen and outcomes_here.intersection(("failure", "timed_out")):
                    word = second_result(results, key) if attempt == 1 else f"first failed on attempt {attempt}"
                    counts[key].append((when, word))
                    seen.add(key)

    lines = []
    for key in sorted(counts, key=lambda k: (-len(counts[k]), k)):
        dates = sorted(t for t, _ in counts[key])
        repeated = any(c - a <= WEEK for a, c in zip(dates, dates[2:]))
        totals = collections.Counter(result for _, result in counts[key])
        outcomes_text = ", ".join(f"{n} {word}" for word, n in sorted(totals.items()))
        suffix = " — failed in at least three runs in seven days: mend it" if repeated else ""
        lines.append(f"{key} — {len(dates)} run{'s' if len(dates) != 1 else ''}, {outcomes_text}{suffix}")
    lines += [f"{name} — never got a runner in {len(ids)} run{'s' if len(ids) != 1 else ''}, the newest is {max(ids)}" for name, ids in waited.items()]
    print("Failures on main.", *(lines + missing or ["No named failures to count."]), sep="\n")
    if cutoff is None:
        for line in details:
            print(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", nargs="?")
    parser.add_argument("--retry", nargs=2, metavar=("ATTEMPT", "RUN_ID"))
    parser.add_argument("--since", type=datetime.date.fromisoformat)
    parser.add_argument("--week", action="store_true")
    args = parser.parse_args()
    if args.week or args.since:
        now = datetime.datetime.now(datetime.timezone.utc)
        cutoff = now - WEEK if args.week else None
        try:
            report(cutoff.date() if cutoff else args.since, cutoff, now.date())
        except json.JSONDecodeError:
            sys.exit("GitHub sent an unreadable reply.")
        except subprocess.CalledProcessError as error:
            sys.exit(f"{error.cmd[0]} failed with exit code {error.returncode}.")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as error:
            sys.exit(f"Could not read reruns: {error}")
        return 0
    if args.retry:
        return retry(*args.retry)
    return retry(args.attempt)


if __name__ == "__main__":
    sys.exit(main())
