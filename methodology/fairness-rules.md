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
> | 6. CPU clock ceiling falls past 15 % exclude runs, except Android long-input CPU tasks and accelerator arms | `cpu-cap-rule` |

## 1. Same prompt, same token budget  <!-- slug: same-budget -->

Every runtime sees the same prompt text and the same `maxTokens` limit. If a runtime needs special chat-template wrapping (e.g., `<|im_start|>` tokens for ChatML), that wrapping is applied uniformly per model, not per runtime.

**The short chat has a context of 2,048 tokens on the Mac and iPhone too (2026-12-23).** Until then the program sized it
to the prompt when the command named none: 672 tokens for LiteRT-LM, which llama.cpp rounded up to 768, while ExecuTorch
and ONNX Runtime GenAI ran with 2,048. The size decides how much memory these engines set aside. It is now the 2,048 of
the other tasks for every engine that takes one (`BenchmarkRunner.shortChatContextTokens`; harness stamp
`+chat-ctx-2048` on LiteRT-LM and llama.cpp); MLX and Core AI grow or fix their own, so for them it is a label. Older rows
keep their numbers and their `contextTokensConfigured`. `--context-tokens` still names another size.

**Which Mac and iPhone rows cannot be set beside newer ones (23 December 2026).** The programs built from that day's source
on run some rows under other conditions than every program released up to 19 December 2026 (`macos-yardstick-20261219-724fee63`,
`ios-yardstick-20261219-724fee63`). The harness stamp of a record says which conditions it had, not its date. Between a
number from before and one from after, the program changed too, so their difference does not say what an engine or its new
version does. The page gives no order between a row from before and a row from after, of whatever runtime
(`render_leaderboard.unlike`); rows from before keep the orders they have among themselves:

| Rows | Until then | Now | Harness stamp now |
|---|---|---|---|
| LiteRT-LM, `native-benchmark`, runs 2 to 4 | a new engine for every pass | one engine for all passes | `+litert-one-engine` |
| LiteRT-LM, text tasks | top-k 40 at temperature 0 | the sampler the model file names | `+litert-file-sampler` |
| LiteRT-LM and llama.cpp, short chat without `--context-tokens` | a context of 672 tokens (llama.cpp: 768) | 2,048 | `+chat-ctx-2048` |
| llama.cpp, models with sliding-window layers (Gemma), every task | a cache as long as the context | as long as the window, as in llama.cpp's own programs | `+llama-swa-window` |
| MLX, `native-benchmark` with 1,024 tokens | 1,023+1 tokens on the Mac | unchanged; the package's own step on request (`--mlx-native-step package`) | none; `+mlx-default-step` on request |

`scripts/regression_watch.py`, `./bench digest` and the history page cut a series where its stamp changes, so none of these
steps is told as a faster or slower release. Older rows keep their numbers. Every other row runs as before.

**A runtime is held against its own past only where both numbers were measured in the same way (2026-12-23).** The stamp says
only what a program of ours was told to write into it. `scripts/same_way.py` therefore compares everything that a record says of
the way: the pass that counts and the rest before it, threads, cores and the options passed, which of a release's files and
programs ran (`b13368` and `b13368-snapdragon` are two files of one release), the room for tokens, the length of the prompt,
whether the model was asked to think first, for
the reply speed a reply past the task's length or more than twice as long, and for the memory of LiteRT-LM on the Mac whether
the launch built the weight cache. Where one of them changed, the history says "Measured in a new way since ..." and what
changed, and nothing calls the step faster, slower, more or less. A new version of an engine stays a new version. What one side
did not record cuts nothing; a session that did not name its program or cores counts as run like the next one that does.
`results/summary/own-past.json` holds the answer for every two runs of a cell.

**A step between two versions is slower or faster only when it was seen twice (2026-12-24).** Either both versions ran in
turn in one session, three starts or more of each, and no run of the one overlaps the other's; or each was measured on at least two
nights and all numbers of the newer version lie on one side of all of the older version's, further than the limit. Everything else
is shown with both numbers and both dates as "changed between two measurements, not confirmed". Across an update of the device's own
system it says "cannot be said yet", with the update, until the older version has run on the new system too. A
step that also crosses two kinds of our own build (LiteRT-LM's GPU library linked into the program, or loaded as the separately
shipped file), or launches that compiled their programs for the phone's GPU against launches that took them from the cache, is
shown with that reason and is not the release's. `docs/dashboard-autopilot-v1.md` section 8 has the rule in full.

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
MLX arm and the Core AI arm rendered through the same swift-jinja without that step: their Gemma 4 prompts carry the extra
token (21 / 1,107) until the app is built with swift-jinja 3.4.0, which renders
the templates of all models here as jinja2 does.

**Every runtime asks the same question (2026-12-23).** A model gets the text of its maker's own chat template, with nothing
said about thinking. Where one runtime would then send something else, all runtimes of that model are told the way the model
takes by itself. One table holds it: `THINKING` in `android/bench/run_cell.py`.

| Model | By itself (maker's template, nothing said) | What we say | Why it is said |
|---|---|---|---|
| Gemma 4 | answers at once | off to llama.cpp | llama-cli and llama-server turn thinking on by themselves |
| Qwen3, LFM3 | thinks | nothing | every runtime then sends the same text |
| Qwen3.5 0.8B and 2B | answers at once | off | the 0.8B `.litertlm` file's template thinks |
| Qwen3.5 4B and 9B | thinks | on | the 9B `.litertlm` file and unsloth's 9B GGUF carry templates that answer at once |
| MiniCPM5 1B and 2B | thinks (five of five questions; the template writes nothing about it) | on | the `.litertlm` files answer at once, llama.cpp's tools write `<think>` |
| Qwen3.5 4B 3D Coder | thinks | off | its `.litertlm` files always write the empty thought, whatever is said |
| Ornith 1.5 9B | thinks | on | the `.litertlm` file's template is closed to thinking |
| Qwen3.8 27B | thinks, after a system turn "Reasoning effort is set to xhigh. ..." | nothing | every other runtime then sends the same text; the `.litertlm` files leave the system turn out |

Records from before this rule keep their setting (`conditions.thinking`) and their count: Qwen3.5 of every size ran with
thinking off from 2026-12-19, MLX with nothing said until 2026-12-23. MiniCPM5 ran with
nothing said, and on Android for one day, from 2026-12-23, with thinking off. No order is made between a row that thinks first
and one that answers at once in the time to the first visible text.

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
Rows whose records name a counted pass (`conditions.countedPass`) run `llama-server`, which makes the second pass that
counts (§2), and the same template variable goes into the request (`parsers.llama_server_request`).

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
for a text task on Android, warm on Mac and iPhone, warm for a protocol cell whose
session has warm runs, on Windows warm for a text task whose launches make four passes or more, see below, and on Android
for one whose records name the second pass of their launch as the one that counts, `conditions.countedPass`:
`methodology/android.md`, "Regimes"). Before that day prefill and TTFT pooled both regimes, and a cell whose cold and
warm prefill read apart moved with the mix of its runs: the Pixel 11 Pro's Qwen3 0.6B CPU
long-context-1024 cell read 168.6 and then 119.3 tok/s in two sittings (a first-ever cold run left
the first pool; one warm run read like a cold one in the second) where cold against cold read
−3.5 %.

