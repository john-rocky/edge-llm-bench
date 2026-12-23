# Fairness rules

The benchmark is only useful if the comparisons are honest. The full rules:

> **Rule citations in code use slugs, not numbers.** This file and CLAUDE.md's
> "Rules that produce wrong numbers when broken" both number their rules, and the
> two numberings collide (this file's §3 is quantization; CLAUDE.md's #3 is
> budget/mode mixing — scripts used to cite "rule 3" ambiguously). Each heading
> below carries a `slug:` comment; CLAUDE.md's six working rules map to:
>
> | CLAUDE.md working rule | slug |
> |---|---|
> | 1. State the quantization for every arm | `quant-per-arm-rule` |
> | 2. "int4" is not a spec | `quant-label-rule` |
> | 3. Never mix modes or budgets across arms | `budget-mode-rule` |
> | 4. Decode trials must agree within a few percent | `spread-rule` |
> | 5. A number without a stored report is not a measurement | `stored-report-rule` |
> | 6. CPU clock ceiling falls past 15 % exclude runs, except Android long-context CPU tasks and accelerator arms | `cpu-cap-rule` |

## 1. Same prompt, same token budget  <!-- slug: same-budget -->

Every runtime sees the same prompt text and the same `maxTokens` limit. If a runtime needs special chat-template wrapping (e.g., `<|im_start|>` tokens for ChatML), that wrapping is applied uniformly per model, not per runtime.

**llama.cpp on the Mac and iPhone renders the GGUF's own chat template (2026-10-19).** Until then
`LlamaCppRuntime` used `llama_chat_apply_template`, llama.cpp's built-in template set, and sent the
prompt bare when the file's template was outside it. The Gemma 4 GGUFs' `<|turn>` template is outside
it (unsloth's E2B and E4B files carry the same template, sha256 `241c50d8…`), so every llama.cpp Gemma 4
row of the Apple lanes before that date ran without a chat template: 12 prompt tokens for short-chat,
1,098 for `long-context-1024-gen256`, where the LiteRT-LM bundles read 20 and 1,106. Since then the
adapter renders `tokenizer.chat_template` from the GGUF metadata (swift-jinja, HF's `trim_blocks` /
`lstrip_blocks`, one user turn, `add_generation_prompt`), falls back to the built-in set, and marks a
bare run as no measurement; every llama.cpp record says which (`conditions.chatTemplate`: `jinja` /
`builtin` / `bare`) and what the template was told about thinking (`conditions.thinking`). The render
equals Python jinja2's byte for byte on the five dashboard GGUFs (Gemma 4 E2B / E4B, Qwen3 0.6B / 1.7B /
4B, both text tasks): swift-jinja 2.4.2 ignores the `{#-` / `-#}` whitespace control of comments, which
put one `\n` after `<bos>` in the Gemma 4 template, and the adapter applies it before compiling. The
MLX arm renders through the same swift-jinja without that step: its Gemma 4 prompts carry the extra
token (21 / 1,107).

Thinking is set per model family so every arm runs the mode the other arms run (`budget-mode-rule`);
the switch is `ModelInfo.chatTemplateThinking` on the Mac / iPhone (`nil` = the family rule
`RunConditions.familyThinking`, and nothing passed for a family without one) and
`llama_thinking_off` in `android/bench/run_cell.py` on Android:

