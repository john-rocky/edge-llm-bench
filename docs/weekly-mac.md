# Weekly Mac queue

Run `scripts/weekly_mac/stack.sh` once per day on the Mac host, independently
of the nightly `dashboard-job auto` firings. It fetches and fast-forwards a
dedicated job worktree to `origin/main`, asks the dashboard job which M4 Max
parts are pending, and adds each missing part or rung to the host's serialized
benchmark queue. It skips queued/running labels and rungs already admitted
since Monday. Whole-part holds are `expected_hours × 3600 × 1.25` seconds;
a rung's hold is `(expected_hours × 3600 × rung_lines / part_lines + 300) × 1.25`,
rounded up to a second. The line counts omit comments, blanks, anchors and
excluded lines. Queue entries use the configured `WEEKLY_MAC_QUEUE_LANE` for
the queue tool's `--lane` argument, kind `bench` and memory need 24. In normal
operation, the configured wait wrapper runs planning and add commands during
an idle period so they do not interfere with benchmark timing.

The queue runs `part.sh <tag>` when its session starts. The script restores
`results/summary`, checks tracked/staged changes, refuses local commits ahead
of `origin/main`, fast-forwards, and handles earlier admitted results on disk.
An earlier uncommitted result is posted first. A held result from another
part stays for review; a queued retake of its own held part moves the result
and anchor aside. The script checks pending status again, requires at least
50 GB free on `/` (macOS `df -g` units), and runs `inputs_check.sh` against the
selected cells, including ExecuTorch beside builds. Still inside the hold, it
runs `scripts/prefetch_models.py` for the selected cells and the schedule's
anchors, logging the file and cache-status table. The prefetch requires enough
space on the Hub cache volume to leave 50 GB free after the missing downloads.
It uses `HF_HUB_CACHE` or `HF_HOME/hub` (default `~/.cache/huggingface/hub`).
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
| `WEEKLY_MAC_WORKTREE` | stack, part | Dedicated job checkout/worktree with `origin/main`. |
| `WEEKLY_MAC_LOG` | stack, part | Log file. Its parent directory must exist and be writable; it also holds `notify-fallback.txt` and `held/` retake archives. |
| `WEEKLY_MAC_PYTHON` | stack, part | Python interpreter for the dashboard job, post and model prefetch. Install `huggingface_hub` in this environment. |
| `WEEKLY_MAC_QUEUE_CMD` | stack | Command accepting `add --lane ... --label ... --hold-max ... -- <command> ...` and the existing queue arguments. |
| `WEEKLY_MAC_QUEUE_LANE` | stack | Value passed to the queue tool's `--lane` argument. |
| `WEEKLY_MAC_QUEUE_FILE` | stack | Readable queue JSONL: `add` records with `id` and `label`, `state` records with `id` and `state`. The last state wins, defaulting to `queued`. |
| `WEEKLY_MAC_WAIT_CMD` | stack, except dry mode | Command accepting `--max-wait 7200 --poll 30 -- <command> ...`. Wait for benchmark timing to be idle, polling every 30 seconds for up to 7200 seconds, then run the supplied argument vector and return its status. Return a nonzero status on timeout. |
| `WEEKLY_MAC_NOTIFY_CMD` | optional, stack and part | Executable accepting a single English message argument. If unset, empty or unsuccessful, append the message to `notify-fallback.txt` beside the log. |
| `LEG_MARK` | stack, part | Existing host capture-mark Python helper file used by the Mac matrix runner. |
| `PATH` | all | Include Git, `jq`, Python 3, Bash and required host tools. |
| `TMPDIR` | optional, stack and part | Temporary directory for script copies (defaults to `/tmp`). Resolved to an absolute path on startup. |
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
