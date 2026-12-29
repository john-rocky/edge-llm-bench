# From an alert to the change behind it: `./bench bisect`

`scripts/regression_watch.py` says that a row got slower between two versions. This tool goes on from there: it finds
which release, which library and which commit did it, or says why no commit can be named. It ends with a draft for a
person; it never sends anything.
New here? [engine-bisect-guide.md](engine-bisect-guide.md) is the one page to start with.

```bash
# the plan: the first session, which releases lie on the way, which commits would be tried, the most it can cost
# (public source files are read for it; nothing is measured, built or billed)
./bench bisect 2026-01-01-s26-model1b-cpu-1024 --route ddp:m1q-36 --dry-run
# the walk, from an alert of logs/dashboard-job/bisect-requests.json or from a row (<cells file>:<line>)
./bench bisect matrices/dashboard-text-v1.cells:68 --good v0.18.0 --bad v0.19.0 --metric prefill --route ddp:m1q-36 \
    --clone XNNPACK="$HOME/src/XNNPACK" --build-host builder --build-work /data/bisect --build-ndk /opt/android-ndk-r29
# from a fall in the change file of ./bench digest: the row, the versions and the speed are read from it (:2 = the second it lists)
./bench bisect .dashboard/history/changes.json:2 --route ddp:m1q-36 --dry-run
# the same questions asked of records that are on disk already ($campaign = the name of their folder): nothing is measured or built
./bench bisect matrices/dashboard-text-v1.cells:68 --good v0.18.0 --bad v0.19.0 --metric prefill --replay "results/raw/$campaign"
```

A changed **answer** (`--verdict text:contains=…`) is searched in another way, one commit per session: the second half
of this page.

## Decided, or not yet

Whether a new version is slower is said by one rule, `scripts/changed.py`, and nowhere else. A fall of a `changes.json` counts as
decided when it stands among its `cells` (new) or its `still` (an earlier run called it, and it still holds), was measured side
by side, and is called slower there. Any other start (an open change, an alert of `regression_watch.py`, a row named by hand) is
not decided, and this tool then gives only its own number: "12.0 % lower in this session, not decided yet". `BISECT.md` and
`DRAFT.md` say so too.

Not decided, it goes on as far as nothing is built and nothing is billed: records on disk (`--replay`), an attached phone, the
libraries that moved, the releases on the way. Before the first build and before any billed session it stops with exit 1. A
person who wants it to go on says `--go`; that starts builds and sessions, it does not decide anything.

`changes.json` names the row itself. If the row is missing there, the tool says so and stops: it never guesses one.

## A slower speed: the questions, cheapest first

1. **Does the drop come back?** The two published builds are launched in turns (old, new, new, old, …) on one unit.
   The launches must have done the same thing: the same model file and token counts, and the engine's caches built in
   all of them or loaded in all of them. When one version built its caches in every launch and the other loaded them,
   the session is run again with the caches built in every launch (`--fresh=1` of the phone script). A drop that is gone
   ends the walk here, with nothing built. It is put down to the caches only when their states differed between the
   versions; with the same states on both sides the two readings do not agree, which decides nothing (exit 1).
   "There is no drop" (exit 8) means that no fall of 3 % or more is possible. `scripts/changed.py` may call such a fall once
   two nights show it, so without an alert, or with one of a few percent, the answer is then "too small to decide in one
   session" (exit 1). Against a larger alert it is exit 8, with the largest fall that is still possible.
2. **Is it our own build?** The NDK and compiler of each published build are in `releases/android-build-facts.tsv`,
   read from the binary itself (`.comment`) where no build record names them. Alike: ruled out. Different: one version
   that was published in both ways is measured against itself, else both versions are built one way and measured. A drop
   that is gone then came from our building. When only a part of it is gone, the walk goes on with the rest, and builds the
   releases on the way itself too, all one way.
3. **Which libraries moved?** For each version the commit of LiteRT, XNNPACK, KleidiAI and the rest that is really
   compiled. That is not what LiteRT names: LiteRT-LM's `WORKSPACE` runs TensorFlow's macros, and the first declaration
   of a repository wins. A commit that could not be read is written down as open, never filled in.
4. **Which releases?** The published versions between the two, nothing to build. A version whose library lies outside
   the way from one end to the other is left out: a fix release can pin an *older* library than both ends.