| Family | LiteRT-LM | MLX | llama.cpp, Mac / iPhone | llama.cpp, Android | Other Apple arms | Evidence |
|---|---|---|---|---|---|---|
| Gemma 4 (E2B, E4B) | off: nothing passed | off: nothing passed; the repo's `chat_template.jinja` defaults `enable_thinking` to false | off: `enable_thinking: false` passed (the GGUF template's default is false too); every Gemma 4 GGUF row of the catalog sets it | off since 2026-10-19: `llama-cli … -st --chat-template-kwargs '{"enable_thinking":false}'` on the flat and the side build; before, on (llama-cli's default) | — | direct replies without thought text (Mac, 2026-10-19 records) |
| Qwen3 (0.6B, 1.7B, 4B) | on: nothing passed | on: nothing passed | on: nothing passed; the jinja render equals the built-in chatml text (19 / 1,338 tokens, unchanged) | on: nothing passed (`llama-cli … -st`, unchanged) | on: Core AI, ExecuTorch, ONNX Runtime GenAI | every arm's reply opens with its thinking (`<think>`; LiteRT-LM's thought text without the tag; llama-cli's `[Start thinking]`) |
| Qwen3.5 (every size and file), from 2026-12-19 | off: `enable_thinking: false` passed (on the Mac / iPhone `ModelInfo.chatTemplateThinking`, else the family rule `RunConditions.familyThinking`; `--enable_thinking=false` on Android); the `.litertlm` file's own template thinks when nothing is passed | off: `enable_thinking: false` passed since 2026-12-23; before, nothing was passed: the 0.8B template does not think by default, the 4B template does, and the 9B prompt row of 2026-12-23 has thinking replies | off: `enable_thinking: false` passed (the catalog entry, else since 2026-12-23 the family rule; before, an entry that set none passed nothing and its records say `template-default`) | off: `enable_thinking: false` passed (`llama_thinking_off`) | — | Mac 2026-12-19 part t: with nothing passed, LiteRT-LM's replies opened with "Thinking Process:" while MLX's and llama.cpp's opened with the answer |
| Ornith 1.5 (9B), from 2026-12-23 | off: `enable_thinking: false` passed (Mac / iPhone, `RunConditions.familyThinking`) | off: the same | off: the same | no rows | — | the MLX repo's template thinks when nothing is passed; no row was measured before the rule |
| LFM3 (1.7B), from 2026-12-19 | on: nothing passed | on: nothing passed | on: nothing passed | on: nothing passed (`llama-cli … -st`) | — | Mac 2026-12-19 part t and its retake: every arm's reply opens with its reasoning ("We need to …") |

llama.cpp's own tools are not the reference for thinking: `llama-cli` (b11721) passes
`enable_thinking = true` unless `--chat-template-kwargs '{"enable_thinking": false}'` says otherwise,
and its Gemma 4 replies then open with a thinking block the GGUF template's default would not start
(`--reasoning-budget 0` is not the same switch: the Gemma 4 E2B / E4B replies then wrote their analysis
out as the answer). The Android llama.cpp rows ran `llama-cli … -st` with neither flag until 2026-10-19,
and their Gemma 4 replies thought: every Gemma 4 prompt-task run log from 2026-10-05 to 2026-10-19 holds
one `[Start thinking]` (76 on the flat build, b8999 and b11721; 30 on the b11469-snapdragon side build).
Since then a Gemma 4 GGUF row passes the template variable on both builds, its records carry
`conditions.thinking` `false` and every other llama.cpp prompt row `"template-default"`; the cells it
re-measures are in `docs/dashboard-cells-v1.md` "Android llama.cpp Gemma 4 thinking (2026-10-19)".

## 2. Cold and warm runs are reported separately  <!-- slug: cold-warm-split -->

Three distinct regimes — a table must say which one each number is (tightened 2026-07-13 after
the E2B card reconciliation, where conflating them produced a 2.6× prefill "discrepancy" that
was purely protocol):

- **First-ever** — first launch after install: compilation/weight caches (ML Drift cache,
  Core AI Metal pipeline cache) are built during the run. One-time cost; report separately
  where relevant, never as the engine's speed.
- **Cold** — fresh process launch, caches already on disk, first generation. This is what this
  repo's historical "median of 3 cold launches" tables measure. It is a *first-use latency*
  metric, *not* comparable with vendor model cards.
- **Warm** — in-process steady state: run generation N≥2 in the same process (`--runs 4`,
  discard run 1, report the **median of runs 2–4**). This is the vendor-card convention
  (HF litert-community cards, Core AI marketing numbers) and the headline for cross-vendor
  comparison.

Warm-up gains are **engine-dependent** (measured: Core AI ~2.5×, LiteRT E2B ~1.1×, MLX ≈ flat),
so cold rankings do not imply warm rankings — a table that compares engines must hold the regime
fixed, and a table meant to be checked against official cards must be warm.

Every number of a cell reads one regime (2026-11-06): decode, prefill and TTFT alike are
medians over the runs of the regime the cell headlines (`render_leaderboard.headline_regime`: cold
for a text task on Android and Windows, warm on the Apple lanes, warm for a protocol cell whose
session has warm runs). Until then prefill and TTFT pooled both regimes, and a cell whose cold and
warm prefill read apart moved with the mix of its runs: the Pixel 11 Pro's Qwen3 0.6B CPU
long-context-1024 cell read 168.6 and then 119.3 tok/s in two sittings (a first-ever cold run left
the first pool; one warm run read like a cold one in the second) where cold against cold read
−3.5 %.

Thermal guard for warm campaigns: ≥100 s cooldown between cells; verify
`initialThermalState == nominal` in the per-run JSONL post-hoc, re-run flagged cells.

Both numbers matter. Cold matters for app launch latency. Warm matters for the user's second message in a chat — and for any comparison against published vendor numbers.

## 3. Quantization is explicit  <!-- slug: quant-explicit -->

Every result row shows model size, quantization, runtime format, and backend. We never compare a 4-bit GGUF and an FP16 CoreML model as if they were the same model running on different runtimes. They are different deployment profiles.

To compare two runtimes on speed, run both with the weights quantized to the same number of bits in every part of the model, embedding tables and output layer included. Then measure accuracy the same way on both (same questions, prompt, chat-template settings, decoding and scoring) and hold both to the same limit on accuracy loss relative to the unquantized model. Without these two steps, a speed gap may come from the model files, not the runtimes.

## 4. Failed runs stay in the table  <!-- slug: failed-runs-stay -->

If a runtime crashes, OOMs, hangs, or cannot support a configuration, the row stays in the table with a clear failure reason. Hiding failures makes a benchmark useless.

A run whose output is a repetition loop is a failed run even when the engine reports a
rate: a Core AI Qwen3-0.6B export decoded `[nodeelehandlinghandling…` at 148 tok/s on the
phone (2026-08-26) and 1127 tok/s on the Mac (2026-09-08) and passed every timing check.
The cell gate (`scripts/cell_gate.py`, `DEGENERATE`) now flags such a capture; it is never
retried (a re-run reproduces it) and its rate is never quoted as a speed.

| Runtime | Model | Device | Result | Reason |
|---|---|---|---|---|
| _example_ | Llama-3-8B Q4 | iPhone 15 Pro | Failed | OOM during prefill at 4K context |

## 5. Don't hide integration difficulty  <!-- slug: disclose-difficulty -->

A runtime that hits 50 tok/s but requires writing 800 lines of glue code, has no streaming API, and cannot be cancelled is described that way. Integration difficulty is a separate dimension and is not folded into the speed score.

## 6. Same device class  <!-- slug: same-device-class -->

Cross-device numbers (iPhone 15 Pro vs iPhone 17 Pro) are valuable but always shown in distinct rows. We never average across device classes.

## 7. Same build configuration where possible  <!-- slug: same-build-config -->

Debug and Release builds give different numbers. Default to Release. If a number is from a Debug build (e.g., during integration), it is flagged.

## 8. No cherry-picking  <!-- slug: no-cherry-pick -->

For runs where the variance matters (sustained-generation tasks, lifecycle tasks), publish the median of N>=3 runs and note the spread. Don't publish "best" numbers.

## 9. Disclose hardware state  <!-- slug: disclose-hw-state -->

- charging state at start of run
- low-power-mode state at start of run
- thermal state at start of run

Any of these can change measured throughput by 30%+. Hiding them lets a runtime look better than it is.

## 10. Prefer the official runtime SDK  <!-- slug: official-sdk -->

When multiple integration paths exist (e.g., the runtime's own Swift package vs. a community wrapper), prefer the official one and note the version. Wrapper-induced overhead is a real concern but should be documented separately, not silently included.

## 11. Interleave arms; never run one arm's block, then the next  <!-- slug: interleave-arms -->

Run order is a hardware-state variable, and rule 9 (disclose hardware state) is not enough to
neutralize it — disclosing thermal state does not stop order from deciding the result. A
large model heats the GPU within seconds, and absolute decode tok/s on a Mac swings ~30% with
thermal state, so block ordering measures the order, not the engines.

Worked example (2026-08-15, Muse-Glimmer-30B on M4 Max): in a block-ordered first attempt,
ExecuTorch's decode **fell 26 % inside its own block**, and Core AI — the block that went
second, on the GPU the first block had heated — read **24–43 % below its own true value**.
Both arms read below their own true values. A per-trial spread check catches an arm whose
readings spread, as both did here, but not an arm depressed by the same amount on every run.

Therefore:

- **Interleave arms per prompt** (A/B/…/A/B), never block per arm.
- **Cool down between every run** (tens of seconds for a 30B-class model on a Mac; §2's
  ≥100 s guard for warm campaigns).
- **Publish every round**, so the reader can see the order effects that remain.
- First-position cache effects are real too: the first run after another arm has pulled a
  multi-GB model through the page cache can read far below true (measured: 41 % below).
  Discard such a round only on the strength of the following rounds, and say so in the table.

## 12. A run whose decoded text fails the text check is not a measurement  <!-- slug: text-check-rule -->

An engine reports tok/s from token counts and clocks; it does not read what it decoded, so
a run that prints nothing useful gets a normal-looking rate. On the Galaxy S26 GPU the
LiteRT-LM Qwen3-1.7B `dynamic_wi4b32` file decoded 256 newline tokens at the 2K prefill
(`results/raw/2026-09-20-dashboard-longctx-v1-s26-android-gpudiag/README.md`) and fluent
text unrelated to the task at the 1K prefill
(`results/raw/2026-10-06-dashboard-longctx1024-v1-s26-a2-android/NOTES.md`), both at rates
that passed every timing check.

- The Android runner checks the decoded text of every context-prompt launch (a LiteRT-LM
  prompt task with `context-tokens=`: the two-iteration `litert_lm_advanced_main` path) by
  default since 2026-10-06; `BENCH_TEXT_CHECK=0` turns it off. Each iteration's text is
  stored beside its record (`*.decoded.txt`) and screened by
  `android/bench/parsers.text_integrity`: empty or degenerate, off the task's subject (a
  lexical screen for the current prompts' subject, on-device AI), repetition loop.
- A FAIL run keeps its record, text and log (failed-runs-stay): `conditions.textCheck` and
  `protocolFlags` say why, the launch is listed in `FAILURES.txt`, and a text FAIL never
  triggers the gate's re-run — a re-run reproduces it.
- `results/summary/device-runs.csv` carries the verdict (`text_check`: `PASS`,
  `FAIL:<flags>`, empty = not checked); `render_leaderboard.arm_row` keeps FAIL runs out of
  every metric pool, as it keeps `firstEver` runs out, and a dashboard cell left without a
  number shows `— (text check failed: <flags> (k of N runs))`, never the rate.
- The screen is lexical: PASS means on the subject, not correct. A FAIL on a text a person
  reads as a good answer is a defect of the screen, fixed in `parsers.py` — never a reason to
  quote the rate. Paths without a stored decoded text (the plain `litert_lm_main`
  short-chat launch, llama-cli) are not checked by this rule; on the Apple lanes the cell
  gate's `DEGENERATE` screens `outputSample` for repetition loops (§4).
- The Mac and iPhone runners write no `conditions.textCheck`, so the session checker screens each
  run's stored reply with the same tests when the sitting is checked for its commit and keeps the
  verdicts beside the records in the campaign dir's `text_screen.json`, which the summary reads into
  `text_check` (`FAIL:<rules>` / `PASS:screen`; `docs/session-check-v1.md`, "The text screen").

## 13. CPU clock ceiling falls past 15 % exclude runs, except Android long-context CPU tasks and accelerator arms  <!-- slug: cpu-cap-rule -->

A phone can lower a CPU cluster's frequency ceiling (`scaling_max_freq`) during a run while
the thermal status a runner gates on stays at 0. On the Pixel 8a (Tensor G3) charging on AC
at 100 %, policy4 — cpu4-7, the four A715 cores the llama.cpp arm runs on under
`taskset f0` — fell from 2367 MHz to 1418-2130 MHz 20-30 s after a heavy prefill, with the
battery at 33.5-37.2 °C and `Thermal Status` 0 throughout (at the start of that sitting the
HAL's `VIRTUAL-SKIN-CHARGE` sensor read 35.8 °C at mStatus 2; which policy lowered the cap
was not traced). Of 21 llama.cpp launches on 2026-10-07, the 7 capped ones decoded at 2.9-4.6
tok/s and the 14 uncapped ones at the cells' 2026-10-02 rates (Qwen3-1.7B 1K: 11.1 uncapped,
3.3 / 3.6 capped; same build and settings, no difference in the memory counters). A read
before the run does not see it: the cap fell during the run and had lifted by the next
launch 120 s later. LiteRT-LM sets its own affinity to cpu4-8 on this SoC (the X3 core
included), so the rule reads where the engine was allowed to run instead of assuming the
launch mask (evidence: notes outside this repo; the capped records are kept as
`results/raw/2026-10-07-dashboard-v1-pixel8a-a-llama-retake*-android/**/*.json.quarantine-cpu-cap`).

- Before each launch the Android runner (`android/bench/run_cell.py`) waits up to
  `CPUCAP_WAIT` s (default 300) for every cpufreq policy's `scaling_max_freq` to equal its
  `cpuinfo_max_freq`; when the wait runs out the launch runs anyway and carries the flag
  `cpu-capped-at-start` (and a line in `THERMAL_GATE.txt`), as the thermal gate does.
- During the launch the on-device sampler reads every policy's `scaling_max_freq` with the
  engine's RSS (every 0.5 s) and the engine's `Cpus_allowed_list`. The record carries each
  policy's lowest read beside its hardware maximum and CPUs
  (`conditions.cpuMaxFreqMHz = {"policy4": {"min": 1418, "hw": 2367, "cpus": "4-7"}, …}`).
  A run during which a policy of the engine's CPUs (every `Cpus_allowed_list` read during the
  run, else the launch mask, else every CPU) sat below its hardware maximum carries
  `protocolFlags` `cpu-capped`. The flag is a measurement condition, not an engine failure:
  the run counts as completed (no `FAILURES.txt` line), its record, rate and log stay
  (failed-runs-stay).
