# Weekly Mac queue

Run `scripts/weekly_mac/stack.sh` once per day on the Mac host, independently of
the nightly `dashboard-job auto` firings. It fetches and fast-forwards a
dedicated job worktree to `origin/main`, asks the dashboard job which M4 Max
parts are pending, and adds each missing part or rung to the host's serialized
benchmark queue. It skips queued/running labels and rungs already admitted since
Monday. A whole part reserves `expected_hours × 3600 × 1.25` seconds. A rung reserves
`(expected_hours × 3600 × rung_launches / part_launches + 300) × 1.25` seconds,
rounded up. The counts omit anchors and excluded rows. Each row in turns counts twice.
If the rung lists a longer expected session, the queue reserves that time plus 25%.
Each entry requests the part's `mem_gb`, with a minimum of 24 GB.

The device's `monthly` lists are queued in the same way once no
weekly part is pending, one at a time and only between 22:00 and 06:00
(`WEEKLY_MAC_MONTHLY_HOURS=22-6`), so one run of `stack.sh` has to fall into
these hours. An entry that still waits when they are over is taken out by the
script's next run (one shortly after 06:00 keeps the day free) and is queued
again the next night; one that comes up by day all the same measures nothing. A
list or rung that cannot be queued as the schedule holds it (no hours, a file
that is not on `origin/main`) is left out with a log line and a notification;
the others are queued, and the script ends with 3. Queue entries use the
configured `WEEKLY_MAC_QUEUE_LANE` for the queue tool's `--lane` argument, kind
`bench` and memory need 24. In normal operation, the configured wait wrapper
runs planning and add commands during an idle period so they do not interfere
with benchmark timing.

The queue runs `part.sh <tag>` when its session starts. The script restores
`results/summary`, checks tracked/staged changes, refuses local commits ahead
of `origin/main`, fast-forwards, and handles earlier admitted results on disk.
An earlier uncommitted result is posted first. A held result from another
part stays for review; a queued retake of its own held part moves the result
and anchor aside. The script checks pending status again, requires at least
50 GB free on `/` (macOS `df -g` units), and runs `inputs_check.sh` against the
selected cells, including the builds of rows with `beside=`. Still inside the hold, it
runs `scripts/prefetch_models.py` for the selected cells and the schedule's
anchors, logging the file and cache-status table, including the estimated
runtime cache bytes and directory for each row. Before downloading, prefetch
requires at least 50 GB (50,000,000,000 bytes) plus the unique missing download
bytes and estimated peak runtime cache bytes on each affected volume. It groups
directories by filesystem, so downloads and temporary caches on the same
volume share one reserve. It also checks runtime cache space when all model
files are already cached or staged. The Hub cache uses `HF_HUB_CACHE` or
`HF_HOME/hub` (default `~/.cache/huggingface/hub`).

For a LiteRT-LM GPU row (including an omitted `backend=`), prefetch budgets one
model file's size for the GPU weight cache and 30% of the model file's size
(rounded up to whole bytes) per distinct model file for the program cache.
On 2026-12-21 the 15.38 GB Qwen3.8-27B bundle used 4.51 GB of program caches;
smaller bundles used a lower proportion. The matrix runner keeps the weight cache
of one row at a time: a launch that is not recorded writes it, and it goes after the
row's last launch or when the runner stops, so the estimate combines
the largest missing weight cache with all distinct models' missing retained
program caches. This assumes the normal weight-cache cleanup succeeds. Each
allowance is zero if its matching file already exists in the runner's cache
directory (`<basename>_<mtime>_<size>_mldrift_program_cache.bin` or
`<basename>_<mtime>_<size>_mldrift_weight_cache.bin`, with the model mtime in
seconds and size in bytes). The bytes already occupied are reflected in free
space. For models still to be downloaded, prefetch budgets both caches until
the model's actual cache key can be determined. With neither runtime cache
present, a 15.38 GB model needs 19.994 GB in extra runtime cache space, and ten
distinct 800 MB models need 3.2 GB. The direct LiteRT-LM VL GPU driver retains
both caches in its own directory, so both missing allowances are accumulated there.
The LiteRT-LM NPU driver's compiled Core AI cache is estimated at one model
file's size per pinned model because its SDK-generated hash is not known to
prefetch. CPU rows have no GPU cache allowance. MLX, llama.cpp, ExecuTorch and
ONNX Runtime have no comparable explicit model-sized GPU disk cache in the Mac
runners. The estimate does not quantify SDK-managed caches, CPU kernel caches,
logs or other incidental writes. Dry runs use recorded file sizes, catalog
estimates or staged file sizes and report unknown sizes when offline information
is insufficient.