Windows text tasks with `--passes 5`: a launch of either runtime makes five passes of the task in one process (without the option
it makes two, and the row is read like the older ones, below), and
its number is the middle one of its passes 2 to 4, for the prompt speed, the reply speed and the first token each; the cell is
the middle of its launches as everywhere (`bench_common.launch_rows`, `render_leaderboard.SECOND_PASS_PLATFORMS`). The first pass
after a start is slower: Gemma 4 E2B's prompt on an RTX 5080 Laptop read 21 tok/s in pass 1 and 1,253 and 1,280 in pass 2 of the
same two launches (2026-11-10). The engine builds its GPU programs inside the prompt's clock; how much of the time that is was not
measured. On the CPU the prompt reads 25 to 38 % higher in pass 2 (medians of five models) and the reply 1 % lower to 2 % higher.
And a single later pass can be off too. The first pass stays in the records and beside the cell as its cold number (`cold_tps`,
`cold_prefill_tps`, `cold_ttft_ms`).

A launch that builds the engine's caches is out with all its passes (`conditions.launchFirstEver`). So is one in which one of the
three passes is missing, failed its text check or ended badly. A cell without a launch that counts shows no number and says so, or,
where all its launches built the caches, their middle with a note and in no order (§13); it never goes back to the first pass. The fifth pass counts for nothing. It shows whether the launch was still getting faster: where
it is more than 5 % faster than the middle of passes 2 to 4, in the middle one of the cell's launches, on any of the three, the
cell says "still rising" (`still_rising`) and is never called the slower one in it. All passes stay in the records and in the summary, and
`conditions.countedPass` names the last one made.

The 1,024 / 256 task on Windows is read the same way. LiteRT-LM makes five iterations in one process. `llama-bench` runs the whole
prompt once untimed before its first prompt repetition and one token before its first reply repetition, so its prompt repetitions
1 to 3 and its reply repetitions 2 to 4 are its passes 2 to 4, and the mean it prints is not used. A record there is one launch and
holds the launch's number, with all passes in `conditions.launchPasses`.

A row whose launches made fewer than four passes was measured the older way, and its number stays what it was: the first pass, for
all three. That holds for LiteRT-LM's launches of two passes too, whose second pass stays in the records. The two states differ,
so no order is to be read into a pair of an older row and one of five passes, nor into a pair of older rows. Stored records are
not edited; to go back, empty `SECOND_PASS_PLATFORMS`.

Thermal guard for warm campaigns: ≥100 s cooldown between cells; verify
`initialThermalState == nominal` in the per-run JSONL post-hoc, re-run flagged cells.

Both numbers matter. Cold matters for app launch latency. Warm matters for the user's second message in a chat — and for any comparison against published vendor numbers.

## 3. Quantization is explicit  <!-- slug: quant-explicit -->

Every result row shows model size, quantization, runtime format, and backend. We never compare a 4-bit GGUF and an FP16 CoreML model as if they were the same model running on different runtimes. They are different deployment profiles.

To compare two runtimes on speed, run both with the weights quantized to the same number of bits in every part of the model, embedding tables and output layer included. Then measure accuracy the same way on both (same questions, prompt, chat-template settings, decoding and scoring) and hold both to the same limit on accuracy loss relative to the unquantized model. Without these two steps, a speed gap may come from the model files, not the runtimes.

## 4. Failed runs stay in the table  <!-- slug: failed-runs-stay -->

If a runtime crashes, OOMs, hangs, or cannot support a configuration, the row stays in the table with a clear failure reason. Hiding failures makes a benchmark useless.

A run whose reply is a repetition loop still has a rate, and a normal-looking one. The number of such
a run stays and the reason stands beside it, but it gets no order and is not counted. This also holds
where only one engine ran the model. When several engines ran it and every one loops, the model does
it: the order stands and the row says so. In two cases there is no number, only the reason: the
question never reached the model, and a reply of broken characters only (§12,
`scripts/stored_reply.py`), as a Core AI Qwen3-0.6B export's `[nodeelehandlinghandling…`, decoded at
148 tok/s on the phone (2026-08-26) and 1127 tok/s on the Mac (2026-09-08), past every timing check. The cell
gate (`scripts/cell_gate.py`, `DEGENERATE`) asks the same rule at the capture, of the whole reply where
one is stored, and a loop is never retried: a re-run reproduces it.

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

A prompt speed names its slowest and its fastest run, "36.3 (runs 34.3 to 150.5)", where the fastest read the prompt more than 1.8 times as
fast as the slowest. Launches of one session can differ that much, a short prompt on a phone above all; the number stays the median of all of them.

## 9. Disclose hardware state  <!-- slug: disclose-hw-state -->

- charging state at start of run
- low-power-mode state at start of run
- thermal state at start of run

Any of these can change measured throughput by 30%+. Hiding them lets a runtime look better than it is.

**The iPhone's CPU rows can rest between their passes (2026-12-23).** Back to back, the CPU rows of every engine fall from pass
to pass on a phone while its thermal state still reads nominal, so the state alone is no gate. `cool-wait=<seconds>` on a CPU
text row of a cells file makes the app wait at least that long before passes 2 to N, up to twice as long while the state is not
nominal, with the model loaded; `conditions.restBeforeSeconds` is the time it waited. `scripts/validate_cells.py` refuses a
file in which only some CPU text rows rest, or two engines rest for different times on one model. How long is enough is not
settled for every engine.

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

- **Interleave arms per prompt** (A/B/…/A/B), never block per arm. The Android runner turns every
  second round around (A B C, C B A, A B C): no arm always follows the same other arm, whose heat it
  would then always start with.
- **Cool down between every run** (tens of seconds for a 30B-class model on a Mac; §2's
  ≥100 s guard for warm campaigns). On Android the rest before a launch is the longer of its own and the
  one of the row that ran just before it: a large model's heat is the same for whichever row follows.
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
  `MARKED:<flags>`, `FAIL:<flags>`, empty = not checked). `FAIL` is a run without a number (an
  empty or broken reply, or a prompt that never arrived): `render_leaderboard.arm_row` keeps it out
  of every metric pool, as it keeps `firstEver` runs out, and a dashboard cell left without a number
  shows `— (not counted: <reason> (k of N runs))`, never the rate. `MARKED` is a run whose
  number stands with the reason beside it, in no order (a loop, or a reply off the question).
- The screen is lexical: PASS means on the subject, not correct. A FAIL on a text a person
  reads as a good answer is a defect of the screen, fixed in `parsers.py` — never a reason to
  quote the rate. Android's launches of two passes are checked pass by pass. LiteRT-LM's short chats and llama-cli on the GPU and
  the NPU are checked in the same way. llama-cli on the CPU stores no decoded text and is not checked, nor were LiteRT-LM's short
  chats before v0.21.0; for those `scripts/session_check.py` reads the reply out of the log. The cell gate's `DEGENERATE` asks
  `scripts/stored_reply.py` whether the reply repeats itself (§4). A record that keeps the first 200 characters alone (those
  of the Mac and iPhone app until 2026-12-20) shows no loop that begins after them; the check of the sitting counts such records.
