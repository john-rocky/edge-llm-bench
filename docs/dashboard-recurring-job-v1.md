# Dashboard v1 as a recurring job — cadence, device choice, rerun rules

This page is for the people who run this repository's nightly measurements. To measure your own device, start at the
[README](../README.md).

Status: design + implemented job unit (2026-09-07); first end-to-end run on
the Galaxy S26 2026-09-08 (campaigns `2026-09-08-dashboard-v1-s26-*`); the
Core AI arm joined the cells file the same day (§8). The
scheduler is **enabled on the bench host since 2026-09-08**:
`~/Library/LaunchAgents/com.edge-llm-bench.dashboard-v1.plist`, rendered from
`ops/dashboard-v1/com.edge-llm-bench.dashboard-v1.plist.template`; disable
with `launchctl bootout gui/$(id -u)/com.edge-llm-bench.dashboard-v1`. Since
the evening of 2026-09-08 the agent fires `auto` at 02:00 and 05:30 every
night and `auto` takes the first free device that has not been measured this
week (§3) instead of the weekday's fixed device. Every sitting can also be run
by hand with the same command the agent uses.

Companion pages: the cell set and its open questions
(`docs/dashboard-cells-v1.md`), the measurement rules
(`methodology/fairness-rules.md`), the design notes this replaces
(`methodology/continuous-benchmarking-proposal.md` §1–2), the operating
limits the first pass taught (`docs/OPERATIONS.md`, "Known limits").

```bash
./bench dashboard-job auto [--dry-run]            # the pending device whose last admitted session is oldest (§3)
./bench dashboard-job <m4max|s26|pixel8a|pixel11pro|iphone17pro|iphone18pro> [--dry-run] [--once] [--no-post]   # that device, whatever the week
./bench dashboard                       # re-render DASHBOARD.md (local) any time: every list of the schedule; --cells FILE for one list
```

## 1. What one sitting does

One invocation of `scripts/dashboard_job.py` is one device, one sitting. It
does what the operator did by hand on 2026-09-05, in the same order, and
stops where a human is needed:

| step | what | on failure |
|---|---|---|
| choose (`auto` only) | the device to measure at this firing (§3): pending this week, attached, unheld, inside its window; oldest last-admitted first | a candidate whose preflight says busy or not ready is passed over for the next; every pending device busy → poll and choose again; nothing pending → exit 0 |
| preflight | device attached (adb / devicectl), iPhone unlocked (`devicectl device info lockState`), no hold of another process with a live pid, no foreign `litert_lm*`/`llama*`/`ortgenai_run`/`model_benchmark` process on the phone, campaign lock free, no CPU-frequency cap (charge/thermal throttle), host runner idle (a `run_campaign.py` / `run_cell.py` driver on the host counts as this phone's unless it names another phone: `run_cell.py --serial` in argv, a campaign driver's `BENCH_ANDROID_SERIAL` in its environment), Mac heavy-pipeline guard, `bench doctor --platform mac`, a Mac program that holds this checkout's code (`docs/weekly-mac.md`); free space on `/data`; on a phone, the side builds the cells files launch (rows with `engine-build=<tag>`: the tool under `engines/<tag>/`, `android/README.md` "Side builds"); the flat build's `llama-server`, which the anchor and the text rows of llama.cpp run in | busy → exit 3 and poll; not ready → exit 5, human; the rows whose side build, or whose tool in it, is missing are left out by themselves and the rest runs (exit 5 when no file is left, §5, or when the flat `llama-server` is missing) |
| hold | take the phone's hold file (`hold` in `schedule.json`, through `hold_cli.py acquire`, owner pid = the job); from then on the hold also says when the sitting expects to release it, rewritten as the sitting moves (`expected_release`, §10) | refused → busy |
| reboot (opt-in) | on a phone whose entry carries `reboot_before`: when uptime exceeds `uptime_hours`, `adb reboot`, wait for `sys.boot_completed`, settle `settle_seconds`, `am kill-all`; uptime / MemAvailable / swap in use logged before and after (§3, reboot settings) | not booted within `boot_timeout_seconds`, or the model directory unreadable (first unlock pending) → exit 5 |
| phase A | `./bench matrix matrices/anchors.cells --platform P --campaign <base>-anchor` | timeout → exit 6 |
| admission | the fresh primary anchor against the newest **admitted** session's anchor on the same device and the same engine build (§4) | not admitted → exit 4, retried once after a cooldown |
| phase B | `./bench matrix matrices/dashboard-text-v1.cells --platform P --campaign <base>` — or one run per storage half on a phone whose free space is below the whole set (§3) — then the device's extra files, one session each (§3, "Per-device extra files") | runner exit codes are recorded, never fatal: failed cells stay (`FAILURES.txt`) |
| close | `SESSION.json` in every campaign dir it created, hold released, one line in `logs/dashboard-job/ledger.tsv`; then, for a phone (§14; for the Mac before it gives its window back), the summary, `LEADERBOARD.md` and `DASHBOARD.md` | — |
| post (exit 0 only) | after the ledger line, outside the hold: `scripts/dashboard_post.py <the dirs with SESSION.json>` (`docs/dashboard-autopilot-v1.md`) — session checker, local commit of the dirs + `results/summary` rebuilt from the git index, the dashboard page and its checks, push / publish behind the switch | held or failed → `REVIEW.md` in the dirs, a line in `logs/dashboard-job/autopilot-ledger.tsv`; the sitting's exit code and ledger line stand |

Campaign names follow the first pass: `<date>-dashboard-v1-<device>[-<half>]-<platform>`
plus `<date>-dashboard-v1-<device>-anchor-<platform>` for the admission probe.
The anchor probe is its own short campaign on purpose: it costs one anchor
capture (a few minutes) and lets a contended or hot sitting be refused before
it spends two to four hours of device time producing rows that would have to
be thrown out.

The job never edits a cells file and never deletes a raw record. Since
2026-10-18 a sitting that exits 0 is committed by the post step
(`scripts/dashboard_post.py`, `docs/dashboard-autopilot-v1.md`) when every one
of its campaign dirs passes the session checker: one local commit of those dirs
and `results/summary` rebuilt from the git index, by path (other staged
and untracked files stay as they are). Pushing the bench, pushing the dashboard
page and publishing it are off until the checkout's own
`ops/autopilot/switch.local.json` turns them on (`docs/dashboard-autopilot-v1.md`
§3; the page is published only after every page check passed; with the bench push on, `main` is first fast-forwarded to
`origin/main` when it is only behind, `docs/dashboard-autopilot-v1.md` §2). A
person is needed for a HOLD or a FAIL (the reasons are in each dir's
`REVIEW.md`) and for the switch. The only destructive step is the storage rotation on a phone
(§3): pushed model copies are deleted between halves, together with their
engine caches and `firstEver` markers, and the host Hugging Face cache
re-pushes them next time.

## 2. Cadence

Default: **one full pass per device per week, taken by whichever device is
free first**: launchd fires `./bench dashboard-job auto` every night at 02:00
and 05:30, and each firing measures at most one device that has no admitted
session since Monday 00:00 local. Plus **a release-triggered pass** when an
engine pin is bumped.

Why first-free instead of a fixed weekday per device (the design until
2026-09-08): a device that was unplugged, held by another process, throttled
or locked on its weekday lost its whole week, and a device that was free on
Monday waited for Wednesday. With two firings a night every pending device
is tried again the next night, the week's order is whatever the devices
allow, and the ledger says which device ran when. What the weekday map
bought — one device per morning to review — is kept: one device per firing,
and a long phone sitting started at 02:00 absorbs the 05:30 firing (launchd
does not start a second instance while one runs). Since 2026-12-23 each
phone has its own firing and the phones sit side by side (§12).

Why weekly and not nightly:

- Freshness is the only thing cadence buys. A cell's number is always "the
  latest admitted session" (`render_leaderboard.arm_row`); sessions are never
  pooled, so running more often does not make a number more accurate, it
  makes it newer. Devices drift 16–25% between sittings, and every session
  carries its own anchor, so a weekly point per device is a usable drift
  series while a nightly one would mostly be a thermal-state series.
- A full pass occupies the host and the phone. Keep the USB cable connected, the phone
  unlocked, the iPhone's screen on (an Android phone's screen may be on or
  off; the runner reads and stamps it per launch); the phones are shared with
  other processes on this host; and
  every session produces a campaign dir somebody reviews and commits with a
  message that carries no cross-runtime ordering. One device per firing is
  a review load a person actually does.
- Upstream moves at roughly that rate. LiteRT-LM tags have arrived two to
  three weeks apart; a pin bump is a decision (`./bench release-watch`
  informs, a person decides), and the bumped arm gets its own
  release-triggered pass regardless of the weekly slot.

Release-triggered pass: after a pin bump and rebuild (OPERATIONS runbook
"an engine shipped a release"), run `./bench regress
matrices/dashboard-text-v1.cells --engine <runtime> --baseline
campaign:<previous admitted campaign of that device>` per device. It says what
changed by the rule of `./bench digest`. The weekly slot that follows becomes the
first ordinary session on the new pin.

The 2026-10-15 Android LiteRT-LM bump (v0.16.0 → v0.18.0, `android/engine-pins.json`
`android_pins`): on the Galaxy S26 the Gemma 4 E2B GPU protocol cell read 25.9 tok/s decode at
1024 / 256 on v0.16.0, while 0.18-era builds read 44–47 on the same phone and file
(`results/raw/2026-10-11-s26-gallery-vs-binary`). Its pass runs the weekly set's LiteRT-LM rows
(and the Gemma 4 E2B protocol rows) as slot cells files, `matrices/dashboard-0180-<device>-<slot>.cells`:
the session anchor row plus one or two rows byte-identical to their weekly source, each slot
estimated at 45 minutes or less from the previous weekly sitting's launch times. A keeper queues
for the phone and takes its hold, then runs
`python3 scripts/dashboard_job.py <device> --cells <slot file> --suffix 0180-<slot> --once --hold-held-by <keeper pid>`
inside it and releases the hold when the job ends, so every slot is an ordinary sitting:
preflight, the anchors phase, admission exactly as in the weekly job, SESSION.json and a ledger
line. The weekly sittings that follow run on the new pin. v0.18.0's `litert_lm_advanced_main`
prints `BenchmarkInfo:` on a glog line and an aggregated block (`Aggregated BenchmarkInfo`, the
median over the iterations) after the iterations; `android/bench/parsers.py` reads both forms
since 2026-10-15 and never takes a value from the aggregated block.

The 2026-10-19 llama.cpp bump (b8999 → b11721: the comparison arms are measured
on their current release too) takes the same route with one cells file per platform,
`matrices/dashboard-llama-b11721-{mac,ios,android}.cells` (the session anchor row and the weekly set's ten
llama.cpp rows, byte-identical; the Pixel 8a skips the four 4B-class rows by their exclude-on), one
`dashboard_job.py <device> --cells <file> --suffix llama-b11721 --once` sitting per device. On Android the
session anchor is itself a llama.cpp row, so each phone's first sitting on b11721 is the build's first
session there (§4: no same-build reference; a hot start is refused).

In the October ONNX Runtime GenAI checks outside the weekly schedule, each slot used one anchor and one or two test rows.
The anchor came from the first Android row of `matrices/dashboard-ortgenai-v1-android-ort.cells` for that release.
The test rows came from `matrices/dashboard-ortgenai-v1.cells`. Allow at most 45 minutes per hold.
The keeper queues first (`queue_cli.py enqueue`, then `wait`), takes the hold, pushes
the arm's runtime directory when the arm needs one, and runs
`BENCH_SITTING=1 python3 scripts/dashboard_job.py <device> --cells <slot file> --suffix <name>-<slot> --once --hold-held-by <keeper pid>`
inside the hold; it releases the hold when the job ends and removes what it pushed. The job does
not set `BENCH_SITTING` itself; with it set, `run_cell` checks every launch against `android_pins`
and stops a build that is not the pin (`PIN MISMATCH before launch`). The job's `reboot_before`
runs as in a weekly sitting. Before it queues, the keeper reads the CPU clock ceilings only to log
them: on a phone that runs use back to back, that reading is often another run's load,
so a keeper that waits there for full clocks stays out of line. It waits inside
the hold instead: idle, one read a minute for up to 10 minutes against the cpu-cap-rule's 15 %
line, then it releases, waits 15 minutes and queues again.
The job's own preflight line (a ceiling under 0.6 × the
hardware maximum: busy, exit 3 under `--once`) still applies, and the preflight reads a host
`run_campaign.py` as a driver on this phone unless it names another one (`--serial` in
`run_cell.py`'s argv, or `BENCH_ANDROID_SERIAL` in the driver's environment, read since
2026-10-15): a by-hand driver without the variable makes every phone busy. A driver is a process that
runs the script (`scripts/running_script.py`); one that only names it in its command line, such as an
ssh client, does not count.

A bundle replacement is re-measured the same way (2026-10-19): when a page row's file changes with no
engine bump, the moved rows run as cells files of the session anchor row and those rows byte for byte,
each an ordinary sitting through `scripts/dashboard_job.py <device> --cells <file> --suffix <name> --once`.
The Qwen3 0.6B LiteRT-LM rows that left `qwen3_0_6b_mixed_int4.litertlm` (its template drops the user
turn on LiteRT-LM v0.18.0, google-ai-edge/LiteRT-LM#3688) for `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`
run as `matrices/dashboard-q06-dynamic-android.cells` (Galaxy S26, Pixel 8a) and
`matrices/dashboard-q06-dynamic-ios.cells` (iPhone), `--suffix q06-dynamic`; the rows, the anchors and
the DDP slot's growth (16 jobs in 2 sessions to 20 in 3) are in docs/dashboard-cells-v1.md "Qwen3 0.6B
LiteRT-LM file (2026-10-19)".

Host-only checks (no device): `./bench release-watch` is already a one-shot
command; an artifact-identity watch (sha256
of the pinned files on the Hub, to see a hash change even
when the numbers look stable) is a follow-up, not built here.

Not in v1, deliberately: a nightly anchor-only heartbeat. It needs the
phones attached and unlocked every night for a drift point the weekly
session already provides; add it when the table needs a denser drift
series, not before.

## 3. Which device a firing measures

Firing times are in `ops/dashboard-v1/schedule.json` (`slots`: 02:00 and
05:30 local, both `auto`); the launchd template fires the same times. The
devices and their per-device conditions are `devices` in the same file.
`auto` (`resolve_device` in `scripts/dashboard_job.py`) decides in this order:

1. **Pending this week.** A device is pending when it has no admitted
   dashboard session since Monday 00:00 local. An admitted dashboard session
   is a `-dashboard-v1-` campaign that is not the anchor probe, with rows on
   the device's identifier in `results/summary/device-runs.csv`, whose
   `SESSION.json` does not say `admitted: false` (absent = admitted, as the
   renderer reads it); its time is its last record's. So a hand-run first
   pass counts, a refused sitting does not, an anchor probe alone does not,
   and a timed-out sitting whose anchor was admitted does (its captured
   cells stand, §5). A device whose set is in parts (the Mac since
   2026-10-28 and the iPhone 18 Pro since 2026-11-04, "The Mac set in two
   parts" and "The iPhone 18 Pro set in two parts" below) is pending while one
   of its parts has no such session.
2. **Available now.** Attached (adb state `device`; `devicectl` lists the
   iPhone as available), no hold of another process with a live pid (the same files
   preflight checks), and per device: the Mac only while no capture and no
   heavy export pipeline runs (the runner's own guard, replicated); the
   iPhone only inside `auto_window` (05:00–08:00 local, so only the 05:30
   firing) and only after `auto_idle_hours` (4) since its last record from
   the phone in the accumulation layer — the all-nominal sittings so far
   came after that much idle. Use of the phone by another process that leaves
   no record here is invisible beyond its hold file. An entry with
   `auto: false` is never a candidate (its report line reads `by-hand`): it
   is measured only by `./bench dashboard-job <key>`, by hand. The iPhone 17
   Pro is that entry since 2026-10-18 (the bench iPhone is the 18 Pro).
   With `own_rounds: true` beside it the machine runs rounds of its own, such
   as `./bench cloud-week` on a second Mac, whose finished folders
   `scripts/mac_week_import.py` brings in: it then counts among the machines
   that are measured regularly.
3. **Oldest first.** Among the available pending devices, the one whose last
   admitted session is oldest; a device never measured is oldest of all;
   ties fall to `schedule.json` order (m4max, s26, pixel8a, iphone18pro;
   iphone17pro is `auto: false`). Two iPhone entries pending in the same 05:30
   window would be two candidates of one firing: one is chosen, and the other
   waits for a later 05:30 — a firing measures one device, and a second iPhone
   sitting beside a running one is refused at preflight (`bench_matrix_iphone`
   running = busy).

A pending retake (stage 3a, `docs/dashboard-autopilot-v1.md` §8: a red point of
the dashboard page's regression rule that the post step found in a sitting, queued in
`logs/dashboard-job/retakes.json`) changes two of these steps: a device whose
weekly set is done is a candidate again while a retake of it is pending (that
firing runs the retake only), and among the available devices those with a
pending retake go first, then the oldest. A retake sitting is not a weekly
session: its `SESSION.json` names its retakes, and step 1 skips it (a by-hand
`--suffix -retake` sitting has no such field and counts as before). Whichever
way a device is chosen, by `auto` or by its key, its pending retakes run as one
sitting of their own before its weekly set (`--cells` and `--no-retake` take
none).

A lab unit on Google's Developer Device Platform (`schedule.json` platform `ddp`,
the entry `s26-ddp` since 2026-10-18, `docs/dashboard-autopilot-v1.md` §9) is no
candidate of these steps (its report line reads `ddp`): it uses no device of
this host, so after the firing's attached sitting (or at a firing with nothing
chosen) the job runs its sitting when it is due: `ddp_weekly` true in the
checkout's switches (off as committed) and no admitted session of the unit in the last
`interval_days` (6) — a rolling window, not the Monday week above.

The chosen device then runs the full preflight (§1). Busy there (a driver,
the campaign lock, a foreign engine process, a frequency cap) passes it over
for the next candidate and reconsiders it at the next poll; not ready
(unauthorized, locked, no app, doctor FAIL) passes it over for the firing.
When every pending device is busy the firing waits `retry.busy_poll_minutes`
(15) and chooses again, for at most `retry.busy_window_minutes` (120). A
firing with nothing pending — every device measured this week, or only the
iPhone pending outside its window — exits 0 and leaves no ledger line; a
firing whose pending devices are all held or detached leaves one under
device `auto` (BUSY / DEVICE with the reasons), which shows
what to plug in. One device per firing (since 2026-12-23 each phone has its
own firing, §12); one sitting per device
(`logs/dashboard-job/.job.lock.<device>` — a second run on a device that is
being measured exits 3 at once, while sittings on different devices run side
by side; `auto` holds `.choose.lock` for the seconds of its choice so two
autos never pick the same device). Until 2026-09-08 the lock was one per
host, which serialized independent devices for no measurement reason: a
phone sitting is adb traffic on the host while the Mac measures itself. What
two concurrent sittings share is only the derived files they regenerate after
their close (`results/summary/*`, `DASHBOARD.md`), and those are written
atomically (temp file + rename) and rebuilt from raw, so the last writer wins
without a torn file. `./bench dashboard-job auto --dry-run` prints the
decision with every device's state and the chosen device's plan.

The per-device conditions and cost, from the first pass (local time is the
bench host's):

| device | when it is a candidate | first-pass wall time | preconditions the job checks | sharing |
|---|---|---|---|---|
| Mac Studio (M4 Max) | any firing with no export pipeline running (the runner refuses while one runs; the job passes the Mac over until it is quiet); since 2026-11-10 also not while the USB HDD that holds model files of the sitting carries 3 or more data streams (`hdd_gate`: the hub-cache files the cells read that resolve to that disk; Busy, and not ready while the HDD is gone) | 1 h 13 min (15 cells × 4 runs, 1 gate retry); v2 set 1 h 04 min (18 cells × 4 runs, 1 gate retry, 2026-09-08) | `bench doctor --platform mac` green, no yardstick running; Core AI bundles staged (advisory, `doctor` warns) | none (host); side by side with a phone sitting since 2026-09-08 (§3) |
| Galaxy S26 | any firing; USB, screen on or off (read and stamped per launch), unmasked (`BENCH_CPU_MASK=`) | 3 h 23 min (15 cells × 3 runs, one session) | attached, campaign lock free, no foreign engine process, no frequency cap, ≥28 GB free or it falls back to halves | hold `.device_hold` |
| iPhone 17 Pro | never by `auto` (`auto: false` since 2026-10-18); by hand, `./bench dashboard-job iphone17pro` — plugged, unlocked (Auto-Lock Never), one hold at a time | 1 h 53 min for 12 cells with every cell HOT-retried; about 25 min more for the E4B cells | attached, `lockState` unlocked, app installed, no `bench_matrix_iphone` running | hold `.iphone_hold` (+ `.device_hold.iphone`) |
| iPhone 18 Pro (entry since 2026-10-06; the bench iPhone, kept on USB) | the 05:30 firing only (`auto_window` 05:00–08:00), after ≥4 h without a record; unlocked (Auto-Lock Never); since 2026-11-04 one part of its set per firing, given back by 08:00 (`release_by`, §11) | the whole set 4.1 h (2026-11-04) and 4.7 h (2026-10-29), its runs in the job logs; since 2026-11-04 two parts of about 2.2 and 2.0 h ("The iPhone 18 Pro set in two parts", below) | attached, `lockState` unlocked, app installed, no `bench_matrix_iphone` running; `udid` is the UDID `devicectl list devices` prints | its `hold` in `schedule.json` + the iPhone 17 Pro's two names |
| Galaxy S26 lab unit on the Developer Device Platform (`s26-ddp`, pool m1q-36 of SM-S942U1, since 2026-10-18) | never the firing's device: after its attached sitting (or a firing with none), while `ddp_weekly` is true in the checkout's `ops/autopilot/switch.local.json`, at most once in `interval_days` (6) | 2026-10-16 by hand: 12 of its 16 jobs in 151 device-min, 92 min wall in three streams; first job sitting 2026-10-18: 42.9 min, 2 sessions (15.3 + 25.2 min), 193.0 device-min | doctor.py `check_ddp` (gcloud signed in, huggingface_hub, the pinned engine files); the plan's Device Run sessions within `ddp_max_sessions`; no phone of this host listed or touched | none on the host |

The Mac sitting holds the machine's measurement window for its whole length (2026-10-19): it flocks the lock
`schedule.json` names in `quiet_lock` and writes the `timing` label every other
heavy job on this host waits on; a lock another process holds is busy (exit 3, the auto firing polls).
Before that the runner's name-based guard only refused to start, and an export ran on top of a
sitting on 2026-10-19 12:39.

Bench work goes last (in the job since 2026-10-28): a free window that any other job wants is busy
the same way. With the flock taken, before writing its label, the sitting counts the jobs `quiet_rank.py` counts for
a window: a window waiter registered in `<lock>.waiters/<pid>` (`quiet_hold.py`), a job registered in
`<lock>.yield_waiters/<pid>` while it waits for a build slot, and the job a held `<lock>.yield_slots/<i>` names
(a build or export that runs outside the windows and stops while one is open). A
registration counts while its process lives, is not stopped, and started before the file was written. Every
such job counts. Any
one, and it lets the lock go untouched (its line, and the mtime the build gap reads). A
firing whose jobs want the window past its busy window (`retry.busy_window_minutes`) leaves the Mac to the next one.

On the Galaxy S26, the Pixel 8a and the Pixel 11 Pro the job installs nothing on the phone: the flat engine build in
`/data/local/tmp/llmbench` is replaced by hand with `android/scripts/deploy_litert_lm_android.sh`,
which also resets the engine caches and markers.

For a campaign's wall time, compare the first and last records in `results/summary/device-runs.csv`.
Allow for initial pushes and cooldowns. If a job still holds the phone at the next firing,
read the job log before planning another set of runs.

For the short-chat and 1024 / 256 cells together, use the following estimates for
sitting length, hours (`docs/dashboard-cells-v1.md`, "Second task in the
weekly set", has the derivation): Mac Studio 3.8 (the added 51 minutes of
the 1K task measured; +1.0 for the ExecuTorch rows since 2026-10-08, "ExecuTorch
arm in the weekly set, Mac leg"; +0.6 for the ONNX Runtime rows since 2026-10-09, "ONNX Runtime
GenAI arm in the weekly set"), Galaxy S26 10.3 in three halves plus the ONNX Runtime session and,
since 2026-10-09, the NPU / GPU session (+2.1, "NPU and Android GPU rows in the weekly set";
11.5 with a gate retry per session),
iPhone 4.8 with every
cell HOT-retried (the iPhone 18 Pro 5.8 since 2026-10-09: +1.0 for the ONNX Runtime
rows, "ONNX Runtime GenAI arm in the weekly set"). `schedule.json` carries them as `expected_hours`, and
`timeout_hours` = 1.5 × the estimate — for a phone in storage halves, 1.5 ×
its longest half times three, because the job gives each half an equal share
of the timeout; an extra file's session (below) runs under its own
`timeout_hours` instead (S26: ONNX Runtime 1, NPU / GPU 4). The evening step
names a list whose limit is less than 1.15 × its length. The Mac's 3.8 was the whole set
as one sitting; since 2026-10-28 the set is two sittings, part b 3.1 and part a 2.5, each under
the 5 h timeout ("The Mac set in two parts", below). The iPhone 18 Pro's whole set ran 4.1 h on
2026-11-04 and 4.7 h on 2026-10-29; since 2026-11-04 it is two sittings, part b 2.2 and part a 2.0,
each given back by 08:00 ("The iPhone 18 Pro set in two parts", below).

The jobs on this host do not all use one name for a phone's hold file
(iPhone 17 Pro `.iphone_hold` and `.device_hold.iphone`, Pixel 8a
`.device_hold.pixel8a` / `.device_hold.<serial>`), so each device checks every
name in use (`hold_also_check`). The iPhone 18 Pro's lockfile is written
by other processes with noclobber, as a JSON line with a keeper pid or as a plain text
line; the job reads a text line as an unowned hold and passes the phone over,
and it takes the hold (a JSON line, through `hold_cli.py`) only after
preflight found the file absent or its pid dead. That JSON line says
`"device": "S26"`: `hold_cli.py` labels a hold by its file name, and
`.device_hold` is the S26's original name — the path is what arbitrates. The Pixel 8a no longer checks the S26's
`.device_hold` (dropped 2026-09-08): one Pixel gate script used that name and
made the Pixel report busy whenever the S26 was in use; a Pixel gate script
that takes only the S26's name is now caught by the foreign-engine-process
check on the phone, not by the hold. The host-driver check had the same
shape on 2026-10-15: the job's own S26 sitting made the Pixel 8a report busy
for the whole sitting, because a `run_campaign.py` driver names its phone
only in its environment (the `bench` wrapper hands it `BENCH_ANDROID_SERIAL`
and `CAMPAIGN` there, not in argv). The preflight now reads that one
variable out of the driver's environment (`ps -E` on macOS, `/proc/<pid>/environ` on Linux; nothing else of it is
kept or logged), so the job's sittings on two phones run side by side; a
driver that names no phone either way still counts as busy.

Storage on phones is the binding constraint, not memory. The whole Android
set needs about 28 GB on the device (models plus LiteRT's XNNPACK/ML Drift
caches beside each bundle). The job compares free space with
`storage_gb_full` and, when short, runs the split files
one after another. In the standing week all three phones run `t`, `qwen06` and
`qwen17`. The S26 and Pixel 11 Pro also run `e2b` and the two Qwen3 4B parts
(`qwen4b-short` and `qwen4b-long`). Only the S26 runs `b2` (Gemma 4 E4B).
Each part has the session anchor. The job checks that each CPU row from the
device's `in_parts` lists appears in exactly one part. The two small Qwen3
parts include ExecuTorch and ONNX Runtime GenAI on all three phones. In
`qwen06`, llama.cpp short chat is the anchor and runs before ExecuTorch.
A manual Android run of the whole set in one piece has no ExecuTorch or
ONNX Runtime GenAI rows. Before each part whose floor
(`min_free_gb`, for these parts counted from their files and caches until a
log has the footprint) is not met it
deletes the *other* halves' pushed copies — models, the caches that share
their prefix, and their `firstEver` markers — never this half's own and
never a raw record (which copies may go and when, since 2026-12-23: §13).
Under `for_now` (§15) only the S26 runs `a` and `b1`. Both Pixels skip `a1` and `a2`
while the temporary lists run, and the Pixel 11 Pro skips `b1` too. The
job log carries, per half, the free space before and
after it ran and the on-device footprint of its copies with their caches;
that footprint is the measured floor.

An entry may carry `reboot_before`. Leave it unset if a person has to unlock the phone after reboot for the runner to read its files. After the hold
is taken and before the anchor probe, a phone past the uptime limit is
rebooted, waited for, settled, and its background apps dropped, with the
memory figures logged before and after so every sitting adds a data point.
A dry run only reports. No phone in the current schedule opts into automatic reboot.
The driver now also drops an artifact's markers on any
real re-push, because a marker that outlives its cache turns the next run 1
into an unlabelled cache build that would pool as speed (selftest campaign B2). The iPhone’s storage is read the evening before and at
the start of a sitting (§17).

The iPhone is the device that stays half manual: a headless launch needs
the phone unlocked, and an unlocked phone left overnight is either charging
(then it reports "fair" in a warm room and is admitted only through the
anchor rule, §4) or draining. The job passes over a locked phone (not ready)
and the ledger shows it; unlock it for the next 05:30 firing or run it by hand.

The iPhone 18 Pro's app is a pin. The job installs nothing: a sitting measures whatever
build of `com.example.CoreMLLLMChat` is on the phone, and every record stamps that build's
engines (`engineVersion`). The pin is kept on the bench host in the main checkout at
`.build/dd-ios-pin/BenchmarkApp.app`, next to `PIN.txt`: the main binary's sha256 on its first
line, then where the build came from and when it went onto the phone. Both are replaced
whenever a new build is installed. The pin of 2026-10-19 is a Release build from the side
tree `.build/dd-ios-0180-18pro/src` with LiteRT-LM v0.18.0 and llama.cpp b11721, signed with the
team profile of `com.example.CoreMLLLMChat` and its increased-memory-limit and
extended-virtual-addressing entitlements. Another app installed
under this bundle id shares the bench's data container (`Documents/`: models, results,
side-loaded files; `Library/Caches/`: the Hub cache, ONNX Runtime GenAI's cache; `tmp/`:
LiteRT-LM's cache). Such a job takes
the iPhone hold through the queue, removes only the files it added, and puts the pin back
without uninstalling (an uninstall deletes the container's models). It checks the main binary
against `PIN.txt` before the install, and makes one throwaway launch after it: the first launch
after an install is killed by the scene-create watchdog.

From 2026-10-09 the pin was a Release build of bench `50ab482` (main binary sha256
`042df03a…`) with LiteRT-LM v0.16.0, llama.cpp b8999 and the ONNX Runtime GenAI 0.17.0
XCFramework. Its check on the phone
(`results/raw/2026-10-09-iphone18pro-pin-check-ios`, NOTES.md) found the two session anchors
within 1 % of the 2026-10-08 anchors, and one ONNX Runtime GenAI launch. The Core AI stock
bundles on the phone (Gemma 4 E2B, E4B) loaded neither with it nor with the build the Core AI
arm had measured them with: the app's specialization cache pointed at compiled Neural Engine
programs the phone no longer had (`No model at modelFilePath … existsInCache=0` in the device log).
The phone's first LiteRT-LM v0.18.0 records are from 2026-10-17.

What the job does about a device it cannot attach: the Galaxy S26
must be attached by a person — while it is not, every firing reports it not
ready and measures the other pending devices; it is measured the first night
it is attached and free.

### Per-device extra files (2026-10-09)

A device entry may carry `extra_cells`: cells files measured on that device only (an arm that
is valid on one phone and not another). After the set — the whole file or the storage halves —
the job runs each as its own session, campaign `<base>-<tag>` with the tag the entry's `tag`, else
taken from the file name as for a half, under its own `timeout_hours` (default 1) and `min_free_gb`; the file starts with the
platform's session anchor row (as every half does), because §4 re-judges each payload session by the anchor
records inside its own campaign and a session without them is anchor-short, not admitted, and retried (in halves mode
the other halves' pushed copies are rotated out first, as between halves). An explicit `--cells`
retake never fans out into them. First use: the ONNX Runtime GenAI short-chat cells on the
Galaxy S26 (`docs/dashboard-cells-v1.md`, "ONNX Runtime GenAI arm in the weekly set").

The same-bits lists include 1,024 / 256 rows. To fit the available time and storage,
the lists are split into sessions (`-tracked1` and so on) before the job runs.
`part_gb` in `models/tracked-models.json`, where set, limits the files in each part (see `docs/model-list.md`).
A new or changed part gets its `expected_hours` from the planning times in `scripts/testdata/phone-week.json`.
Count two launches per llama-bench run.

The 1,024 / 256 protocol task, 1,024 tokens in and 256 out with each runtime's own benchmark and warm runs, is in every week since
2026-12-23. In the standing week the Android extras include `native-e2b`, `native-t` and
`native-a-cpu` on all three phones. The Pixel 8a runs Gemma 4 E2B on the CPU alone.
The S26 and Pixel 11 Pro add `native-b1`, the S26 alone `native-b2`.
Under `for_now` the S26 keeps `native-a-cpu` and `native-b2`, both Pixels keep
`native-t` and the Pixel 8a keeps `native-e2b`. All three have a separate ExecuTorch
list then. Only the S26 and Pixel 11 Pro run the separate ONNX Runtime GenAI list.
In the standing week the engines' rows run in the parts of the set (§3).
On the S26 the lists for the NPU and Adreno
(`-npu`, `-npu1k-<model>`) and `-stress` stand last: their files are small and in several of them the same, so on Saturday evening they
find room beside the night's own, and Sunday by day runs them. The iPhone
18 Pro takes it, for the files the tracked list does not carry, as one more part (`native`, before `k`). By the estimates
in `schedule.json` each phone needs a start of its own every night (§12, §13); one shared start does not hold these weeks.
When a night is lost, that week leaves out the runs at the end of the phone's order. While a newer model file runs beside the older
one, a week may leave out one list too, for want of time or room; it comes the week after. Until a log holds the length of one of these
runs, the job takes its entry's `expected_hours` for it (`scripts/hold_eta.py`), so that it starts none that
would end past `release_by`. The hours are those of the pinned rows: the lines of a newer release are counted on top (§13),
so nobody writes them into the schedule.

Of the list `a` the phones take only Gemma 4 E2B (`-native-e2b`) in the standing week. Its other models run the task at the
same bits on both runtimes in the tracked parts. The file stays for runs by hand. Qwen3 0.6B and 1.7B also run with the files of the
text rows, on the CPU and with both engines in turns (`-native-a-cpu`, on all three phones in the standing week). Of Qwen3.5 0.8B and LFM3 1.7B the tracked
parts hold the 8-bit files alone: list `t` has their 4-bit ones and runs whole on all three phones in the standing week (`-native-t`).

**A week that does not hold every run** (2026-12-23). By these lengths the S26's week is a few hours over what seven
nights hold. After the set, the entries marked `every_week` (the 1,024 / 256 lists) therefore run first, in their order,
and then the others, the longest without a session first (§16): what one week leaves out, for want of room or for
a lost night, is among the first in the next. The `whole_weeks` self-test runs the job’s scheduling code
for three weeks (four with multiple releases), with and without lost nights. It checks what fits using file sizes
and sample durations from `scripts/testdata/phone-week.json`.

An entry in `extra_cells`, `split` or `parts` may set `extra_catalog` to a single catalog JSON path
(for example `models/updates-pairs-catalog.json`, relative to the repo or absolute). Its payload
and any rungs use that catalog in place of the device's `env.BENCH_EXTRA_CATALOG`, including
storage checks and prefetch. If any storage half sets this field, the job runs the halves even
when the whole set fits. Generated rerun and retake files keep their source entry's catalog and
group rows by catalog. The separate anchor phase uses the device default, and a nonempty
`BENCH_EXTRA_CATALOG` from the caller overrides both defaults.

Second use (2026-10-09): `matrices/dashboard-npu-v1-android-s26-short.cells`, the session
anchor and the short-chat rows of the S26's NPU / GPU plan file (llama.cpp's Snapdragon side
build), as the session `-npu` after the ONNX Runtime one: about 2.1 h, `timeout_hours` 4
(`docs/dashboard-cells-v1.md`, "NPU and Android GPU rows in the weekly set", has the derivation).
Its 1K and protocol rows stay by-hand: on 2026-10-08 one such launch raised the battery up to
4.1 °C (1K) and 6.4 °C (llama-bench 1024/256) against at most 1.6 °C for a short-chat launch, and
the job sets no battery stop for a weekly list (§21 has one for gap runs) — the runner waits up to 600 s for thermal status 0
before a launch, then runs. Its five GGUF files are the storage halves' own copies, so its
`min_free_gb` (7) is the room to push back the three a rotation between the halves can take
away (Qwen3 1.7B, Gemma 4 E2B, Qwen3 4B: 6.6 GB as the job counts space), not its 11.8 GB footprint: a floor above what
the halves leave free (13.9 GB after them on 2026-10-05) would rotate their LiteRT bundles and
caches out every week.

A cells file with side-build rows (`engine-build=<tag>`) needs that build on the phone
(`android/README.md`, "Side builds"; without it the runner stops each of those cells before its
launch). The preflight lists the tools those rows launch with one `ls` under `engines/<tag>/`:
the tool the runner starts for that row, `llama-server` for a text task of llama.cpp and
`llama-bench` for a `native-benchmark-` one. Its log names each row that lacks its tool. Those
rows are left out (`BENCH_TOOLS_NOT_THERE`, the runner writes them to `GATE_DEFERRED.txt` with
the verdict `NO_TOOL`), the other rows of the file run, and a later set of runs of the week takes
the rows up again (the rerun run). A file in which every row lacks its tool gets no session and
no rotation. The verdict stays the sitting's, and the ledger reason names the rows, or the
file. A `--cells` retake of such a file alone is not ready (exit 5) before the hold is taken.

### The Mac set in two parts (2026-10-28)

The Mac's weekly set outgrew one sitting. Since 2026-10-19 it is 61 Mac cells (the four MLX
Gemma 4 PTQ rows joined that day), 31 of them with a 300 s cooldown before them. On 2026-10-28 the
02:00 firing took the window at 02:47, and `gtimeout` cut the payload after 300 min at 58 of the 61
cells (24 gate re-runs, 159.5 min of cooldowns): no session admitted, so `auto` takes the Mac again
the next night. The whole set had taken 232 and 224 min on 2026-10-19 (57 cells, 12 and 10 gate
re-runs), and the 2026-10-16 sitting was cut the same way (44 cells, 27 re-runs). A sitting of 4 to
5.5 h against a 5 h timeout fails on a noisy night, and it holds the Mac's window
into the morning.

So the m4max entry of `schedule.json` carries `parts`, one sitting each, in this order:
`matrices/dashboard-text-v1-mac-b.cells` (Qwen3 4B and Gemma 4 E4B on every arm, then the ONNX
Runtime GenAI Qwen3 4B rows) and `matrices/dashboard-text-v1-mac-a.cells` (Qwen3 0.6B, Qwen3 1.7B
and Gemma 4 E2B on every arm, then the ONNX Runtime GenAI Qwen3 0.6B and 1.7B rows). They are the
parent file's Mac rows, byte for byte and in its order, and each starts with the session anchor
row, as every Android half does (§4 re-judges each payload on its own anchor records);
`scripts/dashboard_job_selftest.py` fails when a Mac row of the parent is in no part
(`parts_problem`). A part is an ordinary sitting: preflight, the window, the anchor phase and
admission, the payload, SESSION.json, the ledger line and the post. The campaign base names the
part, `<date>-dashboard-v1-m4max-<tag>` (anchor phase `<base>-anchor-mac`, payload `<base>-mac`,
`-r2` on an abort retry), and the payload's SESSION.json names the part's file in `cells` and its
tag in `part`. No number is pooled across the two sessions: each is admitted on its own anchor.

The week: a part is done when a session whose SESSION.json names its file was admitted since
Monday; the whole set's session covers every part. A `--cells` sitting of another file and a hand
run without SESSION.json cover none: nothing says which rows that one ran. The Mac is pending while a
part is, and its line in the `auto` report names the pending parts. A sitting, chosen by `auto` or
run by key, takes the first pending part in the list's order; when every part is done (a sitting
by hand) the part whose newest session is the oldest; `python3 scripts/dashboard_job.py m4max
--part <tag>` names one. `./bench dashboard-job m4max --dry-run` prints the part and why.

Part b goes first because part a holds the session anchor's model. Both parts measure the anchor
row (MLX Qwen3 0.6B short-chat), and the page shows a cell's newest admitted session, so with part
a last in the week the anchor cell comes from the session of that model's other arms. Every other
model has all its arms in one part: no cross-arm comparison spans the two sessions, except the
anchor cell between the week's two sittings, when it shows part b's number.

Lengths, from the 2026-10-28 m4max log: each cell's span that night (its start to the start of the
next cell's cooldown; the last started cell, ONNX Runtime GenAI Qwen3 4B CPU short-chat, to the
timeout, an upper bound), the three cells the night did not reach from the 2026-10-19 02:00 log,
each cell's own cooldown before it in the part's order (none before a part's first row), and that
night's preflight (1.3 min) and anchor phase (7.1 min, two gate re-runs). Part b: 186.7 min (3.1 h;
115 min of it cooldowns); part a: 149.8 min (2.5 h; 54.5 min of cooldowns). `expected_hours` is 3.1
and 2.5 per part and 3.1 for the device; `timeout_hours` stays 5, per sitting, 1.6 × the longer
part. The gate re-runs a cell once at most: with a re-run on every cell, part b would take about
4.1 h.

