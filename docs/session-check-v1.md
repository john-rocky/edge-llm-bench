# Session checker v1 — the commit review of a job sitting, as code

This page is for the people who run this repository's nightly measurements. To measure your own device, start at the
[README](../README.md).

Status: written 2026-10-18; wired into the job the same day by the post step (`scripts/dashboard_post.py`, `docs/dashboard-autopilot-v1.md`).
Code: `scripts/session_check.py`; selftest `scripts/session_check_selftest.py` (CI, data
pipeline); allow-list `ops/session-check/allow-list.tsv`. The rules `pin-drift` and `protocol-off`
and the text screen (`text_screen.json`) were added on 2026-10-19.

Until 2026-10-18 the dashboard job (`scripts/dashboard_job.py`, `docs/dashboard-recurring-job-v1.md`)
never committed: each campaign dir was read and committed outside the job, with a message that says
what ran and what reproduced (§6 of the job doc). This checker does that reading for the points that
the messages of 212 commits under `results/raw` name, and says per dir (the post step,
`scripts/dashboard_post.py`, commits a sitting whose every dir is PASS):

| verdict | meaning |
|---|---|
| PASS | commit as is — every rule passed, or each finding is excused by an allow-list line |
| HOLD | The post keeps the sitting back for review. With `held_rows` on, it can keep just the rows a finding names for review or another measurement (`docs/dashboard-autopilot-v1.md` §13). |
| FAIL | do not commit the dir as it is — among them two rules (2026-10-19): a LiteRT-LM cell of an older release than the newest one a platform's pin names on the sitting's day, except the rows that a list names with `beside=` (`pin-drift`), a LiteRT-LM headline cell off the protocol (`protocol-off`); these two never take an allow-list line |

```bash
python3 scripts/session_check.py results/raw/<campaign>... [--json <out>] [--markdown <out>]
#   exit 0 = every dir PASS, 1 = a HOLD or a FAIL, 2 = usage (not a dir, a malformed allow-list)
#   --history <csv>   prompt-token history (default: results/summary/device-runs.csv at git HEAD)
#   --ledger / --job-logs   default: <repo>/logs/dashboard-job/{ledger.tsv,*.log}
#   --user <name>     the account name to look for in paths (default: this account)
#   --no-text-screen  write no text_screen.json; judge the dirs as if it were written
```

