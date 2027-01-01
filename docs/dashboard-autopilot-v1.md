# Dashboard autopilot v1 — what follows a sitting: check, commit, page

This page is for the people who run this repository's nightly measurements. To measure your own device, start at the
[README](../README.md).

Status: written 2026-10-18 (stage 3a, the regression
response, the same day: §8; stage 4, the Developer Device Platform weekly slot, the same day: §9;
the protocol rules in the checker and the message guard, 2026-10-19: §11; the text screen for
the Mac and iPhone, the same day: §12; the fast-forward of `main` before the commit, 2026-11-07: §2);
the pushes, the publication and the weekly slot are off until a checkout's own `switch.local.json` turns them on (§3); since
2026-12-22 every check of the page repo runs before a page commit, so before a publish (§2); since
2026-12-23 a page job can take the page out of the posts (§2, "The page job"). Code:
`scripts/dashboard_post.py`, `scripts/page_job.py`, `scripts/regression_watch.py`; selftests
`scripts/dashboard_post_selftest.py`, `scripts/page_job_selftest.py`, `scripts/regression_watch_selftest.py` (CI, data
pipeline); switch `ops/autopilot/switch.json` and `scripts/switches.py`; the page's regression rule as copied
`ops/autopilot/regression-watch.json`; ledger `logs/dashboard-job/autopilot-ledger.tsv`.
The checker it runs: `docs/session-check-v1.md`. The job it
follows: `docs/dashboard-recurring-job-v1.md`.

```bash
python3 scripts/dashboard_post.py results/raw/<campaign>... [--dry-run] [--switch <file>]
        [--page-out <dir>] [--no-page-commit] [--allow-subset]
#   exit 0 = committed (or nothing new to commit) and every later step as the switch allows
#   exit 1 = held (nothing committed), or a step after the commit failed (the ledger says which)
#   exit 2 = usage (not a campaign dir, dirs of two checkouts, an unreadable switch)
```

The dirs' checkout is the repo it commits to. `scripts/dashboard_job.py` runs it by itself after
a sitting that exits 0; a person runs it the same way over any sitting's dirs.

## 1. The flow

```
dashboard_job.py main()
  attempt(): preflight, hold, phase A, admission, phase B, close (SESSION.json), hold released
  ledger line (logs/dashboard-job/ledger.tsv), "=== done" line
  post_sitting(): exit 0 and dirs with SESSION.json?  -- no -->  nothing more
        | yes: python3 scripts/dashboard_post.py <dirs>       (its output in the job log)
        v
dashboard_post.py main()                       one at a time (logs/dashboard-job/.post.lock)
  scrub()           /Users/<name> ... -> USER, this host's device ids -> <serial> / <device-id>,
                    in the dirs' text files
  check()           scripts/session_check.py <dirs> --json, on main's allow-list (fetched before), on the checkout
                    the sitting was measured from
                                                             -- any dir not PASS -->
                                                  REVIEW.md in each dir, ledger line, exit 1
                    (held_rows on and the findings about rows only: those rows stay back, §13)
                    (it writes text_screen.json in a dir with Mac / iPhone text cells, §12;
                    --dry-run: --no-text-screen)
  fast_forward()    push_bench on, on main: fetch; main only behind origin/main, no sitting or
                    campaign driver running from the checkout -> git merge --ff-only (the disk
                    results/summary set aside for it); else nothing moves (§2); the ledger note
                    (it moved and the check had found something: once more, the one that finds less counts, §13)
  git_busy()        MERGE_HEAD / rebase-merge / rebase-apply / CHERRY_PICK_HEAD / REVERT_HEAD,
                    detached HEAD                               -- busy --> held, exit 1
  build_tree()      temp index = HEAD + the dirs -> exported tree -> its build_summary.py
                    -> results/summary into the temp index
  commit_message()  one line, generated; REFUSED_WORDS checked, then STANDING_WORDS ('%', vs,
                    faster, slower, than, beats, leads, outperforms) -- one found --> held, exit 1
  commit_index()    pre-commit + commit-msg hooks, commit-tree, with push_bench on the pre-push hook over that
                    commit (it stops it --> held, exit 1: REVIEW.md in each dir, the branch stays, and the
                    next sitting's commit goes out), update-ref compare-and-swap
                    (HEAD moved meanwhile -> build again on the new HEAD, three tries);
                    the checkout's index takes the new HEAD's entries for those paths only
  push_bench()      push the bench; on divergence replay the local results commits that main lacks onto origin/main
                    with one final summary rebuild (at most three push attempts); the checkout stays where it is
  settle()          at the end of the post: the checkout goes to origin/main by fast_forward()'s rules, or stays (§2)
  push_left()       in place of it when this post committed nothing (held, or stopped by an error): the results
                    commits earlier posts left here go out the same way (§2)
  off_main()        after a push the hook refused, and before the next post's fast-forward: a results commit
                    nobody has that the hook stops goes off the branch again; its files stay, held as above
  post_again()      after a post that went out: each sitting the hook stopped, once a day, by a post of its
                    own (at once for one that only lay above the stopped commit); a sitting whose
                    REVIEW.md is gone or a person's own stays back
  -- with a page host's keys in ops/local-paths.json: red_step(), the ledger line, the end; the page is the
     page job's (§2, "The page job") --
  page lock         exclusive lock in the page checkout's Git directory (20-minute wait)
                    held through build, checks, page commit, page push and publication
  page_step()       <page repo>/build.py with EDGE_LLM_BENCH = the exported tree, into
                    --page-out; then every check of the page repo with --dist (page_checks:
                    each tools/check_*.py and tools/render_check.py)  -- any exit but 0 -->
                    the bench commit stands, no page commit (so no page push, no publish), exit 1
  number_changes()  the page committed before vs this build's cells.csv: the cells that had a
                    number and have none now (and the reverse) -> the ledger note, the page message
  red_step()        the tree's own scripts/regression_watch.py --respond <dirs> (§8): the
                    sitting's eligible drops -> retakes, a retake sitting's verdict -> a bisect request;
                    --compare the build's regression.json and record the result in the ledger
                    it ends with an error -> the results are out all the same, the note says `red: error (...)`, exit 4
  answer_earlier()  after a red_step that worked: the same for the sittings of the posts since the last one
                    whose check worked (at most seven days), so that no drop of those nights is lost
  page_commit()     dist/ := the checked build, committed in the page repo if the comparison is equal
  push() publish()  each only when its switch is true and the page's named bench commit is on
                    freshly fetched bench origin/main; recover stale build-only page history when
                    needed; off: "would …" in the ledger
  release page lock
  write_ledger()    one line per post
```

## 2. Rules

- **One sitting, one commit.** A post commits the campaign dirs of one sitting (its anchor phase,
  its payloads, its extra files) and `results/summary`, nothing else, in one commit; at most one
  page commit follows. A dir is never committed in pieces.
- **Every dir PASS, or nothing** (with `held_rows` on, and for a release beside the pinned one always: nothing of the rows a finding names, §13). The default takes a sitting whole: `session_check.py`'s pair
  rules hold an anchor phase whose payload is neither committed nor given (`pair-incomplete`)
  and a dir whose admission reference is neither (`reference-uncommitted`). HOLD or FAIL in any
  dir = no commit for any of them.
- **`--allow-subset`** (by hand): the dirs given are part of a sitting whose other dirs stay out
  (a HOLD payload beside PASS ones). It lets through exactly two links to a left-out dir of the
  same sitting (`<date>-dashboard-v1-<device key>-…`): an anchor phase's other payloads, and an
  admission reference. The message names each left-out dir and what it is. A payload without its
  anchor phase still holds; so does every other finding. The job passes it when a part came home short: the whole
  parts go out together without it (docs/dashboard-recurring-job-v1.md).
- **`--page-again`** (by hand): the bench commit stands and the page failed one of its checks. After the
  fix, posting the same dirs with this flag builds the page from HEAD, checks, pushes and publishes it as the switch
  says. Without it a post with nothing to commit ends before the page, unless `push_bench` is on and
  HEAD is a results commit still to be pushed.
  HEAD must be origin/main or an unpushed results commit: a fix made in this repo is pushed first. The flag makes no
  bench commit and queues no retake; the next sitting's post builds the page anyway. With a page host's keys set the
  flag is refused: `scripts/page_job.py --again` is the same step there.