## A sitting for releases

1. Set up the weekly job and its timing queue as below. Keep the same
   `quiet_lock` and queue in both checkouts if the shared firing runs elsewhere.
2. Install the pinned program in the measuring checkout. A published second
   program, as for LiteRT-LM, comes by itself: the sitting downloads it before
   its first line, and the plan keeps five minutes for it. One that is built on
   the Mac, for MLX Swift or llama.cpp, has to be there first: follow
   [the build steps](../releases/README.md). Prefetch the models of the weekly
   parts first. A missing local build or model leaves a line saying why the pair
   waits, and so does a download that failed twice the same way. It retries
   automatically after seven days or when the archive in the index changes.
   The weekly list can still run.
3. Add `"release_sitting": {"hours": 1, "a_week": 3}` to
   `devices.m4max` in `ops/dashboard-v1/schedule.json`. The key is absent
   by default. Check `./bench dashboard-job m4max --dry-run --no-retake`.
   Once the schedule and lists are on main, check
   `WEEKLY_MAC_DRY=1 bash scripts/weekly_mac/stack.sh` too.

Either the stacker or the shared firing can queue the part called `release`.
Both check the queue under the same lock. The entry is
`weekly-mac-part-release` or the shared job with `--part release`. The job
checks again at the head of the queue. It writes
`logs/dashboard-job/release-<day>-m4max.cells` with the anchor rows and
whole pairs of lines copied from the parts. LiteRT-LM, llama.cpp and MLX
Swift use this two-program run. ExecuTorch and MLX-LM keep their ordinary
weekly rows. A first pair goes ahead of open parts unless its own part is
due within a day. A sitting of second sessions alone comes after them.

Allow five minutes for anchors and a pinned row's share of its part's hours
for each turn, including the first pinned run. The extra turns also have
to fit in the part's `beside_minutes`. One sitting a day and three a week
give at most 180 planned minutes a week with these settings, and none in a
week without a release. Both ways in hold the queue for a quarter more than
the hours, here 75 minutes. A pair gets two counted sessions at most this way,
those of its part included. What is open then waits for its part, and the
morning check says so once.

In a queue that goes by numbers, `"numbers": [1, 2]` in `release_sitting`
gives an entry with a first session the number 1 and one of second sessions
alone the number 2. `"number"` in the device's `queue` is the number of the
weekly entries, from the stacker and from the shared firing. Each gets it with
the queue's `number ID N` right after `add`, which prints the ID. An entry that
misses its number stays in the queue with a line saying so.

### Rows left out

`BENCH_PREFETCH_MAX_FETCH` is the most a sitting may download, in bytes, all its files
together. `stack.sh` gives every part it queues 5000000000 (5 GB) unless the variable
is set; set it empty for no limit. A file that cannot come costs only the rows that need
it: they are left out, and the rest of the list is measured. The reasons are

| In the line | What happened |
| --- | --- |
| `over the limit of this run` | the missing files do not fit; the rows that need least are fetched first |
| `no room for it on the disk` | the download would leave less than the reserve; the row that needs most goes first |
| `the download broke off` | or took longer than 120 s and its bytes at 5 MB/s. The next try goes on where it stopped. The other files of its repo are then fetched each by itself |
| `the Hub does not answer` | for this repo. A row whose files are all here is measured without it |
| `not on the Hub as our list has it` | the repo has no such file |
| `it changed on the Hub meanwhile` | between the count and the end of the downloads |