It reads: the dirs, the git index and HEAD of the repo that holds them, the pin registries
as they were committed when the sitting ran (`git log` of `android/engine-pins.json` and
`environment.lock.json`), and the job's logs and ledger. No device, no network. It writes, besides
`--json` / `--markdown`, one file: `text_screen.json` in a job dir with Mac / iPhone text cells
(below, "The text screen"), only when its content changed; `--no-text-screen` writes nothing (a dry
run, or dirs that are not this checkout's to change). 77 dirs take about
12 s on the Mac Studio.

## What it reads per dir

- **Kind.** `job anchor` / `job payload`: a `SESSION.json` with `schema`
  `dashboard-job-session.v1` and `job` `dashboard-v1` (what `write_session` stamps), or a
  `-dashboard-v1-` dir with no `SESSION.json` whose campaign a job log names (`--campaign <name>`;
  without job logs the name decides). `job payload (ddp)`: a DDP dir (below) with the job's
  `SESSION.json` — the weekly lab-unit sitting of `dashboard_job.py` (`docs/dashboard-autopilot-v1.md`
  §9): the job-session rules, with `pair-broken` / `pair-incomplete` / `reference-uncommitted` n/a (no
  anchor phase; a note says so) and the lab unit's caps a note. `DDP`: a `ddp/` or `ddp-session/`
  subdir, `-ddp-` in the name, or records with `device.ddp`, with no job `SESSION.json` (a run by
  hand). `dev`: a name ending in `-dev`. `job (stopped)`: `-stopped-`
  in the name. Everything else is a `hand run`, including hand sittings that wrote a
  `SESSION.json` with another `job` text.
- **Records** — the `.json` files directly in the session's `app-path*/` and `device-jsonl/` folders
  and the `.jsonl` files directly in the session folder (a Mac native-benchmark cell's
  `.jsonl` of console lines only, `YARDSTICK_NATIVE_OK` by design, c32f4705, or a Core AI stock
  cell's, which opens with `YARDSTICK_BEGIN`, is read through the records imported to
  `app-path-native/`; the Mac runner imports a Core AI stock cell's lines itself since 2026-12-20).
  The plan and protocol checks use the last attempt. Checks of numbers and replies also read the first launches
  of a row repeated the same night (`*.attempt1`, `device-jsonl-flagged/`), as the summary does
  (`build_summary.made_again`). Files ending in `.quarantine-*` supply no records.
- **Files the commit would carry** — tracked or untracked and not ignored (`git ls-files`); outside
  a git work tree every file counts.
- **The reply of each run** — `outputSample` (Apple); the stored `*.decoded.txt` (Android
  context-prompt launches); else read out of the run's engine log: `litert_lm_main` short-chat
  between its `input_prompt:` line and `BenchmarkInfo:`, `litert_lm_advanced_main` through
  `android/bench/parsers.litert_reply`, a launch of two passes from its records' own `*.decoded.txt`
  (one per pass), llama-cli after its prompt echo and backspace spinner up
  to `[ Prompt: … ]` (else `parsers.llama_cli_reply`), ONNX Runtime GenAI between
  `[OUTPUT BEGIN]` and `[OUTPUT END]`. Protocol cells (`native-benchmark-*`, benchmark mode)
  decode no text and have none. A Mac / iPhone text cell's replies go into the text screen
  (below); an Android cell's into the `reply-*` rules.

## Rules

Every rule has a source: the commit whose message names the check, or the doc section
that sets it. A finding carries the rule id and a detail; one finding per cell or per file.

| id | verdict | source | reads | passes when |
|---|---|---|---|---|
| `not-admitted` | FAIL | 046c4dab (job doc §4, §5: a sitting admitted or refused on its anchor; "a refused sitting is never partially kept"); e3010721, 0efecb01 (the admission and its ratio stated in the commit); `render_dashboard.load_admission` | `SESSION.json` `admitted`, `verdict`, `reason` | `admitted` is not false. One case is re-read: a payload with verdict TIMEOUT and reason `anchor-short` whose dir holds ≥ 2 usable primary-anchor runs (the job re-judged it on a summary `bench matrix` never rebuilt, killed at the timeout) — the admission is unjudged and the dir gets `verdict` instead |
| `session-missing` | FAIL | 046c4dab (job doc §1 close: "`SESSION.json` in every campaign dir it created", §6); e998c56c ("each with `SESSION.json`") | `SESSION.json`; the job logs | a job dir has its `SESSION.json` (none = the sitting was killed before its close) |
| `stopped-sitting` | FAIL | e3010721 (the stopped 01:42 sitting's records "kept out of this commit (an uncommitted quarantine dir)") | the dir name | the name has no `-stopped-` |
| `logcat-unscrubbed` | FAIL | f231ad66 (`android/ddp/scrub.py` on every pulled logcat), 0186dcd5 / d6077c6b ("execution-level logcat.txt kept out, run logcats scrubbed") | the logcats of a DDP dir (or under `ddp/`, `ddp-session/`) | no `execution-*/logcat.txt` would be committed, and `scrub.scrub_text` would replace nothing in the others |
| `big-file` | FAIL | `.gitignore` "Models and weights — never commit" and `android/bin/` (ca5dfe6e); 73620406 (trace bundles, perf.data stay local); f3db1b23 (".perfetto-trace files stay on the measuring machine") | file names, ELF / Mach-O magic, ignore status | no weights (`.litertlm .gguf .pte .onnx .safetensors .tflite .task .mlpackage .mlmodelc .aimodel …`), trace (`.perfetto-trace`, `.trace`, `perf.data`) or engine binary (`.so .dylib .a .apk .aar`, executables) would be committed; none ever has been under `results/raw` |
| `secret` | FAIL | an Instruments trace stores the environment of the traced process | text of the files the commit would carry | no Anthropic / Hugging Face / GitHub / AWS / Google / Slack credential pattern and no private key |
| `pair-broken` | FAIL | job doc §1 (the anchor probe is its own campaign and admission reads it); e998c56c, 936c5ca3 ("each with `SESSION.json`") | payload `anchor_phase` | the anchor phase dir is on disk with an admitted `SESSION.json` |
| `pin-drift` | FAIL | `environment.lock.json` `arms.litert-lm.android.note` (the Galaxy S26 Gemma 4 E2B GPU protocol cell read 25.9 tok/s decode on v0.16.0 and 44–47 on 0.18-era builds, same phone and file: a cell of an older release reads as the device's speed); tables that compare runtimes are not committed here, the dashboard page makes them from this repo's summary | the `engineVersion` of the LiteRT-LM arms (`litert-lm`, `litert-lm-cpu`, `litert-lm-gpu`; `litert-lm-npu` is a side build); the registries as `engine-stamp` reads them at the session's day: `arms.litert-lm.default_tag`, each platform block of `arms.litert-lm` (`mac`, `ios`, `android`) from its `since` day, and `android/engine-pins.json` `android_pins.litert-lm` (from the lock's android block's `since`; when the two differ the higher counts, a note says so) | no stamp is a release older than the newest of those (versions compared as numbers). An older release that a row of the list names with `beside=` is measured on purpose and is no finding. A stamp that is no release tag (`main@1dadd00c`, `main-20260821-selfbuilt`) is a note, not compared. One finding per platform and arm; the detail names the stamps, the newest release and the blocks and `since` days that name it. An older release of another runtime (llama.cpp with its GPU and NPU builds on a phone, ONNX Runtime GenAI, ExecuTorch, Python MLX) is a note, not a finding: some platforms have no newer release to run |
| `protocol-off` | FAIL | `methodology/protocol-gemma4.md` "The spec" (prefill exactly 1024 through `benchmark()`, decode 256, context forced to 2048) and "What a compliant capture looks like" (a result without its configured context is not comparable with the card) | LiteRT-LM records of the protocol cell `native-benchmark-1024x256` and of the page's overview workload `long-context-1024-gen256`: the context as `results/summary` reads it (`build_summary.context_tokens_of`: `metrics.contextTokensConfigured`, else `conditions.contextTokens`), `metrics.promptTokenCount`, `metrics.generatedTokenCount` | every run's context is 2048, and every protocol-cell run read 1024 prompt and 256 generated tokens; a run without a context is off. One finding per cell, with the values off and their run counts. Not read: `short-chat` (no forced context), the context ladder `long-context-2048-gen256` (2304 / 4096 / 8192 by design), other arms (MLX sizes its KV as it goes, llama-bench sets its own context). A declared context ladder of the protocol (2026-10-23, `matrices/ctx-ladder-*.cells`: a model id ending in `_ctx<N>`, one per allocation) has its context read as N instead of 2048, its prompt and decode as any protocol cell's, with a note |
| `gpu-accelerator-static` | FAIL | 2026-11-03: the 2026-11-02 Galaxy S26 sitting's LiteRT-LM GPU rows ran the flat v0.19.0 build, whose GPU accelerator bazel compiled from the open-source tree and linked in (log "Statically linked GPU accelerator registered"); Google's prebuilt `libLiteRtGpuAccelerator.so`, loaded at run time, read 2,617.9 against 1,506.9 tok/s prefill at the same commit, phone and file; 9794d957 (the side build `v0.19.0-pregpu`, `android/README.md`) | Android `litert-lm-gpu` records: `conditions.gpuAccelerator` (`android/bench/run_cell.py`, `android/ddp/record.py`, from the engine's registration line, `parsers.litert_gpu_accelerator`); a record written before the field, its `provenance.rawLog` read with the same parser | every GPU run is `prebuilt-dynamic` (the line "Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered", or on the side build `v0.20.0-pregpu` "Dynamically loaded GPU accelerator(libLiteRtClGlAccelerator.so) registered": the release tag ships no prebuilt accelerator, the file is Google's from `com.google.ai.edge.litert:litert-gpu:2.4.0`, `android/README.md`). `static-source` (the Statically linked line: an `android/bin` build with the accelerator compiled in) and `unknown` (neither line, both, another file loaded, no log) are off. One finding per cell: the runs off, their values, the line read. Allow-listed only by a line whose commit says why that build's GPU number counts |
| `engine-part` | FAIL | 2026-12-23: a llama.cpp side build started in the pinned build's folder on a Galaxy S26 ran with that folder's `libggml-cpu-android_armv9.2_2.so`: llama.cpp looks for its parts beside the tool and in the current folder, never in `LD_LIBRARY_PATH` | Android `llama.cpp*` records: the raw log, each launch by itself (`parsers.llama_launch_parts`: the last `CPUPART` line above the output, which the launch's sampler writes from the process's memory map, and the tool's own `loaded … backend from …` lines); without a log `conditions.engineParts` | every part of every launch lies in the build's own folder (`engines/<engineBuild>/lib`, on a Developer Device Platform unit `bin` too; the pinned build's directly in `/data/local/tmp/llmbench`), and each launch of a row beside the pinned build names its CPU part. The runner flags such a run itself (`engine-part-of-another-build`, `engine-part-not-said`), and it is then in no number; this rule reads the runs without a flag. Notes, not findings: a launch of more than 2 s that names no CPU part (in a record from before `conditions.engineParts` only a side build's); the Snapdragon file's runs from before it, which loaded the pinned build's part and computed with their own; and two kinds of CPU part on one phone (`armv8.0_1` beside `armv9.2_2`), with the builds that ran them. When no launch on a phone names its CPU part, the look does not work there: one sentence in place of the notes per cell and of the `FAILURES.txt` lines that say nothing else (`cpu_part_unread` in the result), which the post writes into its ledger note and `scripts/night_report.py` calls a person for, once per phone |
| `conditions` | note | A missing condition can prevent a comparison (`docs/check-against.md`). The measurement still counts. | All runner forms. The iPhone app and Mac yardstick in jobs (LiteRT-LM, llama.cpp, MLX and Core AI on fixed-length and text tasks), and every Windows runner record including hand runs. | The note lists missing run numbers, CPU thread counts, model file hashes and context sizes. MLX can name a commit and needs no context size. Private files need no hash. Only Core AI can report a bundle without a hash (`modelShaSource=none`), which gets its own note. `python3 scripts/record_conditions.py folder <dir>/device-jsonl` adds what can be known afterwards. |
| `gpu-kernels-builtin` | FAIL | 2026-12-24: the same rule for llama.cpp. Its file for Snapdragon phones brings Qualcomm's own OpenCL kernels from b13400 on (`lib/libadreno-opencl-kernels.so`). Without that file on the phone the engine runs on, and reads the prompt with its built-in kernels (llama.cpp's `docs/backend/OPENCL.md`) | Android `llama.cpp-gpu` records on an Adreno 840 or 850, or on a GPU the record does not name: `conditions.gpuKernelLibrary` (`loaded` or `not loaded`), and whether `android/engine-pins.json` lists the library among the build's `so_files`. The engine's log is not read: it does not hold that line | no run that counts is `not loaded` on a build that brings the library. Three cases are a note: a record without the field (not known), a build that is registered without the library, and a run that a flag of its own leaves out of every number (`scripts/run_flags.py`). One finding per cell |
| `verdict` | HOLD | 046c4dab (job doc §5, timeout: "look at the log"); 84364fc1 (verdict DEVICE: "re-run the missing cells by hand") | `SESSION.json` `verdict` | the verdict is not TIMEOUT or DEVICE |
| `partial` | HOLD | 65a36964, 69131de8, 178f0750 (people named the cells without records) | `cells_with_records`, `cells_expected`, `not_run` | every expected cell has records (as the job counted them at its close), or the cells without are no more than the ones the job names a reason for in `not_run` (`scripts/not_run.py`: the gate re-run deferred at release_by, the engine or the model not on the phone, a newer release left out), or `not_in_this_commit` covers them: a note. That number also has the rows whose records were left out of the commit, which are the ones the folder holds fewer than `cells_with_records` |
| `runner-exit` | HOLD | `docs/OPERATIONS.md` Known limits ("read the job log's tail, not only the ledger, before calling a sitting clean"); 90c96a11 | `runner_exit` | 0 (124 is `verdict`) |
| `left-out` | HOLD | 2026-12-23 (a release that crashes or hangs costs the pinned one nothing) | `SKIPPED.txt` lines `CELL_LEFT_OUT <arm> <model id> <task> beside=<tag> cause=<crashed\|hung\|not-on-the-phone> [exit=<n>] [launches=<n>]`, one per row of the cells file that was left out; the captures of that release | no record of a release that was left out is in the dir; with records it names all of them. Such rows are not `partial` when they add up with `cells_expected` minus `cells_with_records`; a line without `beside=` is a finding about the sitting |
| `failures` | HOLD | job doc §6 (a person reads `FAILURES.txt`); 936c5ca3, 178f0750 | `FAILURES.txt` (dir and `app-path-android/`); the line's cell's record count | no line. Known exception (allow-list): the Mac llama.cpp teardown abort after the runs (c7b60c2b), when the cell has records |
| `busy-launch` | mark | fairness-rules §16.2 | Mac `conditions.hostLoad` and `conditions.hostGpu` | The row keeps its number. The mark counts launches where other programs used at least six cores in half or more of the readable passes or at least 10% of GPU time in any pass or launch. A note counts launches set aside in `.jsonl.busy`. |
| `flagged` | HOLD | job doc §5 table: LEVEL → "a targeted retake", DEGENERATE → a reply that repeats itself keeps its number, one of broken characters has none (fairness-rules §12); b6ddcb2c (GATE_ERROR = a gate that crashed) | `FLAGGED.txt` | no LEVEL / GATE_ERROR line, no DEGENERATE line of a row whose replies take its number away (`stored_reply.why`) or that has no record here, and no line outside the `GATE_FAIL` and `BUSY` forms. Any other DEGENERATE line is a note: the number stands with the reason beside it, in no order. A HOT / SPREAD / DEAD / COLLAPSE retry is a note: §5 gives it no human step, the table renders it ⚠ |
| `text-fail` | HOLD | c6498ccd (job doc §5 "Decoded-text check": "read the stored text before the campaign is committed"; fairness-rules §12); edab6ed9 | `conditions.textCheck`; for the runs it passed, the stored reply (since 2026-12-23, `stored_reply.why`, Android) | no run FAIL, and no passed run whose reply is empty or broken or whose prompt never arrived. A passed run whose reply repeats itself or is off the question keeps its number and is a note |
| `engine-stamp` | HOLD | CLAUDE.md (rows stamp the observed engine, which may differ from the registry); edab6ed9, 0efecb01, d6077c6b, e3010721 ("every LiteRT-LM record stamps v0.18.0"); dad937b1 / f36512ae (the Mac's LiteRT-LM: `arms.litert-lm.mac`); the iPhones' `arms.litert-lm.ios`, 2026-10-19 | `engineVersion`; `android_pins` (since d33ffa53, else the lock's Android tags) and `environment.lock.json` as committed at the sitting's first record; the Mac's LiteRT-LM reads `arms.litert-lm.mac` for a sitting on or after its `since` day (the campaign name's date; a block registered after the fact is taken from the newest registry, and the finding names the commit), the iPhones' LiteRT-LM `arms.litert-lm.ios` the same way (since 2026-10-19, registered that day), else `default_tag`; llama.cpp the same way per platform (2026-10-19, b8999 -> b11721): the Mac `arms.llama.cpp.mac` from its `since` (also taken from the newest registry), the iPhones `arms.llama.cpp.ios` (b8999 without a `since` until the iPhone 18 Pro's app on b11721 is installed), else `arms.llama.cpp.tag` from its `since` and `previous.tag` before it; Android `android_pins.llama.cpp` from that `since`, `previous.tag` before it. "In effect" is at the sitting's first record, or, when its `SESSION.json` has `pins`, the commit named there: the pins it began with (origin/main's at its evening step), however main's pin moved after them | each arm's records carry one stamp, and it is the registry's pin (a whole version token of the stamp). An Android row that names the build it runs (`engine-build=` without `beside=`) is asked by itself: its records carry exactly the stamp of that build's entry in `android/engine-pins.json`, whatever the rows beside it run, and the finding names those that do not; a build without an entry is asked as a row that names none. Side builds (`llama.cpp-npu/-gpu`, `litert-lm-npu`) and arms without a registry entry are notes |
| `beside-pair` | HOLD | 2026-12-23: a second Mac program measures a new release in the pinned one's session | `…_beside<tag>.jsonl` of a Mac LiteRT-LM, llama.cpp or MLX Swift line; `beside_pairs.json`; the session's cells file | the file holds the very records of a pair that counts, they stamp its release, and a beside row asked for it. These records are in no other rule's cell: their replies and token counts are notes, and the text screen keeps a failed run out of every number |
| `prompt-tokens` | HOLD | edab6ed9 ("Prefill Turn 1: 9 tokens; v0.16.0: 20 / 1339"), d6077c6b ("the short-chat prompt reaches the engine whole … 19 tokens Qwen3, 20 Gemma 4 … 1338 / 1106"), e3010721 (20); job doc §4 "Model bytes on the phone" (8 tokens) | `metrics.promptTokenCount`; the committed summary (`model_file` since 2026-10-19: the history of another file of the same model id is not read) | every count equals the mode of the committed history for the same platform, build, arm, model and task (admitted campaigns, text-check FAIL rows and this sitting left out), or a count of its newest admitted dashboard sitting (since 2026-12-23: after a change the allow-list let in, the mode stays the old count for weeks). A week on another Mac is held to the weeks of Macs with its chip, because its program can render a template a token longer; the first of them passes within 10 % of the other counts. No history at all: a note, not a HOLD |
| `prompt-newtag` | HOLD | edab6ed9 (the first v0.18.0 sitting read 9 where v0.16.0 read 20) | as above | with no history on this build, the count is within 10 % of some other build's mode. In the committed history the largest difference between builds for one cell is 5 % (Qwen3 4B short-chat 20 → 19, v0.16.0 → v0.18.0); a prompt that did not reach the engine reads 55 % low |
| `reply-empty` / `reply-loop` / `reply-off-task` | `reply-empty` HOLD on Android, the other two a note there; on the Mac and the iPhone all are a note (the text screen, `text_screen.json`) | e3010721 ("the replies read as answers to the prompt"), edab6ed9 ("answer the question"); fairness-rules §12 (`parsers.text_integrity`: empty, off the task's subject, repetition loop) and §4 (a loop is a failed run); 6dbaa099 (`cell_gate` DEGENERATE); the note, 2026-10-19: 8ac9b8bb (the 2026-10-12 Mac sitting's two failing cells set aside by hand, which left the page with those cells' older numbers) and the rule of that day (a number that disappears from the page instead of being marked leaves its comparisons one-sided: a failed run is marked, not dropped) | the reply of each run (above), for cells the runner's own text check did not judge | `text_integrity` finds words and no repeated lines, `stored_reply.repeats` is false, and `stored_reply.off_task` is false (of a reply that the record cut, it asks only for a refusal). The task prompts' subject is on-device AI, so a reply naming none of its terms is off the prompt. A Mac / iPhone cell that fails is a note, "screened text-fail: `<cell>` (`<rules>`): the page shows the cell as text-fail" (or "`<k>` of `<n>` runs, which the page leaves out of the cell's number"), once `text_screen.json` carries its runs; it stays HOLD when the file is not written (a write that fails) or a failed run has no record id |
| `gen-budget` | HOLD | 8bd4cd71 (thought-channel tokens decoded past the 128 / 256 cap: the rate's window held them); b6ddcb2c (`litert_lm_main` v0.16.0 ignores `--max_output_tokens`) | `generatedTokenCount` vs `parameters.maxTokens` / `conditions.outputTokenBudget` | no run past its budget (where the record names one) |
| `prefill-drop` | HOLD | On 2026-11-02 Galaxy S26 GPU median prefill fell 34–67 % from the 2026-10-26 session on the same files (Qwen3 1.7B, Gemma 4 E2B). | `scripts/session_check.py` compares median prompt speeds with the committed summary (Git HEAD) for the same platform, device, arm, model, file name, file hash, task, context, prompt version, counted pass and compatible settings. | Check LiteRT-LM except on iOS and on Mac arms other than the separate NPU runner. Flag a drop above 25 % (`PREFILL_DROP_PCT`) against the newest comparable earlier admitted dashboard session on the same release. If no session matches the release, use the newest comparable session on another release, preferring its pinned row. Skip records without a file hash or a match. `arm_row` uses the headline pass. Android text runs that count a later pass use warm values. Other Android text runs use cold values. A drop between releases can be a note instead (see “A newer release that is slower”). Each finding gives both speeds, the drop and the earlier campaign. An allow-list entry can pass a verified drop. |
| `invalid-decode` | HOLD | aaf64c5e ("invalid decode results at normal throughput"); ee240588 ("0 Invalid decode"); schema `vlInvalidDecodeLines` ("any > 0 voids the rate") | `conditions.invalidDecodeCount`, `metrics.vlInvalidDecodeLines`, `Invalid decode` lines of the run's log | none |
| `model-sha-source` | HOLD | job doc §4 "Model bytes on the phone (correction, 2026-10-15)"; f41b3661 (`push_verified` hashes the phone's copy); 0efecb01, d6077c6b ("modelShaSource device") | Android records after f41b3661: `provenance.modelShaSource` | `device` (the bytes on the phone were hashed) |
| `debug-build` | HOLD | fairness-rules §7 same-build-config; 5ad10ba8 (a Debug-build launch set aside) | `device.buildConfiguration` | not a Debug build |
| `raw-log-missing` | HOLD | ca5dfe6e, 0a6717bd (stored-report-rule: a number without a stored report is not a measurement) | `provenance.rawLog` beside the record, in the dir, or at its `results/raw/` path | every named log is there |
| `unknown-flag` | HOLD | 2026-12-23: a harmless new flag on every run of a row would have emptied its published number under a PASS | the run flags (`scripts/run_flags.py`) of the records of every dir in the check (a sitting is posted whole); the committed summary's rows of the same row (platform, device, arm, model id, task, file; the context where the row is a ladder), chosen as the page chooses them: admitted, `dashboard` campaigns and Windows, a lab unit's accelerator runs in the row of the phone it stands in for (`ops/autopilot/regression-watch.json` `stand_in`) | no row that has a number would have none once the check's dirs are committed, only because the table does not know a flag. A row without a number before is not held |
| `new-form` | mark; once `HOLDS` in `scripts/record_forms.py` is true, HOLD for the first runs of their kind | 2026-12-27: what reads the summary was tried with the runs that are there; one written in another way can stop it after the commit | the runs of the dir as the summary has them; the list `methodology/record-forms.tsv`: kinds of runs, columns filled on a platform, numbers that every run of a kind has, fixed words, and how releases, bits, flags and settings are written | every way in which these runs are written is in the list. The check marks the first two-file set for a platform, runtime and task kind, or the first time one model ID names different models. It also marks a broken timing relation after at least ten runs of the same kind and first-token clock held it. |
| `row-unknown` | mark; HOLD once `HOLDS` in `scripts/record_forms.py` is true | 2026-12-27: a run without its release or its file fits no row | the same | The run gives its device, system, runtime, release, model, bits, task and time. The first matching rule in `methodology/record-kinds.tsv` says which other fields the kind needs from its stated measurement date. |
| `cell-moved` | HOLD on a Mac or an iPhone, or a mark; on an Android phone always a mark | a cell: a run on another processor than its row's, a prompt answered from a cache, a compiled copy of an older model. No field of a record shows them, so nothing else holds the number back | the cell's runs and the committed summary's, both through `render_leaderboard.arm_row`: same device, arm, model id, file name, task, context, prompt version and engine version | every arm; reply speed, prompt speed and time to the first token (the last two not for the short chat) are within 1.25 times of the last admitted sitting on this build, up and down (`scripts/sitting_facts.py` `MOVED`). A cell without one is not compared, and a note says so. A mark where the iPhone was hot the last time (a pass began or ended above "nominal"), is cool now in every pass, and the number is the faster one, near a pass that the hot sitting had too: on 2026-12-18 39.7 tokens a second stood against 23.9 of a launch that had begun at 40.5. On an Android phone the line is how far one version moves by itself on that phone, processor, runtime and prompt (`changed.place_limit`, `scripts/data/version_moves.json`), but at least 1.25 times and at most the loss of a third (`sitting_facts.phone_moved`); both sides are the same build of engine and runner, file (sha256), settings and counted pass, with three counted runs or more each and none of one side among those of the other. Of 980 such pairs of the phones' stored sittings up to 2026-12-23 it marks 23, on 17 of 73 days |
| `another-device` | HOLD | a Mac or iPhone sitting (`scripts/sitting_facts.py`): records of another device go to that device's row, and this row's older number stands again without a word | `SESSION.json` device_identifier, device_display; the records' device | every record is of the sitting's device; a chip that a record names is the one of device_display |
| `another-bundle` | HOLD | a Mac sitting with Core AI: a record names the model id alone, so an older or a newer export in the same folder gives a number under the old name | the `core-ai bundle` lines of `session_provenance.txt` (`main.hash`), this sitting's and those of the last admitted sitting of the same device that has the id | one export for each id, the same as last time. An export is compiled for one chip, so a phone's is not held against a Mac's. A phone's sitting is read where its lines name the hash |
| `sitting-time` | HOLD | as above: a clock a year ahead makes its records the newest for good, a clock at 1970 leaves the older number standing, two tries of one cell are pooled | `SESSION.json` started, ended; the records' timestamps | every record lies within 14 hours of the sitting (its times carry no zone), and one cell's records span no more than the sitting took and 30 minutes |
| `sitting-span` | mark | records of two days read as one sitting, or a sitting that was taken up again | as above | the records span no more than the sitting took and 30 minutes |
| `same-pass-twice` | HOLD | as above: one pass counted as two or three | the records' timestamp and metrics | no two records of a cell have the same time and the same numbers. Equal rates alone are no finding: ExecuTorch counts whole milliseconds |
| `no-first-pass` | mark | as above: a first pass that is not marked counts with the later ones; with three passes and more the middle one is never that one | `metrics.coldRun` | every cell has a pass marked as the first |
| `first-pass-counts` | HOLD | the same with one or two passes: the number is the cold pass, or half of it | `metrics.coldRun` | a cell without a marked first pass has three passes and more |
| `launches-overlap` | HOLD | as above: two engines at once slow each other down | the timestamps of each launch's passes | no launch starts while another cell's is running |
| `launches-apart` | HOLD | a failed try left in the folder or other work during a launch can change the result | median reply speed of each launch's later passes | the launches of one cell lie within 1.25 times of each other |
| `too-few-passes` | mark | as above: a cell that stopped early leaves its row to an older number | the cells file's `runs=` (none: 4); `metrics.coldRun` | a cell asked for four passes made three after a launch's first one |
| `context-off` | HOLD | as above: a run of another context goes to no row, and the older number stands again | the cells file's `context-tokens=`; `metrics.contextTokensConfigured` | the context is the one asked for. Where the list also has a line for the same cell that asks for none, as its anchor, every context asked for has its records |
| `record-unreadable` | HOLD | c32f4705, 43fe4ffb (a record the summary cannot parse is never read: the Mac native line is lifted into `app-path-native/`); `build_summary.py` skips what it cannot parse | the record files | every one parses |
| `native-import` | HOLD | 2026-12-20: the weekly job's Core AI stock native cells left console lines and no records, so their rows were missing | `NATIVE_IMPORT_PENDING.txt` (the Mac runner writes a line when it cannot import a native cell's lines) | no line |
| `pair-incomplete` | HOLD | e998c56c, 936c5ca3, 422983c7 (the anchor and payload dirs of a sitting committed together) | `anchor_phase` both ways; git index | the other half is committed or in the same check |
| `reference-uncommitted` | HOLD | 0684f014 ("the anchor SESSION.json name the two skill-smoke campaigns as their admission reference, and the records existed on disk only"); 422983c7 | the primary anchor's `reference.campaign` | the reference is committed or in the same check |
| `user-name` | HOLD | d25a9985 / 8208edff / dde2149e / ceeaa362 (the account name → `USER` in `/Users/<name>`, `-Users-<name>-`, `_bazel_<name>` and `ls` owner columns); edab6ed9, af2c8b42 ("The user name in paths reads USER") | text of the files the commit would carry | none of those forms. Hygiene, not a secret: a HOLD to scrub, never a FAIL |
| `big-file-size` | HOLD | the largest file ever committed under `results/raw` is 4,961,673 bytes (`git ls-tree`, 2026-10-18); 114a32e8 ("The raw logits stay out of the repo") | file size | no other file over 5 MB |
| `not-job` | HOLD | 046c4dab (job doc §6: the commit is a person's step); 46235e36 (a hand retake beside the job's dirs, read through its own NOTES) — these rules are the job session's | the kind | the dir is a job campaign |

`launches-apart` and `cell-moved` still give HOLD. Each finding names the files of the affected cell in `records`, keeping engine versions separate.
The post can hold the row for another measurement. It holds the whole sitting if the admission row is affected or the two rules together reach three distinct rows and a third of those measured.

A mark is no hold: a number is missing or less sure, and none is wrong. The sitting passes and its numbers go out; `marks` in the
JSON has it, the note of the post's ledger line repeats it after "marked, not held:", and the morning sheet names it.

Notes, never a verdict: HOT / SPREAD / DEAD / COLLAPSE retries, `SKIPPED.txt` lines, an
admission on a non-nominal start, cpu-capped runs (past the 15 % line or counted — the
renderer's cpu-cap-rule already pools or drops each run), `firstEver` runs, cells with no prompt
history, arms with no registry entry, a committed dir with untracked files beside it.

One more note: a run flag `scripts/run_flags.py` does not know, with its record (`unknown_flags` in the
JSON). Its run is in no number (fairness-rules §14, run-ended-rule). With other runs of the row left it
holds nothing: the night job admits and posts the sitting and repeats the note in its two ledger lines.
Where such flags alone would take a row's number away, the sitting is held (`unknown-flag`). What a
person does either way: add a line to the table there that says whether the flag ends the run, and post
again or rebuild the summary.

The notes that start with "replies:" (since 2026-12-23, `scripts/stored_reply.py`, fairness-rules §12) name what
the stored replies say, one line a flag. `reply-without-its-prompt`, `reply-broken`: the summary keeps those runs out of
every number, whatever the runner's own check said. `reply-repeats-itself`, `reply-off-task`, `reply-not-an-answer`:
the number stands with the reason beside it, in no order. The first two hold an Android sitting (`text-fail`), as a FAIL of the runner does; the others
hold nothing. `reply-stopped-58-of-256`: the speed stands with those words beside it, in no order.
`reply-over-492-of-128`: the reply went past its token budget, so the speed is of a longer reply than the task
allows; it stands with those words beside it, in no order.
`reply-in-chinese`, `reply-in-portuguese`: a coherent reply in another language than the question; the speed stands with
those words beside it and keeps its order. `reply-not-kept-whole`: the record keeps only the beginning, so nobody can
check it; what a person
does about it is make that runner keep the whole reply.

### Can the record be true?

`scripts/record_truth.py` compares what a record says with a second source for the same fact, on every platform and for
every engine alike. Runs that are in no number (`firstEver`, a run that ended badly) are not asked. All of these are HOLD:

| id | the record says | the second source | what to do |
|---|---|---|---|
| `file-unknown` | the model file's sha256 | `models/file-bits.json`, `models/tracked-models.json`, `models/ortgenai-recipes.json`, and earlier sittings: the same file name had other bytes | the Hub replaced the file: read it with `scripts/model_files.py`; else push the right file and retake the row |
| `file-name` | the file's name | the file the sha256 belongs to; the path the engine printed when it opened the file | retake the row with the file it names |
| `file-label` | the body's width, e.g. `Q4`, `body 16-bit`, `mlx-affine-4bit` or `fp16`, and explicit MLX embedding or ONNX mixed widths | the shares of weights at each width in `models/file-bits.json` | check the file and its label in the phone catalog or Mac recipe and retake the row |
| `engine-file` | the release it is stamped with | the sha256 of that release's tools in `android/engine-pins.json`; on Apple the version in the archive's name | put the pinned build back and retake the row |
| `engine-log` | the same | the build llama.cpp prints; the folder a side build was started from | as above |
| `engine-place` | GPU or CPU, by the row's name | the backend the engine printed, how many graph nodes or layers the GPU took | retake the row |
| `speed-log` | prompt and reply speed | the speeds the engine printed | the runner read the log wrongly: repair the parser |
| `speed-time` | the same | the tokens, the first token's time, the clock of the whole run, and what the device's memory can deliver | look for another unit (seconds, milliseconds a token) |
| `speed-clock` | Mac and iPhone prompt and reply speeds | the median time ratio for each clock below | check the log for seconds versus milliseconds, keep the row back and measure it again |
| `two-clocks` | prompt and reply speed by the engine's own clock | the runner's clock beside them, over a cell's later passes: 0.8 to 1.25 times | find which of the two clocks starts or stops at the wrong place; until then the row has no speed |
| `memory-size` | the memory a run held | the memory the device has | look for another unit (KB, bytes) |
| `prompt-cut` | the prompt speed, from an engine that prints no token count | the launch's clock: too short to have read the whole prompt | check the prompt file on the device |
| `reply-count` | how many tokens were made, and with it the reply speed | the letters of the stored reply (a Mac or iPhone record must have one; it holds the first 200 letters, a Linux record holds all of it) | read the log's end; a row whose count is wrong has no reply speed |
| `reply-cut` | that the reply is whole | its last line: a reply below its budget that ends in the middle of a sentence. Where llama.cpp's server or ONNX Runtime says that the model ended it (`stopReason` "stop"), it is whole. LiteRT-LM and ExecuTorch do not say it: there an item of a list without full stops, a heading, a table row, an emoji or a script that is not Latin may end a reply too | read the log's end |
| `changed-midway` | one engine and one file a row. Where the session's list (`SITTING.cells` or `list.cells`) says `forms=`: two engines in turns, or two files, not both (a note in the `--json` file names them) | the launches in their order | the launches are no repeats of one number: retake the row |

For `speed-clock`, calculate `expected = promptTokenCount / promptTokensPerSecond + generatedTokenCount / decodeTokensPerSecond`
in seconds per run. Use `prefillTokensPerSecond` when it names the prompt speed. The report gives the median of
`clock / expected`. Allow 0.1 seconds per run for generation alone (limit 2) and 0.5 seconds for limits 6 and 13.
Hold if the median of `(clock - allowance) / expected` exceeds the limit. Take separate medians for each clock and limit in the row.

* **2** for generation alone, including cold runs. Prefer `totalGenerationTimeSeconds` over a process clock.
  Use `wallSeconds` for generation, including LiteRT-LM native runs stamped `+litert-one-engine`.
  MLX-LM's Mac runner starts `launchWallSeconds` after loading.
* **6** for `launchWallSeconds`, `elapsedSeconds` or a LiteRT-LM native `wallSeconds` that includes engine creation.
  Subtract the measured load first. The largest stored median after subtraction was 5.402.
  Skip a launch if the load cannot be separated or the process clock covers several passes.
* **13** for the old LiteRT-LM app's `totalGenerationTimeSeconds` when the engine kept generating after the
  counted reply ended (plain `2026-07-30-protocol-r4` or `+litert-cap-drain`). That median reached 12.01.

Skip endurance sessions with several turns and image or audio tasks. A missing clock is reported as unknown even
when the first token was timed. One suspect row waits for a person. The whole sitting stays back if its admission
depends on that row or if timing findings together affect at least three distinct rows and at least a third of the
measured rows. Both counts exclude the anchor. Check the log's units and where the clock started and stopped before
releasing a row. In a comparison a file with a `speed-clock` finding loses its place in the order on every task.
A `speed-time` finding still holds the whole sitting. The morning report gives the details of both timing checks.

For `file-label`, check the bytes against `models/extra-catalog.json` or `ModelCatalog.swift` on the phone, or the Mac
recipe and config. Read the main width regardless of case. Compare an explicit MLX `embedding 8-bit` with the
embedding weights and the second width in ONNX `int4 + int8 mixed` with the second largest share of body weights.
Ask about each part only when every file known under that name lists it and agrees on its width.

How far a true record strays was read on every stored record from 2026-11-23 to 2026-12-23 (277 sittings; Android, Mac and
iPhone); the limits stand at the top of the module. A question whose second source is missing (the Mac and iPhone records name
no sha256 for LiteRT-LM, llama.cpp and MLX) is a note, "not known, because the record or its log does not say it": never "fine".
A name no list knows and no sitting ran before is such a note too: the first run of a new file.

## A newer release that is slower (2026-12-23)

A release that really is more than 25 % slower would be held like a broken sitting. Where the older release ran in
turns beside it (`beside=`, docs/dashboard-cells-v1.md), that one says whether the phone was well. A `prefill-drop` against an
older release's number is a note, "new release slower, seen in one run", listed in the JSON's `release_slower`, when all of
this holds for the same phone, file, task and context:

- the older release reads at most 10 % below its own earlier number;
- every launch of the newer one stands right beside a counted launch of the older one: no other launch between them, at most 30
  minutes apart, each partner used once. Alternate releases so that every new launch has a partner. Two blocks can pair only at their boundary.
- on a phone's CPU the two launches of a pair began under the same clock: on a lab phone, which holds its clocks down, as
  `scripts/lab_pairs.py` reads it (every group of cores within 2 points); on an attached phone both within 5 % of the maximum. A pair
  without that, or without a recorded start, is left out, and the note says how many were and why;
- on the GPU both releases ran the same accelerator by their records (`conditions.gpuAccelerator`). Check for a change between `static-source` and `prebuilt-dynamic` even if both replies passed the text check.
- three such pairs or more are left, two of them counted: a pair in which a launch built the engine's cache is not, by its record
  (`firstEver`, `engineCache`) or by the engine's own log (`parsers.builds_weight_cache`);
- the prompts of the two are at most 10 % apart in tokens;
- in every pair that is left the newer one is at least 12.5 % below its partner, and in one of them at least it ran first;
- no cell of that release and arm reads less than half of the older one beside it, in this dir or in another one of the same phone that
  began less than 12 hours before or after it. Otherwise all falls of that release and arm stay findings.

Anything else stays a HOLD, and its detail says which of these failed.

The note says what was seen and no cause: slower than the older release beside it in each of so many counted rounds, by how much, one
night so far. A build can still be the cause. A prompt of fewer than 128 tokens (the short chat) has no speed: its note is "new release,
first token later", it takes a first token more than 10 ms later in each counted round, and nothing calls the release slower on it
(`measure` in the entry: `prompt speed` or `first token`).

Where the older release stands 5 % or more below its own earlier number, the phone was slower too: the note then says by how much, and
its entry in `release_slower` has `"repeat": true` (`older_drop`: the percentage). Such a note is one night's reading, and the row wants
another one. To simulate a slower release, lower all its prompt speeds by the same fraction and keep its partners fixed.

Two things are read otherwise than for an order between two numbers, because this lets a number out and makes no claim: the launch
that built the engine's cache counts as a pair that has to agree (else no release could pass in its first sitting, where two of three
launches are counted), and a launch without a partner is not left out but keeps the hold, since a row is run again because of what
it read.

A normal starting clock can still accompany a slow launch. Check the older release against its own earlier result too.

What the records of a sitting do not settle; there the HOLD stays:

- **The pinned version moved and never ran beside the old one.** The other engines' rows of the night do not settle it: on the
  Galaxy S26, 2026-11-19, llama.cpp's Gemma 4 E2B 1K cell replied at 5.2 to 7.1 tok/s (16 to 18 is usual) in all three rounds, while
  LiteRT-LM's cells five minutes before read as always. A release that ran beside the old one before the pin moved
  is held against its own number of that sitting instead.
- **A lab phone's sitting** (each cell on a phone of its own): two units read the same release 453 and 288 tok/s on 2026-12-23.
- **A build that is wrong and mild on the CPU.** A CPU record names its program, which was the pinned one on
  2026-11-02 too, and no accelerator.

## The allow-list

`ops/session-check/allow-list.tsv`: one excused finding per line, five tab-separated fields —
rule, dir glob, match (`*`, a substring of the detail, or `re:<regex>`), the commit whose message
gives the reason, and the reason. A line goes in only when that commit message states the reason;
a finding no commit explains stays HOLD or FAIL.
An excused finding is still printed, with its commit. A malformed line (not five fields, no hash,
a bad regex) is a usage error, exit 2.

A `reply-*` line excuses only Android findings now: on the Mac and the iPhone the screen marks the
failed runs instead and leaves no finding for the line to match (the e3010721 line still serves the
Android v0.18.0 sittings; its iPhone 17 Pro matches find nothing once those dirs are screened).

`pin-drift` and `protocol-off` take no line: a line naming either is malformed (exit 2). A cell
of an older LiteRT-LM release, or off the protocol, is never a number of the page; the fix
is the pin bump (a person decides) and a re-measurement, not an excuse.

Two kinds of lines: known exceptions that hold for any dir (the Mac llama.cpp teardown abort,
c7b60c2b; the Qwen3 0.6B LiteRT-LM bundle whose chat template predates 0.18 and leaves the user
turn empty on every v0.18.0 sitting, e3010721 / edab6ed9; `gen-budget` on a DDP sitting's
LiteRT-LM short-chat cells at v0.18.0, dad937b1, and at v0.19.0, cde05ae1: the DDP records name the
`--max_output_tokens` budget that `litert_lm_main` decodes past, the attached route's records name
none; one line per tag, taken after a pin move once one log reads as a whole reply), and per-dir
lines for committed sittings whose commit message explained the finding.

One exception since 2026-12-23 covers LFM3 1.7B (file 309897ee0d75) on the attached Galaxy S26 on v0.21.0.
In the CPU short chats from 12-20 to 12-23, three launches read the prompt at 34 to 41 tok/s and six at
103 to 176 tok/s, including the cache build. Both groups occurred in one session.
The allow-list line matches `*-dashboard-v1-s26-*-android`.

A release can move the speed itself. On the lab Galaxy S26 of 2026-12-23 the 1K-prompt prefill of the CPU arm read 366, 435
and 426 tok/s on Gemma 4 E2B and 104, 136 and 162 on E4B with v0.21.0; the same files read 475, 615 and 610, and 208, 204 and
206, with v0.19.0 on 2026-12-17 (each launch's first pass). Its allow-list line covers that one dir.

## Launches whose reply fell (`reply_fell.json`, 2026-12-23)

On the Galaxy S26, some llama.cpp b11721 launches gave very slow replies even with nominal thermal status.
Check for a fall in reply speed even when prompt speed holds steady. For each eligible Android
record with a positive reply rate, `cell_gate.fell` compares matching passes in this directory
and earlier admitted sessions in the committed summary. Cache builds, failed text checks and runs flagged for exclusion do not count. It works even with `GATE_RETRY=0`.

- **Only like with like:** the same phone, runtime, engine version, model file and content of that file
  (sha256). Compare cold passes with cold passes and warm passes with warm passes. A release that replies slower than the last one, or an older one
  that runs again, is not a fall. llama.cpp on the CPU is also held against the file's other tasks; no other
  engine is, since it may be slow after a long input by itself.
- **A mark, never a removal:** the run stays in its number and holds no sitting. A note and `fell` in `--json`
  name it with its percentage and ask for another launch on a cool phone. `<campaign dir>/reply_fell.json`
  gives its summary row the flag `reply-fell-<percent>` (`run_flags`), the dashboard says
  `◇ reply fell (k of N runs)` beside the number, and no order is read from the row
  (`render_leaderboard._blocked`). Commit the file with the dir.
- **Not seen:** a row whose launches all fell, where no earlier launch and no other task of that version and
  file exists.

## The text screen (`text_screen.json`, 2026-10-19)

The Mac and iPhone runners store each run's reply (`outputSample`) and write no text check; the
Android runner writes `conditions.textCheck` from the stored decoded text (fairness-rules §12). So
the checker screens every run of a Mac / iPhone text cell (`short-chat`, `long-context-*`) whose
records carry no `conditions.textCheck` with the `reply-*` proxies and keeps the verdicts beside the
records, in `<campaign dir>/text_screen.json`:

```json
{"schema": "text-screen.v1", "written_at": "…", "written_by": "scripts/session_check.py <commit>",
 "about": "…", "rules": ["reply-empty", "reply-loop", "reply-off-task"],
 "cells": {"<arm> <model> <task> (<engine>)": {"verdict": "FAIL", "rules": ["reply-off-task"],
           "runs": 4, "runs_off": 4, "detail": "4 of 4 replies name none of …", "sample": "<160 chars>",
           "run_rules": {"<record id>": ["reply-off-task"], …}}}}
```

- **Per run.** `run_rules` names every screened run by its record id: `[]` = passed. A cell's
  `verdict` is FAIL when one of its runs failed (`runs_off` of `runs`). The cell key is the
  findings' (`build_summary.cell_key_of`).
- **What reads it.** `scripts/build_summary.py` fills the summary's `text_check` of a record without
  `conditions.textCheck` from its dir's file, set right by the stored reply
  (`stored_reply.verdict`, fairness-rules §12): `reply-empty` is `FAIL:reply-empty`, `reply-loop` and
  `reply-off-task` are `MARKED:<flag>`, a passed run is `PASS:screen`, and a run the file does not name is
  empty. From there the Android rule applies unchanged: `render_leaderboard.arm_row` keeps a FAIL run out
  of every number, and a cell whose runs all failed is `text-fail` on the dashboard and the dashboard page,
  the reason in place of the rate. A MARKED run counts, the reason stands beside the number, and no order is
  read from it. Either way the reader sees why.
- **Deterministic.** The file is a function of the records (and the checker): written only when
  `schema`, `about`, `rules` or `cells` changed (`written_at` / `written_by` alone never rewrite it,
  and its mtime stays), removed when the dir has no cell left to screen. Delete it and check again to
  get it back. Android dirs never get one: there the runner's check is the rule and `reply-empty` holds.
- **The post** writes it in the real run, commits it with the dir, and names the text-fail cells in
  the message (`docs/dashboard-autopilot-v1.md` §12); `--dry-run` checks with `--no-text-screen`.
- **What stays a person's** is unchanged: the screen is lexical, and the markdown still lists one
  reply per cell to read; its "Text screen" section lists the text-fail cells per dir.

## A person reads

The machine proxies above screen every reply; none reads it for meaning. The `--markdown` output
lists one reply per cell (the first non-empty one) under "A person reads one reply per cell", and
its table counts them per dir. A PASS never stands for that reading.

## Not covered

What the messages of the 212 commits name and no rule here does yet: the per-run sampler review of
a CPU cap's mechanism, Mac quiet-window CPU samples, local (non-DDP) logcats.