- `results/summary/device-runs.csv` carries the verdict (`cpu_capped`: `true`, `false`,
  empty = not read; `cpu_max_freq`) and its depth (`cpu_cap_drop_pct`, next item);
  where the line applies, `render_leaderboard.arm_row` keeps a `true` run past the line out
  of every metric pool after the text check (§12). A dashboard cell left without a number shows
  `— (no valid run: cpu-capped >15 % (k of N runs))`, never the rate.
- The line (2026-10-08). The flag stays the fact — any fall below the
  hardware maximum, judged by the runner as before; how far the ceiling fell decides the
  pool. `cpu_cap_drop_pct` is the largest `(1 − min / hw) × 100` over the policies of the
  engine's CPUs (`conditions.cpusAllowedList`, else the launch mask, else every CPU), one
  decimal (`0.0` = read, none fell). Where the line applies, a flagged run at or below
  `render_leaderboard.CPU_CAP_MAX_DROP_PCT` (15, the one place the line is set) pools like an
  uncapped run and stays marked: `cpu_capped` stays `true` in the summary and in raw, and the
  dashboard's number carries `◇ cpu-capped ≤15 % (k of N runs)`. A run past the line stays
  out, as every flagged run did from 2026-10-07, and so does a flagged row of a summary built
  before the column existed. A counted run's rate is not corrected for its cap; the mark is
  the disclosure. Material: the Galaxy S26 sittings of 2026-10-08 (USB, not charging,
  thermal status 0 at every start; in the ONNX Runtime GenAI sitting every CPU launch whose
  load lasted beyond about 3 s was capped), where the prime cluster
  (policy6, cpus 6-7, 4742.4 MHz) fell furthest in every capped run. The largest fall of a run
  was 2.8 % in the LiteRT-LM GPU anchor's run 1, 11.7-14.2 % in the ONNX Runtime GenAI Qwen3
  1.7B short-chat runs (policy6 4070-4186 MHz) and 4.9-11.7 % in five ExecuTorch short-chat
  runs (Qwen3 1.7B, Gemma 4 E2B) — inside the line; 18.6 % in the ONNX Runtime GenAI Qwen3 4B
  short-chat runs, an ExecuTorch Gemma 4 E2B short-chat run and an ExecuTorch Qwen3 0.6B 1K
  run, and 34-58 % in the other 1K launches, both clusters capped — past it
  (`results/raw/2026-10-08-dashboard-ortgenai-v1-s26-*-android/`,
  `results/raw/2026-10-08-dashboard-executorch-v1-s26{,-b}-android/`). The Pixel 8a's capped
  launches of 2026-10-07 (above) were renamed `*.json.quarantine-cpu-cap` before the runner
  read the caps: they carry no `cpuMaxFreqMHz` and stay out of the summary whatever the line.