The error itself is in the log alone. The part stops with exit 3 when an anchor or every
row lacks its files, and when the disk has no room even without a download or got full
during one. A row that
was left out is no failure: it is in `SKIPPED.txt` as `CELL_NO_FILE` and in
`SESSION.json` as `not_run`. Once all its files are here, or a sitting may fetch them
itself, `stack.sh` queues the list (a part without rungs, or the rung) once more, whole,
on a later day of the same week (`scripts/weekly_mac/once_more.py`), behind the week's
own lists: only when none of them waits, runs or failed twice that day. After Sunday the
row comes with the new week's list, that of a monthly list with the next month's. At most
two such tries a week, on two days, admitted
or not (`part.sh` writes each into `once-more.tsv` beside its log), and an admitted one
ends it. After the second one that was not admitted `left-out.log` names the rows once.
`part.sh` asks again before it measures, and stops when a file has not come after all.
An entry that still waits when a new week begins is measured as that week's own list. A
rung whose part was measured whole is not measured once more. A rung with such a row
does not count as measured.

When the post holds a whole session, including its anchor, the list gets one more try on a later day that week, behind the week's own lists.
Every hold in the post's reviews must be one that another measurement can settle, such as a change in the anchor's speed.
Moving both folders to `held/` beside the weekly log uses up that try, even if the post holds the new session too.

A row whose option the program on this Mac does not know (`program-too-old` in
`SESSION.json`) is left out too, and its rung counts as measured until a program that
knows the option is here. Then `stack.sh` queues the rung once more, whole, by the rules
above: on a later day of the same week, because a second set of runs on the first one's day would go
into the first one's folder, and behind the week's own lists. One such try is made a week,
whatever comes of it. After it the row comes with the next week's list. No monthly
list waits for it. A rung that lacks a model file too is queued once every row of it can run:
the files are here and the program knows the option.

`part.sh` adds one line per part to `left-out.log` beside its log: the files with their
reasons, the number of rows and the command that fetches them. For the morning check to
name them, add to `morning_logs` in `ops/local-paths.json` of the checkout that check
runs in:

```json
{"name": "weekly Mac", "log": "<folder of WEEKLY_MAC_LOG>/left-out.log",
 "person": {"left out": 1}, "step": "tail -5 <folder of WEEKLY_MAC_LOG>/left-out.log"}
```

A program that this checkout built itself is built again before the measurement when
the benchmark's own code or the pinned MLX has changed since (`scripts/mac_build.py renew`
compares them with the `BUILD.json` beside the program). An older program times an engine in the
older way, and its numbers would stand beside numbers of the newer one. The build takes a few
minutes of the sitting. When it fails, the part stops with exit 3 and a notification. It stops
the same way when a patch in `ios/BenchmarkApp/patches` has changed: run
`ios/BenchmarkApp/scripts/bootstrap.sh` first, then `scripts/build_yardstick_mac.sh`, for the build
applies none. The other engines stay the ones that `bootstrap.sh` fetched, and the records name
their versions. A released program (`./bench setup mac`) and one named by `YS_BIN` stay as they are.
`scripts/dashboard_job.py` asks the same before every session of the Mac, whoever starts it, and measures nothing (exit 5)
while the program stays behind. In place of a build it takes the program of another checkout of the computer (`checkouts`
in `ops/local-paths.json`) when that one holds the same code, MLX and engines as this checkout's program has to.
The second program of a pair (a line with `beside=`) has to hold the same code as the first one, so it is built again
after it. Without it the line gives no number for the new release, and every other line is measured.

After successful prefetch it runs the dashboard job once, reads the last matching row of
`logs/dashboard-job/autopilot-ledger.tsv` in the job worktree that started at
or after the measurement start timestamp, and rejects a missing row, any
`HOLD` or `FAIL` verdict, or a refused bench or page push. It fetches from
`origin` and verifies the campaign's `SESSION.json` on `origin/main`.
The measurement starts only if the timestamp can be obtained and the job log
can be opened for append.