- **The summary is the commit's own.** `results/summary` is rebuilt by the tree's own
  `scripts/build_summary.py` in an export of HEAD + the dirs (a temp index): never from the
  checkout's disk (other sittings' uncommitted dirs) and never from the checkout's index (another
  job's staged files). It equals what CI's `summary-fresh` job computes on the commit. The
  rebuilt files are then copied into the checkout (the CLAUDE.md recipe's `cp`), until the next
  `bench matrix` rebuilds them from the disk. A `results/summary` that was staged before is
  replaced by the committed one. During a multi-commit recovery, the intermediate replay commits
  defer the summary rebuild to the final commit.
- **The commit is the tree that was checked.** It is written from the temp index
  (`git commit-tree`), and the branch moves only if it is still at the HEAD the summary was built
  on (`git update-ref <branch> <new> <old>`): another commit in between makes it build
  again, a `bench matrix` rewriting `results/summary` on disk meanwhile cannot reach the commit.
  The effect is `git commit -- <dirs> results/summary` without its window: other staged
  files stay staged, untracked files untracked, unstaged edits unstaged. The pre-commit and
  commit-msg hooks run as `git commit` runs them (`git hook run`).
- **The message** is one line in the results commits' form: `results <date> <device display>
  (<identifier>), <arm>: <engine stamps>, …: <n>/<N> cells of <cells file>, … in one
  dashboard-job sitting <start>–<end> <tz> (anchor admitted at ratio <R> to reference <reference campaign>,
  thermal <states>; the payload's own anchor rows at <R>); text check <k>/<N>[; text screen: none |
  text screen: <n> cells text-fail (<arm> <model> <task> <k>/<N> runs, …)]; cpu-capped counted
  <k>/<N>, past the line <k>; FAILURES: <lines or none>[; gate retries kept: <k>][; SKIPPED: <k>]
  [; not in this commit (--allow-subset): <dir> (<what it is to the committed dirs>)]; results/summary
  rebuilt from the git index (<A> -> <B> lines)`. A reference that `origin/main` does not have is not named (`to an
  earlier run`). An admission with no ratio (the first session on
  a build) reads `anchor admitted: <reason>; thermal <states>`; a sitting with no text check
  (Apple) reads `text check 0/0 (no run carries one)`; the text screen phrase (§12) is there when a
  cell was screened (an Android sitting has none). It states what ran; it orders no runtime
  against another (§6 of the job doc). A message with a word the commit-msg hook refuses is never
  written (held). Nor is one with a percentage or a standing word (`%`, `vs`, `faster`, `slower`,
  `than`, `beats`, `leads`, `outperforms`; case-insensitive): the public repo's text carries no
  standings and no lab-unit-to-attached difference in percent. That hold is the generator's fault,
  not the dirs': one ledger line, exit 1, no `REVIEW.md`; a passing message logs
  `message guard: … OK`. Words reach the message from the records and `SESSION.json` (the
  admission `reason` verbatim when the anchor has no ratio, the `FAILURES.txt` lines), so the
  guard reads the whole line, not only the generator's own words.
- **No ranking of runtimes in what goes out** (`ranks_runtimes()`): with `push_bench` on, every commit that `origin/main` does not have
  is looked at before the branch moves to it, and again at the push. It holds files in the folders of the runs and files directly
  in `results/summary`; no standings file (`LEADERBOARD.md`, `DASHBOARD.md`), picture or page but a row's own `profile.html`; and no
  added text that says which runtime is faster. Read are the message, `.md`, `.csv` and `.tsv` files and the runner's notes
  (`SKIPPED.txt`), not the runs' own output. A table that lists the runs of several runtimes with their numbers is a record and passes. A commit that
  does not pass is stopped as by the pre-push hook: `REVIEW.md` with the file and the line, a ledger line, the records stay here.
- **The name scrub** replaces the account name by `USER` in the forms the checker's `user-name`
  rule reads (`/Users/<name>`, `/home/<name>`, `-Users-<name>-`, `_bazel_<name>`, an `ls` owner
  column), as in the commits before it (d25a9985, 8208edff, dde2149e, ceeaa362), and this
  host's device ids by `<serial>` / `<device-id>` (`scripts/device_ids.py`). The id of our own
  app reads `com.USER.llmbench` in the logs, whoever built it. Text files
  only (no NUL in the first 8 KB, under 20 MB, not a symlink), files the commit would carry only;
  a JSON file is rewritten only when it parses to the same values with only those strings changed.
  A binary file keeps the name (the checker does not read binaries either; a gzip log is one).
- **The page is built from the commit.** `build.py` reads `EDGE_LLM_BENCH` = the exported tree,
  so the page names a bench commit and reads that commit's summary, matrices and scripts — not
  the checkout's disk (the page repo's README describes a build from the disk copy, which carries
  sittings not yet committed; a HOLD sitting is not on the autopilot's page until a person
  commits it). Every check of the page repo runs on that build (`--dist`): each `tools/check_*.py`
  and `tools/render_check.py` (`page_checks`; the four of before 2026-12-22 —
  check_against_bench_dashboard, check_regression, check_aa, render_check — must be there and run
  first, render_check last). A check the page repo names in `tools/nightly-skip.json` (an object of
  file name → reason: a check that needs an input the page does not hold) is not run, and the ledger's page column says so with the reason; a
  skip list naming one of the four fails the page step. A check the page repo adds is run from the
  next post on, with no change here. `tools/check_independent.py` is the page's second count, by code
  that shares nothing with its builder: while the page repo does not have it, the page column says so and
  the page goes on; once it is there, no skip list leaves it out, and a value it finds wrong keeps the old
  page up. It is called like the others (`--dist`, the bench tree in `EDGE_LLM_BENCH`), starts one process
  unless told otherwise, and prints each wrong value on a line that starts with `FAIL` (a part of it that did
  not run: `ERROR`); the note names the first one. The page repo is written only to
  commit `dist/`, only when every check passes, only when it has no uncommitted change to a
  tracked file (else the page would be its working tree's, not its HEAD's), and a commit that
  does not go through puts `dist/` back. The page repo is optional: no `page_repo` in the switch,
  or no `build.py` there, and the page step is skipped (the bench commit is unchanged).
- **The page job** (optional). With the keys below in the checkout's untracked `ops/local-paths.json` no post
  builds a page: a post ends with its bench push, so a sitting's window closes and the next sitting starts without
  waiting for a page. `scripts/page_job.py`, a LaunchAgent of its own
  (`ops/dashboard-v1/com.edge-llm-bench.page-job.plist.template` holds the commands to load and unload it), starts every
  ten minutes, one at a time. Without the keys everything is as described here for a post.

  | key | |
  |---|---|
  | `page_host` | the ssh name of a Linux machine that builds and checks the page (never in the repo, the log or the ledger) |
  | `page_host_dir` | a folder there, `~/…` or absolute |
  | `page_clone` | where the job keeps its own clone of the page repo on this machine; it makes it from the origin of the switch's `page_repo` |
  | `page_records` | local checkout of another repository with records, or `false` to build without it |
  | `page_last_look` | Optional path to an executable file on this computer, absolute or `~/…`. An unusable path holds the page. |
  | `page_host_min_gap_minutes` | optional: minutes between two builds, 170 without the key, so that no day has more than 8; 0 for none |
  | `page_host_limit_minutes` | optional: minutes one build may take there, 180 without the key |
  | `page_host_jobs` | optional: how many steps of a build run there at a time, a whole number from 1 to 12, 4 without the key. The build gets the CPU time of one core per parallel step, with a minimum of four cores' worth; it counts on 8 GiB of memory for 1 to 4 steps, 16 for 5 to 8 and 24 for 9 to 12 |
  | `page_host_quiet` | optional: a file on the host; no build starts while it exists |
  | `mac_timing_lock` | optional: a file here that holds a line while a timing run uses this computer |

  One of `page_host`, `page_host_dir`, `page_clone`, `page_records`, `page_last_look` and `page_host_quiet` is enough to say that the page is built there. A
  missing required key or an unusable setting stops the page. The morning report names the key. No other key counts,
  also not one that begins with `page_` (`page_cells` belongs to `scripts/gap_fill.py`).

  - **When it builds.** For the newest commit of the bench's `origin/main`, when a path the page reads (`READS` in the
    script) changed since the bench commit the published page names, or when the page repo changed outside `dist/` since
    the published build. One build covers every sitting since the last one. Two builds lie `page_host_min_gap_minutes`
    apart; the first one after a build that failed does not wait for that, and `--again` (by hand) does not either. When
    the published page names a bench commit that is not on the bench's `origin/main`, the newest one there is built, and
    the page commit's message and the ledger say so.
  - **Records of another repository.** The job reads the local committed tree before it sends or publishes anything. It builds when
    records are added or their files change. The comparison and the one records archive skip only the top `README.md`
    and `FOLDERS.txt`. A cut copy is never used. The next start tries again.
    A missing, null or empty `page_records` means no records. If the page on main used them, the job waits for a path
    or for `false`, which asks for a build without them.
  - **When records wait.** Finish any Git operation first. A commit in progress skips a start quietly. A lock older than
    an hour holds the page. The tree needs a file under `results/raw/`, no links or submodules and no file over 50 MB.
    The archive must contain every expected file and no others. The job leaves the checkout path and the names of the folders below `results/raw/` out of
    its log, ledger, state and commit messages, where they stand as they are written there. Returned files and the page itself may name them.
  - **With push off.** The same inputs are built once. When push is on again the job can rebuild to send them out.
  - **On the host.** The page repo's commit goes there as a `git archive`. Its own `tools/host_build.sh` (its header holds
    the contract) checks out the bench commit from the public repository, builds the page and runs every check of
    `page_checks`, the regression comparison (§8) and every unit test: `page_host_jobs` at a time, a test's own ones included,
    niced, with the CPU time of four cores (of `page_host_jobs`, when that is more) and `page_host_limit_minutes` at most. One build runs there at a time. It never starts at a
    load of 40 or more, below 95 GiB of free disk or while the file of `page_host_quiet` is there: it looks again every
    10 minutes, three times, and then the ledger says `waits for the host` and the job's next start tries again. That
    wait is not a build: the gap does not count it.
  - **On this machine.** Each step waits for timing runs to finish (`mac_timing_lock`).
  - **Last look.** After comparison and before commit, `page_last_look` gets `checks/new_words.txt` as its only
    argument. A missing or changed file, more than 1 MiB of output or failure to exit 0 within 600 seconds holds
    the page. Both output streams go only to `last_look.txt` in the job's work folder. A publication retry skips
    this step if the same program already passed. Adding or replacing the program requires a new review.
  - **Reusing a build.** After a hold at the last look, commit or push, the next start tries those steps again
    with the compared build. This works while the bench, page and records commits match, the files in `dist/`
    still match and the last look still has the same words. Turning the last look on or off requires a fresh
    build. Replacing the program runs the new one on the kept words. The current push and publish switches apply.
    Reuse counts as the original build, even with `--again`. To force a fresh build, remove `<page_clone>.work/build`
    while the job is stopped and run with `--again`.
  - **What was compared is what goes out.** Every file in the returned `dist/` is compared with the host's sha256 list. The page
    commit is made of the listed files, then read back out of the repository and compared again before the push, and the
    publication uploads those files after one more comparison. Right before the upload, after every wait, the page repo's
    `origin/main` is read again: when a newer page is there, this one is not published, on the first try and on a later one.
  - **What holds a page.** Any step there that exits with anything but 0 (no list excuses a known failure), a step that did
    not run, no end mark, a file that differs, a push that is refused. The ledger says it once and again when it changes
    (`dirs` = `page job`). Without a reusable build, a failed build waits for a new commit or an hour and the
    gap rules still apply. A failed publication waits an hour. `--again` skips these waits. When no build came
    about, the next start tries again. `logs/dashboard-job/page-job.json` has it for a watcher. `at` is when
    the job last wrote, and `trouble`, what holds the page (`why`) and since when (`since`), null when nothing does; both
    times are seconds since 1970.
  - **Killed.** The clone has no working tree and no branch of its own, so there is nothing to clean: the next start
    checks the commit and inputs saved before the push against `origin/main`. A pending page goes out only with the
    current records revision, or with none if none are wanted. Otherwise it is built again. The ledger names the last step.

  The order: first the page repo's `main` holds a version on which every one of its own checks passes, with
  `tools/host_build.sh` and `tools/nightly-skip.json` in it (a check that fails there holds every page, and without either
  file the job holds the page too); then this repo's `main` holds the job; then the keys go into every checkout that
  posts, and last the LaunchAgent is loaded from one of them. That checkout needs `push_page`, `publish` and `page_repo`
  in its own `switch.local.json` (§3); without that file the job builds nothing and the ledger says why.
- **A push carries only this step's commits.** With a push switch on, `origin/main` is fetched
  and the commit is pushed as `<sha>:main` only when `origin/main` is its ancestor and every
  commit between is one this step made, one the ledger records, or a member of a recognized linear
  chain of results-only post commits (a shared checkout's `main` can hold a commit that is not
  pushed). Other commits hold the push and are named in the ledger.
- **`main` is fast-forwarded to `origin/main` before the commit** (since 2026-11-07) **and after the check.** A sitting is
  checked on the checkout it was measured from, by the pins and the lists it had. `origin main` is fetched before that, and
  its allow-list counts from its push on (`main_allow_list`, since 2026-12-23). When the check finds something and the
  checkout did move, it runs once more on the new commit, where a build that is newer on the phone than in the checkout has
  its pin, and the check with fewer findings counts (with as many, the first). That lets no wrong build through: one that
  neither commit pins is found on both, and one whose pin moved between the run and the post is found on one of them only. Another
  checkout's push moves `origin/main` while a sitting runs (two commits from another machine at
  05:40 on 2026-11-07), and a commit on the checkout's older `main` is then no fast-forward of
  `origin/main`: a push was refused and had to be merged outside the job. So with `push_bench` on and the
  checkout on `main`, the post fetches `origin main` first; when `main` is behind and holds no
  commit `origin/main` lacks, it runs `git merge --ff-only --no-overwrite-ignore` to it and commits
  on that tip (ledger note `fast-forwarded main <old>..<new> (<n> commits) before the commit`), and
  the push goes through under the rule above. It moves nothing, and says why in the note (`no
  fast-forward of main <old>..<new> (<n> commits): <why>`), when `main` holds a commit `origin/main`
  lacks (a local commit, or an earlier post's whose push was refused; results that main has under
  another hash are none), while a firing is still to come that the evening step made the phones ready for
  (`docs/dashboard-recurring-job-v1.md` §13), when a sitting or a campaign driver runs from the checkout (`dashboard_job.py`, `./bench matrix`
  and its runners, by the process table; the sittings whose posts are running aside, and the firings at their
  beginning, which wait until the move is over and then start again — a fast-forward would
  change another's scripts and cells files between two of its steps), or when git refuses it (a
  path it changes holds a change, staged or not; an untracked or ignored file sits where it writes
  one: uncommitted work is never overwritten). **Untracked files that main brings with the same bytes are
  no reason to stay** (since 2026-12-24): a sitting that was measured here and posted from another checkout lies here
  untracked and is on `origin/main`, and git refuses to write over such a file whatever is in it. When every
  untracked file that `origin/main` adds has the bytes and the mode it has there, the files are entered in the index
  first, and git keeps them and tracks them. They stay on the disk all the time; a file beside them that main does not
  have stays untracked, and what somebody else staged stays staged. When git refuses the move for another reason, or it is cut,
  only these index entries are taken out again, by the move itself or by the next one (`mend_move`). When one
  of the files is different, none is touched and the note names it. In a sparse checkout nothing is entered, since git takes
  the files of a folder that is left out off the disk once it tracks them. `results/summary/` is the other exception: the
  disk copy every `./bench matrix` rebuilds from all the dirs on disk (on 2026-11-07 the sitting's
  rebuild wrote 11 361 rows where HEAD's file had 9 201 lines, and origin's 12d46d4c changed that
  file: a plain `merge --ff-only` would have refused) is
  set aside for the fast-forward, staged or not (its files, `BUILT`, are never somebody's change),
  and put back byte for byte when the post then commits nothing (a commit writes the committed summary
  over it, as before). With `push_bench` off, on a branch other than `main`, or when the fetch fails, nothing
  is tried and the commit goes on HEAD as before.

- **Bench push recovery.** If origin/main advanced and the push is refused, the post may replay
  a linear chain of local results commits with the generated post subject and changes confined to
  campaign files under `results/raw/<campaign>/` and `results/summary/`. Every path changed by
  the remote commits is checked for overlap with the local changes. Overlap in the generated
  summary is allowed. The campaign changes are replayed in order in a temporary index, with the
  prior summaries discarded and the summary rebuilt once from the final index. Intermediate
  replay commits retain their sitting details and say that the summary rebuild is deferred to the
  final replay commit. There are at most three push attempts. Posting the same already committed sitting
  with an unpushed results commit can retry the push.
- **A push never moves the checkout** (since 2026-12-23). The replayed commit is made beside it, so a sitting
  is public at once although the next one is running here, and that one keeps the lists and the code it began
  with. Until the checkout goes to origin/main its `main` holds the same results under other hashes: `git
  status` calls the two diverged, `git pull` refuses, and `git pull --rebase` ends in a conflict of the two
  summaries. By hand, when nothing runs there, `python3 scripts/dashboard_post.py --left` brings it to
  origin/main. The later posts of the night replay only what main does not have yet (the files outside
  `results/summary/` are compared, not the hashes). When nobody works from the checkout any more, the end of a
  post brings it to origin/main (`settle`), else the next evening step does. A firing that has more to do
  starts its posts with `--goes-on`, and counts as a sitting to them.
- **No good result waits behind a held one** (since 2026-12-23). A post whose push was refused leaves its
  results commit here, and the next post that commits sends it along (note `sent, of earlier posts: <dirs>`).
  When the next post commits nothing, because its own sitting is held or stopped it with an error, it sends what waits
  all the same (`push_left`), with the same words in its note, or `waiting here, of earlier posts: <dirs>`, why, and the
  command that sends them. A results commit whose sitting has a `REVIEW.md` by now (the check holds it when it is posted
  again, or a person does) stays here until the review is answered, and so does a payload whose anchor phase stays. No
  post sends it along: the others are replayed without it, also when origin/main did not move, with a summary that lacks
  it, and the note names what stays. The checkout goes to origin/main all the same, with the held commit made again on
  top. Where the others cannot be replayed, the `push_bench` column says which sitting they wait for. A person's
  `REVIEW.md` in a dir of the post itself stops that post before its commit.
  Posted again, a dir that lies here as a post committed it is not judged by the version pins once more (`waive_pins`): pins
  count from their commit's date on, and those that moved on `main` while the sitting ran on the ones before would hold it.
  Its own verdict and exit code stand, and its `push_bench` column stays empty: that one
  speaks of its own sitting. The held sitting's rebuilt summary is set aside while the checkout moves and put back.
  The page is not built by such a post: the page job does it, or without a page host the next post that commits (the
  note has the command for now). A sitting whose post did not end at all is not in `main` and is posted by its phone's
  next firing.
  A post that had no network, or was cut, needs no later sitting: `python3 scripts/dashboard_post.py --left`, typed in
  the checkout, sends what waits here. Every firing does it at its beginning and at its end, and the morning check names
  what is still "committed here, not public" with this command.
- **Shared page checkout.** Posts from different bench checkouts take an exclusive
  `dashboard-post-page.lock` in the page checkout's Git directory before building. The lock
  covers the checks, regression comparison, page commit, push, any rebuild and publication.
  The wait is bounded at 20 minutes (`--page-lock-timeout` in seconds); timeout holds the page
  step with a ledger note after the bench push attempt. A later post builds the page again.
- **Page ancestry and recovery.** Before a page push and again before publication, fetch the
  bench's origin/main and verify that the bench SHA named in the actual page commit is its
  ancestor (also when `push_bench` is off or a page commit was held by an earlier post).
  Every outgoing page build's named SHA must be reachable for the push. When a page push is
  refused because of stale or divergent local page history, the post can back up the entire
  local-only linear chain on `backup/page-<first-local-sha>` (with a time suffix if that name
  exists), reset the page checkout to the fetched page origin/main, and rebuild and check the
  page from the committed bench tree. Commits exclusively changing `dist/` and matching
  the `dist: the page from the bench at <sha>` build subject are disposable, including manual
  dist-only build commits. The backup preserves their original history. A source change in any
  local commit holds recovery, even if a later commit reverted the change.
- **Recovery rollback.** If a checkout update or the page recovery rebuild/push fails, recovery
  restores the recorded HEAD and index with a hard reset only when the checkout was clean before
  recovery and its branch is still at an expected commit. With pre-existing changes, recovery
  stops with a ledger note for inspection. Successful two-tree checkout updates preserve
  unrelated staged, unstaged and untracked files.

## 3. The switch

Two files say what a checkout may send out, publish or spend. `scripts/switches.py` reads them for the post, the
job, the page job and `./bench autopilot`.

`ops/autopilot/switch.json` is committed, with everything off that leaves the machine or costs money:

```json
{"push_bench": false, "push_page": false, "publish": false, "held_rows": false, "ddp_weekly": false, "ddp_max_sessions": 0,
 "beside_auto": false, "export_versions": false, "repeat_minutes": 0, "first_night_minutes": 0, "first_day_minutes": 0}
```

So a fresh clone measures, checks and commits, and its results stay in that clone.

`ops/autopilot/switch.local.json` is the checkout's own, read on top of the committed file, key by key. Git
ignores it: a clone does not have it, and neither does another worktree of the same repository. (A copy of the
folder does. Delete it there.) To let a checkout push to its `origin`, build and publish a page and run the weekly
lab-unit sitting, its owner writes this, or only the keys wanted:

```json
{"push_bench": true, "push_page": true, "publish": true, "page_repo": "~/my-page-repo",
 "ddp_weekly": true, "ddp_max_sessions": 16}
```

| key | on (`true`) | off |
|---|---|---|
| `push_bench` | `main` fast-forwarded to `origin/main` before the commit when it is only behind (§2), then `git push origin <bench commit>:main` under the rule above | ledger: `would push bench <origin/main>..<commit> (<n> commits[, <k> not made by this step])`; no fast-forward |
| `push_page` | `git -C <page repo> push origin <page commit>:main`, subject to bench ancestry and page history checks (§2) | ledger: `would push page <origin/main>..<commit> (…)` |
| `publish` | `<page repo>/tools/publish_gcs.sh` after a checked page commit whose named bench SHA is on origin/main | ledger: `would publish dist/index.html sha256 <…>` |
| `held_rows` | a finding about rows keeps those rows back and lets the others out; they are measured again and decided by that (§13) | a sitting with a finding is held whole, unless every finding is about a release beside the pinned one (its rows alone stay, §13); the ledger note says `held_rows (off): <n> of <m> rows would have gone out, back: …` |
| `page_repo` | the page repo to build and commit | none: the page step is skipped |
| `ddp_weekly` | the job's weekly Developer Device Platform sitting runs (§9) | no lab-unit sitting, by `auto` or by the unit's key |
| `ddp_max_sessions` | the Device Run sessions one lab-unit sitting may start, by the job or by `./bench autopilot` (its plan's count, before any is billed) | 0: no session starts, and nothing asks the cloud service for a sign-in |
| `beside_auto` | the release road puts a new release's lines beside the pin onto `main` by itself (`releases/README.md`, "The release road"): `true`, or a list of platforms and phones (`["android:pixel8a", "mac"]`). It needs `push_bench` too. The Mac waits for a published program or a record from `build_mac_beside.py VERSION --record`. The [ExecuTorch workflow](../releases/README.md#release-the-executorch-programs) can publish the programs automatically. A person still installs them on the Mac and approves the new lines before the push. A page of your own must keep captures named `..._beside<tag>` out of the pinned release's cells and history | each new release waits for a person's `version-trigger approve` |
| `export_versions` | the release road writes further version comparisons for the page | they are not written |
| `repeat_minutes` | Allow 120 minutes per night including the anchor for pairs that did not fit in the week and changes that need a second night (docs/dashboard-recurring-job-v1.md §20). A phone’s own `repeat_minutes` in ops/dashboard-v1/schedule.json takes precedence. | 0 disables repeats and their messages |
| `first_night_minutes` | the minutes the first nights of a new version have on a phone, before the week's lists, to measure its pairs whose list has run this week (docs/dashboard-recurring-job-v1.md §20); 180 is meant; a phone with `first_night_minutes` in its entry of ops/dashboard-v1/schedule.json has those instead (the Galaxy S26 and the Pixel 8a: 120) | 0: a line that came into a list after its run waits for the next week |
| `first_day_minutes` | the minutes of one block by day, on the day a new version's lines come onto `main`, to measure the same pairs without waiting for the night; it needs hours that wait for a release and a program that knows the phone's bookings (docs/dashboard-recurring-job-v1.md §20); 180 is meant; the Galaxy S26 and the Pixel 8a have 120 in ops/dashboard-v1/schedule.json | 0: the pairs have their first night |

In the checkout’s own file, `"other_repository": {"path": "~/some/clone", "devices": ["KEY"]}` sends the runs of
each listed schedule key to a separate Git checkout. The same checks run here. The folders stay here for planning,
but only the other checkout commits them and builds its own summary. With `push_bench` on it pushes to its own
`origin` if it has one. If the post fails, or the place is not usable, only these runs wait for another try. A key that
the schedule does not have turns everything off, as any mistake in this file does. A checkout that already holds runs
needs their tables before its first post: `python3 scripts/other_repository.py ~/some/clone` writes them there, and
you commit them. Without them the new runs wait, and the post says so.

**A trial.** `./bench dashboard-job KEY --cells FILE --trial` measures a list like any other and writes `"trial": true`
into its SESSION.json. No post brings it to this repository's `main`: its own post commits nothing, no later post takes
it along, and a commit of it that already lies here stays when the others go out. A device that `other_repository` names
sends its trials there. A list made with `--no-post` alone has no mark, so a person can post it after a look.

**What is on here.** `./bench autopilot --switches` prints each key, its value and the file that set it, and runs
nothing. `python3 scripts/switches.py --own push_bench,push_page` exits 0 only when the checkout's own file turns
each of these on; `--checkout <dir>` reads another checkout.

**A file at fault.** Broken JSON, an unknown key or a value of the wrong kind in `switch.local.json` turns
everything off, and the job's log, the ledgers and the printout say `switch.local.json is not valid (<why>):
everything is off`. A key counts as unknown in a checkout whose code is older than the key: write `held_rows` into the file
only once `./bench autopilot --switches` prints it there, and take it out before that code is taken back.

**A result that stays here says so.** With `push_bench` off, the post's ledger line (`note`, §4) and the job's (`reason`)
carry `not sent out: this checkout has no switch.local.json`, or `not sent out: switch.local.json leaves push_bench off`.

Turning a key on is a person's decision (the owner's), one key at a time; the ledger's `would …` lines are what
each key would have done on the nights before. Leave `ddp_weekly` off here if another host runs the weekly DDP set (§9).
Until 2026-12-23 the committed file itself had the pushes, the publication and the weekly slot on.

## 4. The ledger

`logs/dashboard-job/autopilot-ledger.tsv`, one line per post (a dry run writes none):

| column | holds |
|---|---|
| `started` / `ended` | local time |
| `dirs` | the campaign dirs' names |
| `check` | `<dir>=PASS|HOLD|FAIL` per dir (after the allow-list and `--allow-subset`) |
| `bench_commit` | the commit (empty when held) |
| `summary_lines` | `results/summary/device-runs.csv` lines in HEAD -> in the commit |
| `page` | `build <exit> <s>; <check> <exit> <s>; …` (`— FAIL <check>`), or why it was skipped |
| `page_commit` | the page repo's commit (empty: not committed, the note says why) |
| `push_bench` / `push_page` / `publish` | what was done, refused, or would have been done |
| `note` | the scrub count, held reasons, `--allow-subset`, errors; `not sent out: <why>` when the bench commit stays here (§3); `fast-forwarded main <old>..<new> (<n> commits) before the commit`, or `no fast-forward of main <old>..<new> (<n> commits): <why>` when `origin/main` was ahead and nothing moved (§2); `page cells: cells with a number before and none now: <n> (<status> <k>, …), the reverse: <m>` (the page repo's committed `dist/cells.csv` against this build's; the same phrase in the page commit's message; it changes no verdict); `red: …` (§8: whether the page build's red points are the bench's, each red point of the sitting and what it became, each retake verdict and request) |

## 5. REVIEW.md

When a post holds, every dir it was given gets a `REVIEW.md` (first line: a mark that it was
written by this step): the verdict, why the sitting was held, the other dirs' verdicts, a table
of the findings still holding (severity, rule id, detail, what a person does) and those excused
(allow-list line, `--allow-subset`), and the command to post again. It names repo-relative paths
only. A later post that commits the dir removes a `REVIEW.md` with that mark first; a person's
own `REVIEW.md` stays. A dir that cannot pass is committed by hand with the reason in the
message, as before, or stays uncommitted.

The review also records the scripts tree and the contents of the two switch files as a digest.
A later post tries the sitting again when those have changed, for 14 days after its last post.
An older sitting, one whose review has no such line, one kept back with `--keep-back` and one with
a handwritten review stay back.

## 6. Where a person is needed

- With `held_rows` on: `python3 scripts/dashboard_post.py --held` lists what is held, since when, what comes next, and
  the command where only a person can end it (§13).
- A HOLD or FAIL: read the dir's `REVIEW.md` (and `session_check.py --markdown` for one reply per
  cell), then fix and post again, commit by hand with the reason, or leave it on disk. An
  allow-list line goes in only with the commit whose message gives the reason. A `pin-drift` or
  `protocol-off` FAIL takes none: the pin bump and a re-measurement (§11).
- The switch: each key is turned on by a person; nothing else turns it on.
- A refused push: `origin/main` moved and the post could not fast-forward `main` to it (the
  ledger note's `no fast-forward …: <why>`) and could not replay its results onto it either (`bench recovery
  refused: <why>`), or the checkout's `main` holds a commit the post did not make — rebase in a worktree, or push `<sha>:main` by hand once `git log origin/main..<sha>` lists
  only what should go.
- The page repo with uncommitted changes, a page check FAIL: the page is not committed; the
  build and each check's output stay in `--page-out` (default
  `logs/dashboard-job/autopilot-page/`, cleared at the next post; `checks/<check>.out`).
- Reading one reply per cell: the checker's proxies screen the replies; a PASS never stands for a
  person reading them (`docs/session-check-v1.md`, "A person reads").
- `red: error (...)` in the note: the check for drops did not work, so no drop of these nights gets its second run. The
  post ends with 4 when everything else went well, its last line and the weekly job's ledger say `no drop in speed was looked
  for in these results: <why>`, and it is not posted again for that. A post that broke off between its commit and the check
  counts the same. The morning sheet names it until a post's check works again, and calls once; that post answers for the
  sittings before it (`earlier posts, red: ...`).
- The regression response (§8): running a bisect request and posting its draft, a retake
  that stays red on the same engine build or ends `unjudged` / `abandoned` / `superseded`, a
  `red: mismatch`.

### A published session turns out to be wrong

`./bench withdraw <session> --why "one sentence"` takes a session of `results/raw` out of every table, and
`./bench withdraw <session> --undo` brings it back (`scripts/withdraw.py`). It is for a person at a terminal: it shows what will
change and asks for the session's name. The records stay. `SESSION.json` gets `"admitted": false` and the day, the reason and the
values from before under `withdrawn`; that is one commit on main. The page then takes an older number, or says "withdrawn: ..."
where there is none, with its next build. A list of this week is due again at the device's next turn; nothing repeats a lab session,
which is paid for each time, before its own next turn. The reason is public.

## 7. Not covered

- The bisect itself and the issue: §8 writes a bisect request and the draft beside it; running the
  request (`./bench bisect`, billed lab sessions; `docs/engine-bisect-v1.md`) and posting the draft are
  done by hand. The Developer Device Platform weekly slot (stage 4) is §9; a red point of the lab
  unit and a retake on it are not covered (its rows are no page red point, §9).
- A `.gz` log and other binary files are not scrubbed (the checker does not read them either).
- The job's dry run prints the post command only after a preflight that passes; on a host whose
  `bench doctor` fails the sitting exits 5 before it (the selftest pins the line with a fake phone).

## 8. Stage 3a: the regression response

`scripts/regression_watch.py` finds the numbers on the dashboard that lie more than 5% below the one before, says
what `./bench digest` says of each of them, and has them measured again. Two rules have two purposes:

- `scripts/regression_rule.py`, shared with the dashboard page builder, finds the drops. It says which points the
  page marks red and which numbers are measured again. It is a sign, and no verdict on a version.
- What a person reads about a drop, in the printed lines, the tables and the ledger's notes, is what `./bench digest`
  says over the same records (`scripts/history_page/drops.py`): `slower`, `lower` or `more memory` only where the
  digest says so, else `not decided yet`, `no change`, `not compared` or `no verdict`, with the reason. It reads every
  record under `results/raw`, which takes about a minute. If it cannot, the drops have no verdict, the output says
  why, and the retakes are queued all the same.

```bash
python3 scripts/regression_watch.py [--summary <device-runs.csv>] [--compare <page>/dist/regression.json]
        [--json <out>] [--markdown <out>] [--device <key>]
#   exit 0 = computed (with --compare: matching rule, red points and counts)
#   exit 1 = --compare found a difference or an older rule
#   exit 2 = usage
```

**The comparisons.** Per LiteRT-LM cell of the page's devices x models (Qwen 3 0.6B, Gemma 4 E2B)
x workloads (the 1K text task, short chat,
the protocol task), from the cells files' definitions (a cell excluded on its device has no series);
the rows of the admitted weekly sittings (`SESSION.json`, a campaign name holding `dashboard`, a lab
unit's stand-in rows out); one point per sitting = `render_leaderboard.arm_row` of that campaign's
rows, read by `render_dashboard.headline_regime`; one point a day (`latest_session` over the day's
rows); per metric (decode, prefill, peak memory) a shown point with a finite value against the nearest
earlier shown point with a finite value, the same prompt version and harness stamp and the same model file
(by its sha256 where both points have one, else by name, since 2026-12-23: the table of followed models runs another file of the same repo between two weekly
sittings; a point that names no file is compared as before). Decode also
requires the same regime. The percentage uses `diff_pct`. The page's series definitions live in
`ops/autopilot/regression-watch.json`.

**The drop verdicts.** A drop beyond 5% is a red regression only when all of this holds:

- The engine's version changed, and both numbers were measured in the same way (`scripts/same_way.py`).
- For a prompt speed, the prompt has 128 tokens or more. The speed of a shorter one, as in the short chat, is shown with both numbers and
  never called, neither from night to night nor in turn, and nothing is queued for it. The time to the first token follows the same rule there.
- Our build of the engine is of one kind on both sides. On Android, LiteRT-LM's GPU library is either linked into the program or
  loaded as the separately shipped file (`conditions.gpuAccelerator`). On a Galaxy S26 the linked one reads a prompt of Gemma 4 E2B at
  about a third of the speed. A
  step between them, or between two builds of one version, is **other build**. The same holds where a record does not say.
- On a phone's GPU, the launches of both sides did the same with their programs for the GPU: all compiled them, or all took them
  from the cache. For a speed the step is **unconfirmed** otherwise; peak memory is not compared at all. Where the records do not
  say what the launches did, two versions in one session are compared, and memory from one session to another is **unconfirmed**.
- The device ran one system on both sides (`security_patch`, `os_build`, `os_version` in the summary). Across an update of it, or
  where a record does not name it, the step is **unconfirmed** until the older version has run on the new system too.
  Nothing queues that run. Somebody starts it, on Android with `beside=<version>` in the cell's line (`docs/dashboard-cells-v1.md`).
- The step is confirmed: both versions ran in turn in one session (three starts or more of each, and they alternate) and no run of the
  one overlaps the other's, or each was measured on two nights or more and every number of the newer version (its newest three nights)
  lies below every one of the older version's (its newest three) by more than the limit. Two sittings of one night count as one
  (`scripts/changed.py`: a new night begins 12 hours after the first run of the one before). The limit is 5% or the ordinary spread,
  whichever is larger. Until then the drop is **unconfirmed**. Peak memory of LiteRT-LM on a phone's GPU stays unconfirmed between two
  sittings, because its own movement has not been counted for each phone and model.

A gain is held to the same. A red regression is `regression` in the JSON. A change in the engine label or known artifact set
establishes a build change. Equal labels with no artifacts on either side count as the same build. If only one side
has a known artifact and the labels match, the build change is unknown. Spread uses absolute percentages from finite same-build comparisons. Leave out every comparison
touching either sitting under review, including comparisons from other cells. Use at least four
samples from the cell, or pool comparisons from cells with the same device, backend and task.
With four to nine samples, use the second largest so one outlier cannot set the spread. With ten
or more, use nearest-rank P90. With fewer than four even in the pool, spread is unknown.

A red point gives the size of the drop. The digest calls a version slower only when `scripts/changed.py` does.

On a phone of the bench, where two versions run in turns, that file also reads the directions of all pairs of
launches (`changed.by_signs`): 8 of 8 one way from two sessions at least 12 hours apart, or all but one of 12 at
the third, with the middle pair more than 3 % apart. It does so only where launches of one version have shown that
they do not point one way by themselves (56 % of the comparisons inside a night is the line, 50 % is chance), and,
where the two versions start from unlike folders, only after one version has run from both without a difference. A
change called this way stands until 8 later pairs from two nights take it back, no more than half of them pointing its
way, or until the check of the folders fails; the page says so once, with the reason. The
morning sheet has a line on it under its counts, and says it once when a phone loses it.

Every drop beyond 5% receives one verdict. A drop at or below known spread is **within spread**. On the same build, a drop above
spread or with unknown spread is **same build**. The remaining drops are **unjudged** because
spread or build identity is unknown, or because a session has too few counted runs. The watch prints the number of each verdict in its first line.

Where one of the two sessions has fewer than three counted runs, one slow launch is its median. Such
a drop is a regression only when `changed.thin` sees it too: two or more counted runs in each session,
no run of one within the runs of the other, and a larger change than two runs of one version show in
199 of 200 comparisons of one night with the next. `scripts/count_moves.py` counts that limit from the
records, for each kind of machine, processor and each of prompt speed, reply speed and peak memory
(`scripts/data/version_moves.json`, `thin`). An unjudged drop is measured again like every other.

`--compare` requires matching `meta.regression_rule` (`two-sittings-and-runs-v4`) and checks the red
set, percentages and series counts. A missing or different rule is reported as an older rule. A
missing, invalid or malformed page document is reported as unreadable. Both results and differences
exit 1. The bench response runs independently of the comparison. The post records the result in
its ledger and requires equality for the page commit, push and publication. The bench commit and
push proceed under the usual switch.

**A drop that queues a retake.** After the page build (`red_step()` in `dashboard_post.py`), the commit's tree's own
`regression_watch.py --respond <the sitting's dirs>` looks for drops beyond 5% on a changed or unknown build. The display and digest verdicts do not decide eligibility. An unconfirmed drop can get a second
sitting at the next firing. A change in the kind of build, a system update or a change of model file queues no
single repeat of the new version. A model file change can instead get the pair below. The note says both verdicts: `decode -7.00 % vs
<campaign> (not decided yet: the runs of the two versions overlap): measured again in the device's next session
(retake <id> queued)`. A drop on the same build queues a retake only where that number had fallen before, the fall was
past the usual spread and queued a retake, and one shown session of the same version has stood within 5% of the number
from before that first fall since then. Its note adds the day of the recovery (`it had recovered on 9 Sep`). A number
that stays low, comes back half way or falls for the first time on the same build queues nothing. `--device` scopes
both the display and the response. An eligible drop that is its cell's newest sitting (the number the page shows now)
and that no retake already covers (the same cell and previous point) becomes one pending entry in
`logs/dashboard-job/retakes.json`: the device key, the cells row byte for byte (the line of the cells file the red
sitting ran, its `SESSION.json` `cells`, else the page definition's file), the queued metrics with their percentage,
value, spread, verdict, previous campaign and engines, `created` and `status: pending`. Retake sittings are judged for
a bisect request.

**A drop between two model files.** It says nothing about the version, so its retake is a pair: the row, and right after it
the same row with `engine-build=<older> beside=<older>`, both on the new file. The two are judged by `./bench digest` and on
the history page, as measured side by side; a row with `beside=` is in no series of the dashboard page, and the note says so.
The retake's note then gives that verdict. It runs for the CPU and GPU rows of an Android phone whose older build is in
`android/engine-pins.json`; while that build is not in `android/bin/` of the computer that measures, the pair stays pending and out
of every session, the note gives the command that gets the build, and the evening step fetches a published one by itself. In every
other case the note says why there is no pair and, on a phone, which command a person can start:
`./bench bisect <list>:<line> --good <older> --bad <newer> --metric <decode|prefill> --route adb:<device>`.
Where the digest says "not decided yet", the pair runs once more in a session that begins twelve hours or more after the first
one ended, and then its answer stands. That is no failed try, so the second night has both of its own. A pair that found no
change is told for two days in `./bench digest` and the morning report, with the drop that it takes off the version.

**The retake sitting (`dashboard_job.py`).** Before a device's weekly set, its pending retakes run
as one sitting of their own: `logs/dashboard-job/retake-<date>-<device>.cells` = the platform's rows
of `matrices/anchors.cells` byte for byte (the payload re-judges its own anchor rows), then each
retake's row byte for byte (a row of the same cell as an anchor row takes that anchor row's place,
since `validate_cells.py` refuses a cell twice in one file; an identical row is written once). On a phone the
row takes along the rows of the other engines that stand beside it in the list it was queued from
(`scripts/side_by_side.py`; the entry's `together` names them), in turns and without block re-runs: alone, it would get a number of
another night than the one it is compared with. Only the row itself is the retake: what came along is judged for no drop, and a missing
record of it costs the retake nothing. It runs alone in the same night when the other one cannot run, and in the second night when
there was no room for both in the first (docs/dashboard-recurring-job-v1.md section 11). A row that
takes an anchor row's place runs alone, and so does a Mac's, whose sitting has a fixed time. Then
`attempt()` as for any sitting (preflight, hold, the anchor phase and admission, the payload,
`SESSION.json` with a `retake` field naming the retakes, the ledger line, the post) with the suffix
`retake-<slug>` (campaigns `<date>-dashboard-v1-<device>-retake-<slug>[-anchor]-<platform>`; the slug
is model, backend and task, or `<n>cells`). Exit 0 marks the retakes `done` with the payload
campaign; a busy exit (3: the device or the Mac measurement window was not free, nothing ran) is
logged and not counted (2026-10-20: two busy windows had abandoned a Mac retake that never ran);
another exit counts an attempt, and two counted attempts mark them `abandoned`. A retake is not `done` for
good before its numbers were read: where the post holds its sitting, or the sitting left no number of the row
(for a pair: of one of the two versions), the same entry is `pending` again, says so in the ledger, and runs once
more within those two attempts. A pending retake older
than seven days is `expired` (the weekly set has re-measured the cell by then), and one whose row has
left the cells file it was queued from is `superseded` and not run (the page's cell is another row
now; 2026-10-20: a retake re-ran the S26 Qwen3 0.6B protocol row on the file the page had left an
hour after the retake was queued, and its point fell in no series). On a Mac with a timing queue, a
sitting takes its retakes along only when the queue's hours are long enough for them; else they stay
pending for the next sitting, and the morning report says since when and why. When the hours are too
short even then, the pinned rows go without the new releases beside them (`--no-beside`): the ledger
says so in a line of the name `beside-<key>`, and the part's next sitting asks for them again.
A sitting whose pinned rows alone are too long waits whole, for longer hours.
`auto` takes a device whose weekly set is done when a retake of it is pending (that firing
runs the retake only), and a device with a pending retake before the others; a retake sitting is
not the week's session (its `SESSION.json` names its retakes; a by-hand `--suffix -retake` sitting
counts as before). `--cells` (a run by hand) and `--no-retake` take no retake. The retake sitting's
payload has the device's whole-sitting timeout, as every single-file sitting.

**The verdict -> a bisect request.** The post of a retake sitting judges each retake: the retake
payload's point on each queued metric against the original comparison's previous point. The
drop must still exceed both 5% and the spread recorded when the retake was queued. Entries
without a saved spread use the 5% line, including older entries. The page's own `vs_prev` can refer to a different sitting
when the retake is on a later day.
`red-stays`, `not-confirmed` (low again, but not below every number of the version before, or seen on one night only), `cleared` or `unjudged` (no value: the
retake's status, a regime change) goes into the entry. Red stays and the engine label differs from the previous point's -> one pending entry in
`logs/dashboard-job/bisect-requests.json`: the device, the row, `good` = the previous point's engine
label, `bad` = the retake's, `verdict` = `speed:decode<=-5%` or `speed:prefill<=-5%`
(`engine_bisect.py`'s form, with only decode and prefill supported), `route` = the lab unit of the phone's
model on the Developer Device Platform (Galaxy S26 `ddp:m1q-36`, Pixel 8a `ddp:akita-35`; the
iPhone and the Mac `none`), and the command, which names the request by its id: the request holds the row's text,
a line number would name another row once the list is written again (`docs/engine-bisect-v1.md`). A Galaxy S26 CPU row carries a note:
the m1q-36 lab units started every 2026-10-15 run with a CPU ceiling below the cpu-cap line
(`android/ddp/devices.json`); the bisect measures all its builds under that ceiling. Beside each request,
`logs/dashboard-job/regression-<date>-<slug>.md`: the issue draft's skeleton in English and
Japanese (the two points and the retake's number, their sittings and engine labels, the row, the
command that re-measures it, the bisect command or why there is none, the profile). Red stays on
the same engine label or across a model file change ends without a request and is recorded in
the ledger. An artifact-only change can be red and queue a retake, but a bisect needs two
engine refs.

**The per-op profile.** A retake row that is an Android LiteRT-LM CPU or GPU native-benchmark row
adds `./bench profile <the retake cells file> --campaign <the payload campaign>` after the payload,
inside the same sitting and hold: a control run, then the same row under the engine's timers and a
sampling profiler, one page a row in the payload campaign's `profiles/` (`scripts/why_slow/`,
`docs/profiling-subcommand-design.md`; the control's record is an ordinary speed run of the sitting,
a profiled launch never is; the file's other rows go to `profiles/SKIPPED.txt`); `SESSION.json`
`profile` holds its exit. The nightly job profiles nothing else. A text task or a lab phone is profiled by hand
(`./bench profile <row>`, `--ddp` for a lab phone), the iPhone as `skills/profile-litert-lm-system/SKILL.md` says. On the
Mac the command does not work yet, and the NPU side build has no route.
The wiring is in place and printed by a dry run; it has not run on a phone yet (2026-12-23).

**In the morning.** The ledger note of the night's post: `red: page and bench agree (<n> red
points, <m> of them worse by ./bench digest)`, with
`, <k> more with another model file, not called red` where a drop stands between two
model files, or `red: mismatch …`, then one phrase per eligible drop in the sitting (`retake <id> queued`,
`not its cell's newest sitting`, `retake <id> (pending) covers it`), per retake verdict (`retake
<id>: red-stays (decode -7.10 % vs <campaign>)`) and per request (`bisect request <id>: v0.16.0 ->
v0.18.0, speed:decode<=-5%, route ddp:m1q-36 (tooling not on this branch …)`); `page cells: …` as
§4. Before all of these stands `run flag '<flag>' is not in TABLE of scripts/run_flags.py … (<record>)`
when a run carries a flag no reader knows: that run is in no number until the table says what the flag
does. A sitting is held for it (`unknown-flag`) only where a row would lose its number; the line then ends with
what posts it: the table in `scripts/run_flags.py` to add the flag to, and the command. The state files
and drafts are local (`logs/` is ignored); the retake sittings' campaigns are committed as any sitting's.

**Where a person is needed.** Running a bisect request (billed lab sessions; look at
the route and the row first); posting a draft; a retake that stays red on the same engine build,
an `unjudged`, `abandoned` or `superseded` retake (read the sittings), or `red: mismatch` (check
the page builder's series definitions and use of the shared rule).

## 9. Stage 4: the Developer Device Platform weekly slot

The weekly set's Android LiteRT-LM rows also run about once a week (at most once in six days) on Google's lab Galaxy S26 units, with
no person in the loop up to the page's input (the commit): `ops/dashboard-v1/schedule.json` device
`s26-ddp` (platform `ddp`, pool `m1q-36` of SM-S942U1 phones, `android/ddp/devices.json`), cells
`matrices/dashboard-ddp-v1-android-s26.cells` = the 20 `android litert-lm` rows of
`matrices/dashboard-text-v1.cells` byte for byte (the four Qwen3 0.6B rows are skipped on s26 by
their `exclude-on`, as on the attached phone), run by `bench matrix <cells> --ddp m1q-36`
(`android/ddp/run_ddp.py`: one row = one job of `runs=` launches on one unit, at most 8 jobs a
Device Run session, the jobs of a session side by side on several units; 16 jobs = 2 sessions).

```bash
python3 scripts/dashboard_job.py s26-ddp [--dry-run] [--once] [--suffix <s>] [--post-page-out <dir>] [--no-page-commit]
python3 scripts/dashboard_job.py auto [--no-ddp]      # the lab unit after the attached device's sitting
```

**When.** At either firing, after the attached device's sitting (its ledger line and post), or at a
firing with no device to measure: a lab unit uses no device of this host, so it never takes the
firing's one device and never waits for one (`ddp: …` lines in the auto log; the sitting's own log
is `<date>-s26-ddp.log`). At most once in the entry's `interval_days` (6): an admitted session of the
unit that ended in the last 6 days means not due, also when the post held its results back, and so
does a sitting in them that ran Device Run sessions and was not admitted (one billed attempt a
window; the next is a person's, by hand). A
rolling window, not the attached devices' Monday week: a sitting on a Sunday night is not repeated
by the Monday 02:00 firing (changed 2026-10-18; the first real sitting ran on a
Sunday night); the next one comes at the first firing at least six days after it, after that
firing's attached sitting, so the slot recurs every six to seven days. `--no-ddp` skips it at a firing;
`dashboard_job.py s26-ddp` runs it by hand (no week check, as for any explicit key; a second sitting
the same day takes `--suffix`,
also after one that was cut off before it wrote `SESSION.json`).

**The switch.** `ddp_weekly` true in the checkout's `switch.local.json` turns the slot on (§3).
If another host runs the weekly DDP set, set
it false: the slot stops, by `auto` and by hand. `ddp_max_sessions` (0 as committed) caps the sitting: the plan
of `bench matrix --ddp --dry-run` (no gcloud, no network) counts the Device Run sessions before
anything is billed, and a plan over the cap starts nothing (exit 2).

**Who pays.** The job passes no project. A timer starts it without the variables of a shell, so write the two into
`ops/local-paths.json`, this computer's own file, which git ignores:
`"cloud_project": "<your project>", "cloud_bucket": "<your bucket>"`, always both. The variables of `./bench cloud-week`,
`BENCH_CLOUD_PROJECT` and `BENCH_CLOUD_BUCKET`, count before the file. Without either the sitting ends before anything is
billed, and the ledger says what is missing (`CONFIG`, exit 2). To see that it is right, without a cost:
`./bench matrix matrices/ddp-first-run.cells --ddp akita-35 --dry-run | head -5` says "The run itself is billed to Cloud
project $PROJECT (cloud_project in ops/local-paths.json)". The names themselves stand in no line of a log, no ledger line and
no `SESSION.json`. The morning check keeps a copy of the whole file, `logs/dashboard-job/morning/local-paths.json`, which git
ignores too.

When the weekly run with every runtime (`./bench cloud-week`, below) covers `m1q-36`, set `ddp_weekly` false in the
`switch.local.json` that turns it on, once that run's first folder is on the page: until then the slot is the only source of
these rows, after that both measure the same rows.
`cloud_week_import.py` prints a note as long as both are on.

**The sitting.** No hold, no reboot, no anchor phase. Preflight: `scripts/doctor.py`'s `check_ddp`
alone (gcloud on PATH and signed in, huggingface_hub, the pinned engine files in
`BENCH_ANDROID_BIN_DIR`, else `android/bin`) — not the whole `bench doctor`, which lists `adb
devices` and `xcrun devicectl list devices` and, with one Android phone attached, runs `adb -s
<serial> shell sha256sum` on it, a phone another run may be measuring. Then the plan, then
`gtimeout timeout_hours bench matrix <cells> --ddp m1q-36 --campaign
<date>-dashboard-v1-s26-ddp-m1q-36` (uploads what the bucket lacks, runs the sessions one after
another, pulls, scrubs the logcats, writes the records, rebuilds the summary), then `SESSION.json`
in `results/raw/<date>-dashboard-v1-s26-ddp-m1q-36-android/`: `platform: ddp`, `admitted: true` when
the sitting wrote records, reason `ddp lab unit: no session anchor; each run carries its cap marks
and the text check`, `anchor: null`, `cells_expected` = the plan's jobs, `ddp: {id, sessions, jobs,
device_minutes, results, plan}`; then the ledger line and the post. Exit 5 when nothing was recorded
(the platform refused: auth, quota, no unit; `SESSION.json` says `no record` when the dir exists),
6 at the timeout. While a session runs its state is asked every 30 s; a question without an answer, or answered
408, 429 or 5xx, is asked again for up to 30 minutes and ends nothing (a POST is sent once: a second one could bill a
second session). `timeout_hours` (5) bounds the host side only: a session already posted keeps
running on the platform and its output stays in the bucket (`run_ddp.py --resume <operation>` with
the name in `ddp/operation-create-<n>.json` pulls it).

**No anchor, what it means.** Nothing compares the sitting with an earlier one before it is
admitted (each job may land on another unit and firmware build, and DDP has no session anchor): each
run stands on its own marks — `cpu-capped` / `cpu-capped-at-start` with the clock ceilings it read,
the text check on the 1K task, the unit's build fingerprint and serial hash (`device.ddp`,
`conditions.ddp`). The summary names the device `SM-S942U1 (DDP m1q-36)`, so these rows never pool
with the attached Galaxy S26's.

**The checker.** A DDP dir with the job's `SESSION.json` is kind `job payload (ddp)`: the
job-session rules (verdict, runner exit, partial against the plan's jobs, FAILURES, the text check,
the engine stamp against `android_pins`, prompt tokens against the committed history, the reply
proxies, the model hashed on the unit), the pair rules n/a, the caps a note; the logcat rules as for
every DDP dir (an execution-level `logcat.txt` fails). A DDP dir without one (a run by hand, the
2026-10-16 pass) stays `not-job`. The DDP short-chat records name the budget the route passes
(`--max_output_tokens=128`, `conditions.outputTokenBudget`) and `litert_lm_main` decodes past it
(b6ddcb2c on v0.16.0, the same on v0.18.0); the attached route's records name none, so `gen-budget`
meets the DDP short-chat cells only.

**The page.** The page's `STAND_IN` puts the lab unit's GPU rows into the Galaxy S26 panel's GPU
cells while its sitting is the newest (marked lab, the unit on hover); its CPU rows never stand in:
the lab units hold their CPU clock ceilings below the cpu-cap line from the start (`android/ddp/devices.json`),
so the CPU jobs are recorded and give no number. The page's Regression section follows the phone's
own sittings and `regression_watch.py` the same (stand-in rows out): a DDP sitting makes no red
point and queues no retake. A series of the lab unit's own (the unit as a device of the definitions,
no `--compare`) is later; a red point there would route its bisect to the same pool (`ddp:m1q-36`).

**Cost.** About 190-210 device-minutes a week (2026-10-16: 12 of the 16 jobs took 151.4; Gemma 4
E2B's 4 jobs had not run on DDP), about an hour of wall time when the pool has free units.

**The first sitting, 2026-10-18.** By hand
(`dashboard_job.py s26-ddp --once`, the page built into a scratch dir, not committed): 2 Device Run
sessions (`session-03ab291b` 15.3 min, `session-e314180b` 25.2 min; the 8 jobs of each started together
once 8 units were free), 16 jobs PASSED, 193.0 device-min, 72 records on 16 units of one build
fingerprint, 42.9 min for the session. The first post held: the checker failed the
folder. The post again committed the dir and the
summary rebuilt from the git index (0c82ff22, 4739 -> 4811 lines). The page built from that commit
passed three of its four checks; `check_regression` failed on the Galaxy S26 GPU Gemma 4 E2B cells
(short chat, the 1K task): their newest sitting is now the lab unit's (STAND_IN), and the Regression
section, which follows the phone's own sittings, has no point of that campaign. Gemma 4 E2B is one of
the Regression section's two models, which no earlier DDP sitting on the page covered. Until the page
settles it (its check reading a stand-in cell against the phone's own newest point, or no stand-in for
the Regression section's cells), a lab-unit sitting newer than the phone's own fails that check, and the
post leaves the page uncommitted (the bench commit stands; the ledger says `FAIL check_regression`).

**A weekly run with every runtime.** `./bench cloud-week` measures LiteRT-LM and the other runtimes in turns on one lab phone
per model and calls its `hook` once per finished folder (one phone model,
`<date>-cloud-<week, or the setting name>-<device>-<android|ios>`; `<date>-cloud-release-…` is the run a new release starts). On the
host that renders the page, `python3 scripts/cloud_week_import.py FOLDER` checks the finished folder for completeness,
duplicates, serial numbers and private paths, writes its records and a lab session's `SESSION.json` in `results/raw`,
and runs the post. Give it `FILE.tar.gz` for one archive or run
`python3 scripts/cloud_week_import.py --new SETTINGS.json` daily for GitHub runs, oldest first, with `--check` to preview
or `--no-post` to stop before the post.

A folder whose run calls itself `partial` comes in as well, one with a crashed launch too: the rows with a number count, each other row keeps its reason
(`SESSION.json` `cloud_week.rows_without_number`), and the checker reads its `FAILURES.txt` lines as notes. A second call with the
same folder changes nothing; other contents under the same name are refused. The week is read by the version pins its plan took, when
`main` had the same versions then; a checkout that has other versions for the week's days than `main` has to be brought to `main` first. The checkout has to be on `main`. Exit codes and
the order of the checks are in the script's head. Its campaign names carry no `dashboard`, so these runs never stand in for the
attached phone and never answer "is `s26-ddp` due".

## 10. Stage 5: the one command on a host with no phone

A workstation with no phone (Linux or macOS: no adb, a Cloud project of its own) runs a
Developer Device Platform lab unit's sitting and what follows it as the bench host's nightly job
does, with one command (§9, the job's weekly lab-unit slot, is stage 4; this command calls its code).

```bash
./bench autopilot --ddp <id> [--project <p>] [--bucket gs://<b>] [--cells <file>] [--runs N]
        [--suffix S] [--dry-run] [--no-commit]
#   exit 0 = committed (or nothing new), or a dry run whose plan holds; 1 = the check held, or a
#   step after the commit failed; else the sitting's own exit (2 config, 3 a sitting already
#   running on the key, 5 not ready or no record, 6 timeout)
```

```
autopilot.py main()
  lab_unit()    schedule.json's entry whose ddp_id is <id> (s26-ddp for m1q-36), else one made from
                android/ddp/devices.json: key <scheduleKey>-ddp (the product without one), identifier =
                the device string the summary gives the id's rows, "<ro.product.model> (DDP <id>)"
                (no row yet: the catalog's display, a guess where the unit's model name differs), cells
                = --cells, else matrices/dashboard-ddp-v1-android-<scheduleKey>.cells when it exists,
                else matrices/ddp-first-run.cells; --runs N: a copy with runs=N (logs/autopilot/cells/)
  1 sitting     dashboard_job.ddp_slot(): check_ddp, the plan within ddp_max_sessions, bench matrix
                --ddp, SESSION.json, the ledger line; its log logs/dashboard-job/<date>-<key>.log
  2 post        dashboard_post.main() over the sitting's dir, in this process (its row on the screen,
                its output in logs/autopilot/<campaign>/post.txt)
  3 table       scripts/render_dashboard.py -> DASHBOARD.md, .dashboard/ (this unit's cells listed)
  4 red         scripts/regression_watch.py --json --markdown (no --compare: no page on the host); a red
                point in red.md reads "7.0 % lower in this session (not decided here)"
  5 requests    logs/dashboard-job/retakes.json, bisect-requests.json: the pending entries, each
                request's engine_bisect.py command or why it has none, whether the tool is here
  one screen    printed, at the end of the job log, logs/autopilot/<campaign>/summary.txt
```

**Where it departs from the job.** Each is a wrapper in `scripts/autopilot.py` around the job's
functions (`job_overrides`); `scripts/dashboard_job.py` is unchanged.

- The switch's `ddp_weekly` is not read: it turns the bench host's nightly lab-unit slot on and
  off. `ddp_max_sessions` still caps the plan before anything is billed. It is 0 as
  committed, so the first run on a host needs it in that checkout's `switch.local.json` (§3).
- `--project` / `--bucket` reach `bench matrix --ddp` as `BENCH_CLOUD_PROJECT` / `BENCH_CLOUD_BUCKET`:
  the job's plan and run pass neither flag, and `bench matrix --ddp` reads the variables when its
  flags are absent (the plan's summary line names the project and bucket it uses).
- A host without `gtimeout` (GNU coreutils' name on macOS; Linux calls it `timeout`) gets GNU
  timeout under the job's name, `logs/autopilot/bin/gtimeout`, first on PATH.
- `--dry-run` calls no network and bills nothing: the doctor's DDP checks run in process without
  `gcloud auth print-access-token`, which can refresh the token over the network (its line reads
  `SKIP gcloud sign-in not checked in a dry run`; the run checks it before the plan); the plan reads
  the local Hugging Face cache only; the post and the table are printed, not run; the red points are
  computed from local files; nothing is written but a `--runs` copy.
- `--no-commit` runs the post's own `--dry-run` over the sitting: the check and the message it would
  commit; nothing is scrubbed, committed or written.

**What the host needs.** `docs/ddp-phone.md`, "Step by step", steps
1 and 2 (gcloud signed in, a project with the Device Run API enabled and a bucket in it, python3 >=
3.10 with `huggingface_hub`, the pinned engine files), git's `user.name` and `user.email`, which
the post's commit is made with, and `ops/autopilot/switch.local.json` with the sessions one sitting may start,
for example `{"ddp_max_sessions": 4}` (§3). Without it no session starts and nothing is billed.

**Left out on a host of its own.**

- The dashboard page: the post builds it only where the switch's `page_repo` holds a `build.py`;
  elsewhere its line reads `skipped: no build.py in <dir>`.
- The pushes and the publication: off as committed (§3), so the commit stays in the clone and the ledger's
  `push_bench` column says what would have been pushed. A host that sends its results to its own `origin` sets
  `push_bench` true in its `switch.local.json`; with no page repo there is no page commit to push.
- Retakes: a red point's retake is a sitting of the bench host's attached phone, run by its job.
- The bisect: a request's command runs `scripts/engine_bisect.py` (`docs/engine-bisect-v1.md`), by a
  person.
- Red points of the sitting itself: a lab unit's rows make no series of the page's rule (m1q-36's
  are the page's stand-in rows, which its regression leaves out; akita-35's device is not one of
  the page's devices), so the red points are the page's, from the attached phones' sittings.

**From a clean Ubuntu 24.04 container** (2026-10-18, colima's `ubuntu:24.04`, aarch64):
For the setup see steps 1 and 2 of [the DDP guide](ddp-phone.md). The check used a clone from a
Git bundle and a Git identity for `git commit-tree`. `huggingface_hub` 2.2.0 read the model from a 1.8.0 cache.
`./bench doctor --platform ddp` reported ready. The self-tests used the system Python without
`huggingface_hub`. The final check ran `./bench autopilot --ddp <id>` above with `--dry-run`. The live `akita-35` route also produced a bundle
with the generation budget exception and the ignore rule for each execution's `logcat.txt` in place.

## 11. Protocol rules (2026-10-19)

Two of the checker's rules (`docs/session-check-v1.md`, "Rules") carry the measurement rules.
Either finding makes the dir FAIL: the post commits nothing of the sitting (§2), so none of its cells
reaches the page through this step.

- **`pin-drift`**: a LiteRT-LM cell (`litert-lm`, `litert-lm-cpu`, `litert-lm-gpu`) whose records
  stamp a release older than the newest one a platform's pin names on the sitting's day:
  `environment.lock.json` `arms.litert-lm.default_tag`, its platform blocks from their `since` days
  (the Mac's v0.18.0 since 2026-10-12, Android's v0.18.0 since 2026-10-15, the iPhones' v0.18.0
  since 2026-10-19), and `android/engine-pins.json`. On the page such a cell reads as the device's
  speed while it is the older release's: the lock's `arms.litert-lm.android.note` records the Galaxy
  S26 Gemma 4 E2B GPU protocol cell at 25.9 tok/s decode on v0.16.0 and 44–47 on 0.18-era builds,
  same phone and file.
- **`protocol-off`**: a LiteRT-LM headline cell off the protocol
  (`methodology/protocol-gemma4.md`, "The spec"): the protocol cell
  `native-benchmark-1024x256` with a context other than 2048, a prompt other than 1024 or a decode
  other than 256 tokens, or the overview workload `long-context-1024-gen256` with a context other
  than 2048; a run with no recorded context counts as off.

**The fix** is the pin bump and a re-measurement: the bump is a person's decision (release-watch
informs, CLAUDE.md); a sitting whose LiteRT-LM records stamp the newest pinned release passes the
rule. An off-protocol cell is measured again at the protocol. Neither rule takes an allow-list line
(`session_check.py` exits 2 on one). The FAILed dirs stay on disk, uncommitted (a post writes its
`REVIEW.md` in them).

**Cells already on the page.** The rule judges a sitting by the pins of its own day, at commit time;
it does not reach into committed records. The committed iPhone 18 Pro LiteRT-LM rows of
2026-10-06..09 stamp v0.16.0 and were taken before any platform's pin moved, so a cell whose newest
sitting is one of them keeps its committed number; whether the page marks or leaves out a cell whose
release is older than another platform's current pin is the page repo's decision, not this step's.

**The iPhone 18 Pro's weekly sitting.** Its app stamped v0.16.0 through 2026-10-17 (`default_tag`,
which the iPhones read before their block): those sittings pass `engine-stamp` and FAIL `pin-drift`
(the 2026-10-15 and 2026-10-17 sittings on the main checkout's disk read so). The lock's
`arms.litert-lm.ios` (v0.18.0 since 2026-10-19, the app rebuilt on v0.18.0, registered that day) is
its pin from 2026-10-19 on: `engine-stamp` and `pin-drift` read a sitting of that day or later against
v0.18.0. `default_tag` stays v0.16.0, so the earlier sittings read as before. The block counts for a
sitting whose first record is newer than the commit that carries it (the checker reads the registry
as committed then); unlike the Mac's block it is not taken back to earlier commits.

**The message guard** (§2) is the same rule set's third part, in the post: a generated commit
message with a percentage or a standing word is never committed.

## 12. Text screen for the Mac and iPhone (2026-10-19)

**Why.** The Mac and iPhone runners write no text check, so a run whose reply was broken reached the
page as a plain decode number. The 2026-10-12 Mac sitting had two such cells (the llama.cpp Gemma 4
E4B GGUF 1K-task replies were the prompt's own numbered skeleton, the MLX Gemma 4 E4B OptiQ ones
refused the lorem blocks, 4 of 4 runs each); their records were set aside by hand (8ac9b8bb), which
left the page with those cells' older numbers. The rule from the same day: a number that
disappears from the page instead of being marked leaves the page's comparisons one-sided without saying
why. A broken run is to be marked, not dropped.

**What is written.** The checker (`docs/session-check-v1.md`, "The text screen") writes
`text_screen.json` in each job dir with Mac / iPhone text cells whose records carry no runner text
check: the `reply-*` proxies' verdict per run, by record id. The post's real run writes it and the
commit carries it with the dir (`build_tree` adds the dir whole); the summary rebuilt in the
commit's tree reads it into `text_check` (`FAIL:<rules>`, `PASS:screen`); the page shows a cell whose
runs all failed as `text-fail` with the reason, as it does an Android cell, and a cell with some runs
failed keeps a number from the others. The checker's `reply-*` finding on such a cell is a note, so
the screen does not hold the sitting; the message says `text screen: none`, or names the text-fail
cells with their runs off. `--dry-run` writes no file and prints what it would.

**Android differs.** Its runner checks the stored decoded text at capture time and writes
`conditions.textCheck` into the record; the checker leaves those cells alone, writes no
`text_screen.json` for an Android dir. An Android cell the runner did not check holds on `reply-empty`;
a reply that repeats itself or is off the question is a note there too, since its number stands with that beside it.

**What a person reads** is unchanged: the screen is lexical (PASS means on the subject, not
correct), and the checker's markdown lists one reply per cell. A cell that is text-fail by the screen
while a person reads the reply as a good answer is a defect of the screen (fairness-rules §12), fixed
in its code (`android/bench/parsers.text_integrity`, `scripts/stored_reply.py`), never a reason to
quote the rate.

## 13. Rows held back (2026-12-23)

`scripts/held_rows.py`, behind the switch `held_rows`. Without it one finding holds the whole sitting, most often for one or two
rows of dozens.

**Which rows stay.** A finding names the records it is about. One about rows keeps those rows back: a runtime, a model
repository and a task, with every file and release of it measured in the same run, so nothing goes out one-sided.
A release measured beside the pinned one (`beside=<tag>`) is also a row of its own: what is wrong with it alone never keeps
the pinned row back. A finding about a row's model file (`file-unknown`, `file-name`, `file-label`) holds that row unless
three rows of its runtime have model file findings, in which case the sitting stays whole.
The whole sitting still stays for a FAIL, for a finding about the engine, the pair of dirs, other files or
the session, for one on the row the admission rests on (a DDP unit's sitting has none), for one that names no row, and when
three rows of one build fell together (`TOGETHER`: that is the build or the device, and it reads the same the next time).

**Changes in speed.** When launches disagree (`launches-apart`) or a cell's timing changes from its last sitting (`cell-moved`),
the row waits for another measurement. Three affected rows (`TOGETHER`) that are a third of the measured ones (`SHARE`) hold the whole sitting
for a check of the device.
Count each row once across both rules. A release beside the pin counts separately only if it has a finding of its own.

**A release measured beside the pinned one** (`beside=<tag>`) needs no switch to keep its own rows back. A finding whose every
row is a release's keeps back that release's rows, subject to both sitting-wide checks above. A finding that names
no row, or a pinned one too, counts as before. When three rows of a release ran and gave nothing to read (a crash, a reply that
fails the text check), or the runner left it out part way (`CELL_LEFT_OUT` in `SKIPPED.txt`), the release is down: all its rows
stay out, the sound ones too, nothing waits for a decision, and its next run is judged by itself. `runner_exit` 1 is the release's when the
session ran to its end, every line of `FAILURES.txt` names a release and every pinned row has all its launches. The ledger says
`beside v1.1.0: 8 lines held, exit 139` (the code from the records' `conditions.exitCode`), `REVIEW.md` in the dir has the findings.
A row that never started (no record, no line in `FAILURES.txt`) says nothing about its release: it alone stays out.
Without the switch such a row is not measured again out of turn: its next weekly run decides.
Where the table below says "a person", a row of a release beside the pinned one is a finding about that release instead: it stays
out, the morning check says so once, with the model, and nobody is called. `--held` keeps naming it with both commands.

**The anchor row** holds the whole sitting, with one exception: a launch of it that failed (its line in `FAILURES.txt`) holds nothing
when the job admitted the session on at least two good launches of that row (`Dir.anchor_stands`, `admission.min_anchor_runs`).
The ledger line says so.

**The commit** carries the dirs without the held rows' records and logs, a `WITHHELD.txt` in the dir that names them, and
their names in the message. The counts in `SESSION.json` stay as the run left them, and `not_in_this_commit` says how many of its rows
the commit does not hold; it goes down with every row that goes in later, and away with the last one. The rebuilt summary is searched for them before the commit; one found = nothing is committed.
The files stay on disk, untracked. A row whose files are all in `HEAD` already is not held again.

**What ends it.**

| the row was held for | the next sitting that measures it reads | then |
|---|---|---|
| prompt speed (`prefill-drop`) | the same speed, within 10 % | both readings go in |
| anything, and has a number | no number (its CPU clock was held down) | nothing: the row goes on waiting |
| prompt speed, a lost run or row, no steady speed, `launches-apart` or `cell-moved` | clean | the new reading stands and the held one stays out for good |
| `launches-apart` or `cell-moved` | another finding, even at the same speed | a person |
| prompt speed | low again, another speed; or low every other time within 30 days | a person |
| prompt speed | the same speed, while three rows of that build wait on the device | a person |
| model file bytes, name or label | the original records pass a later check | the held row goes in |
| model file bytes, name or label | the finding still holds | a person |
| broken text, prompt count, budget, invalid decode, unhashed file | anything | a person, from the start: the same build and file read the same twice |

A phone measures held rows again in its next run of the week, in the rerun run (`docs/dashboard-recurring-job-v1.md` §11;
at most three rows a device, `AGAIN_MAX`: the rerun is the sitting's first run and must end by `release_by`), and its week is
not done while one waits. The Mac and the DDP unit measure them in their next weekly run. A row not measured again within 14
days is a person's. A release that the checker lists as slower (`release_slower` in its JSON) is let out and measured once more the same way,
unless that entry says `"repeat": false`.

**A sitting held whole, and one with a row that waits,** are looked at again after every later post, for 14 days, when the
allow-list, a registry, the checker, the table of run flags or a dir it waits for changed: what passes goes out by itself, with its own ledger line
(a row held in two sittings: only the reading the change excuses). When a later run of the
device over the same cells file is on `main`, it is set aside instead: a line written for another day must not let it out.
One that only waits (for its reference, its anchor phase or a run flag's line, or because git was busy) is never set aside: its
data is sound. A run is judged by the cells file and the registries as `main` had them when it began (`session_check.list_ran`,
`registry_at`): a release's lines leave the list when the pin moves, and its runs from before still count. What `HEAD` holds is
not held any more, also when it was committed by hand. A run that is posted after a newer one does not settle a row held since
the newer one by a clean reading. After two minutes of looking (`LOOK_MAX_S`) the rest is the next post's: the post holds its
lock meanwhile, and a firing waits five minutes for it.

**The commands** (the reason goes to the ledger and the state, never into the commit):

    python3 scripts/dashboard_post.py --held
    python3 scripts/dashboard_post.py --let-out <id> --why "<reason>"      a row's readings go in (one set aside too)
    python3 scripts/dashboard_post.py --keep-back <id> --why "<reason>"    a row or a sitting stays out for good

State: `logs/dashboard-job/held-rows.json`, written under the post's lock; one that does not read stops the post. Tests:
`scripts/held_rows_selftest.py`.