### Lists that run once a month (2026-12-23)

A device's `monthly` lists in `schedule.json` are owed once a month, after everything the week owes. Today they are the long
inputs (`matrices/dashboard-longinput-v1-*.cells`, written by `scripts/model_list.py write` through
`scripts/long_inputs.py`): 4K, 8K, 16K and 32K on the Mac, 4K and 8K on the Galaxy S26. One file is one sitting.

- **When a list is owed.** While no session of its own file was admitted since the first Monday of the month
  (`dashboard_plan.turn_began`). A week belongs to the month its Monday is in, so a run in the week over the turn of a month
  counts for the old month only: one on Wednesday 30 December and one on Saturday 2 January are both December's, and
  January owes its own from Monday the 4th.
- **The Mac.** `device_parts` puts the monthly lists behind all weekly parts and a sitting takes the first pending one, so
  no monthly list is chosen while a weekly part is pending; the next Monday the weekly parts come first again. A month
  whose weeks leave no hour free has no run, and the `auto` report names the list as pending.
- **The Galaxy S26.** No part of the job reads its `monthly` key yet: its week (`plan_left`, `dashboard_plan.plan_entries`)
  does not know these lists, cannot wait for them and keeps no model file for them. `python3 scripts/long_inputs.py` prints
  what is owed, with the command for one sitting by hand; `long_inputs.due` is the same answer for a job that fills a
  night's free hours. 16K and 32K have no sitting there: their rows stand excluded, with the reason, in the 8K lists.
- **Files and pins.** On the Mac each runtime uses its own file from `matrices/mac-weekly-v1.cells`. The phone uses the
  files from the weekly same-bits lists. These lists need no extra model files. The phone's GPU builds are those of the
  releases pinned in `android/engine-pins.json`: `pin_bump.py` moves the LiteRT-LM ones
  with the weekly lists, and after any other change of a pin `model_list.py check` is red until `model_list.py write` has
  written the lists again. The pinned llama.cpp GPU build has to be on the phone (`android/README.md`, "Side builds"); the
  weekly NPU and GPU rows run the same one (`validate_cells.py --check-builds`). `version_trigger.py` leaves these lists out:
  a new release is measured beside the old one on the weekly lists.

### Android YNNPACK on and off

`scripts/ynnpack_round.py` starts isolated comparisons of LiteRT-LM with YNNPACK on and off and on the GPU, using the seven Galaxy S26 lists of one file or the nine Pixel 11 Pro lists of two.
The GPU has a third launch of every file, because one that builds the engine's cache is not counted.
No row is run again after the last round (`GATE_RETRY=0`): the sides are compared in turns.
Run `python3 scripts/ynnpack_round.py PHONE --release-by HH:MM` by hand, or from cron or launchd; `--no-post` leaves the captures in the running checkout.
Its CPU speed launches wait for a cool phone, up to a time limit, so a list starts only when it is expected to end some time before `--release-by` (`COOLING` in the script, for each phone).
A list counts as measured when one complete admitted sitting at the pin has, for every model on each of the three sides, two counted launches, crashes only (two or more), or an answer that fails its check or repeats itself; after two payload sittings without that the starter leaves the list alone until the pin moves.
Read the comparisons with `python3 scripts/ynnpack_onoff.py`. `--other-checkout DIR` adds the runs that `other_repository` sent to DIR.
To stop the comparisons, do not start the starter; to stop a running list, send TERM to its `dashboard_job.py` process, which gives the phone back and ends the round.

### The iPhone 18 Pro set in two parts (2026-11-04)

Since 2026-12-23 part b is two parts, `matrices/dashboard-text-v1-ios-b1.cells` (Gemma 4 E2B on every arm) and
`matrices/dashboard-text-v1-ios-b2.cells` (Qwen3 4B on every arm). Part b took 3.2 h on 2026-12-18, longer than
the 2.5 h from 05:30 to 08:00, so no night could start it and the parts behind it waited. In that run Gemma
4 E2B took 2.0 h and Qwen3 4B 1.6 h, each with an anchor phase. The week's order is t, b1, b2, a, then the
tracked models; the shortest part has another place while an iPhone measures another version of an engine
(docs/dashboard-cells-v1.md, "Two apps on the iPhone"). The text below is the plan of 2026-11-04.

Since 2026-11-04 the iPhone 18 Pro gives its hold back by 08:00 (`release_by`, §11). That day
the 05:30 sitting of the whole set gave it back at 09:38:58. The whole set does not fit between the 05:30
firing and 08:00: its run took 4.10 h on 2026-11-04 and 4.72 h on 2026-10-29 (the job logs, as
`hold_eta.history` reads them).

So the iphone18pro entry of `schedule.json` carries `parts`, as the Mac's does:
`matrices/dashboard-text-v1-ios-b.cells` (Qwen3 4B and Gemma 4 E2B on every arm, then the ONNX
Runtime GenAI Qwen3 4B rows) first, then `matrices/dashboard-text-v1-ios-a.cells` (Qwen3 0.6B, Qwen3
1.7B and Gemma 4 E4B on every arm, then the ONNX Runtime GenAI Qwen3 0.6B and 1.7B rows). They are
the parent file's iOS rows, byte for byte and in its order, each part starting with the session
anchor row (MLX Qwen3 0.6B short-chat), and `parts_problem` holds them to the parent. Part b goes
first for the Mac's reason: part a holds the anchor's model. The week, the campaign names
(`<date>-dashboard-v1-iphone18pro-<tag>`), admission and `--part` work as for the Mac.

Lengths, from the 2026-11-04 iphone18pro log: each row's span that night (its first CELL line to the
start of the next row's cooldown, its gate re-run included; the last row to the run's exit), each
row's own cooldown before it in the part's order, and that night's preflight (1 s) and anchor phase
(2.7 min). Part b: 129.6 min (2.16 h, 4 gate re-runs); part a: 121.9 min (2.03 h, 7 gate re-runs).
The 2026-10-29 log gives 144.8 and 144.3 min (2.41 h each; 4 and 9 re-runs). `expected_hours` is 2.2
and 2.0 per part and 2.2 for the device; `timeout_hours` 3.5, per sitting, 1.6 × the longer part.
From the 05:30 firing, part b ends about 07:40 at its 2026-11-04 length and about 07:55 at its
2026-10-29 one.

Two parts, not three: the iPhone is a candidate only at the 05:30 firing, and a 05:30 firing comes
only on a night whose 02:00 job ended before 05:30. The auto logs have no 05:30 entry on 2026-10-26,
10-27, 11-02 and 11-03, when a phone sitting ran past it, and one on 2026-10-29 and 11-04, when the
02:00 job was a short retake. In the week of §11 that leaves the Mac's two nights, one part each.

What can still go wrong:

- Until 2026-11-07 the iPhone runner took no gate deadline: a cell's re-run follows it at once,
  inside the run, so each re-run pushes every later cell back. That morning part a's eight re-runs
  (60 min with their cooldowns and the pause one of them caused) held the phone to 08:06:21. Since
  then the job hands the iPhone runner `BENCH_GATE_DEADLINE` too, and the runner starts a re-run
  only when it and the cells after it end by then (§11). A part's own cells can still run past
  08:00 if they take longer than on record (a run under way is not stopped, but for the one of "A list too long for a
  night", §11).
- The start test reads a part's newest run on record, apart from its gate re-runs
  (`hold_eta.history` "rounds": an iPhone run less what its payload rows' re-runs took, from the
  runner's CELL, cooldown and gate lines). 2026-11-06's part b: 2h28m, 1h43m of cells; 2026-11-07's
  part a: 2h33m, 1h33m of cells. A part whose cells alone take more than about 2.45 h (08:00 less
  the 05:30 firing and the anchor phase) starts once more or waits for its split ("A list too long for a night", §11),
  and the next part takes the firing. A sitting by hand in the day runs it (`./bench dashboard-job
  iphone18pro --part <tag> --release-by none`).
- Both 05:30 firings of the week are needed. A week with one (a lab unit's sitting that follows a
  Mac part past 05:30, the S26's third sitting, a Mac part that started late) measures part b only,
  and the next week starts with part b again, so part a waits for a week with two, or a sitting by
  hand.

## 4. Session admission

A sitting is admitted or refused on its **primary anchor** — the platform's
non-LiteRT anchor in `matrices/anchors.cells` (MLX Qwen3-0.6B on Apple,
llama.cpp Qwen3-0.6B on Android), the same cell the dashboard file uses as
its `anchor=1` row. The LiteRT anchor is recorded alongside and does not
gate: it belongs to the engine most often under test and legitimately moves
with a pin bump. Basis: the session's warm median on Apple, cold median on
Android (its anchor is a short chat, always cold), cache-build runs excluded — the
same basis as `arm_row`. Thresholds live in `schedule.json` `admission`.

| rule | test | default | source |
|---|---|---|---|
| short | fewer than `min_anchor_runs` usable runs (crash, timeout, zero decode) | 2 | no-cherry-pick |
| collapse | median below `collapse_ratio` × the newest admitted session's anchor median on this device, same engine build | 0.5 | half, as in the cell gate's COLLAPSE: that one compares the runs of one cell, this one the anchor medians of two sessions |
| thermal | any anchor run started outside nominal → admitted only if the median is within `thermal_tolerance_pct` of the newest **all-nominal** admitted session's anchor on the same build | 5% | the iPhone 17 Pro rule (`devices/iphone-17-pro.md`): a plugged phone reports "fair" regardless of load; fair-at-full-speed is admissible, fair-with-throttling is not |
| second pass | where a launch does its task twice, the pass that counts is held to the three rules above as well, against the newest session that has one (`counted` in `SESSION.json`) | as above | a second pass can fall while the first stays; the page shows the second |
| first session | no earlier admitted session on this device, or none whose anchor ran this engine build | admitted, `reference: null` | a new device's first sessions establish its anchors; so do a build's |

The reference is matched on the engine build the anchor rows carry
(`engine_version` in `device-runs.csv` — the stamped witness, not the pin
registry): the newest admitted session on this device whose anchor ran the
same build and that is public, on `origin/main` as this checkout last read
it. A sitting that is committed here and not pushed yet (a hold, or no
network) is no reference (with `push_bench` off: each one that is
committed and not held). With no such session the sitting is the first session on that
build and is admitted with `reference: null`; a hot start then has no
all-nominal session to be measured against and is refused, as on a new
device — the retry, or the next firing that starts nominal, establishes
the build's baseline. Rows without a stamp (pre-v1) never match; a session
whose own anchor rows carry no stamp is judged against any build and its
reason says so. `SESSION.json` also keeps the build-blind choice, as
`reference_any_version`, so a rejected session can be reviewed. Match the build to avoid mistaking a different binary for device drift.

The verdict, the anchor medians, the reference session and the ratio go to
`SESSION.json` (`"admitted": true/false`). `scripts/render_dashboard.py`
drops non-admitted campaigns *before* `arm_row` picks the latest session,
so a refused sitting never displaces the last admitted one in the table.
Campaigns without a `SESSION.json` (the first passes, hand-run sessions)
stay admitted, as they were. `LEADERBOARD.md` stays unfiltered; its rows
carry the thermal state per run. A list that is only for the spread by
chance (`docs/dashboard-cells-v1.md`) is in neither: its session says
`"admitted": false` and `spread_only`, however good its anchor was, and
counts as run.

Ordinary cross-session drift (up to 25%) is **not** a refusal: it is what
anchor normalization exists for, and the ratio is recorded as the drift
signal. The payload session's own anchor row (it runs first inside `bench
matrix`) is judged again post hoc with the same rules, so a contention that
began after the probe still marks that session `admitted: false`.

## 5. Failure and rerun rules, by layer

| layer | condition | automatic action | what stays on disk | human step |
|---|---|---|---|---|
| run | crash / hang / zero decode | the runner records it; `gtimeout` bounds a cell | record + console log | none |
| Mac launch | Other programs used at least six cores in half the readable passes or more, or at least 10% of GPU time in any pass or launch | Wait for quiet, three minutes at most, and repeat once in place, including rounds; the waits and repeats of one runner invocation add five minutes at most | `.jsonl.busy` holds the discarded records and `session_provenance.txt` names each repeat | A busy launch that stands gets a `BUSY` line in `FLAGGED.txt`. Its row goes out with a mark in the post. |
| cell | HOT / SPREAD / DEAD / COLLAPSE (`scripts/cell_gate.py`). With at least two eligible decode rates, COLLAPSE checks whether the minimum is under half the median or the median under half the maximum. The Android runner uses this check for CPU cells and counted text passes. | Quarantine the capture (`.attempt1`, `device-jsonl-flagged/`), cool down and retry **once**. Both attempts supply eligible launches. A flagged retry stands with `FLAGGED.txt` and renders ⚠. | both captures | none |
| cell (retry) | LEVEL (`cell_gate.py --previous`, Android runner): the block re-run's median under half the median of the quarantined capture's un-collapsed runs — a uniformly slow re-run passes every within-capture test; judged before HOT, SPREAD and COLLAPSE are said, which let the number stand | the retry stands with `FLAGGED.txt` and renders ⚠; never a third run | both captures | a targeted retake in a fresher window; on a phone with `reboot_before`, the next sitting reboots first if uptime exceeds the limit |
| cell (first capture) | LEVEL against the last weekly sitting in which the cell counted, on the same phone with the same engine version (`run_campaign.last_sitting`, Android, payload rows; since 2026-12-23): the median under half of it. Three equally slow runs pass every test inside the capture | as HOT: quarantine, cool down, re-run **once**; a re-run that is back stands without a mark, one that is as slow stands with `FLAGGED.txt` (LEVEL, the row above) | both captures | none, or as above |
| cell | FELL (`cell_gate.py --history <earlier records of the phone, runtime and file>`; the rule is `cell_gate.fell`): a launch fell when its reply ran under 0.30 of the upper quarter of the other launches of the same phone, runtime, file, task and context, or under 0.15 of that of one of the file's other tasks, this sitting's and earlier launches only. A row with a fallen launch gets no order and says so | flag only | the capture | measure the row again |
| cell | SHORT (crash / timeout) | never retried in the session (failed-runs-stay) | record(s), `FAILURES.txt` | none |
| cell | DEGENERATE (the reply repeats itself, by the one rule for stored replies, `stored_reply.repeats`, over the whole reply; `scripts/cell_gate.py`, added 2026-09-08 after a Core AI export decoded garbage at a fast rate) | flag only, said when nothing else is — a re-run reproduces it; the capture stays, `FLAGGED.txt` names it | the capture | none: the number stands with the reason beside it, in no order. A reply of broken characters has no number: fix or retire the artifact, never quote the rate |
| session | anchor short / collapse / thermal (§4) | refuse the sitting (exit 4); retry **once** after `abort_retry_after_minutes` (collapse 30, thermal 60) | anchor campaign + `SESSION.json admitted:false` | none |
| session | whole-session timeout (`timeout_hours` per device) | exit 6; captured cells stand, missing cells keep last week's value in the table | records so far, `SESSION.json verdict:TIMEOUT` | look at the log |
| session | the phone stops accepting launches mid-session (two consecutive CoreDevice launch refusals with nothing pulled — a lost USB session, a locked phone, a device no longer listed; added 2026-09-09 after the first iPhone firing cycled 13 cells through their cooldowns) | the iPhone runner ends the session at once (`DEVICE_LOST.txt`); the job records verdict DEVICE (exit 5), admission stays the anchor's, captured cells stand, missing cells keep last week's value | records so far, `DEVICE_LOST.txt`, `SESSION.json verdict:DEVICE` | replug / unlock; re-run the missing cells by hand |
| session | a cells file's side build is not on the phone (rows with `engine-build=<tag>`; the preflight's `ls` of the tools they launch, §3 "Per-device extra files") | its rows that launch such a tool are left out, the file's other rows run, the reason names the rows; a file with no other row gets no session and no rotation, the reason names the file; the sitting keeps its verdict; a newer release's rows (`beside=`) keep no file going by themselves, and when only they launch that build, they alone are left out (§18); a `--cells` retake of such a file alone exits 5 before the hold | ledger reason, sitting log | push the build (`android/README.md`, "Side builds"); a `--cells` retake of the file measures the week's rows, or the next weekly sitting does |
| firing | a list `schedule.json` names is not in the checkout | the device's other lists run as on any night; its line in the ledger has the verdict `NO LIST` and the file (one line a firing). All parts or all storage halves of a device gone: it is not ready, exit 5. The anchors file gone: nothing starts, exit 2 | ledger line | bring the file back, or take its entry out of `schedule.json`: the morning check calls a person the same morning |
| firing | device busy (hold, lock, foreign process, guard, frequency cap) | `auto`: passed over for the next pending device; when every pending device is busy, poll every `busy_poll_minutes` (15) for `busy_window_minutes` (120), then exit 3. An explicit device: exit 3 after the same polling | ledger line only (device `auto` when none ran) | none — the next firing tries again, or `./bench dashboard-job <device>` by hand |
| firing | device not ready (absent, locked, no app, storage floor unmet, doctor FAIL) | `auto`: passed over for the firing, the other pending devices run; exit 5 only when nothing ran. An explicit device: exit 5, no retry | ledger line only | plug in / unlock / free storage; the next firing takes it, or run by hand |
| week | a cell SHORT in 3 consecutive weekly passes with the same failure | nothing automatic | the three campaigns | convert the row to `exclude=<slug>` in the cells file (the reason is the datum) |
| week | a cell ⚠ (flagged retry kept) in 2 consecutive passes | nothing automatic | — | a targeted retake — anchor + that cell as its own campaign in a cooler window: `--cells` with a file of the form the retake sitting generates (`logs/dashboard-job/retake-<date>-<device>.cells`: the platform's rows of `matrices/anchors.cells`, then the cell's row byte for byte) and `--suffix retake-<slug>` |
| week | a red point of the dashboard page's regression rule (below −5 % against the cell's previous point, `scripts/regression_watch.py`) in the sitting just committed, the cell's newest | the post step queues a retake; the device's next sitting runs it first, as its own sitting over a generated cells file (`auto` takes the device for it at the next firing, its weekly set done or not); the ledger's note says what `./bench digest` says of the number and that it is measured again; the retake's post holds it against the red point's previous point: the drop is there again on another engine build → a bisect request and an issue draft (`docs/dashboard-autopilot-v1.md` §8) | the retake sitting's campaigns, `logs/dashboard-job/retakes.json`, `bisect-requests.json`, `regression-<date>-<slug>.md` | run a bisect request and post a draft; read a retake that stays red on the same build |
| pin bump | `release-watch` shows drift | nothing automatic | — | bump + rebuild, then `./bench regress` per device (§2) |
| cells change | a recipe or model changes (e.g. another Qwen3 file, or new models such as Qwen3.5 / LFM2.5) | the changed rows are new cells; their first admitted session is their value | — | edit the cells file; the table shows the recipe per row |

Two rules the job enforces by *not* acting: a flagged or failed cell is
never averaged away or dropped, and a refused sitting is never partially
kept — the whole campaign is either admitted or shown as an attempt.

Decoded-text check (2026-10-06, text-check-rule in
`methodology/fairness-rules.md`): the job sets no `BENCH_TEXT_CHECK`, and the
Android runner now checks by default the decoded text of every
context-prompt launch — the weekly LiteRT-LM 1024 cells, which until then
ran unchecked. For a launch whose reply is empty, off the task's subject or a
repetition loop, both records, the stored text
(`*.decoded.txt`) and the log stay in raw, the launch is in `FAILURES.txt` and
so in `SESSION.json`, the text FAIL never triggers the gate's re-run (a re-run
reproduces it), and admission is untouched (the anchors are short-chat cells,
which store no decoded text). The summary's `text_check` column carries the
verdict (since 2026-12-23 by `scripts/stored_reply.py`). Two of them take the
number away, and a cell whose runs all have one renders `— (not counted:
…)` in place of a rate, every week, without an `exclude=`: an empty or broken
reply, and a prompt that never reached the model. A loop and a reply off the
question keep the number, with the reason beside it, in no order. Human step:
read the stored text before the campaign is committed.

Model bytes on the phone (correction, 2026-10-15): until 2026-10-15
`run_cell.push_verified` skipped the push when the phone's copy had the host
file's size, and the record's `model.sha256` was the host file's. The Hub
update of `litert-community/Qwen3-1.7B` on 2026-10-11 (commit 87603f0f,
LlmMetadata for litert-lm 0.18.0: a chat template with content parts,
weights unchanged) changed both files at the same byte size —
`Qwen3_1.7B.litertlm` 66064a4e… → 362ec1c9… (2,056,729,520 bytes),
`Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm` 2eeffef7… → 2a72330b…
(977,184,032 bytes). A size check alone misses such changes. The same day’s
`qwen3_4b_mixed_int4.litertlm` update (f0794bc7… → 569fe029…) changed the size (2,659,057,664 → 2,659,053,760 bytes) and was
pushed; on the Galaxy S26 the 2026-10-11 sitting's rotation had deleted the
copies, and its 2026-10-14 sitting pushed all three new files (job log).
The template and the engine must match: on v0.16.0 the old template received
the prompt (Prefill Turn 1 = 19 tokens for short-chat, 1,338 for the 1024
task) and the new one did not (8 tokens for both tasks, the reply unrelated to
the question on the S26 on 2026-10-14, Qwen3 1.7B and 4B). The
S26 2026-10-14 1024 rows fail the text check; short-chat rows carry no text
check.
Since 2026-10-15 `push_verified` compares sha256: the phone's sha is cached
in `<file>.sha256` (`<size> <mtime> <sha256>`, trusted while `stat` reads
that size and mtime, otherwise the phone hashes the file once), a copy with
other bytes is pushed again (its engine caches and firstEver markers go with
it), and `model.sha256` is the sha checked on the phone
(`provenance.modelShaSource: "device"`). Rotation and `deploy_litert_lm_android.sh
--reset-caches` delete the marker with the copy's other `<file>.*` files.

## 6. Outputs and where they live

| artifact | path | committed? |
|---|---|---|
| raw records, console logs, gate quarantine | `results/raw/<campaign>/` (unchanged layout) | yes: by the post step when every dir of the sitting passes the session checker, else by a person |
| the list of a sitting that is not in the repository (a retake, a re-run, a list passed with `--cells`) | `results/raw/<campaign>/list.cells`: its rows, without comments, as they stood when the sitting began. `SESSION.json` and `session_provenance.txt` name a list of the repository by its path (`matrices/...`), one the job made by its name under `logs/`, and one from outside the checkout by this copy; a reader opens the copy first (`scripts/list_copy.py`, whose `old` does the same for records from before) | yes, with the campaign |
| why a run is in no table, where its list is only for the spread by chance | `results/raw/<campaign>/SPREAD_ONLY.txt`: the list's words, written before the first record; `scripts/build_summary.py` leaves the folder out | yes, with the campaign |
| session record | `results/raw/<campaign>/SESSION.json` (`schema: dashboard-job-session.v1`: device, cells, times, `admitted`, `verdict`, `reason`, anchor medians + engine build + reference (same build) + `reference_any_version` + ratio, runner exit, failures / flagged / skipped lines, cells expected vs with records, `part` on a device whose set is in parts) | yes, with the campaign |
| accumulation layer, leaderboard | `results/summary/*.csv` (regenerated by `bench matrix`), `LEADERBOARD.md` (local) | csv yes; leaderboard no |
| dashboard table | `DASHBOARD.md` + `.dashboard/dashboard-v1.{csv,json}` (`./bench dashboard`) | **no** |
| job log + ledger | `logs/dashboard-job/<date>-auto.log` (the firing's device choice), `<date>-<device>.log` (the sitting, and the post step's output), `logs/dashboard-job/ledger.tsv`, `logs/dashboard-job/autopilot-ledger.tsv` (one line per post) | no |
| regression response state | `logs/dashboard-job/retakes.json` (pending / done / expired / abandoned / superseded retakes, their verdicts), `bisect-requests.json` (requests: engine labels, row, verdict, route, command), `regression-<date>-<slug>.md` (issue drafts, EN + JA, never posted by the job), `retake-<date>-<device>.cells` (each retake sitting's generated cells file; its rows are also in the payload's `SESSION.json` `retake`) | no |

The commit subject is public text and must state what ran and what
reproduced, not a runtime-versus-runtime ordering, and
`FLAGGED.txt` / `FAILURES.txt` / `SESSION.json` are read before the numbers enter the
record. Until 2026-10-18 that happened outside the job for every session; since then the
session checker (`scripts/session_check.py`, the same points,
`docs/session-check-v1.md`) reads them, and a sitting it passes whole is
committed by the post step with a generated one-line message of that kind
(`docs/dashboard-autopilot-v1.md`). A HOLD or a FAIL stays a person's step, as
before. Nothing is pushed while the switch is off.

The dashboard renderer (`scripts/render_dashboard.py`) is the display
surface's skeleton: the cells files are its authority. Without `--cells`
these are the standing list, every other list of the schedule on the devices
it runs on, and the lists for a new model or version
(`matrices/dashboard-tracked-onchange-v1-*.cells`). A cell with no rows
renders "not yet measured" with a numbered note: its next turn, or that no
schedule runs it. An `exclude=` cell renders its reason, a place no list asks
for says so, and a followed model without a row stands under its device with
the reason (`scripts/gaps.py`). Rows
keep cells-file order and columns are alphabetical (nothing is ranked),
the recipe sits next to every number, cold and warm are named per platform,
and a cell older than `stale_days` (10) says "last measured N days ago", so a missed slot is
visible in the table. Its numbers come from `arm_row` only.

## 7. Enabling the scheduler

Operator requirements before the first automated firing:

1. Phones attached over USB (an Android phone's screen may be on or off: the
   runner reads and stamps it per launch); the iPhone unlocked with Auto-Lock
   Never for its window; the S26 plugged in (it is not attached today).
2. The Mac stays awake at the firing times (the bench host runs with sleep 0).
3. Whatever else uses a phone on this host takes its hold file too — the job takes the
   hold and refuses while another live pid holds it.
4. `./bench dashboard-job <device> --dry-run` for each device passes
   preflight (it prints the exact commands and env the sitting would run).
5. Load the LaunchAgent from the template (commands in its header). Disable
   with `launchctl bootout`. After changing the firing times in
   `schedule.json` and the template, re-render the plist and bootout +
   bootstrap it again — the loaded agent keeps its old times until then.
6. The job runs in the checkout the LaunchAgent names (`cd __REPO__` in the
   template; the main checkout on the bench host) and never pulls: a
   change to the cells files, `schedule.json` or the job's scripts reaches the
   job only once that checkout is updated (`git pull --rebase --autostash`
   there, after reading its uncommitted files). On
   2026-10-10 it was fourteen commits behind main, three of them changes to
   the weekly set.

The first automated week is a rehearsal: read each morning's ledger line
and `SESSION.json`, confirm the admission verdicts against the console logs,
and replace the storage floors in `schedule.json` with the per-half
footprints the job logs.

## 8. v2: the Core AI arm joins the job (2026-09-08)

Why the v1 job did not carry it:

- Reproducibility of the arm, not device time, was the blocker. v1 admitted
  only arms with a published artifact per model; Core AI had our own
  side-loaded exports, one of them staged, and the Gemma 4 bundles ran only
  on a patched engine. A weekly slot re-measuring rows that a third party
  cannot rebuild would have produced numbers the public harness cannot
  stand behind (`docs/dashboard-cells-v1.md`, "Core AI arm (v2)").
- The Mac had no protocol-identical path. The job's Mac sitting is one
  `bench matrix` over the cells file; the only Core AI entry point there
  was the external `llm-benchmark` wrapper with its own timing, which
  cannot produce a short-chat row. Putting it in the file would have made
  every Mac sitting write `SKIPPED core-ai … llm-benchmark-is-native-only`.
- Staging is a human step (side-loaded multi-GB folders over USB), and the
  job never stages anything: a not-staged row costs a review line every
  week for nothing.

What v2 changed, and why it fits the job without special-casing:

- The Qwen3 bundles are published (0.6B, 4B; the phone's 1.7B), and the
  Mac yardstick links `CoreAILM`, so the core-ai rows are ordinary cells:
  the same `bench matrix`, the same cell gate and quarantine, the same
  record and the same `arm_row` aggregation. `scripts/dashboard_job.py`
  did not change.
- Cost: three active cells more on the Mac and on the iPhone (the four
  Gemma 4 rows are `exclude=` and are not counted in `cells_expected`).
  Measured on the Mac: the first v2 sitting took 1 h 04 min for 18 cells
  (2026-09-08) against 1 h 13 min for v1's 15 on 2026-09-05 — each sitting
  had one gate retry, and the Core AI cells themselves cost under a minute
  each plus the 300 s cooldown before the 4B one. The iPhone adds a similar
  amount once its folders are staged.
- The first v2 sitting was also the first run side by side with a phone
  sitting (the per-device lock, §3). One cell was gate-flagged (LiteRT
  Gemma 4 E4B, one stalled warm run in each capture) during the minutes the
  host pushed an artifact over adb. The same
  cell was clean on 2026-09-05. Not established as the cause — the note is in
  `docs/dashboard-cells-v1.md` — but if it recurs, the Mac guard should
  treat an active `adb push` as busy, or the phone job should pause pushes
  while a Mac capture runs.
- A missing bundle is a `SKIPPED` line (Mac) or a load failure (iPhone),
  never a refused sitting: admission is judged on the MLX anchor, so the
  arm cannot block a week. Stage
  the folder, or the row stays empty.
- The bandwidth-utilization column in the rendered table normalizes each
  cell by its artifact's bytes and the device's cited ceiling, so an
  own-export arm is read next to published-artifact arms with the recipe
  in the number. Still no ranking: columns stay alphabetical.

### First automatic iPhone firing (2026-09-09, 05:30) — two gaps it exposed

The 05:30 `auto` firing took the iPhone 17 Pro as designed (pending, inside
its window, 4 h idle, `results/raw/2026-09-09-dashboard-v1-iphone17pro-*`).
The anchor probe started at thermal nominal and matched the newest
all-nominal session within 1.2 %, so the sitting was admitted; the phone
then reported `fair` (its charging quirk, §4) and, for one cell's retry at
06:06, `serious`, before reading nominal again at 06:37. The four cells that
completed reproduced their previous session's warm medians within 1.2 %
(the `serious` capture included), each carrying its HOT flag. At 06:42 the
phone stopped accepting launches (`CoreDeviceError 4016`: the trusted
connection and its power assertion were no longer assertable — a lost USB
session, not a phone-side crash) and stayed `unavailable` to `devicectl`
afterwards; the runner then spent 47 minutes cycling every remaining cell as
`SHORT 0` with its full cooldown, and the job closed the sitting as
COMPLETED / admitted with 4 of 17 expected cells recorded. Both behaviours
are the design working as written, and both are gaps:

- A device that has become unreachable should end the sitting at once
  (verdict DEVICE, captured cells stand) instead of paying every remaining
  cooldown; the signal is a run of launch failures with no records pulled.
  Done the same day (§5, `DEVICE_LOST.txt`): two consecutive launch
  refusals end the session; it cannot change a number.
- A run that starts at `serious` or `critical` is marked and re-run once,
  never stopped. `fair` is this phone's charging label and the anchor rule
  handles it; `serious` is a real thermal escalation and the session should
  pause until nominal (or stop, if it does not return) rather than keep the
  numbers with a mark. Whether to stop or pause is an owner decision.

The `core-ai/qwen3-0.6b-4bit-gpu` cell failed with `not_in_catalog`: the
installed app predates the id (the Mac yardstick was rebuilt, the phone app
was not); the 1.7B / 4B Core AI cells fell inside the unreachable window.

## 9. Open items this design leaves to people

- The Qwen3 rows run the files named in `docs/dashboard-cells-v1.md`; the
  recipe shows per row.
- Qwen3.5 / LFM2.5 stay as disabled placeholders until they are enabled;
  uncommenting them adds cells to the same slots (about +40% device time).
- iPhone MLX Gemma 4 E4B: the QAT OptiQ row stays `exclude=app-killed-at-model-load-sigkill`; since
  2026-10-19 the PTQ 4bit build is a second row, and it loads on the iPhone 18 Pro
  (peak 5,139 MB, `results/raw/2026-10-19-dashboard-v1-iphone18pro-mlx-ptq-r3-ios/`).
- The second task (1024-prefill / 256-decode / ctx 2048) is scheduled since
  2026-10-06: every sitting measures `long-context-1024-gen256` beside
  `short-chat` (rows and reasons: `docs/dashboard-cells-v1.md`, "Second task
  in the weekly set"; estimated device time per sitting: §3). It roughly
  doubles a sitting; `expected_hours` / `timeout_hours` in `schedule.json`
  carry the estimate until the first sittings replace it.
- The iPhone 17 Pro is `auto: false` since 2026-10-18 (the bench
  iPhone is the 18 Pro). Its entry stays
  for the by-hand route (`./bench dashboard-job iphone17pro`), its `udid` now the UDID `devicectl list devices` prints;
  until then the entry carried the CoreDevice identifier, which
  `iphone_attached` never matched (found 2026-10-06), so every 05:30 firing
  reported the phone "not available to devicectl", attached or not.
- Follow-ups found while building this: the iPhone runner has no per-device
  lock (the Android runner's `flock` pattern would close the gap the hold
  files only partly cover); the iPhone runner's default `APP` is the retired
  bundle id (the job refuses an iPhone slot without an explicit `app`, and the
  default should move); `devices/iphone-17-pro.md` cites an
  `ios_admissible_campaigns` helper that is not in `generate_charts.py` —
  the admission rule now lives in the job and `SESSION.json`; per-half
  storage floors are estimates until the first rotation measures them.

## 10. When the device frees up: the hold's release estimate (2026-10-26)

While a sitting holds a device with a hold it took itself, that hold file
carries three more keys beside `pid` / `script` / `device` / `started`
(`scripts/hold_eta.py`):

| key | what |
|---|---|
| `expected_release` | `YYYY-MM-DD HH:MM`, local time: when the sitting expects to release the hold |
| `release_basis` | what that time adds up: the run under way and its progress, then each run still to come with its minutes; it says when the gate may still add re-runs |
| `release_updated` | `YYYY-MM-DD HH:MM:SS`: when the job last wrote them |

Read them with `queue_cli.py list <hold file>` (the tool beside `hold_cli.py`: the
holder line ends in `expected release …`, the basis under it) or `cat` the
hold. The job rewrites them at each run's start and end, each round, each
gate line, when the time moves 10 min, and at least every 30 min; it stops
writing before it releases the hold. A waiter still waits on the hold
(`queue_cli.py wait`), never on the clock: the time is an estimate.

Why: on 2026-10-26 the Galaxy S26 was read as free early four times: in the
09:40s and at 09:30 (the main matrix's round 3/3 taken for the sitting's
end), then twice at about 12:00 (with the ONNX Runtime and NPU sessions after
it, but not the gate's block re-runs of four collapsed cells, 09:27–10:22).
The hold was released at 12:47:58.

How the time is made: the job reads its own log while each run goes (the
runner's output goes there; `run_logged` lets the estimate read it every
`WATCH_POLL_S`, 30 s) against the sitting's plan (`sitting_runs`: the anchor
phase, the payload whole or in its storage halves, the extra files, a
retake's profile pair; a file whose side build is missing left out). An
Android run is counted launch by launch: each row of its cells file owes its
launches (an anchor row one block of its runs, any other row one launch per
round), each at the length it took earlier in the current sitting, else its median
in the device's newest job logs, else the device's median launch. The gate's
re-runs come from the runner: since 2026-10-26 `android/bench/run_campaign.py`
prints `gate ahead: <cell> (<verdict>)` right after a cell's last round (its
verdict is final then) and `gate plan: re-run N of M payload cells …` before
the first re-run; each counts 180 s, or its row's longer `cooldown=`, plus a block of the cell's runs (two of
its round launches when no block of it is on record). On a device with
release_by the re-runs count only up to the gate's deadline, release_by less
2 min (§11): the runner defers a later one, and the basis says `the gate
re-runs a cell only when the re-run ends by HH:MM`. A Mac or iPhone run
(their runners print no rounds) is counted whole, from its length in the
logs, else from the device's `expected_hours`. Since 2026-11-07 an iPhone
payload run's length is split in two: its cells (the median of its runs
less their gate re-runs, from the runner's CELL, cooldown and gate lines)
and its re-runs (the rest). The re-runs it has made come off the second as it
goes, and on a device with release_by they count only up to the gate's
deadline; the basis says how much of the time left they are (`a: 1h30m in,
18 cells, 3 gate re-runs, ~55m left, re-runs ~19m of it as on record`) and
`+ any re-run the gate adds for a cell of a: 4 min, 10 after a serious
capture, + the cell's runs again each, only one that ends with the cells after
it by 07:58`. Before the run starts, on a device with release_by, it counts
its cells only (the start test's length). A run past its length is taken to
end now, so the time slips as it overruns.

What it leaves out: a reboot before phase A (`reboot_before`: the first time
is written after it); the re-runs of cells still to finish their last round
(the basis says so); the weekly set after a retake sitting (named in the
retake's basis, but it takes a new hold); a keeper's hold (`--hold-held-by`:
the job never writes into a hold it did not take); the Mac's measurement
window (`quiet_lock`), which is not a device hold.

Safety: the job writes only while the hold names its own pid, in one write
into the very file it read, on one line with the hold's own keys first
(`scripts/phone_line.py update_hold`, since 2026-12-23). Until then it
replaced the file (`os.replace` of a temp file): a hold given back and taken
by another process between the read and the replace was overwritten by the
sitting's. Every reader of these files read them by key or
print them whole and ignore a key they do not know (checked 2026-10-26:
`device_hold.py`, `queue_cli.py`, `hold_cli.py read`, `check_holds`, the
drivers that `json.load` the hold, the iPhone gate scripts that read
its first line).

The 2026-10-26 S26 log replayed with the lengths of the logs before that day
(`scripts/testdata/hold-eta/`, `python3 scripts/hold_eta.py replay …`; the
selftest pins it), minutes from the release at 12:47:58:

| when | with the two gate lines | the log as it was |
|---|---|---|
| hold taken 02:00, anchor end 02:10 | −62, −70 | the same |
| main matrix round 1/3, 2/3 | −44, −45 | the same |
| round 3, as `gate ahead` names the 4 re-runs (08:03–09:22) | −31, −20, +1, +19 | — |
| main matrix round 3/3 | **+13** | −56 |
| the re-runs (09:22–09:44) | +13, +3, −1, −14 | −42, −37, −27, −19 |
| main matrix exit 10:22, ONNX Runtime exit 10:42 | +5, +6 | the same |
| NPU rounds 1–3 | +7, +2, −1 | the same |

Before round 3 the time is early by the gate's re-runs, which no line names
yet (58 min that day); the basis says they may come.

The 2026-11-02 S26 log replayed with release_by 08:00 (`replay --deadline`;
`2026-11-02-s26-job-log.txt` there is that night's log to b1's last round,
then the tail the runner prints under the deadline, made from that night's
times): no estimate is later than 07:58 at any mark, and the hold is released
at 07:53:16 with the long-context re-run deferred. The log as it ran read
08:05 at 07:24:50 and 08:19 at 07:45:23 (the re-runs named but not bounded),
and the hold came back at 08:07:52.

## 11. Giving the device back by a time: release_by (2026-10-31)

A device with `release_by` in schedule.json (`"HH:MM"`, local time) gets its
hold back by the first such time after the firing began. Set on the Galaxy
S26, the Pixel 8a, the Pixel 11 Pro and, since 2026-11-04, the iPhone 18 Pro,
all 08:00. See `_release_by_doc` in schedule.json for how to apply the deadline.

Why: on 2026-10-26 the 02:00 sitting of the S26 (10.8 h) gave the hold back at 12:48.
The schedule added the Pixel 11 Pro on 2026-10-31 and
the iPhone 18 Pro on 2026-11-04 (that day
the 05:30 sitting of the whole set, 4.1 h, gave it back at 09:38:58). Its set runs in two
parts, one per 05:30 firing (§3, "The iPhone 18 Pro set in two parts"); since
2026-11-07 its runner takes the gate deadline below too.

What the job does (`scripts/dashboard_job.py`):

- Before the hold (`window_plan`): the anchor phase and the first payload
  run must be expected to end by release_by. If not, nothing starts and no
  hold is taken (`TooLate`): `auto` passes the device over for this firing
  (state `waiting`, not polled again) and takes the next candidate; a device
  named by key exits 3; an abort retry that no longer fits keeps the abort's
  verdict.
- The whole set gives way to the storage halves when it would end past
  release_by and the device has halves: the same rows, one session each, so
  the sitting can stop between them.
- Before each run (a half, an extra file): a run expected to end past
  release_by is not started, and it is not cut to what fits. A shorter run
  after it still starts, before the line and the anchor phase too
  (`late_parts`); the ledger reason names the one passed over, and it stays
  the first of the next night. A run under way is not
  stopped (one is: "A list too long for a night"), so the overshoot is at most
  that run's estimate error. The length
  tested is `hold_eta.Sitting.start_length`: the launches the run's rows owe,
  or the newest length of its rounds in the job logs when that is longer (a
  median would mix set versions), plus 5 min (`CAP_WAIT_S`: what a run is
  given for the CPU cap to lift) when a payload run comes before it in
  the sitting: that run leaves the phone hot (2026-11-02 S26 b1 after a:
  90 s; 2026-10-14 b2: 100 s). The gate's re-runs are not in it; the next
  point bounds them.
  On Android, missing model files are sent before the run, bounded by the
  earlier of the no-send window opening and `release_by` less the tested run
  length, and the run is passed over if its latest start has passed when the
  sends end.
- A launch's length holds all its replies. The runner's `run` line says how often a
  launch replied (`passes=2`). A log without that word is of a launch that made fewer:
  its length gets the missing replies, each as long as one of those it made, and the rest
  between them. How often a row replies and how long it rests is asked of
  `android/bench/run_cell.py` (`counts_second_pass`, `PASSES`, `second_pass_rest`), so a
  change there is planned with. A LiteRT-LM row with `context-tokens=` replied twice
  before, without a rest: it gets the rest alone. A launch that builds an engine's cache
  counts for nothing and the runner makes one more: it is counted for each cache that no
  launch in the logs has built. The first run in the new form says all of this itself.
  `expected_hours` of a list is written for one reply a launch, and gets the same on top
  while the list has no log.
- The gate's block re-runs come after a run's last round, inside the runner
  (`run_campaign.py`). On an Android device the job hands the runner
  `BENCH_GATE_DEADLINE`, release_by less 2 min (`hold_eta.GATE_RESERVE_S`:
  after the runner's last line the job judges the session and writes
  SESSION.json before it gives the hold back). The runner starts
  a re-run only when its cooldown (180 s, or the row's longer one) and block (the cell's runs at its
  longest one-run launch this session, with their cooldowns) end by then. A
  later one is deferred: the flagged capture is quarantined as before
  (`*.json.attempt1`), no record of the cell stands, `GATE_DEFERRED.txt`
  names the cell, its verdict and its row, and the run's SESSION.json lists
  it under `not_run`. An anchor row's re-run is never deferred (it runs
  first, and the session's admission reads it). `session_check.py` reads a
  payload dir whose cells without records are only those as PASS with a
  note, and the post step's commit message counts them. Why: on 2026-11-02
  the S26's b1 finished its last round at 07:45; the gate re-ran two
  collapsed cells (07:48–07:53 and 07:56–08:07), and the hold came back at
  08:07:52. Under the deadline the runner defers the second (counted at
  about 19 min from 07:53, past 07:58), and the hold comes back at about 07:53
  (`scripts/testdata/hold-eta/` holds that night's log with the tail the
  runner now prints and the selftest replays it). Budget cooldown time for each possible retry.
- The iPhone runner (`scripts/bench_matrix_iphone.sh`, since 2026-11-07)
  re-runs a flagged cell right after it, so a re-run pushes every later cell
  back, and a test of the re-run alone does not keep the hold's time: on
  2026-11-07 part a ran eight re-runs (05:47–08:06, 60 min with their 240 s or
  600 s cooldowns and the 600 s pause one of them caused) and the hold came
  back at 08:06:21; with a re-run tested by itself (the Android runner's test,
  the night's cells replayed with it) it would have come back about 08:00:40.
  The job hands the iPhone runner the same
  `BENCH_GATE_DEADLINE`, and the runner starts a payload cell's re-run only
  when the re-run and the cells after it end by then: its cooldown, its runs
  again at the length of its first capture, each later cell's cooldown and
  runs at the longest seconds per run of a cell so far this session, the
  pause a serious capture owes the next cell, and `SERIOUS_COOLDOWN` (600 s)
  more after a HOT capture, whose re-run may turn serious (each of the 13
  re-runs that caused that pause in the iPhone job logs, 2026-09-09 to
  2026-11-07, followed a HOT capture). A later one is deferred as on Android: the capture moves to
  `device-jsonl-flagged/`, `GATE_DEFERRED.txt` at the campaign dir's top
  names the cell, its verdict and its row, the run's SESSION.json lists it,
  and an anchor row's re-run is never deferred. 2026-11-07's part a replayed
  through the runner (`DRY_RUN=1` with `DRY_RUN_PLAN`,
  `scripts/testdata/hold-eta/2026-11-07-iphone18pro-a-plan.tsv`; the selftest
  replays it): with no deadline its CELL lines fall at the night's times and
  end 08:06:20; with 07:58 it runs six re-runs, defers two (Gemma 4 E4B
  LiteRT-LM 1K at 07:17, Qwen3 1.7B ONNX short-chat at 07:45) and ends
  07:54:52. 2026-11-06's part b (run 08:52–11:20, by hand), replayed the same
  way from 05:33, ends 08:00:45 with its six re-runs and 07:52:37 with five
  and one deferred.
- The sitting closes with the runs it finished. The ledger reason names the
  runs left (`release_by 08:00: not started, left for a later firing this
  week: b2, ort, npu`), each payload SESSION.json carries `release_by`, and
  the post step judges the dirs it wrote. When no payload run fits after the
  anchor phase (the anchor overran its estimate), the sitting exits 3 and
  posts nothing.
- The hold's estimate (§10) ends with the runs before the cut and names the
  rest.

The week count: a device's week is done only when every run of its plan has
an admitted session since Monday 00:00 local, meaning the whole set or each
storage half, plus each extra file (`plan_left`). What a session covers is
the cells file its SESSION.json names: the set file covers the whole set, a
half or an extra file covers itself, and a hand run with no SESSION.json
covers the whole plan, as before. A `--cells` file (a slot or a by-hand
retake) covers nothing. Before this change any admitted `-dashboard-v1-`
session completed the week. Retakes still do not count, and the Mac's parts
rule (§3, 2026-10-28) is unchanged. A row whose gate re-run release_by
deferred keeps the week open (`plan_left` `rerun`) until a later admitted
session that week carries it (its SESSION.json `carries`) without deferring
it again; `auto` reports it as `rerun, … pending this week`. A row the post step kept back to be measured again counts the same way
(`held_rows.again_rows`, `docs/dashboard-autopilot-v1.md` §13).

Carry-over: the week's next sitting runs only the runs left
(`sitting_left`). Rotation drops the copies of every other half of the
device, also the halves that earlier sittings ran. `auto` reports the device
as `last admitted …; b2, ort, npu pending this week`. A second sitting on the
same day takes the campaign name `…-r2` (then `-r3`, …) when that day's dirs
are on disk, because admission pools the rows of one campaign name.
Admission is unchanged: each sitting is judged on its own anchor, with the
same thermal and collapse lines. A run that is not admitted stays pending
and runs again at a later firing, as a whole sitting that was not admitted
did before. A row left out because the phone lacks its tool waits in the
rerun run. So does an extra file skipped for a missing side build; a
firing that finds only that file left reports the device not ready (exit 5)
until the side build is back on the phone.

The deferred rows run first at the device's next sitting, right after the
anchor phase: the rerun run, campaign `<base>-rerun`, over
`logs/dashboard-job/rerun-<date>-<key>.cells` (generated, not a committed
matrix: the set's session anchor row, so the session is judged on its own
anchor, then each deferred row byte for byte, once). On a phone a row takes
along what it is compared with: the rows of the other engines that stand beside
it in its home list, for the same model, task and processor
(`scripts/side_by_side.py`, which prints the sets of a list). They run in turns
as at home, without block re-runs, so the numbers that are put in order come
from one night. A row with no other engine beside it at home runs alone. A
number without its partner is better than none, so a due row also runs alone,
with its block re-run,
- in the same night when the other one cannot run: its model file or its engine
  is not there, or its copy cannot get onto the phone in the no-send window;
- in the second night when the first had no room before `release_by` for all of
  the set. In the first night the set waits, and the rest of the list runs.

Where both are due, one runs the same way without the other, which stays due. A
list that is too long for the night keeps as many due rows as fit, then what
came along. In the evening the copies of the due rows of all lists go to the
phone first; a copy for a row that only comes along goes last, and not at all
when it leaves another list too little room, when its send fails or when it
would not be over in time.

On a phone's CPU the tables give no order to two numbers of two runs (`another
set of runs`), on its GPU only where the lead is larger than two runs of one row
were ever apart there (`devices/sittings-differ.json`). Nobody waits for a newer
release (`beside=`), and it takes nobody along. The generated list says all of
it in comment lines (`# measured together again: …`, what only came along, what
may wait, and why a row went out), `SESSION.json` lists what only came along
(`along`; `carries` is what was due), and the morning sheet names the sets that
are due. What came along and got no number is not due for it: it has its old
one. With no launch on record the start test counts 26 minutes for the run of
one such row with its anchor row, and 40 for two. The run's free-space floor is
the largest of the halves and extra files that hold its rows, and on a phone
with halves, when short of space, it rotates out the halves' copies (its own
models kept) as a half does. Its own gate
meets the same deadline; a row deferred again stays pending. A retake
sitting whose gate deferred a re-run stays in the retake queue as busy (not
an attempt), so a later firing takes it again.

For example, the S26 anchor took 13 minutes and part a took 3.3 hours in the job logs. Plan for a second sitting when the next part or a retry would overrun the deadline. A deferred retry goes back in the queue.
Not covered: the Mac (no hold file; its window is
`quiet_lock`), the lab units (no hold), and the iPhone 17 Pro (by hand
only). The iPhone 18 Pro is covered since 2026-11-04, in two parts. A row its
gate defers keeps its week open as on Android: the next sitting runs the rerun
run before its part (the rerun run alone when both parts are admitted), and a
rerun run's session covers no part. Its parts' cells take 1h43m (b) and 1h33m
(a) on their newest runs, so a part started about 05:33 (after the anchor
phase of the 05:30 firing) leaves 42–52 min for the gate to 07:58. The start
test counts a rerun run 10 min a row, its anchor row among them, and tests the
part after it when the part starts: part a (1h33m of cells; the week runs b
first) must start by about 06:27, so a rerun run before it may take about 54
min from 05:33, four deferred rows and the anchor row at 10 min a row
(2026-11-06's part b, replayed: one deferred). The two-week simulation above
was not run again for this.

Where a row that part a defers goes. Part a is the week's
last iPhone sitting, and the planned week above leaves the iPhone no third
05:30 firing (it takes the two Mac nights'); real weeks leave some idle (the
week of 2026-10-26: `no device to measure now` at 05:30 on 10-30, 10-31 and
11-01). In this order: an idle 05:30 firing later that week runs the rerun run
alone (`auto` lists the iPhone `rerun pending this week`, and the sitting gets
no part); without one, one sitting by hand (the
rerun run alone, as every part is admitted) or the next week's part a, which
runs the row anyway. Which of the two is chosen by hand; the job takes neither by itself. A hot morning can defer one or two
rows a part (replayed: 2026-11-06's part b one, 2026-11-07's part a two), and
on 2026-11-07 seven of part a's eight re-runs were flagged again (each retry
kept with a `FLAGGED.txt` line), so a deferral loses little that the re-run
would have given.

By hand: `./bench dashboard-job <key> --release-by HH:MM` sets another time
for one invocation, and `--release-by none` lifts it. A dry run logs the cut
line: `--dry-run` takes no hold and starts nothing, but its preflight runs
adb on the phone.

Check on the device: the S26's first sitting under release_by
(2026-11-02, 02:00) ran a + b1 and left b2, ort and npu, as planned, but gave
the hold back at 08:07:52 because of b1's gate re-runs; the gate's deadline
above came after that night. From the next sitting on, for a phone with
release_by, its log
(`logs/dashboard-job/<date>-<key>.log`) carries `the gate starts a block
re-run only when it ends by 07:58 (BENCH_GATE_DEADLINE)`, and the hold comes
back by 08:00. The first night a re-run would end past 07:58, the runner
prints `gate: <verdict> — quarantined, re-run deferred: ~N min would end …,
past the deadline 07:58:00`, the job logs `gate: 1 re-run deferred at
release_by (…)`, the payload dir holds `GATE_DEFERRED.txt`, and the post
step commits it with the deferral counted. That device's next sitting logs
`the week's plan: 1 cell whose gate re-run release_by deferred earlier this
week — the rerun run over logs/dashboard-job/rerun-<date>-<key>.cells after
the anchor phase` and runs `<base>-rerun` before its other runs. The
day's auto log (`logs/dashboard-job/<date>-auto.log`) names the device each
firing took. The iPhone 18 Pro’s
next sitting (a 05:30 firing) logs `the gate starts a re-run only when it and
the cells after it end by 07:58 (BENCH_GATE_DEADLINE)`, its run's env carries
`BENCH_GATE_DEADLINE`, the runner prints `gate deadline 07:58:00` before its
first cell, the hold's basis carries `+ any re-run the gate adds for a cell of
<part>`, and the hold comes back by 08:00; a deferral prints `=== gate:
<verdict> — quarantined, re-run deferred: ~N min would end …, past the
deadline 07:58:00 … ===` and leaves `GATE_DEFERRED.txt` at the payload dir's
top, in `logs/dashboard-job/<date>-iphone18pro.log`.

## 12. One firing per phone (2026-12-23)

Until 2026-12-23 every firing took one device (§2, §3), so at most two phones
sat on a night. On 2026-12-22 the S26 had to wait until 05:30 and left eight runs for later. The host can run phones concurrently because its guard checks which device each driver uses.

**What changed.** A slot in `schedule.json` may name a phone (`"only":
"<key>"`). The slots that name the same phone are that phone's own firing: a
launchd job of its own, label `com.edge-llm-bench.dashboard-v1.<key>`, that
runs `./bench dashboard-job auto --only <key>` at those times. `--only` is the
choice of `auto` (§3) among that one phone: its week, its window and idle
hours, its holds and its line, its release_by, its retakes, its busy polls.
The slots without `only` are the shared firing, as before:
`./bench dashboard-job auto` under the label `com.edge-llm-bench.dashboard-v1`.
The S26, the Pixel 8a and the Pixel 11 Pro have own firings at 02:00 and 05:30
and the iPhone 18 Pro at 05:30 (its window). The shared firing keeps 02:00 and
05:30 for the Mac and the lab units.

- launchd starts no second instance of a label while it runs. A long sitting
  therefore absorbs only its own phone's 05:30; the other phones' firings start
  on time.
- An Android phone's own firing has one more start at 04:00 (`spare_at` of the phone in `schedule.json`). It is for a night that
  ended early, above all one whose phone went away from adb: on 2026-12-30 the Pixel 11 Pro was lost at 03:29 and stood idle
  until 05:30, and its last run no longer fitted before 08:00. This start takes runs of the week alone: no repeat, no open cell of
  the page, no owed post. It waits for no sitting by hand and ends at once when nothing is owed. While it is still at work at 05:30
  launchd drops that start, so the whole turn of 05:30 follows in the same job. No plan counts on it, and a night that is
  still at work at 04:00 absorbs it.
- A machine of its own (`HOST_RUNNERS`) may have a week open that its last firing left. The shared firing lets its
  module close it in a process of its own (`leftovers`) and waits a minute at most. A module that lacks the function,
  throws or takes longer costs one ledger line; a slow one goes on by itself, and the phones have their night.
  That process is no sitting: its argument `--leftover` says so, and a post may move the checkout while it is at work. It
  has read all its code before it begins, writes no summary of its own, and commits through `dashboard_post.py` only.
- The lists of such a machine come once a week, so a firing notes in `logs/dashboard-job/<key>-post.json` that a list still
  owes its post, before anything says that the list is done. When the firing ends before its post did (a restart, a post
  that gave up behind another one), the next firing of that machine posts the list, whatever it finds to do itself. After
  three posts that left no commit its line names the command for a person. A list with a `REVIEW.md` is a person's
  already, and one measured with `--no-post` gets no note.
- The shared firing alone asks the timing queue for the Mac's week. The queue
  still holds one Mac sitting at a time (`queue_sittings`). It enters the first
  open part that `scripts/weekly_mac/stack.sh` does not have there, whole or in
  rungs, and none when that has them all. The shared firing
  also runs the lab units (§3). A phone's own firing does neither. Only phones
  may have an own firing, and a schedule with own firings keeps at least one
  shared slot (`check_slots`).
- The shared firing leaves a phone to its own firing only while launchd holds
  that firing (`launchctl print gui/<uid>/<label>` exits 0). Its report line
  still shows what the phone's firing would find. While the firing is not
  loaded, the shared firing takes the phone as before, and the line says
  `its own firing … is not loaded in launchd, so the shared firing takes it`.
  The schedule can reach the job's checkout before or after the plists are
  installed, and no phone loses a night either way.
- `./bench dashboard-job auto --dry-run` starts every device's line with the
  firing that takes it and when that firing fires next, for example `[own
  firing 02:00, 05:30: next 2026-12-23 02:00]` or `[shared firing 02:00, 05:30:
  next …]`. `--as-installed` (dry run only) reads every own firing in the slots
  as loaded: it shows a night after the plists are installed.
  `./bench dashboard-job auto --only <key> --dry-run` prints that phone's plan.
- An own firing's busy or not-ready ledger line names its phone, not `auto`.

**One sitting per phone stays.** Nothing here runs two jobs on one phone:

- the device lock `logs/dashboard-job/.job.lock.<key>`: a sitting holds it
  for its whole length; a choice that finds it held reads the phone busy.
  It goes with the phone: the tables and the post of a sitting may wait a
  long time for this computer's own measurements, and another list on that
  phone waits for neither;
- the choice lock `.choose.lock`: the firings that start at the same minute
  choose one after another, and each takes its device's lock before the next
  one chooses. The choice and its report lines are written under it, and the
  shared firing reads which own firings launchd holds again at each choice,
  with the lock held.
  An `auto` invocation no longer probes every device before its first choice:
  that probe took and let go of each device lock outside the choice lock;
- the phone's hold through `hold_cli.py`, created exclusively, so another
  process and a sitting never hold a phone together. Each of a phone's hold
  names is created apart, so the sitting also takes the phone's other names
  (`hold_also_check`) that are its alone: no other device of the schedule
  names them, and no id is missing. A process that holds the phone by such a
  name then waits for the sitting. A name another phone shares (the two
  iPhones' `.device_hold.iphone`) is only read. With its holds taken, the sitting reads the
  other names again. When a live process took one meanwhile, the sitting gives
  its holds back and polls as for any busy device;
- the phone's line (since 2026-12-23): a process that wants a phone waits in
  a line beside its hold (`queue_cli.py`, next to `hold_cli.py`:
  `<hold>.queue`). A keeper waiting there takes the hold within seconds of its
  release. A sitting that would take the hold itself reads the phone busy
  while one waits, and polls as for any busy device: at its choice, at its
  preflight, and once more right before the hold, under the line's own lock
  (`<hold>.queue.lock`, which `queue_cli.py` takes for every change of the
  line), so a keeper that queued meanwhile goes first and one that queues
  later finds the phone held. A lock file that cannot be opened means busy;
  the hold is never taken past the line unlocked. A waiting keeper is an entry
  whose `waiter` is a live process that started before the line's last write,
  whose command line is this entry's `queue_cli.py wait <hold> <script> <owner
  pid>`, and whose `owner` is alive. Not counted: entries with no live waiter, entries
  without the field (older keepers, whose life cannot be read: a stale one
  would stop the phone for good), and the entry of a live holder. A keeper's
  sitting (`--hold-held-by`) holds the phone already and does not read the
  line.

The Mac's measurement window is unchanged: a phone sitting's heavy host steps
(pushes, hashes, the summary, the page) wait for an open window as before
(`host_stage`), whichever firing started the sitting. Which of them run while the
phone is held is §14.

**Installing.** `python3 scripts/dashboard_plists.py --out <folder>` writes one
plist per firing from the slots and the template
`ops/dashboard-v1/com.edge-llm-bench.dashboard-v1.plist.template`. It prints,
for each label, the lines that install, check and disable it. It installs
nothing: enabling a firing is the owner's step (§7). The shared firing's plist
keeps its label, command and times, so the loaded one can stay. Each phone's
own firing is a new label to bootstrap. Its launchd output goes to
`logs/dashboard-job/launchd.<key>.out` and `.err`.
`scripts/dashboard_job_selftest.py` ("own firings") pins all of the above.

## 13. The phone's line, one part at a time, and the night's sends (2026-12-23)

§12 gave each phone a firing of its own. That firing still only read the
phone's line and polled while someone waited in it. This section has it wait
in the line, give the phone back between parts, keep a free-space floor while
a part runs, and send model files only outside the night's measuring hours.
The settings are in `schedule.json` (`_line_doc`).

**What an evening step made ready is what the night runs.** The evening step
begins on origin/main, sends the phone the builds that its lists name, and notes
the commit in `logs/dashboard-job/night-plan-<key>.json` with the firings that
follow, those by day included (`scripts/night_plan.py`). Until the next evening step every firing stays
on that commit, and no post moves the checkout while one of them is still to
come: a list of a newer commit can name a side build that no phone has, and is
then skipped as a whole. What is pushed in between, a version pin too, counts from
the next evening step on; the firing's ledger line says so when there is
anything. The phones run from one checkout, so an evening step that finds
another phone made ready stays on that one's commit. Each sitting writes the
version pins it began with into its `SESSION.json` (`pins`: their commit, and when
it was origin/main's), and `scripts/session_check.py` reads the sitting by them,
also when it is checked again after the pin moved. A pin that moved before the
evening step is the night's pin: the evening step puts the pinned LiteRT-LM or
llama.cpp build into the phone's own folder too, or says why it does not
("The phone's own builds" below).

**Every other firing begins on origin/main.** A firing (`auto`, the evening step
too, not a dry run) first brings its checkout to origin/main and starts itself
again with the code, the schedule, the lists and the builds of that commit
(`dashboard_job.begin_on_main`). Until 2026-12-23 only the post after a sitting
did that, so lines pushed at 19:00 were neither sent at 20:30 nor measured at
02:00. It is the post's own fast-forward (docs/dashboard-autopilot-v1.md) with
the same rules: not under a running sitting, not over local changes, only with
`push_bench` on, and on another branch than main only when
`DASHBOARD_POST_FF_BRANCHES` names it. Firings that launchd starts in the same
minute take turns and do not count as sittings to each other until they are
through. A post that works in the checkout is waited for, up to five minutes,
and does not count the waiting firing as a sitting either: it brings the checkout
to origin/main, and the firing starts on that. While somebody moves the checkout
no firing begins its sitting; after eleven minutes it does all the same. Before the checkout moves, the new commit is tried: its own code,
unpacked in a folder of its own, loads the schedule, the week's lists and every
module and program a firing uses (`--starts`, a few seconds, no phone). A commit
that does not start is not moved to, and the line names it and its error. A
move that was cut while git wrote the files (the power) is put back by the next
firing before anything else (`dashboard_post.mend_move`). The files of
`results/summary/` are built at the end of every run and change with every post on
main: they never hold the move back. The firing takes main's and builds them
again, so that a sitting that is on no main yet keeps its rows; when the builder
fails on a record, main's stay and the firing's ledger line says so. When the move cannot
be done the firing goes on with the tree it has, and its ledger line ends with
"the checkout stayed behind origin/main" and why; the evening step and a night
firing with nothing left to measure, which write no line of their own, write
one then (EVENING, NOTHING); so does any other firing that wrote none. A phone's
own firing that finds work left and turns the phone down before its first run (the
iPhone's idle hours or window, a night that is over) writes a NOTHING line with the
reason. A post still moves the checkout untried, so that
the results get onto main; when the job does not start with what it moved to,
the post's ledger line says so the same morning. A log line that a full disk
does not take is dropped and the sitting goes on. And a firing that ends without
a word of its own (it does not start, breaks, is killed) gets its line from
`./bench`: DIED, with its arguments, its exit, its last error and the commit of
the checkout.

Four questions come up at several steps of a sitting. Each has one answer in
the code, and every step asks it there:

- who has the phone: the job, from the first byte of the hold to its release
  (`PhoneHold`; the facts more than one process reads are in
  `scripts/phone_line.py`);
- which model files a run needs, and whether the phone holds them: the runner
  (`run_cell.cell_copies`, `run_cell.phone_states`), which also sends them;
- whether the phone has the side builds a run launches:
  `dashboard_job.android_side_builds_missing`, by the runner's own witness;
- whether a run can start now: `dashboard_job.part_state`.

**Waiting in the line** (`own_firing_line`, default on). A phone's own firing
(`auto --only <key>`, not a dry run) joins the phone's line through a keeper,
`scripts/line_keeper.py`. `queue_cli.py` ranks a waiting entry by the start
environment of its keeper process. The keeper is started with
`QUIET_CLASS=bench` and without any `QUIET_LANE`, so the entry waits at the
bench rank of the host's priority table, and the job's own processes keep their
environment. The line's own rule decides the turn: rank, then arrival, then any
`front` moves.

The keeper only waits. In its turn it creates the hold in the job's name, says
so and ends; no keeper runs during a sitting. From then on the hold is the
job's, as in a sitting that takes it directly, and the sitting takes the
phone's other hold names as in §12.

- It waits only while the phone's `release_by` still leaves room for the
  anchor phase and the next run that can start (below). The room is each run's
  start length (`hold_eta.Sitting.start_length`) plus `GATE_RESERVE_S`. The
  latest start is a time of day, not a length: the keeper takes no turn that
  comes after it, and the job stops waiting for the keeper soon after it
  whatever the keeper does. The ledger line (BUSY) then names the holder and
  the entries served before it, with their ranks. Without a `release_by` the
  wait is the busy window.
- On every way out the keeper takes its own entry out of the line, never one
  of another keeper, and a hold it had created goes back. A signal that comes
  while the hold is being created is acted on when its record is written. A
  keeper killed hard leaves an entry with no live waiter, which blocks no one
  (`queue_cli.py`). The next keeper of the same script removes it as it joins,
  in the same change of the line (the stale-entry rule). A second keeper of the
  same sitting is refused and leaves the first one's entry as it is.
- The shared firing and runs by hand take the hold directly, with the line
  read under its lock as in §12. They see the own firing's keeper as a keeper
  waiting. An own firing that finds a sitting by hand on its phone looks again
  every busy poll, within the busy window, and joins the line after it.
- `./bench dashboard-job auto --only <key> --dry-run` prints when the firing
  would stop waiting and how the line stands now (`queue_cli.py list`).

**The hold under a run.** Everything that uses the phone runs in a session of
its own (`run_on_phone`). Its process groups are written into the hold before
it starts and while it runs, those a nested `timeout` opens too. A job killed
hard leaves its hold behind, and `device_hold.dead_hold` keeps the phone from
other processes until the last process of those groups is over; then the next
keeper takes it. The job itself gives the phone back once, whatever ended the
sitting (an error, a TERM, a stop between two names), and only after nothing of
the run is left on this host: its processes, and its adb connections through
the send limit's proxy. After a run that was cut short or ended with an error
the job also looks for its engine in the phone's process list, since the end of
an adb shell on this host does not end it. The engine gets 3 seconds to end by
itself, then a TERM, then a KILL; what still runs after that is named in the
log. If the hold stops naming the job while a run is on the
phone, the run is stopped, its campaign is marked `LOST` and is not posted, and
the other process's hold is left as it is. The release estimate (§10) is written
into the file that was read, so it can never land on a hold another process has
taken meanwhile.

**Which run can start.** `part_state` answers for one run: it can start, or it
was made or given up earlier in this firing, or it is too long for a night
(§11), or a side build that a row of the pinned releases launches is missing or
differs from `android/engine-pins.json`, or its model files are not on the
phone in the no-send window, or the free space is too small for it, or it would
take the phone below its floor. The same answer
is used for the time the firing may wait in the line, for the start test before
the anchor phase, again when the phone is the sitting's, for the release
estimate (§10: a run that cannot start is not counted), and right before each
run. A run that cannot start therefore never holds up one that can, and the
anchor phase does not run when no run can follow it. This check applies to
every Android sitting, the shared firing's and those by hand too. A dry run
plans what the sitting would do; when no run can start, it says so and plans
as if each could.

**One part per sitting.** A sitting of an own firing runs the anchor phase and
one part. A device with storage halves always runs them as parts. After the
part, the sitting checks the phone's line. If a keeper waits there, the sitting
gives the phone back and the firing joins the line again for the next part.
If none waits, the next part follows under the same anchor phase. A new
sitting repeats the anchor phase. Set `own_firing_part_yield` to
`"always"` to give the phone back after every part. Each sitting writes its
own ledger line and goes to the post.

A firing makes a run at most once, whatever came of it; what it lacks is left
for a later firing. A sitting that made no payload run is not a measured
sitting: it ends BUSY or DEVICE, nothing is posted, and the firing stops. A
retake with no room that night stays pending and says so in the ledger; the
week's runs go on. A retake that finds the phone busy is asked for again after the
busy poll, within the busy window, like any run. One that was refused and is tried
again on the same day gets campaigns of its own (`…-r2`), so no number is the
median of both tries. A retake counts as done only when its run was made with a
record for every row.

**Measured lengths.** A run's start length already took the larger of its
counted length and its newest measured rounds. `hold_eta.history` used to read
only the phone's newest 16 job logs. It now looks further back, up to 120
logs, for a planned run that those 16 do not measure. From the older logs it
takes only that run's own lengths.

**The free-space floor during a part** (`free_floor_gib` per device: S26 60,
Pixel 11 Pro 30, Pixel 8a 15). Before each part, the job checks what the part
will still add to the phone: its footprint less what of it the phone already
holds, and at least what it still sends plus 1 GB. A weight cache that another
part left for a file this one runs on the GPU only is not in its footprint, so
it does not count as held. Free space less that amount
must stay at or above the floor; free space that cannot be read fails the
check. A part that would go below is skipped that night, and the log line gives
the figures. When no part passes, the firing runs nothing and writes a DEVICE
ledger line with the figures.

The footprint is the entry's `min_free_gb`, a measured value (the job logs what
each part took), or the size of its files, whichever is smaller. The files
count once each, and a file LiteRT-LM runs on the CPU once more, for the weight
cache it writes beside it. That count is up to 20 % above what was measured for
the halves of the weekly set, and at most 0.1 GB below. It takes over when the
files or the engine got smaller and `min_free_gb` stayed: on 2026-12-23 the
S26's half `a` had 18 GB in the schedule, 14.7 GB of files and caches, and
11.0 GB measured. An entry without `min_free_gb` has the count of its files
alone; when this host lacks one of the files, `min_free_gb` stands alone. The
whole set has its `storage_gb_full`.

A weight cache belongs to the parts that run its file on the CPU. For a part
that runs the file on the GPU only, a cache another part left there does not
count as already on the phone, and it may go when room is short. A file whose
rows the phone leaves out (`exclude-on`) does not count either.

**The room for the next part.** A phone does not hold all of its week at once,
so the copies on it change from part to part. When a part lacks room, for
itself or for the phone's floor, these go, in this order, as many whole models
with their caches as it needs:

1. the copies of parts that have their admitted session of the week, less those
   a part still to come needs too;
2. in a sitting, for a storage half: the other halves' copies. In the evening
   step: those of the week's parts that are not expected tonight, the last of
   the week's order first (they are sent again on a later evening);
3. in a sitting only: the copies no file of the phone's week uses.

Nothing goes when all of that would not be enough, or before the part is known
to start by its `release_by`. Never deleted: the part's own copies and the
anchors', in the evening the copies of every part expected tonight and of every
pending retake, at night the copies sent ahead for tonight or for a retake and,
in the no-send window, those of every later part of the sitting. The evening
step names only files of the phone's own weekly parts, so nothing else on
the phone goes. Every deletion is a log line with its size, and each is
made with the phone held.

A part without room tonight often has it on a later evening, when the parts
before it are done and their copies may go. One that would have no room even with
the copies of every other weekly part gone waits for a person. The evening step
then writes a DEVICE line into the ledger for each evening until the room is
there: `<tag>: <GB> GB free, needs <GB> GB, evening <n>`, where the second number
takes those copies as gone and `n` counts the evenings in a row. The night's own
line repeats it beside the copies that are missing.

Step 2 of the evening is what gets a phone from one week into the next: on a
Monday nothing of the new week is done, and the last week's copies still fill
the phone. `scripts/dashboard_job_selftest.py` walks whole weeks of evenings and
nights with the real schedule and file sizes. It uses the run lengths in `scripts/testdata/phone-week.json`
(synthetic for both Pixels) and prints for each phone which parts ran,
which never did and why. `scripts/model_list.py write` puts the size of a new
followed model's files there; a file in a hand-written list needs its size added.

**The followed models' table in parts.** `matrices/dashboard-tracked-v1-android.cells`
takes about 45 GB on the S26, more than the phone can
make free. `scripts/model_list.py write` also writes it in parts by size,
`matrices/dashboard-tracked-v1-android-<n>.cells` (`docs/model-list.md`,
`part_gb`). A phone runs the parts when its `extra_cells` name all of them in
place of the whole table, each with a tag of its own and without a
`min_free_gb`. `write` keeps those entries in step with the parts, with the
hours of a new or changed part estimated from `phone-week.json`.

**The send limit** (`pc_send_limit` in the schedule). This host
reaches the Pixels through the Windows PC's adb server, over a link that
other work on the PC shares. `adb push` has no rate option, so the job puts a
proxy in front of that server (`scripts/adb_throttle.py`). The proxy passes
every adb connection on unchanged and lets the bytes sent toward the PC flow
only as fast as a token bucket allows. The bucket is one file under a lock
(`logs/dashboard-job/.pc-send-bucket`), so both phones' jobs and the evening
step share one budget. A connection that ends by an error is ended both ways,
and what a stopped send had still on its way is dropped. The start tests count
a send at the phone's share (the rate divided by the number of phones named): a
part whose copies are not on the phone needs that time first. Set `mb_per_s` to
0 or the setting to null when the link is wired again.

**No sends in the night** (`no_send_window`: 02:00 to 07:00). While the window
is open the job sends no model file from this host to any phone:

- before the anchor phase, the anchors' copies must be on the phone;
- a file this host has no copy of cannot come at all, since nothing is
  downloaded. One log line names it, its rows stay out and the rest of the part
  runs (below, "A row without its model file"). Only a part of which nothing is
  left, or whose anchor lacks its file, does not run;
- a part with any other copy missing waits for the window's end or another
  night, and the log names the copies. A copy counts as missing when the runner would send
  it: it is not there, its size or its checksum differs, or one file of a
  folder is absent. Copies this host built itself (a `file=` path, an
  ExecuTorch export, an ONNX folder) count like those of the Hub cache;
- before the window, a part whose sends would not be over at its start waits
  too;
- a part that starts before the window and may still run when it opens (a run by
  hand in the evening) gets all its missing files before its first row. The
  runner alone would send each file when its row comes, and the later rows would
  find the window open;
- as a guard, the runner (`run_cell.push_verified`) refuses a model push while
  the window is open (`BENCH_NO_SEND_WINDOW`). It reads the clock again right
  before the push, since the push may have waited for this host's measurement
  window. A push that is still running when the window opens is stopped, and its
  part of the file leaves the phone.

Prompts and tokenizers are small inputs and still go. The iPhone app
downloads its own models on the phone; the job sends it only the Core AI
bundles, which are on no server the app asks (§17).

**A start after the night.** `release_by` is the end of the night a firing
belongs to. A firing that starts after it (the host slept through the night)
does not take the next night's: the phone is reported as "too late" and nothing
runs. A run by hand names the device, or gives `--release-by`.

**The evening step** (`evening_send`: 20:30 to 01:50). `./bench dashboard-job
auto --only <key> --evening-send` sends ahead the side builds and the model
files that tonight's expected parts do not find on the phone. The expected
parts are the pending retakes, which the firing runs first, and then what the
week of the phone's next firing still lacks (on a Sunday evening: the new week;
none when the week is done), as far as they end by the phone's `release_by` from
that firing, one sitting each, counted as the firing counts them.

- A part that cannot run tonight (too little room, no file of it on this host, a
  side build that cannot be sent, a send that failed; for a build that only its
  `beside=` rows launch see §17) gives its hours to the next
  one, as the firing passes over it at night. The log names the reason and the
  new list of the night. Its own copies on the phone may then go for the others, a
  retake's never.
- When a sitting by hand has the phone as the step begins, the step looks again
  every `busy_poll_minutes` until its end.
- When adb does not list the phone, as the step begins or while it sends, the
  step looks again every `busy_poll_minutes` until its end and then goes on.
- It sends one file, or one side build, per turn in the phone's line and gives
  the phone back in between, so short phone checks can get in.
- A side build whose send fails is sent again at once, and a third time
  `busy_poll_minutes` after everything else is over. A model file has its second
  send only when the connection to the phone broke.
- When the coming night would measure nothing on the phone (adb does not list it,
  or none of the night's runs could start: a side build or a model file that is
  not there, no room; asked as the firing asks it at its start), the step
  writes a DEVICE line into the ledger, "nothing would start on the phone
  tonight" and the cause, and calls a person at once with the command of
  `morning_call` (`ops/local-paths.json`). The morning report has it among
  the first findings, unless a sitting ran on the phone after all.
- What to send is decided with the phone held, from the files and the free
  space as they are then. The floor is held against everything this part and
  the parts before it still add, their caches included.
- The files of the anchor rows go first when the phone lacks one: no run of the
  night starts without them.
- It sends the very file this host checked, under the send limit and with the
  runner's own checks: the file of the Hub cache at the row's revision, an
  export, each file of a folder. No model file is downloaded: one this host lacks
  is named in one line and the part's other files are sent.
- It makes room for a part's files as described above, also for a part whose
  files are all there and that lacks room for its caches.
- A copy of the right size whose checksum marker is missing is hashed the first
  time a sitting holds the phone, and the hash that was found is written as its
  marker. A wrong copy is then known as one, and the next evening sends it again.
- A part gets its files only when all of them would be over by the end of the
  step. A send still running at 01:50 is stopped with
  every process it started.
- What is on the phone for tonight's parts and the retakes is listed for the
  night in `logs/dashboard-job/sent-ahead-<key>.json`, and no cleanup deletes
  those copies that night. The step's log is
  `logs/dashboard-job/<date>-<key>-evening.log`.
- `scripts/dashboard_plists.py` renders one evening plist per phone
  with an own firing, the iPhone's for its own check of §17 (label
  `com.edge-llm-bench.dashboard-v1.<key>.evening`), and none for a
  machine of its own (§22).
  Installing it is the owner's step, as in §12.

**Side builds in the evening step** (`android/README.md`, "Side builds"). A
build that a list of tonight launches (`engine-build=`, an ExecuTorch runner)
and that is not on the phone goes over before the list's model files:

- Its files come from `android/bin/` on this computer. Without a folder there, a
  LiteRT-LM build comes from the public archive that `releases/index.json` names,
  and a llama.cpp release from `android/scripts/fetch_llama_android.sh`
  (`scripts/side_build_fetch.py`). Every file that its entry in
  `android/engine-pins.json` lists must have the SHA-256 given there before the
  build is kept or sent.
- On the phone the files go into `engines/<build>.part`. The phone reads the
  SHA-256 of each back, and one rename gives the folder its name. A send that is
  stopped or cut off therefore never leaves part of a build under that name.
- A folder that is there without the tool a row launches (a build laid before
  its rows began to start another of its tools) gets the files it lacks, read
  back in the same way, the tool last. Its other files stay as they are.
- No file of a build that is there is written over. When one differs from its
  pin, the log says so and the rows that launch the build are left out, every
  night until a person removes the folder; the next evening then sends the
  build. The files are read only while the phone is held: by this step before
  each send, and by every sitting before its anchor phase. An evening that has
  no file to send for the list only says that the build is there by name.
- A build that cannot be sent (no pin, no public archive, a file that differs) is
  named in the log with the step by hand. Its rows are left out tonight, and a
  list with no other row is left out of tonight's expected parts.
- The flat llama.cpp build (`android/README.md`, "Push runtime to the device")
  is pushed by hand.
  When its `llama-server` is not on the phone, the log says that tonight's
  firing will not start.
- The free-space floor counts a build like a model file.
- Builds on the phone that no pin and no weekly list of the device names are
  named in the log. The step deletes none.

**The phone's own builds in the evening step** (since 2026-12-23,
`scripts/flat_build.py`). Rows without `engine-build=` run the LiteRT-LM and
llama.cpp files that lie directly in `/data/local/tmp/llmbench`. They were put
there by hand, so after a pin had moved a night was measured to its end on the
build before it, and then held. The evening step reads them now, before anything
else, and puts the pinned build into the place of the one before it:

- It does so only when the pin's commit is on origin/main and every file there is
  the one of the pin before it, by SHA-256. Any other files are a person's: nothing
  is changed, and one ledger line says so with the command. The next evening step
  looks again.
- The pinned build gets a file that it lacks, or in whose place a program of another
  release lies. The one before it gets a program that it lacks, and is then replaced;
  without a library or `llama-cli` it is no known build, and a person's. No list is
  left out for a missing file alone; the preflight and the runner say which rows need
  it, and after two evenings that could not put it in the morning check calls a person.
- It takes a turn of its own in the phone's line, and first asks for the room: the
  new build twice and the old one once, above the phone's floor.
- The new build goes to `flat/<engine>-<tag>` as a side build goes to `engines/`:
  whole or not at all. The old one is copied to `flat/` on the phone and read back.
  For LiteRT-LM the engine caches and their markers go then
  (`deploy_litert_lm_android.sh --reset-caches`).
- One command on the phone renames the new files into place. The programs go first
  and come last. A cut before it leaves the old build as it was. A cut inside it
  leaves no program, so no row runs on a mixture of the two, and the second try or
  the next evening does it again. After two tries the old build is put back. A TERM
  to the job ends the change where it is, as a cut does.
- Files that only the old build had leave the folder, as on a phone that was set up
  new. For llama.cpp that is every `libggml-*.so`, which its programs load by that
  pattern.
- The old build stays in `flat/` until a sitting with rows of the new one has been
  admitted. The next evening step deletes it.
- While a phone has another build than the pin's, the lists that run it are left
  out, in the evening and at night (every sitting reads it again before its anchor
  phase), and the others run. The anchor row on Android runs llama.cpp: with
  another build of that one no list starts. A phone that does not answer that
  question keeps its lists; the runner looks before each row. The sitting's ledger
  line names the build and the lists, and the morning check calls a person when the
  evening step had tried and could not change it.

**A timing run on this computer.** A send costs this host some CPU time, which
a timing run on it would count as noise. When `ops/local-paths.json` (this
machine's own, not in the repository) has the key `mac_timing_lock`, the path
of a file that says a timing run is using this computer, the evening sends wait
for it:

- While the file holds a line, the proxy (`scripts/adb_throttle.py`) lets
  nothing of a model file through. When the line is gone the send goes on at its
  rate. The connection stays open, so adb sees a slow link. A phone on this
  host's own cable is reached through such a proxy too, without a rate limit.
- Commands and small inputs (the first 1 MB of a connection) always pass: a file
  check that waited would look like a phone that does not answer.
- A line that names a process (`pid N`) which is gone does not count.
- A run that only checks answers and times nothing does not hold a send up: its
  line stands in a second file as well, the first one's name with `.accuracy`
  added, or `.gpu-alone` when it wants the GPU for itself. Another line in that
  file says nothing.
- The pause does not count as the send's own time. A send that needs more than
  45 minutes of its own time is stopped as stuck. One that still waits at 01:50
  is stopped there like any other, and its part of the file leaves the phone.
- The log line of the file says how long it was paused in all.
- The phone stays held during a pause.

The fetch of a side build waits for the end of the timing run before it starts.

Without the key nothing waits. A sitting's own sends do not use it: they wait
for the host's measurement window before they start (`host_stage`).

One limit. A retake is sent for on the evenings before it runs, so one queued
after the evening step, with a file that is not on the phone, waits for the
night after the next evening. A retake that finds no room stays pending until it
expires.

**A newer release beside the pinned rows** (`beside=`,
[dashboard-cells-v1.md](dashboard-cells-v1.md)). The lines that
`scripts/version_trigger.py` adds to the phones' lists run after their pinned
lines in the same session, and the nights count them:

- Order: a list goes before all others while it owes such a release numbers, that
  is until a counted session of it has records of that release (§16), so a release
  has its rows after the first nights of a week. Rows that a gate put off earlier in
  the week still go first. A list that has run this week does not run
  again for a line added since: that line's first night is in the next week.
- Time (`hold_eta.Sitting.run_lengths`, the one place that says how long a list
  takes): a list's newest measured length is of the lines the list had then, and
  `expected_hours` is of its pinned lines, so the launches of lines added since are
  added, and those of lines taken out since are taken off (`hold_eta.history`,
  `made`). A launch of a newer release has its own length in the logs. It is
  planned at that length, at its pinned line's at least, and all launches of a
  build together at no more than the budget of §17 on top of their pinned lines'.
  A launch that nobody has measured takes the pace of the list's other rows, their
  time by their cooldowns. No list is planned shorter than its cooldowns, a
  llama-bench run having two.
- The time limit of a list's run (`timeout_hours`) is for its pinned rows too, and
  grows as the list does (`run_limit`).
- How many lines a release brings: the trigger adds lines while the list still ends
  in one night and the week takes no more nights than without them, or seven
  (`hold_eta.PhoneWeek`). The week is counted as the job runs it: a night has one
  anchor phase, a list that no longer fits lets a shorter one go ahead, the
  phone's hours by day (§19) take lists too, and what one week had no time for
  begins the next.
- Space: LiteRT-LM writes a second weight cache for a file that the release
  runs on the CPU, in the side build's own folder. It counts for the run on top
  of its footprint. When a list with such lines has ended, clean or not, the
  caches of that build go from the phone with their firstEver markers, and only
  those: the pinned release's caches and the files stay. What a stopped run left
  goes when the next session closes. So the first launch of each such line
  builds its cache anew every week and is labelled firstEver.
- A phone needs only the side builds of the lines it runs: a line that
  `exclude-on=` leaves out there does not count.
- The anchor is judged on the pinned line's records alone (§4).

What a newer release may cost these lists when it hangs, crashes or is not on
the phone: §17.

`scripts/dashboard_job_selftest.py` pins the behaviour above ("the phone's
line", "the phone's hold under a run", "a timing run on this computer", "the runs
of a night", "the evening", "the side builds of the night's lists", "a newer release
beside the pinned rows", "the room on the phone", "the evening before a retake",
"whole weeks", "the night"). The line cases need the host's `queue_cli.py`,
`device_hold.py` and `hold_cli.py`: the folder `EDGE_LLM_BENCH_LINE_TOOLS`
names, or the one of `schedule.json`'s `hold_cli`. They run on macOS and Linux
and are skipped where neither has the tools.

### What a night gives its minutes to

A phone's own night has one limit for everything in it, its `release_by`. Up to there the
minutes go, in this order, to

1. on the first nights of a new version its most wanted pairs (§20), of at most
   `first_night_minutes`;
2. a pending retake (§3);
3. the week's lists, the rows put off or due again first; the lines of a newer version
   beside the pinned ones are part of these lists;
4. one sitting of repeats (§20), of at most `repeat_minutes`: the pairs the week has no
   place for, then what moved. The two share these minutes;
5. the page's open cells (§21): what is left, in at most four sittings. They have no
   minutes of their own.

Each begins when the one before it is over, so a short night takes from the end of this
list: first the open cells, then the repeats, and never a list of the week for one of
them. Only a first night comes before the week, and the list that has no time beside it
is made on another night. The evening before counts in the same order: what the runs
before it take is not free for the next one, and no file is sent for a run that has no
time.

## 14. What this host does during a phone's sitting (2026-12-23)

This host measures itself at night too, and a heavy step waits until its timing
window opens (`host_stage`). A phone that is held meanwhile does nothing. From
2026-12-03 to 12-21 the iPhone waited 333 minutes like this inside its sittings
and the Android phones 226 minutes for the summary alone. On 2026-12-18 the waits
made one part 61 minutes longer. The next nights read that length and found the
part too long to start.

**While a phone is held, only light steps run, and none of them waits.** Light
means under one CPU second in one process and under 64 MB of files. These are:

| step | CPU seconds (bench host, 2026-12-23) |
|---|---|
| copying the iPhone's records after a cell | 0.2 in this job's processes |
| matching or importing its native records | 0.07 |
| the runner's report | 0.04 |
| the admission of a session | 0.8 |

- Each writes its CPU seconds into the job's log (`phone host <step>: N CPU s`),
  and each run of a phone the sum of all of its steps. A step over the limit
  leaves a `WARN` there.
- The records are a few MB. The phone is asked once a session how large they are;
  after that the last copy says it. If the phone does not answer, the copy gets 90
  seconds and is not waited for. A copy of 64 MB or more waits for the window as
  before.
- Admission reads the session's own records. It no longer needs the summary.

**The rest comes after the phone is given back**: the summary, the leaderboard, the
dashboard and the post, in this order, after the ledger line. Each waits for the
window (`after_phone`). `bench matrix` leaves its summary to the job when the job
sets `BENCH_SUMMARY_LATER`; run by hand it builds the summary itself.

- When the firing goes on with the phone's next part and a timing runs on this
  host, these steps are left for the next gap, or for the end of the firing.
- Until the summary is rebuilt, the job reads the last days' sittings that it lacks
  from their own records (`load_rows`). So a firing that is killed before the
  rebuild loses nothing of the week.

**A list too long for a night.** Neither a whole night (from the phone's firing to
`release_by`, less the anchor phase) nor the time left holds the list by its newest
length. `long_list` in `scripts/dashboard_job.py` is the one place that says what
follows. Either way the other lists run, and the evening step sends their files.

- Its newest run was too long (its time limit ended it, or it took more than a night), but
  the median of its newest three whole runs fits: it starts once
  more, as the first list of a night and by that median. A second firing of the night whose
  run was ended does not start it: it has less time. This run is stopped two minutes before
  `release_by`, however far it is, so the phone goes back in time. A stopped run ends
  as `TIMEOUT` and is not posted by itself.
- Too long twice running (a stopped run counts), or by its median too: it waits, and
  the ledger line says `too long for a night (...): it waits, the next step is to
  split the list`. A list with one run on record that was too long waits as well.
  Shorter lists get their own length on record; `--release-by none` or `--cells` by
  hand runs it as it is.
- The lines of a newer release go first: a list that is too long with them, or whose
  time limit ended it while they ran, runs without them, and only what its pinned rows
  took by themselves counts against it.

**A list that came home short.** A list that ran is over for the week when each of
its rows has a number or a reason known beforehand (an excluded row, a row the
runner names in `SKIPPED.txt`), or when the rows without one were tried twice. After
a phone's payload run the job writes the others into its `SESSION.json`
(`not_run`, below) and names their count in the ledger line. A later firing of the week
takes these rows alone, in the rerun run above, and never the firing that lost them:
what kept them from their number is still there. After the rerun run, or a second
session of the whole list, the list is over whatever came of it. `week_rerun` in
`scripts/dashboard_job.py` is the one place that says which rows are due. The Mac's
lists and the lab units' keep their own rules.
The rows that are due once have a generated file and a run of their own (`rerun-once`), and it comes after the lists that had no
session this week: the list of these rows had one. This holds also for a list that was ended in the middle by its time limit
or by `release_by`, whose rows all have a launch or two of their three. The rows that are due until a session has them (`week` in
the table below) stay in the rerun run before the week's lists.

**One list of the rows that did not run.** `not_run` in a payload run's `SESSION.json`
names each row without a number or with too few runs once, with the reason (`why`, in words `said`) and
whether it is due again (`again`), as `scripts/not_run.py` has them. The week, the session check and the ledger read this list and nothing else.

| `why` | The row | `again` | Session check |
|---|---|---|---|
| `no-model` | did not start: its model is not on the phone (§17) | `no` | excused |
| `no-file` | did not start: its model file is not on this host (`CELL_NO_FILE` in `SKIPPED.txt`) | `week` on a phone; `no` on the Mac | excused |
| `file-too-large` | did not start: its model file is above the size limit this bench sets for the phone (`CELL_TOO_LARGE` in `SKIPPED.txt`; `models/tracked-models.json`) | `no` | excused |
| `no-tool` | did not start: its engine is not on the phone | `week`: until a session has it | excused |
| `program-too-old` | did not start: the program (on a phone the app) does not know an option of the row, such as `native-prompt=text` (`reason=program-without-native-prompt` in `SKIPPED.txt`) | `no`; on the Mac its part of the week counts as done; once the program there knows the option, a rung is measured once more by itself ([weekly-mac.md](weekly-mac.md), "Rows left out"), and a part without rungs is due again | excused |
| `release-left-out` | of a newer release beside the pinned one that was left out | `no` | excused |
| `gate-deferred` | its gate re-run did not fit before release_by (§11), or the list was cut before it (an Android phone's rows are judged after the last round) | `week` | excused; counted when its runs are on record |
| `no-number` | nothing says why it has none, or the iPhone's app did not answer whether it knows the option | `once`: one more try | missing |
| `few-runs` | has a number from fewer runs than its line asks for: a launch failed, or the phone went away between two rounds | `once` | counted; what lost the run holds the session |

A row with two reasons has the first of the table, and is due again when one of them
says so. A row of a newer release (`beside=`) is never due again alone: its number says something only beside the pinned row's of the
same session. A word the check does not know counts as excused and is named in its note.
A row that the runner skipped (`CELL_SKIP`) is in no list. The check counts rows, not
entries, and a row that has a record all the same is marked `recorded`, so none counts
twice.

**A row whose model file is too large for the phone.** A phone can go down with a model
file larger than any it has run, so this bench sets a size limit for each phone (`max_file_bytes` in
`models/tracked-models.json`). The lists of the schedule keep such a row off by
`exclude-on=`; the runner asks once more before it starts any row, because a repeat has
its row from the list that ran before and a list made by hand has none. The row gets
one `CELL_TOO_LARGE <row> | <sizes>` line in `SKIPPED.txt`, and the rest of the list
runs. A phone that is not in the schedule has no limit. The week's exceptions in
`models/phone-size-exceptions.json` apply here too. The runner checks the file's
content on the phone before launch. A local restriction to daytime still applies.
To let another file through, name it in a table of this computer (`"phone_large_files"` in `ops/local-paths.json`, a path to
`{"files": [{"phone", "engine", "place", "name", "bytes", "sha256", "day_only"}]}`;
`place` is `cpu`, `gpu` or `npu`, `name` the file's name on the phone): only that
content on that phone, engine and processor goes on, with `day_only` from 8:00 to
20:00 alone.

**A row without its model file.** A row whose model file is not on this host is not
started while nothing is downloaded (an ExecuTorch export, which never is, at any
time). It is no failure: the runner writes one `CELL_NO_FILE <row> | <file>` line into
`SKIPPED.txt`, the row stands in `not_run` as `no-file`, the check of the
sitting makes a note of it, and the rest of the list is posted. The ledger line says
`left out, model file not here: <file> (<rows> of <list>)`, also for a list, or the
night's anchor, that cannot start at all without it, and the morning check names each
file once with the command that fetches it (one call for all the files on a disk that is
not mounted). `SKIPPED.txt` is published, so it does not say which disk; the log does. A row that was not started was not
tried: it stays due in the rerun run until a sitting starts it, and while its file is
still away that run does not take the phone. On the Mac the rows are left out by the
download before the sitting (docs/weekly-mac.md, "Rows left out"); they come again with
the next week's list.

**A sitting that was cut.** A sitting that ended before its `SESSION.json` (a crash,
a restart, a kill) counts for nothing: its lists are still due, and the phone's next
ledger line says `the sitting of <date> was cut: its lists run again`. The job tells
it from a run by hand, which writes no `SESSION.json` either and covers the week's
whole plan, by the anchor folder beside it, and at a lab unit by the campaign's name.
A lab unit's sitting that was cut after it had started cloud sessions waits for a
person, as one that was not admitted does.

**A run whose folder is not here.** The numbers of a run stand in `results/summary` too, its list only in its `SESSION.json`. When
its folder was renamed or moved, or the clone was made without `results/raw`, the job reads the `SESSION.json` of the last commit
instead (`scripts/gone_runs.py`): the week counts as if the folder were here, a finished one stays finished, and a run that was
withdrawn stays out of the measured lists. The lab unit also reads evidence of prior attempts from the commit, and the Linux firing
reads how many rows its list covered. When the last commit has no such folder either, a run of a phone on this host counts for no
list. Its line in the job's log names it, and what the week lacks runs again. For a lab unit or the Linux host, a
summary row still holds off another automatic run. The morning check names the missing folders it finds and gives the command that
restores tracked folders missing from a full checkout. If Git times out, the log and morning check say so. A gap run (§21)
counts only cells with records in this checkout.

**A sitting that owes its post.** Before the ledger says that a sitting is done, the job notes in `logs/dashboard-job/<key>-post.json` that its post is still to
come. The note goes when `origin/main` holds the sitting's dirs (with `push_bench` off: when a commit does), or a post gave them to a
person (`REVIEW.md`; one that only names the rows which stayed out of a commit does not count), or the post step holds the
whole sitting or was told to keep it out (`logs/dashboard-job/held-rows.json`): that one looks at it again itself. A sitting of
which only rows are held still owes its post until the rest is there. When the firing ends before its post did (a kill, a restart, also between the commit and its push),
or the post gave up waiting for `logs/dashboard-job/.post.lock` (120 seconds for the Mac's own post, 30 minutes for a phone),
or the sitting was cut in a later part,
the next firing of that device posts the sitting, also when it finds nothing to
measure; the shared firing does it for a phone without a firing of its own. After three posts that left no commit one ledger line names the command for
a person. A sitting measured with `--no-post` gets no note.

**A part is posted for itself.** The week counts a part as soon as it has its
`SESSION.json`, so its post is owed from then on. When every part of a sitting came
home whole, one post takes them all. When one did not (rows without a number, a
launch that failed, an error, a phone that went away, the time limit), the anchor phase and the whole parts
go out together (`--allow-subset` names the part left out), and the other part gets a
post of its own, so what the check finds in it holds no other part. After a sitting
that did not exit 0 the parts that are not whole are not posted: a person looks at
them. `sitting_posts` in `scripts/dashboard_job.py` says which posts a sitting has.

**A length on record is the time the phone worked.** `hold_eta` takes the waits in a
log (`phone host <step>: waited N s`) out of every length, also in logs written
before this change.

## 15. A change of the week for some days (2026-12-23)

`for_now` in `schedule.json` changes the week of a phone until a moment and leaves the standing week as it is:

- `until` (`"2026-12-27T20:00"`, local time) is compared with the time a firing **begins**. A night that has begun is never
  cut by it; the evening step asks with the time of the night it sends for. From that moment on the job, the evening step and
  the morning check read the schedule as if the block were not there. Nobody has to take it back; the block and its cells
  files can go any time later. To end the change early, set `until` to a time that has passed.
- `devices.<phone>.first`: the lists that run first, in this order. An entry with `cells`, `tag` and `expected_hours` is a list
  that exists for these days alone; a tag alone is a list of the standing week.
- `set`: the halves of the weekly set that stay its set. The set runs before every other list, so it keeps the halves that
  have run this week; the others follow after `first`. Without `set` all of them stay. A half that follows runs under the
  phone's whole `timeout_hours`, not under an extra file's one hour (`list_limit`).
- `instead_of` in an entry: the standing lists whose rows the entry has. They rest meanwhile, and so do the lists in `rests`,
  each with a word why. The ledger line of every sitting names them.
- `week`: for a standing week that is written ahead and begins at `until`. It holds the lists that the new week has no more, the
  halves of the set (`split`) and the extra files that ran behind those of every week (`extra_cells`), and the old
  `timeout_hours` where the new week has others. Until then the phone's
  week is the one with these lists, and `first`, `set`, `instead_of`, `rests` and `again` name lists of that one.
- `waits_for` in an entry: the name of an engine build. While no row of its cells file has it as `engine-build=`, the entry is
  not in the week, and the lists of its `instead_of` run, unless another entry names them too. The day the rows name the build, the
  list is there.
- `env` in an entry, of the standing week too: for the runs of this list alone, whether it is an extra file, a half of the
  weekly set or a monthly list started with `--cells`.
- **No block re-runs where two are compared.** A phone's list with one row twice, by two engines or by two builds of one, runs
  with `GATE_RETRY=0`: a row that is run again after the last round has nothing beside it, and the pair is lost. That goes for
  every run of a phone: the week's lists, the rerun run, a retake, a gap run, a list by hand. The job reads
  it from the rows before each run (`turns_env`, `scripts/side_by_side.py`), so a program that writes a newer release's line
  into a list changes nothing else. A newer release that the run leaves out does not count, nor do two builds without `beside=`
  (the S26's `stress`). An entry may say `GATE_RETRY: "0"`; the word does not count, and one that is not what the
  rows say is named in the log. Its rows keep their scatter mark, and a list that its limit ended owes no re-run. The gate
  still looks at each row: a row below half of its last
  night, a launch at less than half of the others, a start on a warm device each get a line in the run's
  `session_provenance.txt` (`no gate retry <row> verdict=LEVEL 42 (below half of its last night; …)`), nothing runs again, no
  record is put aside, and `scripts/session_check.py` repeats the line as a note.
- `again`: `{"t": "2026-12-24T12:00"}`, standing lists that run once more this week when a newer release has lines in them
  (`beside=`) that no session of the week has captures of. The moment says from when on the lines can be there: a list that
  has had its sessions before it, one or more, runs once after it. When the week's only session is a later one and has no
  captures of the release, the list runs once more too. So a release that never answers takes at most one night from the
  others. Without such lines `again` changes nothing: a list that has run is done for the week.

The order of a changed phone is the one written there: a list with a newer release's lines takes its place in it and does not go
before the others (§16).

`check_for_now` refuses anything else with a word: an unknown key, phone or list, a file that is not there, a list twice.

**The nights of 2026-12-25 to 12-27.** The first night has llama.cpp b13642 beside the pinned b13368 on every phone, in the text
rows of Qwen3 0.6B, on the Pixels of Qwen3 1.7B too. On the Galaxy S26 those of Qwen3 1.7B and Gemma 4 E2B follow in the second.
They are in lists of one model each, `beside-qwen17`,
`beside-qwen06` and `beside-e2b`, with LiteRT-LM's CPU rows in each but the S26's `beside-qwen06`, which leaves the first night room to
spare. Check `exclude-on=` for the phones that omit these extra rows in `a` and `t`.
Qwen3 0.6B's short chat on the CPU has b13642 beside LiteRT-LM in turns, in `a`, in the S26's `native-gpu-2` and in the Pixels'
`beside-qwen06`. The pinned llama.cpp runs it as the anchor, three times at the start, and a list names a row once. So that the two builds
are in turns too, the pinned one has a line with `beside=b13368` of its own in these lists, not in `a`: its records are in the data under
that name, and no table shows them. On the Pixel 8a use `native-qwen06` for the two builds.

The S26 had no pair of LiteRT-LM and llama.cpp on the GPU in the 1,024 / 256 task measured in turns on today's builds.
`native-gpu-first` has four models (Qwen3 0.6B, 1.7B and 4B, Gemma 4 E2B) and begins the first night;
`beside-qwen06` runs behind it. E2B's UD-Q4_K_XL file has no hour there: on the GPU it runs by day, with LiteRT-LM beside it,
and its row for the CPU, in `matrices/nights-1225-s26-cpu-gemma.cells`, is in no night either.
`native-gpu-1` (MiniCPM5 2B, LFM3 1.7B), `native-gpu-2` (four smaller or older models) and `gpu-text` (the reply to a 1,024-token
prompt) come later. These three wait until their llama.cpp rows name b13642 (`waits_for`); until then the CPU lists take their hours.
The third night has `native-gpu-1`, `native-cpu` (Qwen3 4B) and `qwen06-1k`: Qwen3 0.6B's reply to a 1,024-token prompt on the CPU with
LiteRT-LM beside llama.cpp, a row that `beside-qwen06` has on this phone without LiteRT-LM. `native-cpu-e2b`, `native-gpu-2` and `gpu-text` come behind them, by
day, each when its files found room on the phone the evening before. The CPU and GPU rows of `native-e2b` and
`native-b1` are in these lists, so the two rest. Gemma 4 E4B stays in `native-b2`: `matrices/nights-1225-s26-gpu-4b.cells` and
`matrices/nights-1225-s26-cpu-gemma.cells` have its UD-Q4_K_XL file, 4.2 GB, and are in no night, because this file has
no run on this phone yet, and a file of that size runs by day first. On the CPU its rows wait longer (`exclude-on=`): how much memory
llama.cpp needs there has not been measured. Qwen3 4B's text rows are in the weekly list `b1`, whose turn comes after these nights.
`native-cpu-w8` (Qwen3.5 0.8B on the CPU, the 8-bit file of each engine) stands behind these: the first night or day with room
takes it. `npu1k-qwen06`, a list of every week, comes after it.

On the Pixel 11 Pro LiteRT-LM's GPU rows of `a` and `b1` come first, in `gpu-text`. `a`
(on the Pixels its halves `a1` and `a2`) rests, because its other rows are in `beside-qwen17`, `beside-qwen06` and `gemma2b-text`; the last one gives LiteRT-LM's CPU rows of
Gemma 4 E2B a llama.cpp beside them, with a file inside this phone's size limit. `gpu-text` and `beside-qwen17` have the first night,
`beside-qwen06`, `native-gemma2b` and `gemma2b-text` the second, `native-qwen4b` and `native-qwen06` the third. By day come `qwen4b-1k`
and `qwen4b-chat`, the text list `b1` (Qwen3 4B) split by task. `lfm3-gpu`, on both Pixels, has LFM3 1.7B
on the GPU in its file of 2026-12-19; the weekly lists keep the file before it until every phone has run the new one. `cpu-hymt3` has
Hy-MT3 1.8B on the Pixel 11 Pro's CPU, both engines with 8-bit weights. `native-a-cpu` rests on both Pixels: it is new in their week, and
`native-qwen06` has half of its rows in these nights. `t` has run this week and does not run
again there. `native-t` ran on 2026-12-20, with llama.cpp's general file on the CPU. It stands behind all of these; its next run
has the release's Snapdragon file, both engines in turns.

On the Pixel 8a `a` rests: `beside-qwen17`, `beside-qwen06` and `gpu-text` have its rows, and the first night. `native-qwen06`,
`lfm3-gpu` and `native-e2b` have the second. `native-e2b` has Gemma 4 E2B on the CPU: both files are above this phone's limit and
let through by name (`models/phone-size-exceptions.json`) after a run of each by day. Behind it `lfm25-cpu` has
LFM2.5 1.2B on the CPU, both engines with files of the same bits.

For Qwen3 4B, Qwen3 0.6B and Gemma 4 E2B these lists add llama.cpp's Q4_0 file: whether it is
faster than the Q4_K_M file on a phone's CPU is an open question (`methodology/fairness-rules.md`). On the S26's GPU Qwen3 1.7B, LFM3 1.7B and MiniCPM5 2B have both files too. Gemma 4 E2B and E4B get the UD-Q4_K_XL file, made from the weights trained for 4 bits: E4B's Q4_K_M is above the
size limit that this bench sets for the S26, E2B's above the one for the Pixel 11 Pro. A list has every file of its models, because two engines are compared
on a phone's CPU only within one set of runs; with too little room on the phone a whole model waits a night. Some lists repeat rows on purpose.
The GPU row of an `npu1k-` list is the NPU row's partner in the same session. The `beside-` lists bring two builds of llama.cpp
together. On the Pixel 8a, `selfpairs1` and `selfpairs2` come last. Each runs the same LiteRT-LM version from two folders to measure
the spread by chance. The corresponding lists for the S26 and the Pixel 11 Pro run by hand.

The evening step reckons which lists the night holds, one behind the other under one anchor phase, and sends their files. A list
that would end after `release_by` is passed over with a line in the log, and the next one that fits takes its hours, as in the night
itself. It keeps its place, so it is before those lists again in the next night. A lost night moves the order by one: the next night
starts with the first list that has not run, and what the third night would have had is left over. The S26's first night begins
with a GPU list: without the builds that its rows name (`engine-build=`) the job skips it.

The text list `t` is in `again` on the S26: when lines of a newer release come into it, it runs once more, though
it has run this week already. It stands behind the lists of these nights: before them it would push two of them out.

A list whose files are all above the size limit that this bench sets for a phone (`exclude-on=`) is not in that phone's week since 2026-12-24: it
would measure the anchor row alone. On the Pixel 8a these are `b1`, `b2` and `tracked5`, on the Pixel 11 Pro `b2` and
`native-b2`, on the S26 `npu1k-gemmae4b`. `_left_out_doc` in `schedule.json` names them. A list that is in
a phone's week with every row kept from it is left out by the job itself (`has_row`), and its ledger line says so.

Not every list of the week fits into these nights: the S26 leaves `t`, `b1`, `b2`, `npu`, the tracked table and ExecuTorch to
the hours by day or to the next week. A run that the last night of a week does not start is said as "not this week" in its ledger line, any other as "left for a later firing this week" (`later_words`).

For the Galaxy S26, `native_hours_case` checks each list's hours against the row times in
`scripts/testdata/native-row-seconds.json` and the runner's rounds and rests. Other phones use planning
allowances. `native_nights` simulates the three nights and the following night for each phone state.

## 16. The order of a week (2026-12-23)

One rule (`week_order`) orders every phone's week: **the run that is longest without a session comes first, and one never
measured comes before all others.** What a lost night or a full week leaves out is therefore among the first in the
next week, and a week after a full one has the same order as that one.

The rule works inside each group, and the groups keep their places:

1. the storage halves of the set (`split`);
2. the extra files marked `every_week`, always in the schedule's order;
3. the other extra files.

With one night a week the storage halves take it every time, and the lists behind them come only where that night has time left.
That is so without a newer release too, and no rule here changes it.

The iPhone's parts are one group. The Mac's keep the schedule's order, since its timing queue takes them.

**A newer release goes before all of these** (`release_first`), and only as long as it has to:

- A list goes first while it owes the release numbers (`owes_release`): it has a line of that release (`beside=`) that the
  phone runs, and no counted session of it has a record of one. `SESSION.json` names them under `releases`. After that
  the list stands in the week's order again, though its lines stay. Several such lists go in the schedule's order.
- With `repeat_minutes` on (§20), and on a phone with `first_when_due` in its entry of `ops/dashboard-v1/schedule.json`, a
  list goes first again while a row of it moved on one night and waits for the next, for a release beside the pin and for a
  pin that has moved alike.
- At most three of a week's seven nights go to such lists while another list has had no session for two weeks. The rest of
  them come in their ordinary place, or first again from Monday.

- A list that does not come every week goes first only while the lists of every week have the nights they need: as many nights must
  be left of the week after this one as the lists of every week still to run had their last sessions in.

- **It holds no list back for longer than 14 days.** Once a list had no counted session for 14 days, nor since the lines came into the
  lists (the day in the note above them), no list goes first any more: the week's order holds, as it does without a release. A phone
  with too few nights for all its lists still leaves some out. Only a list that could run in that night counts: the evening step asks for
  each one that waits whether a night holds it and whether its files, its side build and its room are to be had, and writes those that
  could not into `sent-ahead-<key>.json` (`cannot`).
- The first two nights of a release on a phone stay its own even then. Before that they too leave the lists of every week the nights they
  need. Only nights that ran count. One whose lines had no room, no build on the phone or no time left of the night's 30 minutes is
  given back once.
- **Releases that follow each other take turns with the lists that wait.** A release does not begin the 14 days anew when another had its
  first numbers in the 14 days before. When a list has waited so long then, it has the night, and the release has the very next one that
  runs, whatever waits then. With five nights a week or more a release is at most one night late, or, where the lists of
  every week need the rest of the week, it comes on Monday; with one night a week the two
  alternate. A list of every week comes before the others that wait. The night's line in the ledger says it: `the new release's first night
  is tomorrow: <list> had waited 15 days`. `release_turn` is the one answer to whose night it is.

Without these limits, a phone with little room (75 GB on the Galaxy S26) never came to its last lists, week after week, or left out one
of every week.

**A list whose sittings are cut goes behind all of them** (`cut_lists`). A sitting that lost the phone's hold or was killed
counts for nothing, so its list stays the longest without a session: it would come first every night, be cut every night, and no
other list would run. After two such tries since its last counted session it goes behind the others, in the evening step too, until
a sitting of it counts. Each new week begins with the list at its own place, for one try: a week with more lists than nights is
never finished, and from behind the others the list would not come again. The ledger says once
`list <tag> was cut on <date> and again on <date>: it goes behind the others`.

- A run without room or side build, or one too long for a night (§11), keeps its turn. The firing passes it over the same
  night, so it costs the others nothing, and it runs on the first night that holds it.

The evening step uses the same order (`week_files`). It deletes the copies of the last runs first, so it has to know which
those are.

`scripts/dashboard_job_selftest.py` walks weeks with lost nights by the job's own code (`lost_nights_cases`).

## 17. The iPhone's storage and the evening before (2026-12-23)

With a full storage no engine of the iPhone can load its model, and `anchor-short` in
the ledger does not say why. Without its Core AI bundle a row cannot run. Both can be
seen the evening before.

**The evening check** (`iphone_evening`, at 20:30 with the other evening steps, `./bench
dashboard-job auto --only iphone18pro --evening-send`). It takes the phone in its
line, reads the free space and the files of the app, and looks at the first part of
the week that is still to make.

1. *Room.* The part needs the size of its missing models, the caches LiteRT-LM writes
   beside its models (1.3 times the file), the copy Core AI makes of each bundle when it
   loads it (the bundle's size once more), and 2 GB. When the phone has less, entries
   of the app go, in this order: models the bench has cells files for and no weekly
   run names, those of the runs this week has made, those of the parts that come
   later. Nothing the part itself needs goes, nothing under `Documents/`, and no
   model the bench does not know.
2. *Core AI bundles*, of this part and then of the later ones. They are copied from the
   folder that `ops/local-paths.json` names as `coreai_bundles`. A copy waits for this
   host's timing run with the phone given back. A bundle that is on the phone with
   other sizes is left alone, unless its own copy broke off: a copy is noted on this
   host before it begins (`logs/dashboard-job/iphone-<key>.json`), and until every file
   was seen on the phone in its size the bundle counts as missing. The next evening
   sends it again, and its row stays out until then.
3. *Models from the Hub*, of this part. The app downloads them, with one short run of
   16 tokens each. Before the first model that the app's build does not name, the app gets
   the list (below).

Before the first step the check takes one picture of the screen (below). Each step is a
turn of its own in the phone's line, and the phone is read again after it. A part that has no room even so is passed over for the next one. What only a
person can mend is one line in the ledger that evening: how much each part needs, how
much the bench can free, and the largest other folders of the app. A cable pulled on the
way, a stop of the job and an error leave their line too, with what was done before.

Each tool of the check runs under the phone's hold, as a sitting's runs do (`phone_tool`, §12). When the job is
killed hard in the middle of a download, the app's launch lives on until it ends by itself, and the hold names its
process group: the phone stays taken so long.

**After the morning list**, the 05:30 firing of `iphone18pro` can run
`matrices/iphone-beside-v1.cells` once with a second app. It plans both installs and the return by 07:50, ahead of the
08:00 handoff. Work that can run without waiting still follows each sitting. The second app gets its turn before
the job waits for a measurement on this host to end. Any remaining summary and page work runs before the day's
post, which comes before the pair's post. If the job stops during the pair, the next firing takes up the day's post.
Each row needs two pairs. The new session uses the day's post switches and retry queue and counts
for no part of the week. Without a numbered weekly app the step is silent. The morning report names apps that
have not run yet, and calls once after seven days or when a build stops for good. Run
`python3 scripts/build_ios_apps.py due` daily outside the Mac's measurement window
([Two apps on the iPhone](dashboard-cells-v1.md#two-apps-on-the-iphone)).

**At the sitting** (`iphone_start`, before the anchor phase) the phone is read once more.

- A row whose bundle is not there does not start. The part goes on, and the session is
  admitted on its anchors as always. `SESSION.json` lists the row in `not_run`, the
  ledger names it, and the session check counts it as said, not as a fault.
- When the models a part still has to download do not all fit, the rows that fit run: the
  smallest models first, each with the cache its engine writes, and 0.5 GB stays free. The
  others stay out as a row without its bundle does, and the ledger names them once. The
  part gives the morning to the next one when only its anchors would run, or when the
  evening check has made this morning ready for another part (it leaves a note of it). A
  retake is made whole or not at all.
- The same when they do not all come in time. The phone goes back at `release_by`, and the start test before the hold
  counts the part's rows only, since the phone was not read yet. Here the downloads count too, at
  8 MB/s (`DOWNLOAD_BPS`: a little under the slowest first launch on record, 1.44 GB in 165 s on 2026-12-19;
  the others had 12 MB/s and more). While another part is left this week, that one gets the morning and the evening
  check brings the models. With none left, the rows that do come in time run; a row that stays out gives its own time back.
- With less than 0.5 GB free nothing starts.
- A phone that does not tell its files is measured as before.

**Models the app's build does not name.** Most rows of the same-bits table (part `k`) name
models that stand only in `models/extra-catalog.json`. The app reads that file from its own
`Documents/models/` and adds the models to those of its build; without it such a row ends at once as
`not_in_catalog`. So the file is copied into the app (`iphone_store.send_catalog`, tried
twice) whenever a row needs it, and only then:

- in the evening, before the first download of such a model. When the copy fails, the check
  stops there, and the ledger says so.
- at the sitting, before the anchor phase (`iphone_tell`). When the copy fails, the part
  is not started, it stays to make, and the morning goes to the next part.
- in the runner, before the first row, for a run by hand too. When the copy fails there,
  the rows that need the file stay out (`not_run`) and the others run.

The file stays in the app: it only adds models, and each run that needs it sends its own again.

`./bench dashboard-job auto --only iphone18pro --evening-send --part k` does the evening
check for one part by hand, at any hour, with `--dry-run` first to see what is missing. It
brings that part's models and deletes nothing that a part still to make this week needs.
A copy that a person puts under `Documents/models/<runtime>/` works too, but its record
takes the revision from the app's own downloads and `MODEL_FILES.json` has no sha256 for
it, so let the app download.

**The reason in the ledger is the app's own.** When an anchor or a cell has no record,
the job reads the last error line of its console file and says it in plain words, for
example `anchor-short: the phone's storage is full (No space left on device): <cells>`.
`SESSION.json` keeps the rule's name in `reason` and has the cells in `cells_failed`. A
full phone or a missing bundle is not tried again half an hour later.

**A box of iOS over the app.** A box such as "iOS 27.3 Release Candidate Not
Installed" can stand on the screen. A launch then returns, the app behind the box runs
nothing, and the sitting goes on without a number. The lock state and the list of apps do not show such a box.
Two things notice it now (`scripts/iphone_screen.py`):

- The evening check takes a picture and reads its text. With a box the ledger says what
  it says and that a person has to tap it away (OK or Later, never Install). Copies and
  deletions go on; no app is started behind it.
- A launch that has not printed `YARDSTICK_BEGIN` 120 s after the app's first line is ended
  (`BENCH_SILENT_S`). The first line comes when the process starts, `YARDSTICK_BEGIN` from
  the app's window, before a model is loaded. A console that arrives in blocks ends
  nothing: then the first line is late too. `LAUNCH_TIMING` at the end of each console
  file says when both came. When a launch was ended and it is the first launch of a
  session, or the second in a row, the session ends there, the job takes a picture, and
  the ledger names the box in place of `anchor-short` alone. There is no second try.

What a box says stays on this computer, in the ledger and the log. A screen can show
an address or a code of the phone's owner, and the campaign folder is committed. So
`SESSION.json` says only that a box was there.

The pictures stay in `logs/dashboard-job/screens/`, the last 20. The program that reads
them (`scripts/screen_words.swift`) is compiled once, by the evening check, and works on
the CPU alone. A launch the phone refuses as busy, as after a copy of several GB, is
tried again every 15 s for 5 minutes.

**The Neural Engine after a full storage.** Once the storage of an iPhone 18 Pro was full,
its Neural Engine can refuse models, also one it took before, and a model can run on
the GPU without a word. So after a firing that found the storage
full, a row on the Neural Engine (`core-ai/...-ane`) does not start until a known bundle
has given its last number again within 15 % (`iphone_neural`). The evening check runs the
smallest one that has a number on record. When it does not give that number, the ledger
says that a person has to install the app again. No weekly run of the iPhone has such a
row today: its Core AI rows are GPU bundles, and they start as before.

**Which file was measured.** A model can change on the Hub under the same name, and an
iPhone record does not say which file it ran. After each payload run the job lists the
app's files once and writes `MODEL_FILES.json` into the campaign folder: per model the
revision, the bytes and the sha256 (`iphone_store.model_files`). The app keeps its
downloads as the Hub's cache does, so the name of a weight file's blob is its sha256 and
the snapshot folder is the revision; no weights are read. For a Core AI bundle the hashes
are those of this host's copy, when every file on the phone has the copy's size; the
evening check takes them. What cannot be told is `null`.

**A week.** The iPhone makes one part a morning, so its six parts take six of the seven
mornings. With one lost morning a week every part still comes every week. With two, the
part that is missed comes first in the next week (§16).

For each weekly Android list with a newer release, the job estimates when it
must finish to leave time for the pinned rows in later lists. It allows half
as much time again for lists without a complete run in their current form.
Before each round and each launch of a newer release,
the runner checks how long the remaining launches and rests should take.
If they would run past the estimate, only pinned rows continue. The records
stay and the release keeps its turn (§18). A launch already under way can
still run long.

## 18. A newer release that is sick or not there (2026-12-23)

A list with `beside=` rows measures the pinned release and a newer one in the
same session. Whatever the newer one does, the pinned rows run as in a list that
never had it: all their launches, in the same order, each after its rest and the
wait for a cool phone. The rules are in `scripts/beside_guard.py`. They hold for a
**build** (`<runtime>/<engine-build>`): one LiteRT-LM release has one build for the
CPU and one for the GPU on a phone, and one can be well while the other is not.

**In the run** (`android/bench/run_campaign.py`):

- **It hangs.** A reply of a `beside=` row gets a limit of its own: four times a reply
  of the newest good launch of its pinned row in this run, at least 600 s, at most 1,800 s
  (1,800 s while the pinned row has none). On a llama.cpp row with a text of 1,000 tokens
  or more it is at least 1,200 s. A launch of
  two replies may take twice that and its rest: 1,320 s on the CPU at the least, 2,520 s
  with such a text on llama.cpp. Of a llama-bench run, which is two launches, the longer
  one counts. The first launch that reaches its limit leaves the build out for the rest of
  the run. The next launch starts only when the phone's own process list shows no engine.
  One that is still there five minutes after the last KILL ends the run: `DEVICE_LOST.txt`
  in the campaign's folder (verdict DEVICE), runner exit 2.
- **It crashes.** Three launches in a row, on three different rows (on all rows of
  the build, where a list has fewer), that end with an
  exit code or without a record leave the build out. A launch whose pinned row
  crashed too does not count: the phone or the model file may be at fault. One model
  that fails alone stops no other.
- **Its crash takes the next launch along.** When the pinned launch right after a crash
  crashes too, the pinned launch before the two ended well and the row had not crashed,
  the build is left out at once. It costs one pinned launch. That the first crash is the
  reason for the second is taken for granted; a phone that goes away in that moment
  looks the same and costs the build one night.
- **It is slow.** A night has 30 minutes for what the launches of newer releases take
  beyond as many launches of their pinned rows: one budget for all builds and all lists
  of the phone together. Once it is used up no `beside=` row runs any more that night, and
  the pinned rows go on. So a night with a slow release ends at most about half an hour
  later than one with a well one. The hours from 09:00 to 20:00 have 30 minutes of their
  own: a sitting by day is there for the lines beside, whatever the night before it used
  up. That the time is used up is held against no release (`budget-spent`): one that is a
  quarter slower everywhere uses it up too, and that is a result, measured again the next
  night. Each build is **slow** then whose launches took at least twice as long as the
  pinned launch beside them: the median of its launches of that night, three or more. Long
  rows can use the time up with two; then the build's launches in the nights next to it
  count with them. Both replies of a launch count, the rests between them do not. A launch
  that left no record counts with the time until it ended.
- **Its replies fall.** A llama.cpp launch can reply at a small share of what the same
  file does in the launches around it, the pinned release's as well as the newer one's
  (`cell_gate.fell`, §5), in either of its two replies; each is compared with the same
  reply of the other launches. Its time counts, since the list has no more of it, but whether
  the release is slow is asked of the launches that did not fall. A pinned launch that
  fell is no measure for the newer release. A release that is that slow all the time looks
  the same at first: three launches or more that all fell, one after the other, over the
  nights, tell it. One launch that does not fall begins that count anew.
- **It loads a library of another build.** Such a launch keeps its number, marked and in no
  comparison. It says nothing of the release's speed, whichever of the two releases it was;
  its time counts.
- **It answers badly.** Its rows run. The text check keeps them out of every table.
- **The spread check** re-runs neither a `beside=` row nor its pinned row as long as the
  build runs: they are launched in turns, and a block of three launches of one of them
  would leave no two that stood side by side. Their captures stand as they are, with a
  `no gate retry` line in `session_provenance.txt`. An anchor row keeps its re-run.
- Each row that is left out has one line in `SKIPPED.txt`, which goes into the
  session's `SESSION.json` (`skipped`); `cells_expected` goes on counting the row:

  ```
  CELL_LEFT_OUT <arm> <model id> <task> beside=<tag> cause=<crashed|hung|slow|budget-spent|not-on-the-phone|no-room|no-time|not-its-turn|no-time-this-week|no-pinned-row> [exit=<n>] [next=<n|no-record>] [limit=<s>] [over=<s>] [since=<day>] launches=<n> build=<engine-build> [regime=warm]
  ```

  `limit=` is the time the launch had, both replies and the rest between them,
  `next=` the exit code of the pinned launch that the crash took along, `over=` the
  seconds the build took beyond its pinned rows in that night.
- The launches after that say `leftOut` in `conditions.roundPlace`.
- **Its pinned row does not run** because that one's tool is not on the phone
  (`BENCH_TOOLS_NOT_THERE`): the row goes with it, since it says nothing alone. That is no
  crash and no bad night, and the build's other rows run (`cause=no-pinned-row`).
- Each build whose rows had all their launches, each of which ended well, has one line in
  `BESIDE.txt` (`SESSION.json`: `beside`):
  `BESIDE_WHOLE build=<runtime>/<engine-build> beside=<tag> rows=<n>`. After each launch of a
  build another one is added, also in a run that is cut later: the seconds the build took
  beyond its pinned rows so far, and how many times as long as the pinned launch beside it
  each launch with a reply took (`f` after one that fell). The newest one of a run holds, and
  `SESSION.json` has only that one:
  `BESIDE_TIME build=<runtime>/<engine-build> beside=<tag> run=<run> over=<s> slower=<x.xx>[f],...`.

**In the job** (`scripts/dashboard_job.py`), which hands the runner the builds it
leaves out from the first round on (`BENCH_BESIDE_OUT`) and what each build used of the
night's 30 minutes before this run (`BENCH_BESIDE_USED`, added up from the `BESIDE_TIME`
lines of the night's sittings):

- **Not on the phone, or not as `android/engine-pins.json` has it:** its rows are
  left out of the run. The next night that finds it there runs it.
- **No room for the weight caches of its rows,** while the pinned rows alone fit: the
  same, for that run. The line in `SKIPPED.txt` says how much was missing (`cause=no-room short=0.9`, in GB).
- **No night is long enough for the list with its rows,** while one is for the pinned
  rows alone (§11): the same, for that run (`beside_too_long`).
- **An engine that cannot be ended,** or a phone whose process list cannot be read
  after a run that failed: the sitting ends there as `DEVICE`, and no other list runs
  beside it. A phone that does not answer is asked again for five minutes first: one that
  was starting anew, or had a loose cable, keeps its night.
- **No turn, or no time in this week:** the same, for that run ("Turns", below).
- **What a build that is left out would take counts for nothing** in the plan of the
  night, so its list starts as if it had no such rows.
- **Its rows are never due again alone** when they have no number: they say something
  only beside their pinned rows in the same session.
- A list goes first for a release (§16) until the release had its try in it: numbers,
  or its rows left out for what it did or for the time they need (`budget-spent` is no try).
- **Crashed, hung or slow:** left out for the rest of the night, the night's other lists
  and sittings included. **On two nights for the same cause: left out for good**, on
  that phone, when 12 hours or more lie between them: a sitting by day can begin a night
  of its own a few hours after another. A night between the two in which the build ran
  whole in a list and was left out of none begins the count anew. A new night begins with
  the first sitting at least 12 hours after the first one of the night before. A crash
  counts for the night when three different rows of the build were left out for it, over
  all lists of that night: one model that fails in a list of its own takes no other list's
  rows. One crash that took the next launch along is enough.
- That is read from the `SESSION.json` files of the phone's sittings of the last 60
  days, held ones included. There is no other list of sick releases. A sitting that
  nobody can read counts for nothing, so the release is tried once more.
- **Another try:** `./bench dashboard-job <phone> --try-beside <tag>`, in the checkout
  the phone's nights run in. It touches no phone; it writes
  `logs/dashboard-job/try-beside-<phone>.json`, and the next sitting runs the release, or
  the next night where newer releases have used up their time of this one.

**In the evening** a build that only `beside=` rows launch goes after its list's own
files. When it cannot be had, does not go through, or has no room or no time, the
list keeps its evening and its night. One that is left out for good is not sent.

### Turns

A newer release's rows make a list up to half as long again, and a week has no hours to
spare for all of them. So before each run the job settles which lists take their
`beside=` rows along (`beside_rotation`; the rules are in `scripts/beside_turns.py`):

- **The rows give way, never a list.** A list takes them only when the nights left of the
  week still hold the same lists as they do with no such rows and no list brought forward
  for a release, and this night holds one if it does so then. That must be so when the
  runs follow each other at once, and when each later one waits for a capped CPU. The
  anchor phase counts once a night.
- **But for first numbers one list may.** Where the nights cannot hold every list as it is
  (the Galaxy S26), the rows that would give a list its first numbers of a runtime's newest
  release may cost one list, one in all at each look. They go list by list, each with all
  the builds that fit. The list that gives way comes first in the next week. Without this
  a full week has no time for most first numbers, week after week. Such rows stay in as
  long as their run takes no more than a tenth longer than planned.
- **The evening sends as if there were no such rows.** It counts each list by its pinned
  rows, so the night has the files of every list it would have them of otherwise, and
  settles then which one gives way.
- **Rows that ran before leave a night spare.** For a list that had its rows of the
  release already, the count must hold with one of the coming nights lost too. Rows that
  never ran do not wait for that.
- **Turns.** No list has its rows of a release once more while another one that had them
  less often is to have them this week. How often is read from the `SESSION.json` files
  of the admitted sessions (`releases`, and rows left out for what the release did), row
  by row: one that another list measured, by day too, counts here as well. A list whose
  rows the week has no time for, or the phone no room for, keeps nobody waiting. One that
  tonight passes over, since its files are not there or its hours are gone, keeps its turn
  and its time: no other list gets them for that. Of two releases of a runtime that a list
  had equally often, the newer one gets the time first. While `for_now` has a list run `again`
  for a newer release, it does so for rows that failed or were not there yet, not for rows
  that gave way.
- **Room.** The caches of these rows go when their list ends, so they need room once a
  night, not once a list. On a phone that cannot hold the files of its whole week at once
  nobody can tell now which lists a later night has the files of, so there each night by
  itself holds the very lists it holds without the rows, in the week's usual order, and
  the week goes on as if there were none. Where its nights are full, no list has the time
  for the rows: the release has its first numbers there in a night of its pairs (§20).
- **Lists that owe a release its numbers go first** (§15) only when that costs the week no
  list. Else the week keeps its usual order. A list that has the night because it waited
  goes first in any case.

A list that ran without its rows still owes the release its numbers, and the next night
asks again. `SKIPPED.txt` has `cause=not-its-turn` or `cause=no-time-this-week`, and the
morning check names the week's lists in one line a phone: `s26: no lines beside this week
for b1: no room; tracked5: no time`.

What it does not do. After a night that is lost, a week can leave out one list more than
without the rows, since rows that never ran leave no spare night. And where a week never
holds all lists (the S26), those it leaves out come first in the next one, so one week can
leave out one more and another one fewer. `whole_weeks` in
`scripts/dashboard_job_selftest.py` runs three weeks of each phone with and without the
rows: the Pixels' weeks are compared one by one, the S26's and those with a lost night all
three together.

**What the ledger says.** The verdict speaks for the pinned release; the reason names
the newer one when it did not run whole:

```
ok; beside v9.9.9: 0 of 8 lines, crashed at three launches in a row (exit 139), left out for the rest of the sitting
ok; beside v9.9.9: 0 of 8 lines, hung (limit 1320 s), left out from now on; another try by hand: cd <checkout> && ./bench dashboard-job s26 --try-beside v9.9.9
ok; beside v9.9.9: 0 of 8 lines, crashed, and the pinned launch right after it crashed too (exit 139), left out for the rest of the sitting
ok; beside v9.9.9: 0 of 8 lines, took 33 minutes longer than the pinned lines beside it in one night, left out for the rest of the sitting
ok; beside b13500: 0 of 4 lines, the 30 minutes a night has for newer releases were used up, left out for the rest of the night
ok; beside v9.9.9: 0 of 8 lines, crashed (exit 139), left out since 2026-12-29
ok; beside v9.9.9: 0 of 8 lines, its build is not on the phone as android/engine-pins.json has it, left out of this run
ok; beside v9.9.9: 4 of 8 lines, v9.9.9-pregpu hung (limit 1200 s), left out for the rest of the sitting
ok; beside v9.9.9: 0 of 8 lines, no night is long enough for the list with its lines, left out of this run
ok; beside v9.9.9: 0 of 8 lines, another list has not had its lines yet, left out of this run
ok; beside v9.9.9: 0 of 8 lines, the nights left of the week hold fewer lists with its lines, left out of this run
device; a: an engine still runs on the phone: litert_lm_main (pid 4711); no run after it
ok; beside v9.9.9: 7 of 8 lines, 1 line with launches that failed (FAILURES.txt)
timeout; t was cut at its time limit while litert-lm/cpu <model id> short-chat (02:33:44) ran
```

Once a day, behind the first evening step that gets to it, the job asks where the model files behind the newest numbers can be
fetched (`scripts/public_files.py --refresh`, in a checkout that has it; four minutes at most, not while a timing run uses this
computer). It writes on a copy of the table, `logs/dashboard-job/public-files.tsv`: the table itself is in git, and a night's commit
holds records and the summary alone. The morning check says how many new lines wait there. A fault is a line in the evening's log.

A line of the evening step has the verdict `EVENING` and exit 0:

```
evening step: beside v9.9.9 (litert-lm): not sent (<why>); its lines are left out tonight, the lists run without them; the next evening tries again by itself; by hand: android/README.md, 'Side builds'
```

**By hand.** After "left out from now on": the command in the line, when
there is a reason to expect another outcome; else nothing. After an `EVENING` line on
two evenings: push the build by hand (`android/README.md`, "Side builds"). After
runner exit 2 with `DEVICE_LOST.txt`: restart the phone.

`scripts/test_beside_nights.py`, `scripts/test_beside_turns.py` and
`android/bench/test_beside_guard.py` pin this.

## 19. The hours by day (2026-12-24)

The nights of a week can be too short for every list of a phone: a list that finds
no room is measured a week later, and a new release waits for the next free night.
By day the phones belong to the other programs of this computer. This section lets
the job measure by day without taking anything from them. **It is off** until this
computer names the hours.

**The switch.** `ops/local-paths.json` (this computer's own, not in the
repository) has the key `phone_day_hours`, the path of a JSON file outside the
repository. Who else uses a phone, and when, is this computer's own and stays
there:

```json
{"pixel8a": [{"days": ["sat", "sun"], "at": ["09:00", "12:00"],
              "until": "20:00", "wait_minutes": 10}]}
```

- `at`: when a firing looks at the phone. `until`: when the phone is free again
  at the latest. `wait_minutes` (0 to 10): how long another program may be made
  to wait for the end of a list.
- `"only": "behind"` keeps hours back. They are taken only in a week that is short
  without them: when the nights left and the other hours of the week do not hold
  every list still open (`kept_back_needed`). A week that loses no night leaves the
  phone alone then, and a lost night is made up for. The evening step asks before it
  sends a file for such hours, the firing when they begin; one that leaves them alone
  says so in its ledger line. A list that is too long for each of these nights and
  hours does not count, nor one that the phone has no room for.
- The count of a phone's week has these hours in it (`week_hours`,
  `hold_eta.PhoneWeek`): `./bench track` names the lists it has no time for, and a new
  release gets no line that would push a list out.
- Only an Android phone with a firing of its own and a hold can have such hours. A
  start before the phone's `release_by`, or an `until` less than 30 minutes before
  the evening step, is refused (`dashboard_job.day_hours`).
- `"only": "release"`: hours that wait for a newer release. No ordinary list runs in
  them; what does is in §20, "The day a version's lines come". Any other word there, and
  any key not named here, is refused.
- The file is read again at every look. A phone taken out of it, or the file
  deleted, ends a sitting that is running within half a minute, and no
  later one starts. A file that cannot be read does the same and leaves a CONFIG
  line; the nights and the evening's sends for them do not read it.

**The firing.** `scripts/dashboard_plists.py` renders one more plist for each
phone in that file: label `com.edge-llm-bench.dashboard-v1.<key>.day`, on its
weekdays at its times, `./bench dashboard-job auto --only <key> --by-day`.
It is installed by hand, as in §12; `--dry-run` shows what it would do.
One firing makes one sitting at most:

- It begins only when the phone is free and nobody stands in its line. It takes
  the hold directly and never waits in the line. Otherwise it ends, and the next
  time of the day looks again.
- It runs the week's next lists in the nights' order: the lists with a newer
  release's lines first, then what the week still lacks. Retakes stay with the
  nights. The admission rules are those of any sitting.
- It runs the commit the checkout stands on and moves nothing: a newer one can name
  a side build that only the evening step sends.
- `until` is the sitting's `release_by` (§11), whatever the phone's own says: a
  list that would end after it is not started, and one that still runs then is
  stopped.
- It sends no model file (the no-send window covers its hours) and cleans up
  nothing on the phone; the next night does. The next night's firing also posts
  what was measured (§14, the note of a post still to come): a post waits for this
  computer's measurement window, by day for hours, and launchd starts no later
  firing of the day while one waits.

**When somebody comes.** While a run is on the phone, the job looks every 30
seconds (`DayTurn`, asked where the hold is read again anyway). It gives the
phone back at once, the run stopped as when a hold is lost (§13), when

- another program waits in the phone's line, unless the list under way is
  through within `wait_minutes`, counted from the time the program was first seen
  there. The time left is the release estimate's (§10); an unknown one counts as
  too long, and so does the anchor phase, which is worth nothing by itself. One
  look that finds nobody does not start the count anew, two in a row do;
- adb does not list the phone in two looks in a row (it was taken off its cable or
  out of the network);
- the hours are over, or were taken out of the file;
- the look itself fails.

None of these looks asks the phone itself anything, since it is being measured. A
touch on its screen is therefore not noticed, nor is a program that wants the
phone and does not stand in its line. Between two lists the phone goes back to
anyone who waits (§13), and the rest is left for a later firing.

**What it leaves behind.** A list that was stopped has its session marked `LOST`:
it is neither admitted nor posted, and its file stays to run this week. Lists that
were through before stand. Every firing writes one ledger line that
begins with "by day:". One that measured nothing says NOTHING and why, and is no
failure. The phone may still be warm when it goes back.

**What others waited.** The ledger line of a sitting also says for how many minutes
another program waited in the phone's line while the sitting had it ("another
program waited 2, 9 min for the phone", one number each time), never which one.
A wait counts from the last look without it to the moment the phone goes back,
rounded up to whole minutes. `./bench dashboard-job auto --day-waits` adds the
ledger up in one line, the sittings whose first list was stopped included. It only
reads.

**The evening before.** Nothing is sent by day, so the evening step (§13) also
sends for the next day's hours. It begins with that only when the night lacks
nothing more, and gives those lists only the room that all of the night's lists
still leave free. The log names them ("expected by day on ..."). Their copies are
not in the night's list of what must stay: a list of the night that needs the room
takes it.

`scripts/dashboard_job_selftest.py` pins this section ("the hours by day").

## 20. What moved is measured again on the next night (2026-12-23)

One night's change of a new version stays "one night so far" (`scripts/changed.py`)
until the weekly run comes round. With `repeat_minutes` in
`ops/autopilot/switch.local.json` (0 as committed: off) a phone's own firing measures
it again on the next night that has room. `scripts/repeat_moved.py` holds the rule.

The Windows PC, the Linux machine and the Mac ask the same function,
`repeat_moved.due`, about the pairs in their weekly lists. They ask without
the phones' extra requests. Their time comes from the machine's own schedule
(§23). The phones' switch and minutes have no bearing on it.

**Which rows.** A row of the phone's weekly lists whose runtime has a newer version
that was measured

- on one night, and the median of decode or prefill moved by 3 % or more in either
  direction, or one version alone has doubled or halved there, so that one night
  cannot judge; or
- on two nights that do not say the same (over 3 %, the runs apart, in one
  direction).

A night with fewer than three counted runs on a side can ask for the next night but is
not one of the two. That is the weekly night of the engine's own benchmark on a new
LiteRT-LM build: its caches go when a list ends (§18), so the first launch with a model
file builds them in every list and does not count. A list of repeats gives the file's
first such pair one launch more on both sides, so that three count. A text task needs
none (the runner makes another launch itself), nor does a row with `regime=warm` on the
GPU, whose first pass builds them. On the CPU a warm launch that wrote the cache does not
count either. No row gets more than three nights of any kind.

A newer version is a line beside the pinned one (`beside=`), measured in the same
session, or the pinned line itself after its pin moved: then every session since is
held against the last one of the version before, and the nights it ran beside that
version count too. Another task text, another way of measuring or another model file
is no change of the version, and neither is another system of the phone: where Android's
version or its security patch (`device` in the records) is not the same on both sides,
the nights are not held against each other, the log and `plan` say so in one line, and
only a night that ran both versions side by side tells. It does not matter which run
brings a night: when the weekly run comes first, the row is off the list.

On a phone with `first_when_due` a list with a row that is due owes that version numbers
again (`owes_release`, §16): it goes first in the next week, within the same three
nights. The schedule sets `first_when_due` on the Galaxy S26 and Pixel 11 Pro and leaves it off on the Pixel 8a.

**The first night of a new version.** A weekly list that has run this week does not run
again for a line added since, so a version that comes out on a Wednesday would wait for
the next week. With `first_night_minutes` in `ops/autopilot/switch.local.json` (0 as
committed: off) it does not:

- Due is each line beside a pinned one that no night has measured (three counted runs on
  both sides) and that no list has which still runs in the same night: that list brings
  its lines itself.
- Order: the page's tables (`TASK_ORDER` in `scripts/history_page/standings.py`), then the
  lists. Where there are pairs on more than one processor, the first two are on two.
- Whose night it is has one answer, the week's order (§16, `release_turn`): the release's
  own first nights, a list that has waited for two weeks, or the lists of every week when
  the days left are few. Only in its own does a release get such a sitting. A pair of
  `logs/releases/WANTED.tsv` that no list has goes in every night that is not a waiting
  list's. A night of its pairs alone is one of the release's own there too.
- They get a sitting of their own **before** the week's, of whole pairs, launch by launch
  in turn, as many as the minutes hold. A phone whose schedule entry has minutes of its own
  has those: the Galaxy S26, whose nights are full, and the Pixel 8a have 120.
- The evening chooses the pairs, puts the week's lists behind them and sends the files. A
  list that no longer fits is made on another night, and nothing is sent for it tonight.
  The night makes the evening's list. Without an evening it takes the pairs of the lists
  that have run this week.
- A retake that waits (§3) keeps its night: it runs behind the first night or at a later
  firing. In a firing with no later one behind it that night, the first night gives way.
- Such a night takes hours from the week's lists: on the Galaxy S26 a list can lose its
  turn in the week of a release. So it is for the runtimes that `first_night_for` in the
  phone's schedule entry names (without it: for all), and not for a version of which a
  pair was measured whole by day on this phone: its other pairs come with their lists.
- A version gets two such nights on a phone (`FIRST_NIGHTS`). The rest comes with its
  lists. The second night of a pair is its list's, when that still runs this week, and a
  repeat otherwise: no pair is measured three times in a week for one question.
- A pair is measured with both its lines or not at all. A list of pairs does not start
  while the new version's line would be left out of it (§18): its build is sick or not on
  the phone, its caches have no room, or the 30 minutes that a night has for newer releases
  are used up. The pair waits, and the ledger line says why. When those minutes run out in
  the middle of a sitting, that is no try of the pair. The same holds for repeats.
- A pair that is cut does not count and stays due. The ledger's row `repeat-<phone>` says
  each time how many of how many: `v9.1.0: first night, 5 of 22 pairs measured; the other
  17 on the next nights or with their lists`, or `no sitting:` and why.

**The day a version's lines come.** With `first_day_minutes` in
`ops/autopilot/switch.local.json` (0 as committed: off) the same pairs, in the same order,
do not wait for the night. On the day a release's lines came onto `main`
(`release_road.landed_on`) a firing by day (§19) measures them in the hours that the
phone's entry of `phone_day_hours` keeps for this:

```json
{"pixel8a": [{"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
              "at": ["08:05", "10:05", "12:05", "14:05", "16:05"],
              "until": "19:45", "wait_minutes": 0, "only": "release"}]}
```

- One block of whole pairs, at most `first_day_minutes` long (the Galaxy S26 and the Pixel
  8a have 120 in the schedule, 180 are meant for the Pixel 11 Pro), sending the files
  included, and over by `until`. Two blocks a phone and day, a killed one counted.
- A pair that has no room on the phone leaves its place to the next one, so a small
  block runs where a large one has none. Counted is what the job counts for every run:
  the files still to be sent, and for each LiteRT-LM build on the CPU a cache as large as
  the model file. The caches of the GPU are not in it. For its room the block takes off
  the phone what an earlier repeat brought, then the models, the largest first, that only
  lists use which the phone has done this week. The evening step takes such models too
  when it needs their room (§13). What a list still to run, a row left open or a pending
  retake needs stays, and so does a file that no list names.
- The week's lists go first: where the hours of the week (§19) are open too, a look is
  theirs, and the block has a later one.
- So does everybody else. A block does not give the phone back in the middle, so it asks
  before it begins: the phone is free and nobody waits for it, no measurement of this
  computer runs while files are to be sent, and nobody has booked the phone. It waits for
  the end of such a measurement, without the phone, and asks again then who has the phone,
  how much time is left and what is missing. It waits up to the phone's next look by day.
  The bookings
  are this computer's own: `phone_bookings` in `ops/local-paths.json` names a program that
  is called with the phone and the day (`pixel8a 2099-01-06`) and answers with these two
  words in its first line and then one line a booking (`09:15 12:15`). The block is over
  ten minutes before the next one. No program, an exit code other than 0 or any other
  answer: nothing begins.
- After a pair that was measured whole by day the version has no first night on this
  phone: the other pairs come with the second block of the day or with their lists.
  Without such a pair the night does what it does without this switch, and a block that
  measured none takes none of the version's two first nights.
- Its campaign ends with `-repeat-day`. Its post goes out at the phone's next look by day,
  or with the night. One ledger line a firing that found something due, `repeat-<phone>`,
  beginning with `first day:`; on any other day not a word.

**Then the pairs that the week has no place for, or that are open.** They stand in
`logs/releases/WANTED.tsv` and, from other writers, in `WANTED-<name>.tsv` beside it
(`release_road.wanted`: that file first, then the others by name; a line with `#` says
nothing), the first wanted first: phone, release, until, cells, pinned, beside, why. Read
here are phone, until, cells and the two rows, word for word; release and why are for the
reader. The free hours of a phone's night go to

1. a first night, before the week;
2. the pairs of this file: those without a night that counts (three counted runs on both
   sides) in the file's order, then those that wait for another night by the rule above,
   the largest change first;
3. what moved in the weekly lists and waits for another night, by the same rule;
4. the page's open cells, where runs for them are made.

A pair that has no place tonight stays in the file and is asked again every night until
the day in `until`; after three nights without room the ledger names it once.

`repeat_moved.enough` says when a pair needs no other night; then it leaves the file. A
pair of the file is in no weekly list: it never moves the week's order, no weekly run
comes for it, and once a list has it, it is that list's row. While it is wanted, the
cleanup at the end of a sitting leaves its model file on the phone; a weekly run that
lacks room takes it all the same. A pair or a file that cannot be read is named once a
night in the ledger line, and the other pairs and what moved are measured all the same.

**Where it runs.** One sitting a phone and night, stopped `repeat_minutes` after its
anchor phase began, after the week's part of the firing (`week_firing`). The switch's
minutes hold for every phone whose entry in `ops/dashboard-v1/schedule.json` has none of
its own. The default is 120 minutes. Plan for nine tenths of the budget, including the anchor phase.

- never while a weekly run or a retake can still start tonight; while the week lacks
  a run, it is over before the phone's next firing;
- no copy on the phone goes for it. The evening step sends its files after the week's.
  What came with a repeat (its files, the caches it wrote) is noted, and a weekly run
  that lacks room takes that first, also when another run of the week lists the same
  file, and also after the switch is off again;
- both lines of a pair, launch by launch in turn, in the other order than the night
  before. The gate's block re-runs are off, since they would take the pair apart;
- the longest list the time holds, in this order: wanted pairs, releases beside the pin, then moved
  pins; in each, the losses that one night calls first, then by size against what the
  place moves by itself.

Its campaign ends with `-repeat` (`-repeat-r2` for a second try of the same night), its list is `logs/dashboard-job/repeat-<date>-<phone>.cells`,
its `SESSION.json` names the rows (`repeat`), and it is no session of the week.

**What it says.** One ledger line a firing in which something was due, with
`repeat-<phone>` in the device column, so the morning check shows it. A row that found
no room on three nights is named there once; so is a row whose repeat ended twice
without a number. Both then wait for the weekly run. A row that takes longer by itself
than the phone's minutes is named once with both numbers and then left alone, until the
phone has more minutes. A repeat counts from its start,
whatever ends it (an anchor that is off, a lost hold, an error, a killed job), and not
when the phone was busy or not ready. A repeat whose post is held is not
made again. `python3 scripts/repeat_moved.py plan` shows what is due and changes nothing.
`logs/dashboard-job/repeats.json` holds only the nights without room, the tries and
what came to the phone with a repeat; what is due is read from the records every time.

**Off again:** take `repeat_minutes`, `first_night_minutes` or `first_day_minutes` out of
`ops/autopilot/switch.local.json`. Do that before a checkout goes back to a commit
without this section: there the key is unknown, and an unknown key turns every switch off.

`scripts/repeat_moved_selftest.py` pins it on simulated nights and weeks.

## 21. The page's open cells in the free hours of a night (2026-12-23)

A phone's week leaves hours of its nights free, and the results page has cells
with no number. `scripts/gap_fill.py` puts the two together: when a phone's own
firing (§13) has nothing of the week left that could still start and end before
the phone goes back, it runs open cells.

**Which cells.** Every night the job reads the page's `cells.json` and gives each
open cell of the phone one class. No list is kept by hand.

| Class | Meaning | What happens |
|---|---|---|
| `weekly` | a weekly list of the phone has the row | it comes with that list |
| `gap` | no weekly list has it, the page gives no other reason, nothing is missing | a gap run |
| `needs` | a file, a side build or the check of a stored reply comes first | the words say what |
| `left out` | the row is excluded on this phone alone (`exclude-on=`), or its model file is above the size limit this bench sets for the phone (`models/tracked-models.json`), also when it ran there before | never run; the plan shows what it would cost a week |
| `no test` | the harness has no 1,024 / 256 test for this runtime or model | never run |
| `cannot` | an exclusion, another reason of the page, a phone no night measures, a record that says so, two failed nights | never run |

A gap run takes a cell only when the page says no more than that no run of it came yet:
its status is `not measured`, or `excluded:` with the page's own words for a test that
exists and that no weekly list runs, and the sentence beside it (`empty_reason`, where the
page has one) says the same. The words are compared, not a class (`NO_RUN_YET` in the
script). Any other word (it does not fit, there is no file, it is run by hand only) keeps the
cell out for good, and so does a new wording until the script has it; `plan` and `cells` print it.

The page shows 1,024 / 256 cells that no file has a row for. Such a row is the
cell's 1K text row with its task changed and nothing else, when there is exactly
one and `scripts/validate_cells.py` accepts the result. Otherwise the cell is
named and nothing is guessed. An exclusion that says how many tokens a model file
holds is checked against the file on this computer: files are replaced under the
same name. `proposals` then takes the exclusion out; no excluded row runs before that.

The rows of a device's `monthly` lists in `schedule.json` belong to
`scripts/long_inputs.py`. No gap run takes one and none counts as an open cell; the
plan says how many there are and how many `long_inputs.due` still names this month.

**Which tasks.** While `ops/dashboard-v1/gap-tasks.tsv` names a task, gap runs
measure the open cells of that task only, from the night written beside it (`-`:
every night); every other cell waits as `needs` with the reason written there. A file with no task
line, or no file, lifts the limit. The weekly lists are not touched by it.

**A number needs its partners.** Two numbers can be put in order only when one
sitting took both, launch by launch in turn. So the unit is a job: one model at one
bit width on one phone in one night. A cell brings the rows it is compared with: the
rows of the phone's weekly lists with the same model, bit width, task and place (CPU,
GPU or NPU) whose files are here. For a cell of the 1,024 / 256 task that no weekly list of the phone names, the
files `matrices/dashboard-native-v1-android*.cells` give these rows, and the cell's own:
they hold the task as the phones measure it, whether a week runs them or not. A phone takes only
the arms its page has. The runner goes through the list round by round,
which puts them in turn, and a list with two engines runs no row again after its last
round (`GATE_RETRY: "0"`): one engine alone, minutes later, would end the turns. The bits are the file's own (`models/file-bits.json`), else
what the page, a record or the file's name says; a file halfway between two widths is
left to its name.

**The order.** The jobs with a cell of `ops/dashboard-v1/gap-first.tsv` first (one
reason a line), then the one with the shortest cell, as many as end before
`release_by`. All open cells of a job run together or none does, and a job without
room or time leaves its place to the next one. The file is an order and nothing more: a
cell that would not run without it does not run with it.

**The week comes first.**

- A phone whose week fills its nights (the Galaxy S26, §3) gets a gap run only in an end of a
  night that no weekly run fits into. Its cells wait, and the plan says until when.
- No gap run starts while a weekly run or a pending retake could still start
  tonight (`line_room` of the job).
- The evening step sends the files of the gap runs, a side build among them, after
  everything the week gets. For them go only copies that no run left of the week
  needs: what earlier gap runs brought and what this week is done with.
- A file that a later run of this week brings is sent early only when the phone has
  room for it beside everything the runs before that one bring. Two such files
  (2 GB) cost the Galaxy S26 two weekly runs in a simulated week. Without that room
  the cell waits for the night of that run.
- A gap run without room is left out; the evening's line names only weekly runs that lack room.
- The lists of the phone's hours by day (§19) are the week's. The evening step sends their files
  first. A gap run gets only the room that these lists leave, in the evening and again at night:
  no evening step comes between the night and the day.
- A gap run is stopped when the phone is due back.
- A gap session never counts as a session of the week, whatever it left behind.
- A fault in this part ends in one ledger line, in the evening and at night. The
  week's exit code stands.

**A gap run** is a sitting of its own with its own anchor phase, campaign suffix
`gap` (`gap2` for the second of a night), over a generated list
`logs/dashboard-job/gap-<date>-<phone>.cells`. A list is never written over by another
one: the night's takes the next number (`.2`, and `gap2` for its campaign) when it is not
the one the evening sent files for. So every copy that came for a gap run stays known by a list, and goes when the
week needs the room. A night makes at most four. Two
kinds of row never share a sitting with others: the 2K text rows, which the runner
takes in rounds only (`ROUNDS=3`), and the long-input rows of the Snapdragon side
build.

**The battery stop.** One launch of those rows adds up to 4.1 °C (1K) or 6.4 °C
(llama-bench 1,024 / 256) to the battery. With `BENCH_BATTERY_STOP_C` set (38 for
these sittings) `android/bench/run_campaign.py` starts a launch only while the
battery is `BENCH_BATTERY_RISE_C` under the stop, waits up to
`BENCH_BATTERY_WAIT` (1800 s) for it to cool, and does not make the launch
otherwise; `SKIPPED.txt` says so. A launch that adds more than expected raises the
room the next one needs. Nothing is re-run in a block under the stop. Without the
variable the runner behaves as before.

**Giving up.** A cell that failed on one night runs on the next only with its
partners, in no list with another open cell. After the second it is not tried again, and `python3 scripts/gap_fill.py proposals` prints
the row with an exclusion and the reason its record gives, as a diff to
apply. The ledger line of the second try names that command; the line of a
fault names `python3 scripts/gap_fill.py plan --device <phone>`, which shows the fault. The nights are counted from `results/raw`; a run whose
capture was put aside counts as a failed night, a phone that was taken away does not.
Whatever ended them, two gap runs of a cell in one week without a number are the last
of that week: the cell waits until Monday. A cell that was tried and has no number goes
behind all others, so it does not take the next free hours again.

The evening step gives the choice of the gap runs 300 seconds (`EVENING_LIMIT_S` in
`scripts/gap_fill.py`), after it has sent the week's files. Over it, or after any fault in it, the evening
goes on without gap runs and the ledger has one line that says so.

**The coming nights, for the page.** The jobs of the coming seven nights of every device
that has a `release_by`, in the form of `schema/night-plan.v1.json`:

```json
{"jobs": [{"device": "s26", "date": "2026-12-26", "reason": "weekly", "list": "matrices/dashboard-native-v1-android-b1.cells",
           "model": "Qwen 3 4B", "bits": 4, "rows": ["<a row as a .cells file has it>"], "minutes": 116, "gb": 5.2}]}
```

`date` is the day the night ends in. `reason` is `weekly`, `gap` or `retake`; only a
weekly job names a `list`. A weekly list of several models gives one job a model.
`minutes` are the rows' own launches and rests, without the anchor phase of the
sitting; `gb` is the size of the model files. `scripts/gap_fill.py nights --no-phone --json FILE`
makes the file from the records on this disk.

It is made once a day: when the morning check is over, its guard (`scripts/night_report_guard.py`) starts
`scripts/gap_fill.py daily` and waits for nothing of it. That leaves three files in `logs/dashboard-job/`:
`night-plan.json` in this form; `night-plan.txt`, what `plan` prints: how many cells are open and why, each night, the last
day; and `open-cells.tsv` (`plan --tsv`), a line for each open cell that has a night. It takes minutes of one processor, so it begins when no timing run uses this
computer (`mac_timing_lock` of `ops/local-paths.json`) and stands still while one does. After 30 minutes of work, or ten
hours in all, it is ended. A plan that failed or was ended leaves the files of the day before, and
`logs/dashboard-job/morning-check.out` has one line that says why. Where the machine makes no gap runs, nothing is made.
The page does not get the file by itself: a page is built from a commit of this repository.

No post makes it: a phone's next weekly run waits for the post of the
one before, and the nights of all phones take minutes to plan. It is in no commit: a commit of results holds nothing
but records and their summary. `gap_fill.py nights` writes nothing that is not of the form, and its self-test holds it to the schema's example,
which a test of the page can read too. Reading no phone, it
counts the room the evening step last read there (`logs/dashboard-job/gap-room.json`, eight days).

**On and off.** Gap runs are made where the post builds a page: `page_repo` of the
checkout's own switches (`scripts/switches.py`) names its folder, and the cells are
read from `dist/cells.json` there. Where the page's own job builds the page
(`scripts/page_job.py`), that file grows old: the cells are then read from the job's clone
(`page_clone`), as the newest published page has them. `"page_cells"` in `ops/local-paths.json` names another
file, or another clone of the page's repository, and goes before both; so it is left out where the page's
job runs. `"page_cells": "off"` switches them off: the next evening and the next firing do
nothing for open cells and write no line. When the page is not there or cannot be read,
no gap run is made either, and the night's ledger has one line that says so.

The ledger lines of gap runs begin with `gap: ` and the day of the page their cells are from
(`page of 2026-12-24`): an old page is taken like a new one, and the line shows it. They follow the week's line, and the morning
report (`scripts/night_report.py`) judges a phone's nights without them: it shows them, and
calls a person for one only when it names a step for a person or says `CONFIG`: then the gap
runs themselves are broken, and the open cells stay open until somebody looks. One such line
is about the page: it gives each empty cell a kind (`empty_kind`) and a sentence
(`empty_reason`). When a cell waits for a run (`no-date`, `scheduled`) and its sentence is not
known to `scripts/gap_fill.py`, no gap run takes the cell, and the line says which words to add there.

**Reading and setting it.**

```bash
python3 scripts/gap_fill.py plan        # per phone: tonight's cells with minutes, each later night, the last day
python3 scripts/gap_fill.py plan --tsv FILE     # the same, one line a cell, for the page
python3 scripts/gap_fill.py cells       # every open cell with its class, reason and row
python3 scripts/gap_fill.py nights      # the coming nights as the page would read them now
python3 scripts/gap_fill.py daily       # what the morning check starts: the plan's three files into logs/dashboard-job/
python3 scripts/gap_fill.py proposals
```

Minutes come from the job's own logs. One marked `estimate` is another phone's
time scaled, or a default where no log has the row. Two keys of
`ops/local-paths.json` belong to it: `page_cells` (above), and `gap_hold`, a tab-separated hold list
(`set`, `kind`, `reason`, `who`, `date`) whose first column names cells by the
first words of their name. With that key set and the file unreadable nothing runs.

`scripts/gap_fill_selftest.py` pins all of this. Its longest cases run simulated weeks of
each Android phone twice, without gap runs and with them, and fail when a run of the week
comes later or not at all.

## 22. A machine of its own: the Windows PC's week (2026-12-23)

A PC reached over SSH measures its week alone. Its firing is a slot with `only`
and, for such a machine alone, a `weekday`:

```json
{"at": "08:30", "device": "auto", "only": "winpc", "weekday": "tue"}
```

`scripts/dashboard_plists.py` renders the slots into one plist
(`com.edge-llm-bench.dashboard-v1.winpc`, `Weekday` entries), and
`HOST_RUNNERS` in `scripts/dashboard_job.py` names the module that runs the
week of a platform: `scripts/windows_week.py` here. The shared firing never
measures such a machine; its report says what of the week is pending. By hand:
`./bench dashboard-job winpc`, with `--part`, `--cells`, `--release-by` and
`--dry-run` as for a phone.

**One firing** sends one folder to the PC, opens one SSH session that starts
`windows/run_week.ps1` there and waits for its end, and copies the folder back
once. The PC does the rest:

- It waits, `start_within_minutes` at most, until it is free and quiet: no
  mark of another user of the PC, enough free memory, an idle WSL, an idle CPU
  and NVIDIA GPU. It then sets its own marks and looks once more. Not free in
  time: nothing runs, no mark stays, one ledger line, and the next slot tries
  again.
- It fetches a llama.cpp release or a model file it lacks from the address in
  `windows/engine-pins.json` or `windows/model-files.json` and keeps it only
  with the registered sha256. What cannot be had leaves out its own rows.
  With `files_at` in schedule.json it does this at that time on the day before
  each slot too (`auto --only <key> --evening-send`, label
  `com.edge-llm-bench.dashboard-v1.<key>.files`): the
  files of the slot's lists, no run, and one ledger line that says what was
  fetched or cannot be had, and how many rows that would cost. Nothing is timed
  then, so it waits only while somebody else's mark is on the PC, not for the
  programs that compute there.
- The evening check also reads free space on the job drive. It allows for files still to fetch there,
  `minFreeDiskGiB` and the largest single list's CPU weights, and counts the caches that the list clears
  first as free. A shortage gives the same exit code as
  a missing file. The log and ledger name the drive, the shortfall in GiB and the rows at risk.
- LiteRT-LM CPU rows with `engine=package` need one model file's size per private folder. Before the
  first run, each list clears the caches that earlier jobs of the local LiteRT-LM build left beside its
  models, then grants space in order of first use while keeping `minFreeDiskGiB` free.
  A folder that does not fit leaves only its own rows for retry. The other rows run in order.
  Only launches that load unchanged weights count, as in `./bench compare`. Each list clears its
  private weights at both ends. The guard clears them after a stop.
- It runs each list with `run_job.ps1 -Undisturbed`. A run that an SSH
  connection fell into, during which adb.exe worked or the network moved much,
  or beside which Windows' search indexer was at work, is moved aside and made again, twice at most. A run that finds the indexer
  or, for the NPU and the Intel GPU, any use of the GPU and NPU engines is put
  off to the end of the list, where all of them together wait 45 minutes at
  most. The rest is left out, with the reason.
- It takes its marks away on every way out. A second process beside it does so
  when the first one is killed. After a restart of the PC, which ends both, the
  waiting session does it as soon as the PC answers, and the next week's start
  removes a mark no running week holds.

**The records.** Each planned launch must finish and give every required speed.
The final attempt lists the earlier attempts in `conditions.repeated`.
Only native benchmarks keep successful earlier attempts as records with
`conditions.madeAgainFor`. A chat keeps their logs.
For each deferred row, `SESSION.json` lists `cell`, `row` and `verdict` under
`gate_deferred`. On Windows, `retry: true` marks a row sent to the PC.
The second slot (`-rerun-`) takes it with its other releases. A row already
in `carries` has had its retry. There is no anchor phase: `session_check.py`
reads the session as `job payload (own machine)`, and the post step commits it
like any other.

**A short chat runs five times in one process**, with either engine, as the 1,024 / 256 task does. The middle of passes 2 to 4 is
the launch's number. The fifth is in no number: it shows whether the launch was still getting faster
(`methodology/fairness-rules.md` cold-warm-split).

**Memory is read before every run and twice a second during it.** None starts with less than 12 GiB free, and one during
which less than 4 GiB were free is made again: another program can take all of it within a minute.

**At the start, memory is Windows' own two numbers**, what is free and what is left of its commit limit: an engine does not load without
the second, however much of the first there is. A Linux on the same PC keeps the files it read in memory. With
`"wsl_drop_cache": true` in the host file it gives them back when the PC is otherwise free: once if memory is short, and once
when the marks are set. Its programs go on.

**A row starts only when it can end.** The job keeps what each row took the last time it was whole
(`logs/dashboard-job/<key>-seconds.json`). With every row's time known, no row starts that would not end three minutes before
`release_by`; a shorter one after it still does. Without, no run starts in the last ten minutes.

**A list by hand goes on from where it was cut.** `./bench dashboard-job winpc --cells <file> --suffix <word>` measures the
rows of the file; the same command again takes only those that no earlier session of the same file and word has records of.

**A PC that gives no answer when the slot starts**, asleep or in the middle of a restart, is asked again every minute for
`start_within_minutes`, like one that is in use. Only then the slot is over.

**When this host goes away** the PC finishes by itself. The next firing, or the
shared one that night, copies the folder, writes the records and gives back the
hold file this host's other jobs heed. When the PC does not answer, the week
stays noted in `logs/dashboard-job/<key>-week.json` until it does.

In a week whose lists hold a release beside the pinned one (`beside=`), the part with `first_with_release` runs first:
the 1,024 / 256 task, which the page's first screen compares. In the other weeks the lists of a device with
`parts_take_turns` change places from week to week: together they nearly fill the slot, and what the time does not hold is
missing from the one that runs last. The week's second slot takes what the first one left.

Every firing leaves one ledger line per list, or one that says why nothing ran.
Three firings in a row that end for the same cause wait for a person, except
when the PC was in use: that is tried at every slot.

The PC's own settings (its SSH name, folders, marks) stand in a file
outside the repo that `ops/local-paths.json` names under `windows_host`; the
head of `scripts/windows_week.py` lists its fields.
Set `maxDownloadMBps` under `week` in the PC's settings file to limit engine and model downloads in MB/s
(1 MB = 1,000,000 bytes, default 0 for no limit).

**A new release.** For llama.cpp, a person registers the release's assets in
`windows/engine-pins.json` and moves `windows_pins`; the PC fetches it at the
next slot. LiteRT-LM has no Windows asset: the release is built on the PC
(`windows/build_litert_lm.ps1`), its `pins.json` becomes the registry entry,
and `windows_pins` names the label, whose build stands in
`engines\litert-<label>`.

`python3 scripts/windows_week_selftest.py` runs all of this against a stand-in
PC (`windows/standin/`, PowerShell 7 on Linux): the PC in use, gone in the
middle and back, this host gone, disturbed runs, a busy NPU.

## 23. A new release on the next free morning (2026-12-23)

A machine of its own (section 22, and the Linux machine of
`scripts/linux_week.py`) has its weekday, so a release waits for it up to a
week. With its release mornings on, the release is measured on the next
morning the machine is free, at the hour of its own slots:

```json
"release_mornings": {"on": true}
```

**The switch** stands in the machine's entry of `schedule.json` and is
on for the Windows PC and the Linux machine. `scripts/dashboard_plists.py` then
renders one launchd agent more, `com.edge-llm-bench.dashboard-v1.<key>.release`,
for the weekdays without a slot of the machine: `./bench dashboard-job auto --only <key>
--release-morning`. A person installs it. The machine's weekly agent does not
change; the PC's `.files` agent gets the evenings before these mornings and is
installed again. To take it back: `launchctl bootout
gui/$(id -u)/com.edge-llm-bench.dashboard-v1.<key>.release`, and the switch
off again.

**When a release is due.** A list of the machine names it, as the pin or as a
`beside=` row, its program is on record (`windows/engine-pins.json`,
`ops/linux-engines.json`), and no admitted list measured it.
`SESSION.json` says what a list measured (`releases`) and for which release a
morning was taken (`release_morning`); of an older session the records say it.
The list runs, old and new in turn. It is the week's list when the week
had none, and the weekday then measures only what is missing. An engine
gets one first morning a week. Its next release that week waits for the weekday. A first and a second session of different releases can
share one morning. Both kinds together can take the machine twice a week
outside its usual slots.

**A second morning for a release that moved something.** One session does not
decide a change, and the weekday's next list would be the second one a week
later. So a release whose first session moved a row by 3 % or more in either
direction, or cannot judge one, gets one more morning, at least twelve hours
after it. The rule that says which rows are due is the phones'
(`scripts/repeat_moved.py`). For each of them its pinned row runs too, and the
pinned rows of the same model and task on the other engine and the other
backends: an order between two engines stands only when both come from one
session. On the PC they are a list of their own (`repeat`), the row that moved
most first; what does not fit into the hours is left to the weekday. On the
Linux machine they run with the anchor rows (`run_linux_week.py --again`), and
even the whole list fits. The morning check says it when such a list did not
reach main, since no other morning measures it again. `SESSION.json` names the
release under `release_again`; such a list is no list of the week. When one of
the machine's own slots comes first, it takes these rows along behind its own.
A place without a history of its own cannot judge a release on one session, so
there every release takes the second morning. A release that has become the
pinned one in the meantime has no row beside it and waits for the weekday.

**What the Windows PC runs on a first morning.** Both of its lists whole, with a
release beside the pinned engine, take longer than the four hours between 08:30
and 12:30. So a morning measures what shows the release's effect: in the
1,024 / 256 list and in the short chats, the release's rows and the pinned rows
beside them, on every backend, for the models of `release_mornings.models`
(Qwen3 0.6B, Gemma 4 E2B and Gemma 4 E4B, the three whose 1,024 / 256 rows the
iPhone runs too). When the release runs none of them, all its rows are taken.
The session names the rows it leaves to the weekday: all others of a list the
week has not measured yet, else only the release's. The Linux list runs whole.

**When the machine is in use.** A morning begins only when nobody holds
the machine at that minute and no hours until its end are booked. A local
command answers that: `booked` in the PC's host file, `free` of
`linux_queue`, the command that asks the Linux machine's queue
(`ops/local-paths.json`). Without an answer nothing starts. A morning that finds
the machine taken leaves a `NOTHING` line and the next one tries again. After
the third the line names the command for a person, and the weekday measures the
release as before. A firing that comes more than an hour late takes nothing.
In one week a machine is taken on two release mornings at most, whatever came of
them.

**Whatever else uses the PC sees such a morning before it comes.** With the
switch on, the evening look at the files (`files_at`) comes before each release
morning too, and there it does not ask the PC. When a release waits and nobody
has booked the hours, it enters them in the PC's timetable, by a
second local command of the PC's host file: `book`, which gets `booked`, the two
times and the releases. A release that comes only in the night is entered when
the morning begins. When the morning is over, or measured nothing, the command
gets `free` and the two times. Without the command, or when it fails, the
morning runs all the same, and the evening's line says that its hours are not
entered.

The Linux machine has other work on it. `linux_clear` in
`ops/local-paths.json` names a command there that keeps that work off for so
many minutes. It is called only inside the hours that `clear_hours` of the
schedule names: the first row of a list begins with it and asks for the time
that is left of them, and the end of the second row, a failed download or a list
taken back calls it with `stop`. A list that begins in those hours waits for the
machine only as long as its measurement still fits into them, and one that has less
than 30 minutes for that counts as outside. The 130 minutes for measurement include the extra
starts that write LiteRT-LM's CPU weight caches. A release morning has to begin by 05:35.
It can wait at most 35 minutes for the machine, so the list still ends by 08:15.

Without the command no release morning begins on this machine, and when it refuses
because somebody else has the machine, the release morning measures nothing. The
weekday's list runs in both cases. When it was refused, or began at another hour,
it runs beside the other work, leaves the other one's hold alone, and its ledger
line and the morning report say that the machine was not cleared. The same holds
for a list that ends after the hours because the firing that watched it died.

A failed release morning never counts among the three failures after which the
weekly list waits for a person.

**Right answers on Linux.** With `answers` in the `linux-cpu` entry the queue
counts right answers after the week's list. With `free_mornings: true` there,
the clock also enters one count by itself at 05:30 when no release waits or
the week's list is done. First it brings home finished counts and posts them.
It skips the new count if an earlier row may still run, the queue cannot say,
or the firing failed or waits for a person. A dry run describes the row.
A run by hand, a rehearsal and a trial never add this extra row.
The ledger keeps `NOTHING` for a release morning and `OK` for a finished week.
Neither adds a session. The next firing retries a missed collection or post.

The row shares the machine. It uses the same plan as `./bench answers --missing`
on the host, where the programs, downloads and saved replies are. With no
file to ask it ends after that look. It has at most eight hours, ending at
least a minute before the next slot even if it started late. A list that comes
sooner withdraws a waiting count or asks the host to stop one already running.
The measurement still runs alone, and a release still has to pass the queue's
`free` check. The host stops the engines too if the count dies.

After the queue reports the end and the firing has read the result, it removes
the count's folder under `~/bench-linux/out/` and its `kit-<commit>-answers`
when no other row needs it. They stay when a record in them was refused or, after
three tries, could not be read. The replies in `~/bench-linux/answers` stay there.

`python3 scripts/test_release_morning.py` drives both machines through weeks
with a release on each weekday, to its first session and to its second. With the
lines on main at 18:00 and the machine free, the second session of a release that
moved starts after 38.5 hours on the PC and 35.5 on the Linux machine, whatever the
weekday. Without the mornings it is a week after the first one.


### A release sitting on the Mac

The Mac shares the timing queue with its weekly parts. With
`"release_sitting": {"hours": 1, "a_week": 3}` in its device entry, a
release can have a sitting even after the week's last part. Leave the key
out to keep the weekly plan alone. See [the Mac queue](weekly-mac.md) for
the setup and the hours.

For each pair the Mac runner records in `beside_pairs.json`, the first
session is still due until an admitted session has `counts` true for that
capture and release. A part due within a day brings the pair itself. If the
part ran already or comes later, the pair goes ahead of the open parts.
The rows that moved (§20) can come back after twelve hours. A sitting for
those alone goes behind the open parts. Within each set the first tables on
the page go first. A release sitting counts towards no weekly part. Its
numbers and failures reach the same summary files and the release's
`NUMBERS.md` through the usual post.

The morning check gives each switched-on computer one line with the releases
waiting for a first or second session and the next time the schedule allows.
A booking or an earlier entry in the queue can delay it. A Mac pair that
ended twice without a number, or that two sessions leave open, goes back to
its weekly part. The check names it once, on the morning after.

## 24. Model files before a sitting

`models/measured-files.json` records the SHA-256, byte count and source commit of
each file. Keep the history when changing a file. Append a line with a later
`since` and update `models/artifact-bytes.json`. A small file can also have a
Git blob ID. The ONNX recipes and the tracked model list supply content for
rows pinned to a commit.

```bash
python3 scripts/measured_files.py find litert-community/Qwen3-0.6B Qwen3-0.6B.litertlm
python3 scripts/model_files_ahead.py check
python3 scripts/model_files_ahead.py record
python3 scripts/model_files_ahead.py --dry-run
```

`record` appends the lines that `check` finds missing, from the commit and the
content in `models/tracked-models.json`. It changes no line that is there, and
it names each file it has no line for. `./bench track` runs it after it writes
the lists.

The plan, launcher and comparison use the same lookup. A copy at another
commit counts if it has the measured content. A row without a known hash uses
its pinned snapshot or the cache's `refs/main`. The Apple app loads the Hub's
current branch. The prefetch in `scripts/weekly_mac/part.sh` prints
`NOT THE RECORDED FILE` when it detects different content. Resolve that
warning before comparing runs.

The daily step covers the standing week and active temporary phone lists.
It includes separate anchors and rungs. The iPhone, Windows and Linux fetch
their own inputs. The host supplies its own runs, attached Android phones
and Android lab runs. CI checks the lists against the record.

### Before enabling the daily step

- Reserve a window in the timing queue with no measurements. Polling alone
  permits overlap until the next poll. Set `mac_timing_lock` in
  `ops/local-paths.json` to the readable timing file described in §13.
  The step waits for a quiet minute before transfers. A write between
  polls restarts that wait. An interruption discards private scratch data
  and a later attempt starts the file again.
- Set `BENCH_PREFETCH_MIN_FREE` in bytes (default 50 GB). A higher volume
  floor in `volume_floors_gb` also applies. Allow space for the remaining
  files and an extra copy of the largest file, with room for other writers.
  The step checks free space before and during a download. It cannot reserve
  space against other processes.
- Check that the cache supports hard links on the blob volume and symlinks
  in snapshots. A download uses a private directory on the blob volume.
  The step checks size and hash before publishing through exclusive links.
  A conflicting path stays in place and needs inspection. Existing cache
  hits are read and hashed during quiet time too.
- The launchd template in `ops/dashboard-v1` is inactive until installed.
  `--until` stops work at the local cutoff that day. Without it the default
  window is four hours. The step also limits each download by file size.

### Reading a firing

Under `logs/dashboard-job`, `model-files-keep.tsv` lists the paths to retain
for two weeks. `model-files-proposed.json` lists changes on the Hub for review.
Proposals never change the record. After three failures the file waits for
`--again` or a change of content or source commit. A pause or lack of space
costs no attempt.

The `model-files` line in `ledger.tsv` reports OK, BUSY or PERSON. BUSY
covers a concurrent firing, interruption or unavailable service. PERSON
includes unresolved files and incomplete comparisons. Repeated failures
retain a nonzero exit even when the ledger gives only their count. Consult
`model-files-state.json` for the reasons for exhausted tries.

## 25. Taking finished cloud weeks

**The switch.** Set `cloud_week_settings` in the untracked
`ops/local-paths.json` to the weekly run's settings file. A path can begin
with `~`. On the checkout that keeps the records, on main, render the plists
with `python3 scripts/dashboard_plists.py --out DIR` and install the
`com.edge-llm-bench.dashboard-v1.cloud-week` agent as in §12. It runs daily
at 08:10 local time. `cloud_week_at` in the same file sets another time
in `HH:MM` form.

**The firing.** `./bench dashboard-job auto --take-weeks` waits for the
timing run named by `mac_timing_lock` (§13), then runs the
[bucket import](cloud-week.md#bring-a-week-from-github-into-your-own-records)
for at most 60 minutes. The `cloud-week` ledger line gives the import's
words. OK covers a clean import, an empty look, or a post whose check for
drops failed. HOLD means a post needs another try, REFUSED means the import
turned a run down, CONFIG means the settings or bucket could not be read,
and TIMEOUT means the import was cut. A second start while one is already
running leaves a BUSY line and gives the first one its turn.

**The morning sheet** shows the last completed look and the newest folder
for this week on origin/main. It calls a person for a held, refused, misconfigured
or cut import, for a look more than 30 hours overdue, or for a week more than
three days past its usual interval (`days_between_runs`, seven days by default).
For an overdue week, the sheet gives the import check and points to the
weekly run's Actions page on GitHub.

## Renewing comparison lines

Run `./bench lines` after adding records. It builds a fresh summary for the count and
replaces the tables together. After counting `scripts/data/version_moves.json`, it runs
`next/tools/first_swings.py` to renew `next/lists/swings.jsonl`, keeping lines added by hand.
If that step fails, all the old tables stay in place. `./bench lines --check` leaves them alone and exits
1 for a missing line or one more than 10% too narrow, 2 on failure. Check both sets
it names before deciding whether one belongs in `devices/conditions-left-out.tsv`.

The renewal also adds a line to `models/public-files.tsv` for each model file of a new number that stands, under its sha256, in a
Hugging Face repository that anybody can open without a login. It changes no other line there, and it counts the files that still
need `scripts/public_files.py --refresh` by hand.

To run this each morning, set `"renew_lines": true` in `ops/autopilot/switch.local.json`.
It is off by default. Once the morning check has started the heartbeat, the renewal
waits until no measurement holds the host, takes the post lock and counts committed records.
It does not wait for a session that runs from this checkout. The records of that session
count from the next morning on.
With `push_bench` on, it sends the device systems, the seven comparison tables and `next/lists/swings.jsonl` in one commit, and
the new addresses in another one with a push of its own: a push hook that refuses an address holds
no table back. Where `origin/main` holds commits that this checkout lacks, as while a session runs from
it, the records and the code of `origin/main` count, and the commit goes onto it alone: nothing changes
in the checkout, and its next fast-forward brings the tables. A failed push takes its commit back. Later posts skip any renewal left
by an interruption. The next morning counts again. The daily import of cloud weeks
(`--take-weeks`) starts the same renewal when it has taken one in.

The count takes some minutes of a whole computer. Another one can do it, for example after every push of records: run
`python3 scripts/renew_lines.py --morning` there in a checkout of main, bring every file in `renew_lines.TABLES`
(including `next/lists/swings.jsonl` and `models/public-files.tsv`) back in a folder under its own path, and run
`python3 scripts/send_tables.py DIR COMMIT` here. They go onto main alone, and only while it still has the tables that they were
counted from. `--dry-run` sends nothing.

For records of your own, run `./bench lines --results DIR`. The folder must hold
`raw/` and `summary/device-runs.csv`. Keep that summary current. The seven files go
beside `raw/` under their usual names. The shared swings list stays as it is. The page, digest and pair comparisons use
them for devices without repository lines. For example, run `./bench page --results DIR`
or `python3 scripts/pair_orders.py --summary DIR/summary/device-runs.csv`.
