# edge-llm-bench — agent operating notes

Neutral, reproducible standing benchmark for local LLM engines on real
devices. "Neutral" and "reproducible" are load-bearing: breaking the rules
below produces *wrong-looking-right* numbers, which is worse than an error.

## Commands (all non-interactive, exit codes are meaningful)

```bash
./bench doctor            # preflight; every FAIL prints its fix command; exit 1 on failure
./bench release-watch     # upstream releases vs environment.lock.json pins
./bench matrix  <cells>   # capture -> summary -> LEADERBOARD; exit 2 if zero cells matched
./bench regress <cells> --engine <arm> --version <v> --baseline <sel>   # exit 1 = REGRESSION or candidate TEXT-FAIL
```

First-time setup and honest per-lane durations: README "Setup" (Mac ~45 min,
Android ~15 min, iPhone half a day + GUI signing, Windows ~1 h: `windows/README.md`). Runbooks:
`docs/OPERATIONS.md`. What breaks from a clean clone and why:
`docs/first-run-rehearsal-2026-08-26.md`.

## Machine-readable surfaces (prefer these over parsing prose)

- `schema/result.v1.json` — every run record's shape; raw records in
  `results/raw/<campaign>/` (a number without a stored report is not a
  measurement).
- `results/summary/*.csv` — derived accumulation layer (regenerate, never edit).
- `results/regression-reports/*/verdicts.json` — machine-readable verdicts.
- `environment.lock.json` / `android/engine-pins.json` — pin registry; rows
  stamp the *observed* engine (witness) which may differ from the registry.

## Rules that produce wrong numbers when broken (slugs cited in code)

Full text: `methodology/fairness-rules.md`. The six working rules:
`quant-per-arm-rule` (recipe visible in every row), `quant-label-rule`
("int4" is not a spec; Gemma-4 `.litertlm` = wNa8o8, non-transferable),
`budget-mode-rule` (never mix budgets/modes across arms),
`spread-rule` (wide trial spread ⇒ throw out, re-run),
`stored-report-rule`,
`cpu-cap-rule` (on Android CPU arms, short-chat and every task outside the
`long-context-` family pool only runs whose engine CPUs' clock ceiling fell
at most 15 %, with capped runs counted and marked ◇. The line is set only in
`render_leaderboard.CPU_CAP_MAX_DROP_PCT`. On NPU and GPU arms in
`render_leaderboard.CPU_CAP_EXEMPT_ARMS`,
and since 2026-12-20 on Android CPU tasks starting with `long-context-`,
capped runs pool at any fall. The cell carries the ◇ mark, counted runs and
deepest fall. All 30 long-context runs in the Galaxy S26 experiment on
2026-12-20 fell past 15 %, while short chats stayed within the line.
The explicit `--include-cpu-capped` option also admits capped runs beyond
the line for other CPU tasks, with a warning).

## Hard constraints for agents

- **Never pool numbers across capture sessions.** Devices drift 16-25%
  between sittings; cross-session deltas only count through session anchors.
  `render_leaderboard.arm_row` is the one aggregation — charts import it;
  do not write a second one.
- **Generated files are generated.** LEADERBOARD.md between its markers,
  `results/summary/*`, `docs/charts/*.png` (only via
  `scripts/generate_charts.py` — never hand-draw a numbers figure).
- **Commit `results/summary/` only as rebuilt from the git index, never from
  this checkout's disk.** `build_summary.py` globs the disk, and a shared
  checkout holds other sessions' uncommitted campaign dirs: an in-tree
  rebuild bakes their rows into the CSV and turns the data-pipeline CI red
  (2026-09-18, seven runs). Stage your campaign dirs by explicit path, check
  `git diff --cached --name-only` lists only your paths, then
  `d=$(mktemp -d) && git checkout-index -a --prefix="$d/" && python3 "$d/scripts/build_summary.py" && cp "$d"/results/summary/* results/summary/ && rm -rf "$d"`
  and commit the summary with those dirs.