- The accelerator arms (2026-10-08). On the Android arms whose engine places
  the model on the NPU or the GPU — `llama.cpp-npu` (Hexagon NPU, `--device HTP0`),
  `llama.cpp-gpu` (Adreno GPU through OpenCL), `litert-lm-npu` (NPU through the Qualcomm
  dispatch), `litert-lm-gpu` (GPU), `executorch-vulkan` (Vulkan delegate, GPU) and
  `executorch-qnn` (QNN delegate, NPU), the set `render_leaderboard.CPU_CAP_EXEMPT_ARMS` — a
  flagged run pools, counted, however far the ceiling fell, and the number carries
  `◇ cpu-capped, counted (accelerator arm), max drop D % (k of N runs)`, D the largest
  `cpu_cap_drop_pct` among those runs. The CPU arms (`llama.cpp`, `litert-lm-cpu`,
  `executorch-xnnpack`, `onnxruntime-genai-cpu`, `litert-cpu`) keep the line for short-chat
  and other tasks outside the Android long-context exception below. The runner, the
  flag and the summary columns do not change: an accelerator arm's run is flagged on the CPUs
  its process may run on, as every arm's. Why: on these arms the capped CPUs carry the
  engine's host side, and the cap on the Galaxy S26 is the phone's, not a setting's. Material
  (notes outside this repo): two llama-bench runs on the S26 on 2026-10-07,
  during which the ceilings fell (policy0 to 3187 MHz and policy6 to 3130 MHz on
  the NPU arm; both to 2227 MHz on the GPU arm) — the NPU arm's five tg256 repetitions spread
  1.2 % with no trend, the GPU arm's fell 3.4 % from the first to the last (the cap's
  direction; the cause not established); a diagnosis of the cap on 2026-10-08 (five
  llama-bench loads) — it follows the SoC's temperature (the clusters stepped down at AP
  sensor readings of 46-51 °C, two loads read), not the skin sensor (29-38 °C, under its
  first threshold) or charging (capped alike charging and not), so no phone setting removes
  it; and the S26 sitting of 2026-10-08, where with the line alone the Qwen3 1.7B
  1K cells of both llama.cpp arms (falls of 28-44 %) and every protocol cell (53-63 %) had no
  valid run.