- **What the stored reply says of a speed** (since 2026-12-23, one rule for every engine and every table:
  `scripts/stored_reply.py`, read when the summary is built and again when a sitting is checked). For an answer about an image
  and a transcript of speech, only the second row is checked; the fourth comes from a list.

  | The reply | Flag | What the tables show |
  |---|---|---|
  | answers an empty message, because the prompt never reached the model: the engine counted no more prompt tokens than the prompt has words, so only the chat markup was in there | `reply-without-its-prompt` | no number, "the prompt did not reach the model" |
  | is empty or broken characters only: no word, one sign or one piece of a word again and again without a space, or a whole reply that is one string without a space | `reply-broken` | no number, "the reply was empty or only broken characters, so the model did not run correctly here" |
  | is the same word over and over: at most two different words in 32 tokens or more | `reply-one-word` | no number, "the reply was the same word over and over, so the model did not run correctly here" |
  | is that with every engine that ran the model on this prompt, two at least | `reply-one-word-by-the-model` | the number, "the model itself repeats this word" beside it; its order stays |
  | failed the screen by its first 200 characters, or begins with a refusal that does not name the subject and went on to its token budget, and the record keeps no more | `reply-not-checked` | no number, "only the first 200 characters of each reply were saved, and they say nothing about the topic of the prompt" |
  | is whole words that do not fit the recording or the image. No check marks such a run: it stands in a list with the place that shows it, `results/failures-found-by-reading.tsv` | `reply-does-not-fit-its-input` | no number, "the reply does not fit the recording or the image" |
  | failed the screen by its first 200 characters, and those restate the request | `reply-read-by-its-beginning` | the number, "only the first 200 characters of the reply are kept, so it cannot be judged" beside it; its order stays |
  | goes round in circles | `reply-repeats-itself` | the number, "the reply repeats itself" beside it, in no order |
  | never mentions what was asked | `reply-off-task` | the number, "the reply never mentions what was asked" beside it, in no order |
  | does not answer the question, as a person read it | `reply-not-an-answer` | the number, "the reply does not answer the question" beside it, in no order |
  | has a word of the subject, but fewer than two of the question, and is the filler text again or has hardly a small word such as "the" (checked on Linux only, by `./bench compare`) | `reply-in-other-words` | the number, "the reply uses almost no word of the question" beside it, in no order |
  | is coherent, but in Chinese or Portuguese to an English question | `reply-in-chinese`, `reply-in-portuguese` | the number, "the reply is in Portuguese, to an English question" beside it; its order stays |

  "In no order": never the fastest or the slowest, no sentence and no count that says faster, and below the others in
  the leaderboard. It holds where only one engine ran the row too. Where several engines ran the model and the same reason
  stands beside every one, the model does it: the order stands and the rows say so (`render_leaderboard.settled`).
  Beside a number in no order, for this reason or another, no sentence and no count calls a lower one the fastest
  (`render_leaderboard.fastest`): it is not known to be.
- **A reply goes round in circles** when fewer than half of its pieces of six characters are different and fewer than
  12 % of the words in the last third of its characters are new, numbers aside, when it is one word again and again, or when it
  ends in a passage of a quarter of its words that stands in it before, word for word (a long round whose second turn the token
  budget cut). The
  Android runner's loop screen compares whole lines only, and ONNX Runtime and LiteRT-LM cells passed it while their
  replies repeated one thought to the end of the budget. The second line lets through a list whose items share their
  beginning and end, code, and a poem with a refrain. A reply in Chinese that repeats itself is a loop, not an empty reply,
  although the runner's screen counts English words.
- **One word over and over** is no work of the model that a speed could be read from: the engine did not answer. A short right answer
  ("Yes.") has fewer than 32 tokens and is never meant. In a script without spaces each character counts as a word. One engine that
  answers the same prompt with any file of that model shows that the model can, and the others have no number.
- **Off the question** is asked of a whole reply in the prompt's letters. Of a beginning it is asked only where the model
  refuses ("I must inform you that I cannot …"): any other reply can name the subject later.
- **A reply that ended before its token limit** keeps its speed, with "the reply ended after 58 tokens (limit 256)" beside it,
  and that speed is in no order (`render_leaderboard.unlike`): it is counted over less work than the cell asks
  for. The prompt speed of the same run is not touched. One token less than the budget is the whole budget:
  ExecuTorch and ONNX Runtime do not count the token the prompt gives. The llama-cli runs on Android and Windows
  record no token count, so nobody can tell their short replies.
- **A reply that went past its limit** keeps its speed too, with "the reply was longer than the task allows (492 of 128 tokens)"
  beside it, in no order by the same rule. The limit is the record's own, else the task's. These are short chats of LiteRT-LM: on
  the Mac and iPhone from before 9 November 2026, when the engine itself got the limit, and on Android up to v0.19.0, whose
  program ignored it.
- Whether a reply repeats itself or names the subject takes the whole reply: the first 200 characters of a reply
  that repeats itself look healthy. A record that keeps only the beginning is flagged `reply-not-kept-whole`. The
  run counts, and nobody can say of it that it does not repeat itself. Where the screen of the first 200 characters missed
  the subject, nobody can say either whether the reply is any good: `FAIL:reply-not-checked`, no number. A model that thinks
  first restates the request before it names the subject. Where the beginning speaks of the user's request and has at least five
  different words of more than four letters from the prompt, nothing speaks against the reply and nothing for it: that number
  stands, and the words beside it say that the reply cannot be judged. A beginning that declines the task ("cannot", "sorry", "unable" and
  the like), a greeting, a bare echo of the prompt and an empty reply have no number.