5. **With `--operator <name>`** (from `./bench profile`): the commits left between the two pins whose code (not tests)
   touches that operator; when they are more than four, those that also name it in the subject. Up to four are each taken
   out of the slow version, which is built and measured. This can answer after a few sessions. One that brings back less
   than half of the drop is written down as a part of it, and the walk goes on.
6. **The library or the rest of the tree?** The slow tree is built with the fast one's library (`--override_repository`).
7. **Which commit?** The middle first, on the line of the library or of LiteRT-LM. Two releases sit on two release
   branches, and a pin can move back: the line then goes back to where the histories part (each step takes one commit
   *out*) and forward from there. A LiteRT-LM commit that only moves the library's pin leads on into the library.
8. **The proof.** The slow version once more with only that commit taken out, in turns with the slow and the fast one. A
   commit is named only when this brings back at least half of the drop, in two sessions. When it cannot be taken out, or taking it out
   does not help, the commit is left as a candidate, with the reason, and no draft is written.

## What makes it safe to name a commit

- Only builds of **one session on one unit** are compared. Every step launches the fast end, the build in question and
  the slow end in turns; a number of another session is never put beside them. Each round starts one build further on.
- One session is read as *build level + a straight drift + noise*. A difference counts when it is larger than its own
  99 % margin and larger than 2 %. The noise of earlier sessions on the same kind of device is pooled in.
  When one question took several sessions, the difference read inside each is averaged. Speeds of two sessions never
  meet.
- A step whose two ends do not show the drop says nothing about the build between them: it is run again, then the
  walk stops (exit 3). A step that is not clear is run again with more launches, then the build is left out and neither
  end moves. So is a build whose own launches agree with nothing while the two ends still show the drop.
- "Not seen" is never read as "equal": the side that is followed has to hold at least half of the drop.
- When the speed changes on both sides of a build, the larger part is followed and the other one is listed as open.
- Builds of one search share one machine, NDK, flag set and output base. The commit of each library is read back from
  bazel after the build.
- When the last commits cannot be built or judged, all of them are listed and none is named.
- The session that led the search to a commit is not a reason to name it: a build can be fast or slow for a whole session,
  and the search then ends at a commit beside the right one. Only the proof counts, which does not use the builds of the
  search, and it is asked twice: with every build 5 % off for a whole session, one session named a wrong commit in 1 of 75
  walks.
- When no commit holds half of the drop, none is named, and the parts that were found are listed with their size.

`scripts/engine_bisect_walk_selftest.py` plants a commit in two small repositories and lets a made-up phone run the
walk: 120 walks with drops of 10 to 35 %, noise of 2 to 5 % and, in half of them, one launch in ten a quarter slower.
None called a wrong commit shown; the walks that did not reach the commit said so.

## What it needs