- Android long-context CPU tasks (2026-12-20). On Android, a capped CPU run whose task
  starts with `long-context-` pools at any fall. The cell carries
  `◇ cpu-capped, counted (long-context), max drop D % (k of N runs)`, where D is the
  deepest clock-ceiling fall among the counted runs. The short-chat task and every other
  task on CPU arms retain the 15 % line.
  On 2026-12-20 a Galaxy S26 ran Qwen3 0.6B `long-context-1024-gen256` at context 2048
  on llama.cpp and LiteRT-LM CPU, with 10 runs in each of three orders: first in the sitting
  on a cool phone, immediately after a GPU warm-up as in the weekly runs, and after waiting
  each time for the phone's temperature to return to its starting value (up to 905 s).
  The battery was held at 80 % with charging stopped. Every one of the 30 runs fell past
  15 % (big-core ceiling drops of 19-58 %, 21-28 % in most runs with the wait). Short chats
  in the same orders had no run past 15 %. Under the former rule, the long-context CPU
  cells on that phone could never show a number. The measured rates now pool and the
  deepest fall is stated next to the number.
- To revert the accelerator exemption, make `render_leaderboard.CPU_CAP_EXEMPT_ARMS` empty.
  To revert the Android long-context exemption, make `render_leaderboard.is_android_long_context`
  always return `False` so that pooling and the dashboard's marks follow the 15 % line for
  those tasks outside the accelerator exemption. Each change can be made independently.
  Re-render the surfaces with the default options using the existing summary, which depends
  on neither exemption.