- The Mac and iPhone runners write no `conditions.textCheck`, so the session checker screens each
  run's stored reply with the same tests when the sitting is checked for its commit and keeps the
  verdicts beside the records in the campaign dir's `text_screen.json`, which the summary reads into
  `text_check` by the table above (`FAIL:` / `MARKED:<flags>` / `PASS:screen`; `docs/session-check-v1.md`, "The text
  screen").

## 13. CPU clock ceiling falls past 15 % exclude runs, except Android long-input CPU tasks and accelerator arms  <!-- slug: cpu-cap-rule -->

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
launch mask (the capped records are kept as
`results/raw/2026-10-07-dashboard-v1-pixel8a-a-llama-retake*-android/**/*.json.quarantine-cpu-cap`).

- Before each launch on the CPU the Android runner (`android/bench/run_cell.py`) waits up to
  20 minutes for every cpufreq policy's `scaling_max_freq` to be back at 95 % of its
  `cpuinfo_max_freq` or more; when the wait runs out the launch runs anyway and carries the flag
  `cpu-capped-at-start` (and a line in `THERMAL_GATE.txt`), as the thermal gate does, and no order
  is read from its number (§16). `conditions.clockWait` says how long it waited. A GPU or NPU launch
  waits 5 minutes at most (`CPUCAP_WAIT`) for the whole of the maximum.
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
  of every metric pool after the text check (§12). A cell in which no other run counts shows the middle
  of these runs, with a note and in no order (below).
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
  and other tasks outside the Android long-input exception below. The runner, the
  flag and the summary columns do not change: an accelerator arm's run is flagged on the CPUs
  its process may run on, as every arm's. Why: on these arms the capped CPUs carry the
  engine's host side, and the cap on the Galaxy S26 is the phone's, not a setting's. Measured:
  two llama-bench runs on the S26 on 2026-10-07,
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
- Android long-input CPU tasks (2026-12-20 for `long-context-*`, extended to the protocol's
  `native-benchmark-*` entries on 2026-12-23). A long-input task is one whose fixed input is
  1,024 tokens or more (`render_leaderboard.LONG_INPUT_TOKENS`, `is_long_input_task`): the
  `long-context-<P>-gen<D>` prompts and `native-benchmark-<P>x<D>` with P at or above it. On
  Android, a capped CPU run of such a task pools at any fall. The cell carries
  `◇ cpu-capped, counted (long input), max drop D % (k of N runs)`, where D is the
  deepest clock-ceiling fall among the counted runs. Short chats and every task with a
  shorter input keep the 15 % line on CPU arms.
  - A `native-benchmark-*` run counts so only from a fixed release of its engine on: LiteRT-LM v0.21.0, llama.cpp b13368,
    ExecuTorch v1.5.1, ONNX Runtime GenAI 0.17.0 (`render_leaderboard.PROTOCOL_CAP_FLOOR`). A run of an older release,
    or of a build from a branch, keeps the 15 % line. The protocol task is measured seldom, so without a floor capped runs
    of an older release would stand as today's number: on the Galaxy S26's CPU Qwen3 1.7B read 10.1 tok/s in this task with
    LiteRT-LM v0.18.0 on 2026-10-18.
  - Evidence, `long-context-*`: on 2026-12-20 a Galaxy S26 ran Qwen3 0.6B
    `long-context-1024-gen256` at context 2048 on llama.cpp and LiteRT-LM CPU, with 10 runs
    in each of three orders: first in the sitting on a cool phone, immediately after a GPU
    warm-up as in the weekly runs, and after waiting each time for the phone's temperature to
    return to its starting value (up to 905 s). The battery was held at 80 % with charging
    stopped. Every one of the 30 runs (their records are not in this repository) fell past 15 % (big-core ceiling drops of 19-58 %,
    21-28 % in most runs with the wait). Short chats in the same orders had no run past 15 %.
  - Evidence, `native-benchmark-1024x256` (the same 1,024 tokens in, 256 out), from the stored
    sittings in `results/summary/device-runs.csv`, not from a controlled experiment. On the
    Galaxy S26, 117 of 118 CPU runs with their clocks read fell past 15 % (16.2-58.3 %) in the
    18 sittings of 2026-10-15 to 2026-12-01 that had such a fall (LiteRT-LM CPU 66, its
    YNNPACK variant 33, llama.cpp 15, ONNX Runtime GenAI 3 of the 117); in the same sittings
    8 of 48 short-chat CPU runs did (in 3 of them). Fifteen S26 runs of the task in the
    sittings of 2026-11-21, 2026-12-20 and 2026-12-21 stayed within the line. On the other
    phones with such runs, 24 of 126 fell past it: Pixel 8a 13 of 54 (17.8-40.1 %),
    Pixel 11 Pro 3 of 18 (21.6-35.5 %), and two lab units, a Pixel 9 4 of 27 (18.1-31.0 %)
    and a Galaxy S25 Ultra 4 of 27 (56.2 %).
  - Under the former rule, a long-input CPU cell whose every run fell that far could never
    show a number; on the Galaxy S26 that was the usual case. The measured rates pool and the
    deepest fall is stated next to the number.
- To revert the accelerator exemption, make `render_leaderboard.CPU_CAP_EXEMPT_ARMS` empty.
  To revert the Android long-input exemption, make `render_leaderboard.is_android_long_input`
  always return `False` so that pooling and the dashboard's marks follow the 15 % line for
  those tasks outside the accelerator exemption. Each change can be made independently.
  Re-render the surfaces with the default options using the existing summary, which depends
  on neither exemption.
- A launch that starts under a free ceiling counts at any fall (2026-12-23): `cpu_cap_start_drop_pct` of 5 or less. How far the ceiling
  falls afterwards is the engine's own work, and its user gets exactly that speed. The number carries
  `◇ cpu-capped, counted (free at the start), max drop D % (k of N runs)`. The line stays for launches whose start is not on record or was lowered.
- A cell of DASHBOARD.md or LEADERBOARD.md never stays empty for this line alone (2026-12-23). When no launch of its newest set of
  runs counts and some are out only for the 15 % line, it shows the middle of those (`render_leaderboard.cell_row`), with the note "the clock's
  ceiling fell by more than 15 % during these launches"; for a phone of a device lab that was held down from the start the note says so,
  and at how much of the maximum (`ceiling_note`). When there are none of them either, it shows the middle of the launches that
  built the engine's file cache, with the note "each of these launches also built the engine's file cache"; a cell in which another
  launch failed says that instead. A number with one of these notes stands in no order.
- With `--include-cpu-capped`, the dashboard also pools capped runs that would otherwise
  be excluded by the 15 % line and marks them with a warning and the deepest fall.
- Phones of a shared lab (2026-12-23): the page of `./bench page` counts every capped CPU
  run of a phone whose device name carries its lab unit (`(DDP <unit>)`,
  `render_leaderboard.on_lab_phone`), with ◇ and the deepest fall beside the number. Such a
  phone holds its clock below the maximum from the start of every run (28 % on the Galaxy S26
  unit of 2026-12-23), so past the line its CPU would never have a number. The dashboard and
  the leaderboard keep the line.
- Charging is not stopped to avoid the cap: the weekly job is unattended and a sitting
  outlasts the battery. A CPU arm's cell subject to the 15 % line whose every run is capped
  past it keeps its note, and has no order, until a sitting gives it a run that counts. The GPU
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
  (`cpu-capped`, `cpu-capped-at-start`, `end-state-unavailable`; for the caps §13 decides;
  `reply-fell-<percent>`: the reply ran far below what this file and engine do on this phone, the
  run stays in its number and the row gets no order).
- Runners that write no flag say it in another field, and the table reads that as a flag too:
  `conditions.exitCode`, or `metrics.exitCode` in the image and speech tasks (`engine-exit-<n>`), the apps'
  `metrics.stopReason` other than `stop` and
  `length` (`stop-<reason>`), a record's `status` (`status-failed`), an endurance session's
  `status` (`endurance-<status>`), and token counts other than a `native-benchmark-<P>x<D>` task
  names (`prompt-token-count-mismatch`, `decode-token-count-mismatch`).
- On Windows a launch is out too, with all its passes, when somebody logged into the PC over SSH while it ran or in the second before it
  (`login-while-running`): a login starts programs of its own for some seconds. The job reads it from Windows'
  own OpenSSH log after each launch (`conditions.sshConnections`); where that log is missing the record says
  nothing of it, and the rule does not apply. A cell whose launches all had one keeps its number: the middle of those
  launches (`render_leaderboard.cell_row`), with the note "somebody logged into the PC during each of these launches", in no order.
- `results/summary/device-runs.csv` carries the flags (`run_flags`). `arm_row` keeps a run they end
  out of every metric pool, before the text check, so a crash gives its own reason and not that of
  the empty reply it left. The same table is read by the dashboard, the regression watch,
  `./bench digest`, the job's session anchor, `scripts/compare.py`'s report, the pair tables and
  the long-context report.
- A number over the runs that are left carries `✕ left out: <flags> (k of N runs)`; a cell left
  with none shows `— (no valid run: <flags> (k of N runs))`, never the rate. The record and its log
  stay (failed-runs-stay).
- A flag the table does not know costs its own run and no other: every reader leaves the run out as
  if it had ended badly, until the table says what the flag does. The weekly job goes on. It admits
  and posts the sitting on its other runs, and its ledger reason, `SESSION.json`, the session check's
  notes and the post's ledger note name the flag and the record, a lab phone's sitting included. An
  anchor left with too few runs is still not admitted, and the reason names the flag.
  `build_summary.py` prints it too.
- One flag names an error of the harness that was found later: `prompt-clock-early`. Until
  2026-12-05 22:27 UTC (commit fffa0d85e) the Mac and iPhone app stopped llama.cpp's prompt clock
  before the GPU had finished the prompt, in every task but `native-benchmark-*` (builds b8999 to
  b12359). The prompt rate of such a run is several times too high and is in no number; its decode
  rate is a few percent too low and counts. The summary adds the flag to the run's
  `harness_stamp`, so no series is compared across the fix.
- Such a flag never empties a published row by itself. When a row that has a number would have none
  only because the table does not know a flag, the session check holds the sitting (`unknown-flag`):
  nothing of it is committed or published until a person has added the flag to the table.
- `scripts/test_run_flags.py` collects the flags, the stop reasons and the statuses from the code of
  the runners and fails on one without a line in the table.

## 15. A `native-benchmark` rate is one pass with one whole pass before it, never a mean of later passes  <!-- slug: same-pass-rule -->

Since 2026-12-23, for `native-benchmark-<P>x<D>` on Android and Windows. A phone lowers its CPU clock ceiling while an
engine runs, so repetitions in one process are taken in different states of the phone: on the Galaxy S26 the five
prompt repetitions of one llama-bench launch read 154.4, 95.2, 54.2, 57.9 and 108.1 tok/s (Qwen3.5 0.8B, CPU). Until
then a llama-bench record held their mean, and a warm LiteRT-LM record one pass, its second.

- What counts. llama-bench warms up with the whole prompt, so the prompt launch counts its first repetition (`-r 1`).
  For the generation it warms up with one token only, so the generation launch counts its second (`-r 2`): the first is
  the whole pass before it. LiteRT-LM with `regime=warm`: iteration 2 of 2. One pass per run counts, and a cell is the
  median of its runs.
- Not a Windows record with `conditions.launchPasses` (five passes a launch, for both engines): its rate is the middle one of
  passes 2 to 4, for the prompt and for the reply, and no reader takes a single repetition in its place.
- What the engine has done in that process just before the counted pass:

  | | before the prompt is timed | before the generation is timed |
  |---|---|---|
  | LiteRT-LM, `regime=warm` | one iteration: P tokens in, D out | that, and this iteration's P tokens in |
  | LiteRT-LM, cold (no `regime=`) | nothing | this iteration's P tokens in |
  | llama-bench, two launches | the warm-up: P tokens in | one token out, P tokens in (`-d P`), the first repetition: D out |
  | llama-bench, one launch (records without `+llama-bench-d<P>`) | the warm-up: P tokens in | six prompts of P tokens, one token out, the first repetition: D out; the generation starts on an empty context |

- In seconds from the start of the launch to the counted pass, the model load included (P 1024, D 256; medians of three
  runs; the launch's elapsed time less its timed passes from the counted one on, for both engines):

  | CPU | prompt: LiteRT-LM warm | llama-bench, 1st | generation: LiteRT-LM warm | llama-bench, 2nd | (1st) |
  |---|---|---|---|---|---|
  | Galaxy S26, Qwen3.5 0.8B (2026-12-23) | 10.0 | 6.6 | 11.6 | 11.0 | (6.5) |
  | Galaxy S26, LFM3 1.7B (2026-12-23) | 12.2 | 10.7 | 15.5 | 18.1 | (10.2) |
  | Pixel 11 Pro, Qwen3.5 0.8B (2026-12-20) | 18.1 | 7.6 | 20.8 | 13.0 | (7.8) |
  | Pixel 11 Pro, LFM3 1.7B (2026-12-20) | 24.8 | 11.1 | 30.1 | 20.3 | (11.5) |

  For the generation the second repetition is the nearer one in all four; on the Pixel 11 Pro LiteRT-LM has still worked
  longer. What remains different: before its counted prompt LiteRT-LM has also generated D tokens, and before its counted
  generation it has read one more prompt of P tokens, where llama-bench puts the context of a later repetition back from
  memory. A cold LiteRT-LM row has nothing before its prompt and is not in the same state as a llama-bench row.
- The first repetition is not always the fastest: Galaxy S26, 2026-10-06, Qwen3 4B, CPU, prompt: 17.1, 32.6, 29.4, 29.3,
  29.3 tok/s, on a run that started with the phone's thermal status nominal (the cause is not established). It counts all
  the same: the best repetition is never picked (§8).
- Stored records are not edited. `scripts/build_summary.py` reads the counted repetition of an older record from the log
  beside it (`parsers.llama_bench_counted`; llama-bench prints every one as `samples_ts`), and the leaderboard, the
  dashboards and the regression watch read the summary; `scripts/pair.py` calls the same function. The mean stays in
  `prefill_tps_mean` and `decode_tps_mean`, and `bench_pass` says which repetition the rates are, with
  `after 5 prompt passes` on the one-launch form. A record without a readable log keeps its mean, and a launch that ran one
  generation repetition only keeps that one (`decode mean, no log`, `decode first of 1`). Such a run never pools with
  counted ones (`render_leaderboard.arm_row` leaves it out beside them); a cell that has no other run shows its number
  with `(mean of repetitions)` or `(first repetition only)`, and the regression watch does not compare it with the others.
- The CPU cap of a run (cpu-cap-rule) is read over the whole launch: on a record of five repetitions the fall it states
  can lie after the counted one.
- The spread gate (`scripts/cell_gate.py`, 5 %, one re-run) reads the generation rate of the record, so the counted
  repetition. It does not read the prompt rate. A phone's CPU cells are not under its 5 %: their clock alone spreads the
  launches by 15 to 30 %, and a re-run as one block no longer alternates with the engine beside it. They run again only
  when a launch falls to half the level of the others (`COLLAPSE`).
- Not under this rule: the Mac and iPhone rows (four passes in one process on one loaded engine, the first reported as
  cold, the median of the others, for every runtime of the app). For LiteRT-LM this holds since 2026-12-23, harness stamp
  `+litert-one-engine`: the app loads the model once with the forced token counts and opens a new conversation for each
  pass, which starts from an empty context. Its rows without that suffix called LiteRT-LM's `benchmark()`, which builds a
  new engine in every call; they keep their numbers, and `render_leaderboard.latest_session` never puts the two ways into
  one median. The one-engine way needs a method that LiteRT-LM's Swift package keeps internal
  (`Engine.initializeForBenchmark`), so our copy of that package makes it public
  (`ios/BenchmarkApp/patches/litert-lm-swift-engine-benchmark-public.patch`); the engine is the released binary, and
  every such record says so (`conditions.enginePackage`, the binary's sha256 in `engineArtifact`). LiteRT-LM's Python
  package needs no change for the same thing: a `Benchmark` keeps its engine while its `with` block is open. How a token
  is picked is each engine's own setting, not part of this rule: LiteRT-LM keeps the sampler its model file names, in
  these passes as before and, since the same day, in the text tasks of the Mac and the iPhone (`+litert-file-sampler`;
  before, those passed top-k 40 at temperature 0). `conditions.sampler` says what it was, read from the file. The
  engine seeds it anew for each conversation (the file's seed, 0 where it has none). `--litert-sampler top1` takes the
  most likely token instead (`+litert-top1`). The step in which MLX's Swift package reads the prompt is set by our
  program: 1,024 tokens are read as 1,023+1 on the Mac; on the iPhone 1,024 at once by a text class and as 1,023+1 by
  Gemma's class with pictures (`conditions.mlxPrefillSplit`). No chunk of a longer prompt is above 1,023 tokens. The
  package's own step cuts 1,024 tokens into 512+511+1.
  `--mlx-native-step package` runs it (harness stamp `+mlx-default-step`), `--mlx-native-step <n>` a step of n tokens
  (`+mlx-step-<n>`). Such a run is a trial: it never shares a median with the others, and
  `render_leaderboard.latest_session` takes it only where a cell has no other. On Android
  (`matrices/native-benchmark-1024x256-v1.cells`), ONNX Runtime GenAI's row counts the iteration after the tool's own
  warm-up of the same length (`model_benchmark -w 1`); ExecuTorch's row times one pass in a fresh process with nothing
  before it: it is cold and is not set beside warm rows.
- To revert: set both entries of `parsers.LLAMA_BENCH_COUNTED_PASS` to `None` and rebuild the summary. The runners then
  leave llama-bench at its default of five, and the summary holds the mean of the repetitions a record has: the numbers of
  before for every record of five, the mean of one or two for a record made in between. The dashboards still mark each such
  number `(mean of repetitions)`, and `pair.py check` reports every llama-bench pair as `regime-mixed`, since a mean is not
  one pass; for the old behavior there too, make `bench_common.other_pass` return "". A number in place of `None` counts
  another repetition, for one phase or both.

## 16. Numbers timed in different states carry their state  <!-- slug: same-state-rule -->

Since 2026-12-23. "Cold" and "warm" (§2) do not say what an engine has done before the pass that counts: two cold runs
can differ by an empty run at load, two warm ones by an engine that was built again. Where the numbers of one device,
model and task were not timed in the same state, each of them says its own, and no order is read into a difference
between them.

- The states, and which runs are in them (read from the runners and the engines' source at the pinned versions):

  | State | What ran in the process before the counted pass | Runs |
  |---|---|---|
  | `first pass` | nothing | Android and Windows: LiteRT-LM on the CPU and the GPU, ExecuTorch, ONNX Runtime GenAI, each without a warm-up pass and in its first pass. Linux: run 1 of both engines (llama-server runs with `--no-warmup`) |
  | `after a start-up run` | the engine's own run at load, at most two tokens | Android and Windows: llama-cli (its "empty run" of the start and end tokens, `common.cpp`); LiteRT-LM on the NPU (one inference of each signature) |
  | `after a full pass` | one pass of the task's length or more, on the same engine | llama-bench; LiteRT-LM with `regime=warm`; the second pass of an Android text launch whose records say two passes (`conditions.countedPass`); runs 2 to N on the Mac, the iPhone and Linux, those of LiteRT-LM's `native-benchmark` where the harness stamp has `+litert-one-engine` (one engine for all passes of a launch); ExecuTorch on the Mac (passes 2 to N of one launch, or launches with `--warmup`) |
  | `new engine in a used process` | passes of the task's length, each on an engine object of its own | LiteRT-LM's `native-benchmark` runs 2 to N on the Mac and the iPhone without that stamp (`benchmark()` loads the model for every call) |

  Anything else is `state not recorded`, and is marked beside any other number. One earlier pass and three count as the
  same state.
- On Android llama.cpp's anchor row stands in every list, and it runs before a night's lists as a sitting of its own too. Since
  2026-12-24 its launches in a list with other rows end after the first pass (`run_cell.first_pass_only`). A list is judged by the
  first pass of its anchor row, so nothing that is judged changes, and the row's own number comes from the sitting before, which
  makes both passes. Its records in a list name no counted pass, so they never stand in for a second one. It makes both
  passes in a list where a newer release of the same row stands beside it.
- `render_leaderboard.pass_state` reads the state from a summary row, so stored records need no new field and keep their
  numbers. Where a record says its state itself, in one of the four words (summary column `pass_state`), that word counts.
- One place says which of two numbers is better: `scripts/render_leaderboard.py`. `order` names the better one and the kind
  of the order, `not_ranked` the reasons why neither runtime may be called faster, `ranks` the best and the worst number of
  a line. A table, page or report that names one asks there; `scripts/compare.py` prints the answer under each ratio.
  LEADERBOARD.md and the two dashboards name none, they only mark what was not timed alike (`unlike`, which `order` asks
  too). Memory is not ranked. An order takes all of this:
  1. one place of compute: CPU beside CPU, GPU beside GPU, NPU beside NPU;
  2. the same state before the counted pass, or a difference whose largest effect is known (below);
  3. the same work: the same wording of the text (`prompt_version`; a record without one had the task's first text), token
     counts of the prompt within 10 %, those of the reply the same or one apart, and both counts of both sides on record (some engines report the steps after the first
     token), and the same context length on record, as the engine made it:
     llama.cpp rounds the length it is asked for up to a multiple of 256, so the 672 of an older short chat are 768 there. MLX, whose
     cache grows with the text, and llama-bench, which makes its context from the token counts, hold what the work needs and
     can be compared with any. An NPU file and ExecuTorch's `.pte` files are made for one length: that length belongs to the file,
     is no reason against an order, and the order is of the second kind at most (below);
  4. the same clock. Every prompt speed is read up to the first output token (`prompt_speed`, `scripts/prompt_clock.py`;
     `measurement.md`, "Prefill tok/s"): LiteRT-LM's own prompt timer stops one step earlier, so that step is added. Where it
     was not measured, the speed is a span, and the order has to hold over all of it. So is the time to the first token of a
     LiteRT-LM `native-benchmark` pass, which the engine reports as the prompt's time plus an average reply step: from the
     prompt's time alone to that time plus the longest first step on record. The time to the first token has no common clock between the test app and an engine's own program. Nor has a mean of repetitions beside one counted pass,
     a llama.cpp number that the test app timed before its clock was repaired, or a reply timed from an empty context (an
     older llama-bench record) beside one that starts after the prompt;
  5. three counted passes a side, of one launch (Mac, iPhone) or of three (Android, Windows). On a Mac's CPU, on the iPhone
     17 Pro and on Linux it takes two launches a side, because one gave false orders there or nobody has shown that it does not. The prompt of the 1K text on a Mac's
     GPU takes two launches a side or medians more than 10 % apart, for the same reason. A model file of 12 GB or more, or of a size nobody knows, heats
     the machine: its launches take turns that change direction, on every device;
  6. the slowest launch of the faster one above the fastest launch of the slower one (of a side with one launch: its counted
     passes), and medians more than 5 % apart, two times to the first token also more than 10 ms. The slower one was
     not held back (below);
  7. between two sittings, medians further apart than 10 % and than the largest difference this repository has between two
     sittings of one row on that device, place and task, for a first pass or for a later one as each side has it
     (`devices/sittings-differ.json`, with how it was counted). What is not in that table has no order between sittings. Both
     sides come from one version of the system. In one set of runs or in two, the launches of a side are one build of its engine.
     A program that we built ourselves has no order where a trial showed its maker's own package ahead (`OUR_BUILDS_LACK`: LiteRT-LM
     v0.21.0 on the Windows CPU, a trial with two Qwen3 models). Its number stays, and the row says why. Where the package has not been
     measured, on that laptop's GPUs, the order stays too, and the row says that. A LiteRT-LM program of any other release is treated
     the same on that laptop, unless `windows/engine-pins.json` names it as a part of Google's package (`litert-lm-package`);
  8. an order that holds for the whole span of the open questions (below).
- The number of a launch is the middle one of its passes 2 to 4 (on Android one pass counts, because the phone rests before
  it), and the number of a row the middle one of its launches' numbers, for the reply, the prompt and the first token alike.
  ExecuTorch's program on the Mac is started for every run, so each of its runs is a launch. A fifth pass, where it is
  recorded, counts for nothing: it shows whether the launch was still rising. Where it is more than 5 % faster than the
  middle of passes 2 to 4, the middle one over the row's launches, the row was held back.
- On a phone's CPU, whose clock falls as it warms, an order takes one sitting in turns that change direction (A B, B A), so
  that neither runtime always runs right after the other, two launches a side or more, and the same start of every launch.
  On Android that is a free clock: both ceilings at 95 % or more of the hardware's maximum, or, on a lab phone that holds
  them down, held alike on both sides within 2 points, both runtimes inside one job on one phone of the lab. On an iPhone, where no program can read a ceiling, it is the heat
  state `nominal`. A start that is not recorded does not count. Both engines are started on the same cores: the same core
  mask of ours, or none, on both sides (`cpu_mask`), and each with the number of threads its maker names for phones
  (`cpu_threads`: LiteRT-LM, llama.cpp and ExecuTorch 4, ONNX Runtime no number; LiteRT-LM without a number takes 4). The cores
  an engine picks by itself are its maker's setting and take no order away: where the record of LiteRT-LM on one of
  Google's chips, the only ones on which it does so, shows that it ran on others than our mask gives (`conditions.cpusAllowedList`), our mask, or a missing one, is not compared. A record without that
  list shows nothing, and there the masks are compared. An engine that never picks its cores and yet ran
  on others than its mask gives was bound by somebody else: no order. A record whose runner names both
  (`conditions.cpuSetupForm`) and that lacks one of them has no order; an older record is not held to it. Without a number
  ExecuTorch takes every core: 9 threads on the Pixel 8a, 8 on the Galaxy S26. Such a number stays, with its date, and has no
  order. Beside a number of ExecuTorch with 4 threads it is another setting, so a difference between the two says nothing
  about a version of ExecuTorch. How far the ceilings fall during the launch (§13) is shown
  and is no condition: that fall is the engine's own work. For llama.cpp with any other file than Q4_0 one question is
  always open there: Q4_0 may be faster. A second one is open on the Galaxy S26 and the Pixels where llama.cpp ran its general Android
  build: its Snapdragon build, kept on the CPU, read a 1K prompt more than three times as fast on a Galaxy S26 with Qwen3 0.6B and Gemma 4 E2B, and whether its reply is
  faster is not settled. Until a row has that build, llama.cpp keeps its orders there, and another engine is called faster only with a
  larger lead than `SNAPDRAGON_GAIN`. The sentence for the row is `build_note`.
- An iPhone's launch that starts in another heat state than `nominal` has no order on its GPU and Neural Engine either.
- A row was held back where its launches were still getting faster (above), or where other programs ran beside a launch that counts: from
  half a core on beside a CPU row, from one core on beside a GPU or NPU row (`beside_cores` in `results/summary/device-runs.csv`; Windows:
  the second before and the second after the launch, Mac and Linux: just before it). Each number stands by
  itself: a prompt that was still getting faster holds back the prompt speed and the time to the first token, a reply the reply speed; other
  programs hold back all three. A row that was still getting faster is never called the slower one, because it could have been the faster
  one; it may be called the faster one, for it was faster all the same. Where other programs ran beside a row on a Mac's GPU or Neural
  Engine, an order takes a lead of more than 10 %, and of more than 16 % where two to four cores ran beside the slower row: they slow a
  launch down, and they can also keep a chip's clocks up. On a CPU, on Windows and beyond four cores, where it is not known how much
  they can cost, and for the first token of a short chat, no lead is enough beside the slower row, and beside the faster one it has to
  be more than 10 %. `./bench compare` says beside the order that they ran. The number stays.
  Beside other programs a launch on the Mac's GPU was slower than the quiet ones of its row. With prompts of 1K tokens or more: of 79 launches
  of LiteRT-LM, MLX and llama.cpp with one to 2.3 cores beside them while they ran, none replied more than 1.1 % slower, and one read its prompt 8.6 %
  slower; of ExecuTorch and ONNX Runtime, by a look just before the start, 47 launches beside one to two cores replied at most 4.1 % slower, and of 15
  beside two to four cores one was 10.6 % slower, the others at most 3.4 %. In short chats (47 launches) replies were up to 2.5 % slower, and first
  tokens came up to 13.3 % later. A record that does not say it takes nothing away. A number with other programs beside it says so wherever a table shows it
  (`beside_mark`), also where it stands alone.
- A reply that thinks before it answers keeps its orders: a speed counts tokens, and both sides have the same counts. The row says it
  (`thinking_note`). In the test app (Mac, iPhone) the time to the first token is that of the first text. Where one engine keeps the tag
  of the thought back and the other does not, its first token may have come up to four steps earlier, and an order has to hold after that. A side of which no reply can be read (none is
  stored, or this copy of the repository lacks the records) counts as one that may keep the tag back.
- A reply that goes round in circles is other work than one that does not: the number stays, and where one side's reply does it
  and the other's does not there is no order. What going round in circles means is said once, in §12
  (`stored_reply.repeats`): the same measure for every engine, over the whole stored reply. Where no whole reply is stored, nobody can say.
- Where a record has the reply speed by the engine's clock and by the wall clock, and the two are more than 10 % apart in the
  middle one of the runs, one of them is wrong and the reply has no order.
- The battery of an iPhone. A run that started with less than 20 % of it keeps its number, which says "battery at the start:
  15 %", and has no order. The app stores the level at the end of the run and how far it fell; the start is their sum.
- Every engine takes the most likely token at each step (temperature 0), except in the endurance chat, which draws its tokens at
  random in every run (`methodology/endurance.md`). In any other task a number from runs that drew theirs says "tokens drawn at
  temperature 0.8" and has no order: another text came out, and the drawing is work of its own.
- A run with the system's Low Power Mode on is in no number (`low-power-mode`, §14): the mode holds the processors down.
- The test app's records (Mac, iPhone) have a second clock for the prompt too. In the engines' own benchmark it is the time of the
  whole call (`wallSeconds`): the engine's prompt time and reply time have to add up to it, to a tenth of the time asked about plus
  0.02 s. Where they do not in half of the runs or more, that number has no order. LiteRT-LM is asked only where all passes ran on
  one engine: the call of the older program also made its engine. In a text task it is the time to the first text. That may be twice
  the engine's prompt time plus 20 steps of its reply and 0.02 s at most, and the side with the higher prompt speed has to be ahead
  with its first text by more than 5 % as well. In December 2026 the first two limits refused none of 111 stored numbers of the
  benchmark and none of 559 of the long texts. A prompt that an engine keeps from an earlier run and does not read again truly takes that little time: no clock shows it.
  `./bench compare` on Linux and Windows times each call or request itself (`conditions.runSeconds`), and its benchmark is held to that
  time in the same way. A request to llama.cpp's local server may take 0.05 s longer than the engine's own times; a call of LiteRT-LM's package has no such cost.
- The effect of a state is known in one case (`FIRST_TO_FULL`): LiteRT-LM on an Android GPU, a first pass beside an engine
  that had made a full one. In 238 sittings of the 1K and 2K text tasks its second pass was 0.68 to 1.23 times the first on
  the reply and 0.88 to 2.17 times on the prompt. Its first pass is read as that span, and an order has to hold for all of
  it. That is for two rows of the older form only: beside a row whose launches name the pass that counts, a first pass has no order. Every other unlike state (a start-up run, a new engine for each pass, any first pass on a CPU or on Windows) leaves two
  numbers without an order.
- An order is of one of two kinds. `same bits`: the weights of both files have the same bits, and the order says that one
  runtime is faster. `with each runtime's own file`: the bits differ or are not known, one file is made for one context length
  (NPU files, ExecuTorch's `.pte`), or one is an older export of
  weights known to run more than 5 % faster in a newer one. That order stands in no sentence and no count about runtimes,
  and `ranks` names no best number by it (`RANK_AS_PUBLISHED`); a table that does so carries `AS_PUBLISHED_NOTE` above it
  and the bits of each file in its row (`bits_words`). Best and worst are then the fastest and the slowest number for that
  model, and every sentence and every count of wins still keeps the two kinds apart. The bits are compared group by group
  (body, output, embedding), as read from the files (`models/file-bits.json`, `scripts/model_bits.py`). A name is not enough:
  a file called Q4_K_M has a body of several widths and an embedding of 4, 6 or 8 bits, and files are replaced under the same
  name. Where a record has the sha256 of its file (`model_sha256`), that alone says which bits it has.
- `same bits` leaves out the scales stored beside the weights: a file of 8 bits has 8.01 to 8.50 a weight, one of 4 bits 4.0 to
  4.5. A step of the reply reads the body and the output, so the reply of the heavier file may be faster by the ratio of those
  bits, at most (one engine at two widths gave back 0.1 to 0.9 of it): an order in the reply has to hold after that. The
  prompt and the first token have no such term. In a mixture of experts a step reads a few experts and all the rest; where its
  weights have more than one width, nobody has worked out the bits of a step, and the reply has no order of this kind.
- A phone of a device lab is another phone than ours of the same name: an older system and GPU driver, a clock that is held down.
  A number from one never stands in an order with a number from ours, on the CPU, the GPU or the NPU. Two numbers from the lab may, on
  the CPU only from one job.
- A pair, where orders are counted, is two runtimes with a number of one device, place of compute, task and model (its base
  model: `bench_common.logical_model`). A runtime is one engine whatever its arm is called, and its number is the one of its
  newest sitting there, with the file that sitting ran. A runtime with several files counts once.
- The sitting behind a number (`latest_session`) is the newest full one: three counted passes, on a phone's CPU two launches.
  Only sittings with the newest one's engine version and model file are asked, and where none of them is full it is the
  newest. A shorter check run never replaces a full sitting, first passes never stand in for later ones, and an older engine or file
  never comes back. A newest sitting whose passes were all made stays the row's, also where they failed: an older number would hide
  the failure. The launch that builds an engine's cache counts as made.
  A phone's night that only holds two versions of one runtime against each other (its campaign's name ends in `-repeat-android`, or
  `-repeat-first-android` for a new version's first night and `-repeat-day-android` for the day it came) says what the version changed and
  gives no table its number, as long as a sitting of the same version and file has one: the other runtimes were not in that night, and an
  order needs both sides from one set of runs.
- A prompt of fewer than 128 tokens, the short chat's some 20 among them, is too short for a speed: with most model files LiteRT-LM
  reads a prompt in steps of 128 tokens, so 2 tokens take it as long as 100. The short chat's prompt speed stands without an order; its time to the
  first token can be compared.
- An open question is something not measured yet that could move a number, for example a faster public file, a
  newer build, or a first step that is only estimated. It makes the number a span: it may truly be up to so many times
  better, or worse. An order is named only where it holds over the whole span. A program can hand over such questions in
  a file (`read_questions` has the format, `question_cell` the words for a cell). A line,
  key or filter that is not known here stops the reader. A line that asks what a rule of this section answers from the
  records (`ANSWERED_BY_A_RULE`: the state, the clocks, the launches in turns) has no say there: it takes no order that
  the rule allows.
- `unlike_marks` puts `≠` and a number's own part (`≠ first pass`) on every number of a line that was not timed like
  another one of it, in LEADERBOARD.md and in both dashboards (`pass_state` and `state_mark` in their CSV and JSON), and
  `scripts/compare.py` writes both parts after a ratio. `scripts/pair.py` compares by `regime` and does not read this rule
  yet.
- How much a full pass changes the next one depends on the engine, the device and the task, in both directions: on a
  GPU the first prompt can be many times slower than the second, and on a phone's CPU it is often the faster one,
  because the clock ceiling falls while the engine works (§13). A mark is not a correction, and no factor is applied.
- To revert: let `unlike` return an empty list; the marks go with it.

## 17. A speed at a long input is shown only with a sound answer at that length  <!-- slug: long-context-rule -->

Since 2026-12-23, for inputs of 3,072 tokens and more (`render_leaderboard.LONG_CONTEXT_TOKENS`), where a run lasts
minutes on a phone's CPU and a file or an engine that answers a short prompt can fail on a long one. The lists are
`matrices/dashboard-longinput-v1-*.cells` (`scripts/long_inputs.py`). It adds to cpu-cap-rule (§13), it does not replace
it: a phone lowers its CPU clock during such a prompt as a rule, so a run counts at any fall, with the deepest fall
beside the number (a protocol run from the engine release on that §13 names).

No page shows these lists yet. A page that does has to follow this section.

- **The answer.** A `native-benchmark-<P>x<D>` run forces its token counts and prints no text. Its number stands with a
  `long-context-<N K>-gen256` answer: the same real text for every engine. An answer speaks only for a speed of the same
  device, arm, model file, engine version and context. Where it failed, the speed is not shown and has no order
  (`text-check-rule`). Example: on the Galaxy S26 GPU LiteRT-LM v0.16.0 answered Qwen3 1.7B (4-bit) with blank lines after
  a 2K prompt, at a normal-looking rate (§12). Where the answer is missing, comes from another file, context or version, was not checked, or
  its run ended badly (`run-ended-rule`) or on another device, the speed is shown with these words and is held against nothing.
  On Android the runner checks the text of every engine these lists run, llama.cpp's on the CPU included.
- **Who is faster is not decided here.** `render_leaderboard.long_context_answer` says what is open about the answer, as an
  open question on the number; the one function that orders two numbers reads it with everything else it asks for
  (`same-state-rule`). A list file is one sitting and holds every runtime of its comparisons.
- **The context is the same for every runtime**, for the answer and for the speed, and is stated: N K for (N-1)K tokens in
  and 256 out. `long-context-4096-gen256` with its answer needs about 4,207 tokens, so the answer of a 4K context is
  `long-context-3072-gen256`. A LiteRT-LM file whose cache is shorter than a row needs keeps its row, excluded, with the
  length it holds (`scripts/litertlm_context.py` reads it from the file). A file of another recipe is not put in its
  place: the bits would differ.
- **Every build is a release the pin tables pin**: on a phone the GPU builds are the ones `android/engine-pins.json` has for
  the release its CPU rows run. llama.cpp's CPU rows run that release's file for Snapdragon phones too, kept on the CPU
  (`-ngl 0 --device none`). No list names a build by hand.
- **A length that is not measured says why.** Its rows stay in the list, excluded, with the reason that belongs in the empty
  place (on the Galaxy S26: 16K and 32K).
- What stays different and is stated, not corrected: the prompt is read in pieces of 1,024 tokens (LiteRT-LM, MLX) or
  512 (llama.cpp; on the GPU 1,024 in the text rows); llama-bench sizes its context to the test (P + D),
  LiteRT-LM allocates all N K; MLX grows its cache.
- Not settled: a slower engine works longer, gets hotter and meets a deeper fall. That is part of what a user sees and is
  not corrected. How deep the mean ceiling lay over the counted pass is not recorded yet.
- To revert, stop reading `long_context_answer`; no stored record or summary column depends on it.