- **A phone.** `ddp:<id>`: one Device Run job per session, all builds in it (billed; the first two lines of the output name the
  price of a session and the limit of the search). `adb:<key of
  ops/dashboard-v1/schedule.json>`: an attached phone, only one that is entered in that file (the phones this repository
  measures at night), under the same hold and `release_by` as every other driver. A computer without the hold program
  (`hold_cli` of that file) takes the lock file of `android/bench/run_campaign.py` instead. Both run
  `android/ddp/turns_unit.sh`. That script works on the phone by itself. When the walk ends in the middle of a session
  (Ctrl-C, a TERM, the session's time is over), it stops the script first and gives the phone back then; while the phone
  does not answer it stays held, which is printed. Only `kill -9` leaves the script at work with no hold: the next
  session of a walk on that phone stops it, another driver does not see it between two launches.
- **Clones with full history** (`--filter=blob:none` is enough): LiteRT-LM (`--src`, or `--clone litert_lm=DIR`) and the
  library (`--clone XNNPACK=DIR`). Without them the walk stops at the step that needs them.
- **A Linux machine for the builds**, reached by ssh (`--build-host local` = this one), with git, git-lfs, bazelisk,
  python3 and an Android NDK. `android/scripts/build_litert_lm_step.sh` makes one build: any LiteRT-LM commit, `--use
  XNNPACK=<sha>` in place of the tree's own, `--drop XNNPACK=<sha>` with one commit taken out. The first build of an empty
  output base takes longest. A build that was started goes on when the connection drops, and is not started twice. To
  try a failed one again, remove `run/<build>.exit` there and its entry under `builds` in `bisect.json`.

For a CPU row the search can put another XNNPACK in place, for a GPU row another LiteRT. The commit of ML Drift is
reported, not searched; the prebuilt GPU accelerator comes with the LiteRT-LM tree.

## What it leaves

`results/raw/<campaign>/`: `bisect.json` (every step with every launch, every build, what was ruled out, what is open),
`BISECT.md` (the same to read), `DRAFT.md` (only when a commit was found: the commit, the numbers of the one session that
shows it, how to repeat it with git, bazel and adb alone, what was ruled out, what is not known), `sessions/<step>/` (each
launch's whole log) and `builds/`. Starting the walk again with the same arguments goes on where it stopped (on another
day add `--campaign <the first name>`: the default name holds the date). Steps on record are read, not measured, and a
cloud session that was started is taken up again, never started twice. `--max-sessions` (10) and `--max-builds` (16) bound it.
On a cloud phone `--max-dollars` (20) does too. Before a session is started, what the platform billed for the sessions before it and the
most that this one can cost must fit under the limit together. The service ends a session 25 minutes after its launches should be over.
Before the first session, and in `--dry-run`, it prints how many sessions, minutes of the phone and builds to expect; how
long a launch takes comes from the records of the row at these versions, later from the walk's own sessions.

| exit | a slower speed |
|---|---|
| 0 | a commit was found, and shown by taking it out |
| 1 | not decided yet, and the next step is a build or a billed session (`--go`); narrowed to several commits, one candidate that was not shown to be the cause, only parts of the drop, not decided, or a replay whose records end |
| 2 | usage, or a folder in `android/bin` that holds another build than `android/engine-pins.json` names (the line says how to go on) |
| 3 | the two ends of the search stopped showing the drop |
| 4, 5 | a needed end does not build or `--max-builds`; `--max-sessions` or `--max-dollars` |
| 6, 7 | the route or the build machine refused; a time limit |
| 8 | there is no slower version: there is no drop, was the state of the caches, or our own build |

# A changed answer: one commit per session

`./bench bisect` with `--verdict 'text:contains=<words>'` (`scripts/engine_bisect.py`) finds the LiteRT-LM commit at
which a model's answer on a phone changed: a build on one side of it answers with those words, a build on the other
side does not. It builds commits between a good and a bad one, runs each on a phone, halves the range and goes on until
one commit is left. It writes an issue draft for you and sends nothing.

The phone is a rented one of Google's Device Run (`--route ddp:<id>`; the ids are in `android/ddp/devices.json`). It
cannot use a phone on your cable yet. You need:

- a Google Cloud project with the Device Run API and a bucket, with `gcloud` signed in ([ddp-phone.md](ddp-phone.md));
- `huggingface_hub`, and the model file in your Hugging Face cache;
- a full clone of LiteRT-LM (not a partial one);
- to build it: an Android NDK (r28b or newer, `ANDROID_NDK_HOME`), `bazelisk` and `git-lfs`.

In the folder of this repository:

```bash
GIT_LFS_SKIP_SMUDGE=1 git clone https://github.com/google-ai-edge/LiteRT-LM ~/LiteRT-LM
hf download litert-community/Qwen3-1.7B Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm --revision 73fbc3fe8271c162a603ee66f6e7ed25b6211195
echo 'android litert-lm litert-community/Qwen3-1.7B short-chat backend=gpu file=Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm revision=73fbc3fe8271c162a603ee66f6e7ed25b6211195' > mine.cells

# the plan: the range, the most sessions it can take, the first builds. Nothing is built, run or billed
./bench bisect --src ~/LiteRT-LM --good 945edf3 --bad 8cd9c91e --cells mine.cells --row 1 \
    --verdict 'text:contains=on-device ai' --route ddp:m1q-36 --dry-run

# the search, billed to your project
./bench bisect --src ~/LiteRT-LM --good 945edf3 --bad 8cd9c91e --cells mine.cells --row 1 \
    --verdict 'text:contains=on-device ai' --route ddp:m1q-36 --campaign qwen3-answer \
    --project <your project> --bucket gs://<your bucket>
```

`--campaign` is the name of the search and of its folder in `results/raw/`. When the search stops before its end, type the
same command again: it goes on where it stopped, and no commit is paid for twice. Without `--campaign` the folder is named
after the day, so a search that you take up on another day starts from the beginning and is billed again.

For your own case, change `--good` and `--bad` (a commit, tag or branch of the clone), the words after `contains=`
and the line in `mine.cells` (engine, model, task, `backend`, `file`, `revision`; `--row` is its line number). In this
example the good commit is the newer one, so the search is for the commit that brought the words back.

**What it costs and how long it takes.** One session on the phone for each commit it tries. The example has 152 commits
and takes at most 10 sessions (`--max-sessions`). The dry run plans about 5 minutes of a Galaxy S26 for a session: at
0.083 dollars a minute about 0.43 dollars, so 4.30 dollars for 10. From April 2027 Google names 0.20 dollars a minute,
so 10.50 dollars for 10. A first build takes 10 to 20 minutes and a few GB; later ones use its cache. Builds and
sessions run one after the other, and each session also waits for a free phone.

**Its limits.** It looks only for words in the answer. It tries LiteRT-LM commits on the first-parent line, and the GPU
accelerator that a commit brings moves with it. A session may land on another phone of the same model. More under
[Limits](#limits).

`--row-option KEY=VALUE` sets one option of the row for every session, and `--note FILE` puts a paragraph of yours into
`bisect.json` and `BISECT.md`.

## What it decides

- **Range.** `--good` and `--bad` are refs of one local LiteRT-LM clone (`--src`, default
  `~/.cache/apple-silicon-llm-bench/litert-lm-bisect`): a sha, short or full, a tag or a branch. The older of the
  two (an ancestor on the newer one's first-parent line) is the old side. When the good build is the older one the
  search is for the first bad commit (a regression); when the bad build is, for the first good one (a fix). The
  candidates are the commits after the old ref up to the new one on the first-parent line (`git rev-list
  --first-parent old..new`); a merge is one probe.
- **Order.** The two refs first, each of which must give its own verdict (the bad one first: if it
  does not show the change on this device, the bisect stops after one session). Then the median of the commits still between the
  last old-side verdict and the first new-side one, skipped commits left out: git bisect's choice, with its skips.
  Judged probes stay within `ceil(log2(commits))` and each skip adds one (`scripts/engine_bisect_selftest.py`
  checks this for every boundary of 1 to 70 commits and 3,000 random ranges with skips). For the 152 commits
  `8cd9c91e..945edf3` the first probe is `cd3ef227`, the commit git bisect chose on 2026-09-17.
- **Skip.** A commit whose build fails, or whose run does not pass the checks below, is skipped. When the boundary
  itself sits among skipped commits the result is *inconclusive* and names them with the first judged commit after
  them.

## A probe

1. **Build.** `android/scripts/build_litert_lm_main.sh` with `LITERTLM_REF=<sha>`, `LITERTLM_LOCAL_CHECKOUT=1`,
   `LITERTLM_SRC=<the clone>`. That mode skips the fetch: the sha resolves in the clone (`git rev-parse`), the
   checkout runs with `GIT_LFS_SKIP_SMUDGE=1` and git-lfs pulls `prebuilt/android_arm64/*` only, so every probe
   builds in one checkout and one bazel output base (the default ref path makes a fresh clone and a cold output
   base per label). Output as for any ref build: `android/bin/main-<sha9>/` (both tools, the commit's own GPU
   `.so` set, `SHA256SUMS`, `BUILD_INFO`) and the entry `litert-lm.main-<sha9>` in `android/engine-pins.json`. A
   build whose files match their entry is reused. The script fails loudly (`set -e`, nothing copied from a failed
   build), and a failed build is a skip. One failure is retried: bazel's `undeclared inclusion(s)` of generated files
   of an external repo (`bazel-out/<config>/bin/external/...`), which an earlier build in the same output base left
   where this commit's graph declares none. Exactly the files the error names are removed (through the clone's
   `bazel-out` link; nothing outside that tree, never a source file) and the build runs once more; `build.log` lists
   the files and the retry's exit code. The tool never runs `bazel clean`, so the cache stays warm. The case that
   made this a rule: `931ae69` (2026-08-19) moves sentencepiece's sources from `src/` to the root, and after a build
   of a later commit every earlier commit's compile found the later layout's `sentencepiece_model.pb.h` first
   (2026-10-18, probes 3–5; on 2026-09-17 the same failure at the same commit was cleared with `bazel clean`).
2. **Run.** The row, rewritten with `runs=<--runs>`, as one session on the route (`row.cells` in the campaign dir).
   - `ddp:<id>`: `android/ddp/run_ddp.py` by path with `--engine-build main-<sha9> --jobs-per-session 1`, its
     campaign dir the probe's dir (`BENCH_RAW_ROOT=<campaign>/probes`). By path, not through `./bench matrix
     --ddp`: the bench wrapper rebuilds `results/summary/` and the leaderboard after a billed run. A session not
     done `--session-timeout` (default 45 min) after its POST is cancelled (`sessions/<id>:cancel`) and the bisect
     stops; a cancel the service does not take is said, with the warning that the session may run on and be paid for.
     A `run_ddp.py` that ends with its session unfinished is resumed once (`--resume <operation>`).
   - `adb:<serial>`: named in the interface and refused in v1. An attached phone serves a slower speed only (above).
3. **Verdict** (below), from the probe's records and raw logs.
4. **Record.** The probe's line in `bisect.json` and `BISECT.md`, written after every probe.

Before the first build (and on a resume) the route's plan of the row is made in process (`run_ddp.plan`, one job
expected), and the model is checked: it must be in the local Hugging Face cache, with the sha256 the Hub declares
for it (at the row's `revision=` when it names one, else main); otherwise `run_ddp.py` would download it, so the
bisect stops before anything is built. A row whose `revision=` the route would not honour (the file planned is not
that commit's) is refused. The planned model's sha256 is kept in `bisect.json`; a record that names another model
file makes its probe a skip, and a resume that would push another file is refused.

## Verdicts

| spec | good | bad |
|---|---|---|
| `text:contains=<words>` | the answer contains `<words>`, case ignored | it does not |

- The answer is the engine output after the raw log's `input_prompt:` line, log lines dropped (`INFO:`,
  `WARNING:`, absl `I0000 …`, the sampler's lines), up to `BenchmarkInfo:`. The prompt line itself is never read,
  so a prompt that holds the words (the short-chat prompt holds "on-device AI") does not make a probe good. With
  `--runs` above 1 every run must agree.
- `speed:decode<=-5%` (or `prefill`) is accepted and goes the way of the first half of this page.
- Every run must also: exit 0; carry the build's own engine (the record's `engineArtifact` is one of the build's
  two tools, its `engineVersion` matched in `android/engine-pins.json`; a label whose bytes equal an earlier
  label's is witnessed under that earlier label); and on a `backend=gpu` row show the GPU accelerator registered
  (`gpu_registry.cc … GPU accelerator(…) registered`, not "could not be loaded and registered") with every
  delegate partition at N out of N nodes. Otherwise the probe is a skip, never a bad: on 2026-09-17 a runtime and
  an accelerator from different LiteRT revisions crashed at engine creation, which is neither answer.

## Stops

| exit | when |
|---|---|
| 0 | the boundary commit is found |
| 1 | inconclusive: the boundary lies among skipped commits |
| 2 | usage: a ref, the row, the verdict or the route; a campaign dir that holds another bisect |
| 3 | an endpoint does not give its verdict (the change does not show on this device, or the endpoint cannot be judged) |
| 4 | three builds in a row failed |
| 5 | `--max-sessions` (default 10) reached before a conclusion |
| 6 | the route refused or failed (auth, quota, a unit unavailable, the model not cached as the Hub serves it): its output is in the probe's `run.log` |
| 7 | a session ran past `--session-timeout`: cancelled, or the reason says that the service did not take the cancel |

The last line of a run is `BISECT_DONE status=… first-good=…|first-bad=… sessions=… total=…s exit=…` or
`BISECT_STOP exit=… reason=…`. A rerun with the same `--campaign`, refs, row, verdict, route and runs resumes: the
judged probes stand (a higher `--max-sessions` continues a bisect that stopped at the cap; the cap counts the
campaign's sessions, those of earlier invocations included). A cloud session that was started before the search
stopped, for whatever reason, is taken up first and counted: its commit is never paid for twice. A `run_ddp.py` that
outlived its search is waited for. Only a session that was cancelled, or that the service ended in an error, is followed
by a new one, and both count. A skip from a failed build is tried again on a resume
(no device time); its earlier line stays in `bisect.json` and `BISECT.md`, marked `superseded`. `--note` on a
resume replaces the note.

## Outputs

`results/raw/<campaign>/`:

- `bisect.json`: the arguments, the row as the probes ran it, the note, the planned model's sha256, the range (both
  refs with date, subject and `LITERT_REF`, the commit count, the probe bound), every probe (sha, date, subject, label, `LITERT_REF` and `TENSORFLOW_REF` from that commit's
  `WORKSPACE`, the GPU accelerator's sha256 from the LFS pointer and from the build, build result and time,
  session id and result, verdict and reason, the answer's first 80 characters, per run the record,
  the raw log, the prompt token count, the model's sha256, the GPU lines and the witness), and the result (the boundary and its neighbour, what the boundary
  commit changes: `WORKSPACE` refs, the android `.so` files, the paths outside `prebuilt/`; sessions, builds, the
  build, session and total time).
- `BISECT.md`: the same for a reader: result, range, procedure, probe table, the boundary's change, limits.
- `ISSUE.en.md`, `ISSUE.ja.md`: issue drafts, written when the boundary is found: title, device and OS, engine
  range, the boundary commit and its change, the probe table, the build and run commands, evidence paths. No
  home path or user name. Never posted by the tool.
- `row.cells`, `.gitignore` (each probe's `ddp-raw/`, the logcats as pulled before `android/ddp/scrub.py`, and
  each execution's whole-unit `logcat.txt` stay on disk and out of git, as the DDP campaigns of 2026-10-15/16
  leave them out), `probes/<campaign>-pNN-<sha9>/` (`build.log` with the home dir as `~`, `run.log`, and the
  route's own output: `ddp/` with the request, operation, session and pulled files, `app-path-android/` with the
  records and raw logs).

The probes' records are records like any DDP campaign's: `scripts/build_summary.py` reads every
`results/raw/**/app-path*/*.json`, so a commit that adds them carries `results/summary/` rebuilt from the git index,
or the `summary-fresh` CI job fails. Their engine is a label, so they never take a standing cell
(`render_leaderboard.latest_session`).

## Limits

- **The accelerator and the runtime are one probe.** A probe is a self-consistent build, the binary and the
  `.so` set of the same commit, because the two halves cannot be separated from outside: on 2026-09-17 a runtime
  built at one LiteRT revision with the accelerator `.so` of another did not load the accelerator in either
  direction, and the accelerator's source (ML Drift) is not in the OSS tree. When the boundary commit moves
  `LITERT_REF` and the prebuilt accelerator together, the bisect ends at that commit and the issue draft says
  which of the two cannot be told.
- First-parent line only; a merge is one probe.
- A DDP device id is a pool: each session may land on another physical unit (each record names its unit's serial
  and build fingerprint), so a verdict that depends on the unit can flip between probes. The endpoints are checked
  on the route first for that reason.
- **Pin the model file when the range is old.** Without `revision=` the route pushes the Hub's main of the day
  (`model.sha256` in every record). `litert-community/Qwen3-1.7B`'s `Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm`
  changed on the Hub between the 2026-09-17 bisect (revision `73fbc3fe…`, sha256 `2eeffef7…`) and 2026-10-13
  (`79bf0667…`, `2a72330b…`): same size, 3,029 bytes apart, all in the container header (build time, uuid, the
  Jinja chat template); the model sections are byte-identical. With the newer file the two engines of the first try
  (`8cd9c91e`, and `945edf3` = the v0.17.0 build) logged `Prefill Turn 1: Processed 8 tokens` for the 19-token
  short-chat prompt: an empty user turn, the question never reached the model, and the good end answered "Sure!
  Please provide the specific problem…" (`results/raw/2026-10-18-bisect-rope-s26-ddp-m1q-36-android`, stopped at
  its endpoints, exit 3). So a bisect over an old range pins the file its verdict was set on: `--row-option
  revision=<Hub commit>` (`android/ddp/run_ddp.py` honours a row's `revision=` since 2026-10-18), and the probe
  table shows each probe's prompt token count.
- One session per probe, one probe at a time: the next commit depends on the last verdict.
- The tool reads the clone in process (refs, pack files with their v2 indexes, loose objects; no git process), so
  the dry run runs no subprocess and opens no socket (the selftest runs it with both made to fail). A clone that
  needs a newer pack format or a partial clone's promisor fetch is refused, not fetched.

## Selftest

`python3 scripts/engine_bisect_selftest.py` (CI: data pipeline, "android driver selftest" job): a temporary git
repo (packed objects with deltas, loose objects, a lightweight and an annotated tag, a merge) read against git
itself; the step choice over every boundary of 1 to 70 commits and random ranges with skips; whole bisects with a
fake build and a fake route that writes the records and raw logs of a DDP probe: the text verdict for a fix and
for a regression, build and run skips, an inconclusive boundary, each stop, a resume, the shape of `bisect.json`, `BISECT.md` and the issue
drafts; the real cloud route with a stand-in for `run_ddp.py`: a search killed while its session runs, a session over its
limit, a cancel refused, a session the service ended; and `--dry-run` with every subprocess and socket call made to fail. No device, no build, no network;
temporary dirs only.