- With `--include-cpu-capped`, the dashboard also pools capped runs that would otherwise
  be excluded by the 15 % line and marks them with a warning and the deepest fall.
- Charging is not stopped to avoid the cap: the weekly job is unattended and a sitting
  outlasts the battery. A CPU arm's cell subject to the 15 % line whose every run is capped
  past it has no valid run until a sitting gives it one. The GPU
  clock is not readable from the shell on the Pixel 8a (devfreq is permission-denied); a GPU
  arm is judged on the CPUs its process may run on, like every arm, and pools as the
  accelerator arms do (above).

## 14. A run that ended badly is not a measurement  <!-- slug: run-ended-rule -->

An engine can print rates and then crash, run other token counts than the cell asks for, or run
on another device. Such a run used to be kept out of a number only where its reader knew that one
sign: the flag was in the record, and `render_leaderboard.arm_row` did not read it.

- The runners keep the record and write what they saw into `conditions.protocolFlags`.
  `scripts/run_flags.py` is the one table of these flags. Each either **ends the run** (an exit
  other than 0, a timeout, wrong token counts, a missing or cut report, another context, another
  device, a reply that fails the text check) or **tells something** about a run that counts
  (`cpu-capped`, `cpu-capped-at-start`, `end-state-unavailable`; for the caps §13 decides).