Both wrappers copy themselves to temporary files and re-execute those copies
before changing the worktree. This keeps Bash reading a stable script even
when a fast-forward changes the original file. The copies are removed at exit.
Sibling scripts are resolved relative to the original wrapper directory.

The job retains the worktree's branch in `DASHBOARD_POST_FF_BRANCHES` for the
post's fast-forward. The dashboard's existing hold/preflight and post settings
remain in force (see [recurring job](dashboard-recurring-job-v1.md) and
[autopilot](dashboard-autopilot-v1.md)).

## Other programs beside a run

A record names the programs that were busy just before its launch. A log of the computer with
one line a second says more: what ran while the passes that count were running. The post
(`scripts/dashboard_post.py`) asks such a log through a program of yours and writes
`beside-counted.tsv` into the folder of the runs, one line for each launch that the log covers: the
seconds, and the average and the most cores that other programs kept busy. The summary then goes by these
(`beside_cores`, with `beside_read` = `counted passes`), and two engines can be put in order at a
smaller difference.

Name the program in `BENCH_BESIDE_LOG`, or as `beside_log` in `ops/local-paths.json`. It is called
with two arguments, the first and the last second (Unix time), and prints a line for each second it
knows: the second, a tab, the cores. Leave the engines and the runners themselves out of the
number. Nothing else is written down, no program's name either. Without the program, or when it fails, the
post goes on, and the look before each launch stands. `python3 scripts/beside_log.py <folder> ...`
does the same by hand, for folders whose name ends in `-mac`.

## Environment

The host needs macOS Bash, Git (including a configured `origin` and credentials
for the normal dashboard post), `jq`, Python 3, and the normal benchmark inputs
and runtimes in the job worktree. Configure the following in the calling
process; use absolute paths for host files/directories and writable log
storage. The dashboard Python and notification commands are single executable
names or paths. Queue and wait commands can also include arguments, for example
`WEEKLY_MAC_QUEUE_CMD="python3 /path/queue.py"`. Quote arguments containing
spaces within the command string. The wrapper splits it into an argument
vector using shell-style quoting without shell evaluation, expansion or
globbing.

