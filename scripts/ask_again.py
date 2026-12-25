#!/usr/bin/env python3
"""Read the latest GitHub jobs page on stdin. Exit 0 to retry, 3 to leave the run alone."""
import json
import sys


def decide(attempt, page):
    if attempt not in ("1", "2"):
        return 3, "This run has no retry left."
    jobs = page.get("jobs") if isinstance(page, dict) else None
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= 100 or len(jobs) != page.get("total_count"):
        return 3, "The reply does not show all the jobs."

    retry = False
    for job in jobs:
        conclusion = job.get("conclusion") if isinstance(job, dict) else None
        if conclusion in ("success", "skipped"):
            continue
        if conclusion != "cancelled":
            return 3, "A job did not pass and was not cancelled."
        if (job.get("steps") != [] or "runner_name" not in job
                or job["runner_name"] not in (None, "") or job.get("runner_id")):
            return 3, "A cancelled job may have started."
        retry = True

    if retry:
        return 0, "Ask again for the jobs that never got a runner."
    return 3, "All jobs passed or were skipped."


if __name__ == "__main__":
    try:
        code, reason = decide(sys.argv[1], json.load(sys.stdin))
    except (IndexError, ValueError):
        code, reason = 3, "The attempt or the jobs reply could not be read."
    print(reason)
    sys.exit(code)