- Runners that write no flag say it in another field, and the table reads that as a flag too:
  `conditions.exitCode` (`engine-exit-<n>`), the apps' `metrics.stopReason` other than `stop` and
  `length` (`stop-<reason>`), a record's `status` (`status-failed`), an endurance session's
  `status` (`endurance-<status>`), and token counts other than a `native-benchmark-<P>x<D>` task
  names (`prompt-token-count-mismatch`, `decode-token-count-mismatch`).
- `results/summary/device-runs.csv` carries the flags (`run_flags`). `arm_row` keeps a run they end
  out of every metric pool, before the text check, so a crash gives its own reason and not that of
  the empty reply it left. The same table is read by the dashboard, the regression watch, the
  regression diff, the job's session anchor, `scripts/compare.py`'s report, the pair tables and
  the long-context report.
- A number over the runs that are left carries `✕ left out: <flags> (k of N runs)`; a cell left
  with none shows `— (no valid run: <flags> (k of N runs))`, never the rate. The record and its log
  stay (failed-runs-stay).
- A flag the table does not know costs its own run and no other: every reader leaves the run out as
  if it had ended badly, until the table says what the flag does. The weekly job goes on. It admits
  and posts the sitting on its other runs, and its ledger reason, `SESSION.json`, the session check's
  notes and the post's ledger note name the flag and the record. An anchor left with too few runs is
  still not admitted, and the reason names the flag. `build_summary.py` prints it too.
- `scripts/test_run_flags.py` collects the flags, the stop reasons and the statuses from the code of
  the runners and fails on one without a line in the table.