| Variable | Required by | Meaning |
| --- | --- | --- |
| `WEEKLY_MAC_WORKTREE` | stack, part | Dedicated job checkout/worktree with `origin/main`. It needs `push_bench` true in its own `ops/autopilot/switch.local.json` (`docs/dashboard-autopilot-v1.md` §3): without it the results stay there and the next part stops at the unpushed commit. |
| `WEEKLY_MAC_LOG` | stack, part | Log file. Its parent directory must exist and be writable; it also holds `notify-fallback.txt` and `held/` retake archives. |
| `WEEKLY_MAC_PYTHON` | stack, part | Python interpreter for the dashboard job, post and model prefetch. Install `huggingface_hub` in this environment. |
| `WEEKLY_MAC_QUEUE_CMD` | stack | Command accepting `add --lane ... --label ... --hold-max ... -- <command> ...` and the existing queue arguments, and `number ID N` where the schedule gives numbers. |
| `WEEKLY_MAC_QUEUE_LANE` | stack | Value passed to the queue tool's `--lane` argument. |
| `WEEKLY_MAC_QUEUE_FILE` | stack | Readable queue JSONL: `add` records with `id`, `label` and `cmd` (the command's arguments), `state` records with `id` and `state`. The last state wins, defaulting to `queued`. A queued or running `dashboard-job m4max ... --part TAG` of the nightly job counts as this part: neither it nor its rungs are queued beside it. |
| `WEEKLY_MAC_WAIT_CMD` | stack, except dry mode | Command accepting `--max-wait 7200 --poll 30 -- <command> ...`. Wait for benchmark timing to be idle, polling every 30 seconds for up to 7200 seconds, then run the supplied argument vector and return its status. Return a nonzero status on timeout. |
| `WEEKLY_MAC_NOTIFY_CMD` | optional, stack and part | Executable accepting a single English message argument. If unset, empty or unsuccessful, append the message to `notify-fallback.txt` beside the log. |
| `BENCH_PREFETCH_MAX_FETCH` | optional, stack and part | The most a sitting may download, in bytes ("Rows left out"). `stack.sh` hands on 5000000000 when unset; `part.sh` by itself has no limit. |
| `BENCH_BESIDE_LOG` | optional, part | A program that knows what else ran on this computer, second by second ("Other programs beside a run"). |
| `LEG_MARK` | stack, part | Existing host capture-mark Python helper file used by the Mac matrix runner. |
| `PATH` | all | Include Git, `jq`, Python 3, Bash and required host tools. |
| `TMPDIR` | optional, stack and part | Temporary directory for script copies and the default LiteRT-LM cache directory (defaults to `/tmp`). Resolved to an absolute path on startup. |
| `BENCH_LITERT_CACHE_DIR` | optional, part / Mac release runner | Override the LiteRT-LM Swift runner's cache directory. Use an existing writable absolute directory on another volume to place GPU caches there. The matrix runner's weight-cache cleanup and prefetch disk check use the same directory. |
| `VL_CACHE_ROOT` | optional, part / direct VL runner | Override the direct VL driver's cache root (default `.build/vl-cache` in the checkout). |
| `LITERTLM_NPU_CACHE_DIR` | optional, part / NPU runner | Override the NPU driver's compiled cache directory (default `~/.cache/edge-llm-bench/litert-lm-npu/<pinned revision>`). |
| `ET_PYTHON` | optional | ExecuTorch interpreter (default `python3`, as in the matrix runner). |
| `BENCH_EXTRA_PINS` | optional | Beside pin registry (defaults to the job worktree's `ops/beside-pins.json` for the inputs check). |
| `WEEKLY_MAC_DRY` | optional | `1` prints the queue/measurement plan without adds, merges, summary restore, moving held results, posting or measuring. It still fetches, checks inputs for a part and appends to the log. It suppresses notifications and runs planning directly without a wait wrapper. Defaults to `0`. |
| `WEEKLY_MAC_FORCE` | optional, stack and part | `1` bypasses the part's pending check; defaults to `0`. The stack forwards it to each queued command. |
| `WEEKLY_MAC_CELLS` | optional, part | Cells file relative to the job worktree for a rung. The queue supplies it for rungs. |
| `WEEKLY_MAC_PART` | optional, part | Parent part tag of a rung. The queue supplies it so a rung can skip a completed parent. |

The stack passes the required part settings, `PATH`, the notification setting,
the absolute `TMPDIR`, `WEEKLY_MAC_FORCE`, and any configured
`ET_PYTHON`/`BENCH_EXTRA_PINS` in the queued command, so
these are available when it runs later. The host queue must retain the full argument vector and serialize
benchmark sessions. Keep the checkout containing the wrappers at a stable
path accessible to both launchd and the queue. The directory may be inside
the dedicated job worktree. Keep runtime logs and held archives outside the
worktree.

To place the regular LiteRT-LM caches on an external volume, set `TMPDIR` to
an existing writable directory on that volume before invoking the stack. It is
passed to the queued part. Alternatively, set `BENCH_LITERT_CACHE_DIR` in the
actual queued part's environment when using the Mac release runner (for example
`BENCH_LITERT_CACHE_DIR=/Volumes/BenchmarkDisk/litert-cache`). The stack does not
explicitly forward the cache-directory overrides, so ensure they are present in
the queued runner's environment if using them. The prefetch checks the selected
cache volume and the Hub volume independently when they differ.

## Install a daily LaunchAgent

Save the following text as
`$HOME/Library/LaunchAgents/com.edge-llm-bench.weekly-mac.plist`. Replace all
`REPLACE_WITH_...` values with the host's actual settings (launchd uses literal
values, so expand paths yourself). Create the log directory first. Omit the
optional notification entry if no notification executable is configured. The
example fires daily at 09:00 local time; set `Hour` and `Minute` to your preferred time.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.edge-llm-bench.weekly-mac</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>REPLACE_WITH_ABSOLUTE_CHECKOUT/scripts/weekly_mac/stack.sh</string>
  </array>
  <key>StartCalendarInterval</key>
  <!-- several firings a day: a sitting that failed is queued again the same day (twice failed today: not) -->
  <array>
    <dict><key>Hour</key><integer>9</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>13</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>REPLACE_WITH_HOST_PATH</string>
    <key>WEEKLY_MAC_WORKTREE</key><string>REPLACE_WITH_ABSOLUTE_JOB_WORKTREE</string>
    <key>WEEKLY_MAC_LOG</key><string>REPLACE_WITH_ABSOLUTE_LOG_DIRECTORY/weekly-mac.log</string>
    <key>WEEKLY_MAC_PYTHON</key><string>REPLACE_WITH_PYTHON_EXECUTABLE</string>
    <key>WEEKLY_MAC_QUEUE_CMD</key><string>REPLACE_WITH_QUEUE_COMMAND</string>
    <key>WEEKLY_MAC_QUEUE_FILE</key><string>REPLACE_WITH_QUEUE_JSONL</string>
    <key>WEEKLY_MAC_QUEUE_LANE</key><string>REPLACE_WITH_QUEUE_LANE</string>
    <key>WEEKLY_MAC_WAIT_CMD</key><string>REPLACE_WITH_WAIT_COMMAND</string>
    <key>WEEKLY_MAC_NOTIFY_CMD</key><string>REPLACE_WITH_NOTIFICATION_EXECUTABLE</string>
    <key>LEG_MARK</key><string>REPLACE_WITH_CAPTURE_MARK_HELPER</string>
  </dict>
  <key>StandardOutPath</key><string>REPLACE_WITH_ABSOLUTE_LOG_DIRECTORY/launchd.out</string>
  <key>StandardErrorPath</key><string>REPLACE_WITH_ABSOLUTE_LOG_DIRECTORY/launchd.err</string>