- **Cross-runtime standings stay LOCAL (2026-08-27).** The
  public repo is shared as a harness only: LEADERBOARD.md and the comparison
  charts (crossarm_table / demo_models_table / pixel8a_model_demo) are
  gitignored — render locally, never commit or re-add them. Single-runtime
  regression charts (v0160_regression_verdicts.png) are the committed
  exception. Cross-runtime speed comparison is published for Gemma-4 only,
  and in the archive repo, not here.
  Exception (2026-10-06, decided 2026-09-29): a private dashboard repo renders the comparison page from this repo's summary and registries; nothing cross-runtime is added here.
- **Quarantined captures stay on disk.** `*.jsonl.attempt1` /
  `*.json.attempt1` / `device-jsonl-flagged/` are audit trail, not garbage.
- **Builds**: `bootstrap.sh` then `build_yardstick_mac.sh`; derived data is
  repo-local (`.build/dd-mac`). Wipe it when the vendored LiteRT-LM tag
  changes — stale module state produces bogus "cannot find in scope" errors.
- **litert cells can hang ~10 min at teardown** — runners wrap with
  gtimeout; keep `CELL_TIMEOUT` generous, the on-disk runs are already safe.
- The mac runner refuses to start while a heavy export pipeline runs
  (unified-memory contention) — that guard is correct; don't bypass it.
- **The dashboard recurring job is live** (launchd `com.edge-llm-bench.dashboard-v1`:
  every night at 02:00 and 05:30 it measures the first free device — Mac, S26,
  Pixel 8a, Pixel 11 Pro, or the iPhone 18 Pro (05:30 firing only; the 17 Pro is by hand only) — whose weekly
  plan is not all admitted since Monday; since 2026-12-23 each phone also has its own firing,
  `com.edge-llm-bench.dashboard-v1.<key>` running `./bench dashboard-job auto --only <key>` (design §12; it waits in
  the phone's line at the bench rank, runs a part per turn, keeps a free-space floor, sends no model file 02:00-07:00
  and has an evening step that sends them ahead: §13): while it
  is loaded the shared firing leaves that phone to it, so the phones sit side by side, one sitting each, and the
  shared firing queues the Mac's week and runs the lab units; 1.5–11 h a sitting (`expected_hours` in
  `ops/dashboard-v1/schedule.json`; the S26's took 10 h 48 min on 2026-10-26), but a phone with `release_by`
  there (S26, Pixel 8a, Pixel 11 Pro, iPhone 18 Pro: 08:00) starts no run expected to end past it, nor a gate re-run
  that would end past 07:58 (on the iPhone: with the cells after it; its capture quarantined, `GATE_DEFERRED.txt`;
  the device's next sitting re-runs the cell first, the `-rerun` run), and runs the rest of its week at a
  later firing (design §11); `./bench dashboard-job auto --dry-run` shows which device the next shared firing
  would take and each device's next firing). It takes the
  sibling hold and backs off from a busy device — do the same for it: read
  `logs/dashboard-job/ledger.tsv` and the hold before touching a phone at night
  (while the job holds a phone, the hold says when it expects to free it:
  `expected_release` and `release_basis`, design §10 — read it, never add up the sitting),
  never start a second matrix driver on a device it is measuring, and leave the
  commit to the post step: since 2026-10-18 a sitting that exits 0 is read by
  `scripts/session_check.py` and, when every dir passes, committed locally by
  `scripts/dashboard_post.py` (ledger `logs/dashboard-job/autopilot-ledger.tsv`; push and
  publish follow `ops/autopilot/switch.json`: push_bench, push_page and publish on (publish since
  2026-12-20, 78265aee2; the page is published only when every check of the page repo passed); with
  push_bench on the post first fast-forwards this checkout's `main` to `origin/main` when `main`
  is only behind, never over a local change or under another sitting); a HOLD or FAIL dir
  carries `REVIEW.md` and waits for a person (`docs/dashboard-autopilot-v1.md`, the fast-forward
  in its §2). Design and rerun rules:
  `docs/dashboard-recurring-job-v1.md`.

## Where a human is required (do not try to automate)

Plugging/unplugging devices (energy cells are `manual=1` by design), iPhone
signing + the two increased-memory entitlements (Xcode GUI only), device
thermal environment, and pin-bump decisions (release-watch informs, a person
decides).