</dict>
</plist>
```

With the environment configured in a shell, preview first:

```bash
WEEKLY_MAC_DRY=1 bash scripts/weekly_mac/stack.sh
```

Validate and load the LaunchAgent from the logged-in user's shell:

```bash
plist="$HOME/Library/LaunchAgents/com.edge-llm-bench.weekly-mac.plist"
plutil -lint "$plist"
launchctl bootstrap "gui/$(id -u)" "$plist"
launchctl print "gui/$(id -u)/com.edge-llm-bench.weekly-mac"
```

After replacing an earlier daily job, unload its LaunchAgent so only one
stack runs. To reload this agent after editing the plist, use `launchctl bootout
"gui/$(id -u)" "$plist"` and then `bootstrap` again. Check `WEEKLY_MAC_LOG`,
the adjacent `notify-fallback.txt`, launchd's stdout/stderr and the dashboard
job logs under `logs/dashboard-job/` in the job worktree. Both wrappers exit 2
on configuration errors such as missing required environment variables,
a missing capture-mark helper file or an invalid command string. A part exits
0 on success or no pending work, 3 on a pre-check stop, 4 on an unresolved post,
or the dashboard job's nonzero status. The stack exits 3 on a queue/planning
failure and stops adding further entries. The part logs successful fallback
recording when notification delivery fails.

## Selftest

```bash
python3 scripts/weekly_mac/selftest.py
python3 scripts/prefetch_models_selftest.py
for script in scripts/weekly_mac/*.sh; do bash -n "$script" || exit; done
```

The selftest uses disposable local Git repositories, a temp schedule, fake
queue, wait, notification, dashboard and ExecuTorch commands, and fake macOS
date/disk outputs. It checks notification delivery and fallback, post
verification with an actual TSV ledger fixture, startup guards, queued
environment settings and command arguments, and re-execution through actual
fast-forwards of the scripts.
It uses `jq` when available and explicitly reports a fixture-only substitute
when absent. No device or live host queue is used.
