# Fairness rules

The benchmark is only useful if the comparisons are honest. So **every runtime is compared at its fastest public form**: for
each place of compute (CPU, GPU, NPU) an official release (§16.9 says which), and the file, the flag and the package that its
maker or anybody else has made public. All of them have to run in the same state, by the same clock, on the same work.

The form is the maker's default until runs in turn have shown a faster public one (§16.8). When a runtime has a new release, the
form of its rows is to be checked again until that release has run beside the old one (§16.9). Where a faster form is known and
not measured yet, the number is a span, and an order has to hold over all of it (§16.7, no. 6).

The fastest public form of each runtime, for each device and place of compute, stands in [fastest-forms.tsv](fastest-forms.tsv),
with the proof, what was tried to find it (§16.8), and what is still to be measured. `scripts/check_fastest_forms.py` holds the
lists and the records against it. It names the rows that run another form, and the forms that are to be checked again because a
newer release is pinned or out.

Not yet: some rows run an older or a slower form; the program names them, and §16.8 and §16.9 give the reasons. On `./bench page`,
every speed measured with an older release or a different file, thread count or setting than the one listed
carries ※ and has a note below the comparison table.

The full rules:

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
> | 6. For Android CPU caps check the starting ceiling, size of the drop, task, build and accelerator (§13) | `cpu-cap-rule` |

## 1. Same prompt, same token budget  <!-- slug: same-budget -->

The aim is the same prompt text and the same number of output tokens for every runtime; §16.5 says where this is not reached
yet. If a runtime needs special chat-template wrapping (e.g., `<|im_start|>` tokens for ChatML), that wrapping comes from the
chat template each model file brings, and we use it as it is. So the same message can become a different number of tokens: on
the Mac the short chat is 21 tokens for LiteRT-LM and 63 for llama.cpp and MLX with Qwen3.8 27B.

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
| MLX, `native-benchmark` | the prompt in a step of ours: 1,024 tokens as 1,023+1 on the Mac, on the iPhone at once (Gemma 1,023+1) | in the usual rows, the package's own step: 512+511+1 (`--mlx-native-step package`) | `+mlx-default-step` |

`scripts/regression_watch.py`, `./bench digest` and the history page cut a series where its stamp changes, so none of these
steps is told as a faster or slower release. Older rows keep their numbers.

**A runtime is held against its own past only where both numbers were measured in the same way (2026-12-23).** The stamp says
only what a program of ours was told to write into it. `scripts/same_way.py` therefore compares everything that a record says of
the way: the pass that counts and the rest before it, threads, cores and the options passed, which of a release's files and
programs ran (`b13368` and `b13368-snapdragon` are two files of one release), the room for tokens, the length of the prompt,
whether the model was asked to think first, for the reply speed a reply past the task's length or more than twice as long, and
for the memory of LiteRT-LM on the Mac whether the launch built the weight cache. Where one of them changed, the history says
"Measured in a new way since ..." and what changed, and nothing calls the step faster, slower, more or less. A new version of an
engine stays a new version. What one side did not record cuts nothing; a session that did not name its program or cores counts
as run like the next one that does. `scripts/build_summary.py` writes the answer for every two runs of a cell into
`results/summary/own-past.json`.

**LiteRT-LM on a Linux or Windows CPU through the Python package (2026-12-24).** Earlier package
records with no cache setting ran with the weight cache off. Both `./bench compare` and the weekly lists keep it.
The first load starts a new series for every metric, even across a version change. The Windows GPU package leaves caching off.

**A step between two versions is slower or faster only when it was seen twice (2026-12-24).** Either both versions ran in turn
in one session, three starts or more of each, and no run of the one overlaps the other's; or each was measured on at least two
nights and all numbers of the newer version (of its newest three nights) lie on one side of all of the older version's (of its
newest three), further than the limit. Everything else is shown with both numbers and both dates as "changed between two
measurements, not confirmed". Across an update of the device's own system it says "cannot be said yet", with the update, until
the older version has run on the new system too. A step that also crosses two kinds of our own build (LiteRT-LM's GPU library
linked into the program, or loaded as the separately shipped file), or launches that compiled their programs for the phone's GPU
against launches that took them from the cache, is shown with that reason and is not the release's.
`docs/dashboard-autopilot-v1.md` section 8 has the rule in full.

**llama.cpp on the Mac and iPhone renders the GGUF's own chat template (2026-10-19).** Until then `LlamaCppRuntime` used
`llama_chat_apply_template`, llama.cpp's built-in template set, and sent the prompt bare when the file's template was outside
it. The Gemma 4 GGUFs' `<|turn>` template is outside it (unsloth's E2B and E4B files carry the same template, sha256
`241c50d8…`), so every llama.cpp Gemma 4 row of the Mac and the iPhone before that date ran without a chat template: 12 prompt
tokens for short-chat, 1,098 for `long-context-1024-gen256`, where the LiteRT-LM bundles read 20 and 1,106. Since then the
adapter renders `tokenizer.chat_template` from the GGUF metadata (swift-jinja, HF's `trim_blocks` / `lstrip_blocks`, one user
turn, `add_generation_prompt`), falls back to the built-in set, and marks a bare run as no measurement; every llama.cpp record
says which (`conditions.chatTemplate`: `jinja` / `builtin` / `bare`) and what the template was told about thinking
(`conditions.thinking`). The render equals Python jinja2's byte for byte on the five dashboard GGUFs (Gemma 4 E2B / E4B, Qwen3
0.6B / 1.7B / 4B, both text tasks): swift-jinja 2.4.2 ignores the `{#-` / `-#}` whitespace control of comments, which put one
`\n` after `<bos>` in the Gemma 4 template, and the adapter applies it before compiling. The MLX arm and the Core AI arm render
through the same swift-jinja without that step, so their Gemma 4 prompts carry the extra token: 21 in the short chat, and 1,124
in today's 1K text, where the others have 1,123. That ends when the app is built with swift-jinja 3.4.0, which renders the
templates of all models here as jinja2 does.

**Every runtime asks the same question (2026-12-23).** A model gets the text of its maker's own chat template, with nothing said
about thinking. Where one runtime would then send something else, all runtimes of that model are told the way the model takes by
itself. One table holds it, `THINKING` in `android/bench/run_cell.py`. The runs on Android phones and on Windows and the weekly runs on
Linux go by it:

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

To check across runtimes, run `python3 scripts/same_question.py results/raw/<campaign>`.
It reports different or missing prompt counts for the models, tasks and prompt versions in
`models/question-tokens.tsv`. A different chat template can change the count. Check the
text and the thinking setting before drawing a conclusion. This check changes no result.

Not yet: our Mac and iPhone app and `scripts/run_linux_cpu.py` do not read this table. The app sets thinking by the family of a
model (`RunConditions.familyThinking`, or `ModelInfo.chatTemplateThinking` where an entry names it) for LiteRT-LM, llama.cpp and
MLX: every Qwen3.5 and Ornith 1.5 is told off there, and MiniCPM5 is told on. The app's other runtimes are told nothing.
MLX's Python tool (`mlx-lm`) passes `enable_thinking = true` by itself to every model that can think. Its rows here go around
that and say what the app says. `scripts/run_linux_cpu.py` takes the setting from `models/tracked-models.json`, where most
models, MiniCPM5 too, have none and are told nothing.

Records from before this rule keep their setting (`conditions.thinking`) and their count: Qwen3.5 of every size ran with
thinking off from 2026-12-19. Two were told nothing for some days more: MLX until 2026-12-23, and llama.cpp in eight runs on the
iPhone 18 Pro on 2026-12-20. MiniCPM5 ran with nothing said, in our Mac and iPhone app until 2026-12-30; its Core AI file still
does. How an order reads a side that thinks first beside one that answers at once stands in §16.11.

llama.cpp's own tools are not the reference for thinking: `llama-cli` (b11721) passes `enable_thinking = true` unless
`--chat-template-kwargs '{"enable_thinking": false}'` says otherwise, and its Gemma 4 replies then open with a thinking block
the GGUF template's default would not start (`--reasoning-budget 0` is not the same switch: the Gemma 4 E2B / E4B replies then
wrote their analysis out as the answer). The Android llama.cpp rows ran `llama-cli … -st` with neither flag until 2026-10-19,
and their Gemma 4 replies thought: every Gemma 4 prompt-task run log from 2026-10-05 to 2026-10-19 holds one `[Start thinking]`
(76 on the flat build, b8999 and b11721; 30 on the b11469-snapdragon side build). Since then a Gemma 4 GGUF row passes the
template variable on both builds, its records carry `conditions.thinking` `false` and every other llama.cpp prompt row
`"template-default"`; the cells it re-measures are in `docs/dashboard-cells-v1.md` "Android llama.cpp Gemma 4 thinking
(2026-10-19)". Rows whose records name a counted pass (`conditions.countedPass`) run `llama-server`, which makes the second pass
that counts (§2), and the same template variable goes into the request (`parsers.llama_server_request`).

## 2. Cold and warm runs are reported separately  <!-- slug: cold-warm-split -->

Three distinct regimes — a table must say which one each number is (tightened 2026-07-13 after
the E2B card reconciliation, where conflating them produced a 2.6× prefill "discrepancy" that
was purely protocol):

- **First-ever** — first launch after install: compilation/weight caches (ML Drift cache,
  Core AI Metal pipeline cache) are built during the run. One-time cost; report separately
  where relevant, never as the engine's speed.
  On the Mac the runner writes LiteRT-LM's weight cache with one launch of its own before a row's first launch and
  keeps it to the row's last. Before, from 2026-12-20 on, it removed the cache after every launch, so every launch
  wrote it again while it loaded. Passes 2 to 4 of those launches ran at the same speed, but their memory reads too high.
- **Cold** — the first pass in a new process, with the caches already on disk. Its two speeds are called cold prompt and cold
  reply (§16.3). This is what this repo's historical "median of 3 cold launches" tables measure. It is not the time a user waits
  after a start, because loading is outside it, and it is *not* comparable with vendor model cards.
- **Warm** — a pass on an engine that has already run the same task once in the same process. This is the pass that counts
  (§16.1, with the rows that do not follow it yet): the **median of passes 2 to 4** on the Mac, the iPhones, Linux (`--runs 4`)
  and Windows, one pass in each of three launches on Android phones. This is the vendor-card convention (HF litert-community
  cards, Core AI marketing numbers) and the headline for cross-vendor comparison.

The Linux and Windows package runners give each LiteRT-LM CPU build and model file its own weight cache.
Only `conditions.engineCache.xnnpackWeightCache=loaded` counts. LiteRT-LM must log a load before the first pass
and the file must stay nonempty and unchanged. A build message or a new or changed file means `built`
(`metrics.firstEver=true`). Missing evidence means `absent`. Neither contributes speed, time or memory, even alone.
The first pass after a load is cold.

The older Windows comparison records use `conditions.weightCache`. For `kept` the reader treats
a cache write or a launch marked first ever as a build and the other launches as loads.
The `none` sets and earlier package records without a cache setting count as uncached.
New jobs record the evidence above.

Warm-up gains are **engine-dependent** (LiteRT-LM on Android GPUs: the second pass read the prompt 0.78 to 1.40 times as fast as
the first, §16.11), so cold rankings do not imply warm rankings — a table that compares engines must hold the regime fixed, and
a table meant to be checked against official cards must be warm.

Every number of a cell reads one regime (2026-11-06): decode, prefill and TTFT alike are medians over the runs of the regime the
cell headlines (`render_leaderboard.headline_regime`: warm on Mac and iPhone, warm for a protocol cell whose session has warm
runs, on Windows warm for a text task whose launches make four passes or more, and on Android warm for one whose records name
the pass that counts, both below; else cold). Before that day prefill and TTFT pooled both regimes, and a cell whose cold and
warm prefill read apart could move simply because the mix of its runs changed.

Text tasks on Windows, since 2026-12-23: with `--passes 5` a launch of either runtime makes five passes of the task in one
process, and its number is the middle one of its passes 2 to 4, for the prompt speed, the reply speed and the first token each
(`bench_common.launch_rows`, `render_leaderboard.SECOND_PASS_PLATFORMS`; why: §16.1). llama.cpp does this with `llama-server`
(`windows/README.md`, "Several passes of a text task"). The first pass stays in the records and beside the cell as its cold
number (`cold_tps`, `cold_prefill_tps`, `cold_ttft_ms`). A launch that builds the engine's caches is out with all its passes
(`conditions.launchFirstEver`), and so is one in which one of the three passes is missing, failed its text check or ended badly.
Where all launches of a cell built the caches, the cell shows their middle with a note, in no order (§13). It never goes back to
the first pass. `conditions.countedPass` names the last pass made.

Text tasks on Android: a launch makes two passes of the task in one process, and the second one is its number
(`run_cell.counts_second_pass`; `methodology/android.md`, "Regimes"). So it is for LiteRT-LM, for llama.cpp, there with
`llama-server`, for ONNX Runtime GenAI and for ExecuTorch on the CPU. On the CPU the phone rests for 120 s between the two. The
first pass stays in the records as the cold number. A launch that builds the engine's caches is out with both passes, and the
runner makes one more in its place. A launch whose two replies differ by more than one token is out too. Not yet: ExecuTorch's
text rows on a phone's GPU make one pass. A row whose records name no counted pass (`conditions.countedPass`) was measured the
older way, and its number is the first pass. The two kinds are never put together into one number.

The 1,024 / 256 task on Windows is read the same way. LiteRT-LM makes five iterations in one process. `llama-bench` runs the whole
prompt once untimed before its first prompt repetition and one token before its first reply repetition, so its prompt repetitions
1 to 3 and its reply repetitions 2 to 4 are its passes 2 to 4, and the mean it prints is not used. A record there is one launch and
holds the launch's number, with all passes in `conditions.launchPasses`.

A row whose launches made fewer than four passes was measured the older way, and its number stays what it was: the first pass,
for all three. That holds for LiteRT-LM's launches of two passes too, whose second pass stays in the records. No order is read
into a pair of an older row and one of five passes. The two states can lie far apart, most of all on a GPU, where the engine
builds its programs inside the prompt's clock: the short chat's 20 tokens of Gemma 4 E2B on an RTX 5080 Laptop read 21 tok/s in
pass 1 and 1,253 and 1,280 in pass 2 of the same two launches (2026-11-10). On the CPU, in the sessions of the same day, pass 2
read them 25 to 38 % faster and replied 1 % slower to 2 % faster (five models). Stored records are not edited; to go back, empty
`SECOND_PASS_PLATFORMS`.

Every session of a Mac and an iPhone begins with an anchor row of three passes, which shows how far the device drifts from
session to session. Where the same runtime, model and task runs again in that session with four passes or more, the anchor's
launch is in none of the row's numbers (`bench_common.without_short_launches`): each runtime of a row gives the same number of
counted passes. A session that has the anchor alone keeps its number, and a launch with a pass that ended badly is never taken
for the anchor.

Thermal guard for warm campaigns: ≥100 s cooldown between cells on the iPhones, 30 s on the Mac; verify
`initialThermalState == nominal` in the per-run JSONL post-hoc, re-run flagged cells.

Both numbers matter. What a user waits for after starting an app is "start to first word" (§16.3), and the cold prompt is a part
of it. Warm is a new conversation in a program that has already answered once: the whole prompt is read again. It is not the
second message of a chat, where the engine still holds the first. It is also the number for any comparison against published
vendor numbers.

## 3. Quantization is explicit  <!-- slug: quant-explicit -->

The results page shows one row per model for each device, processor and task.
Each runtime has one [front file](../docs/what-the-numbers-mean.md#one-row-per-model-on-the-results-page).
Two numbers side by side come from one set of runs, measured in turns, where there is one with these files and versions
(`render_leaderboard.one_set`). Where no set has every runtime of the row, the row starts from the newest set with LiteRT-LM and the fastest other
runtime, by its reply speed, because this page asks where LiteRT-LM stands against that one. A set with these two also goes before the one
with every runtime where it is the newer of the two, other programs worked beside that one by the line of
`devices/other-programs.tsv`, and the same reading says no such thing of the newer one. An older set never takes the place of a newer one because it was quiet.
It is not there to make a number better: the choice never asks in which set a number is higher.
The model entry gives its name and bits. The other files appear below the table with their bits.

On a machine with a week of its own (today a Mac with [the weekly comparison](../docs/weekly-on-your-mac.md)) the front file is the one
that the newest week ran. Another public file takes that place only when the next week would run it: its answers have passed,
a file lighter than MLX's has its count of right answers, and its sum is at least 5 % smaller. Of several the smallest wins. It comes
to the front at once, and has no order until a week has run it beside the others, whatever its bits. Until then the week's file stays
in front, and the shorter one is among the other files, with its number, its day and what it waits for. A test file, one that nobody
has checked, or one whose check failed never stands in front. Where the week's file has no number that may stand there, the best checked file
does. Where none may, the week's own number stays with its note, also after its file got a new content on the Hub or left the list, and only without any number of a checked file the place is empty and says why. Where the shorter file ran only with an older release than the week's file, it waits too: the
next week runs it, and until then an old number cannot hide that a new release is slower.

The numbers that decide come from one Mac for all (`CHOOSES` in `scripts/mac_times.py`), and each file has one time on a task there:
its newest number. The text of 1,024 tokens decides, and the short chat follows. A file without a number on that text can come to the
front by the engines' own benchmark, where no other file is 5 % shorter than it. A new content under a file's name is run by the week
once its answers have passed. The page keeps the number of the content before it until a week has timed the new one. After two weeks in which
the new file itself gave no number it leaves the week, and the content before it runs again. A launch that other programs disturbed does not count against it. The rows of a task
that no week runs keep the smallest sum in front, by [the rule for releases](../docs/what-the-numbers-mean.md#one-row-per-model-on-the-results-page)
that holds on every machine. The rule is the same for every runtime. Its weak side: each runtime's number can be
up to 5 % behind its fastest file, two files of one runtime may have been timed on different days, and a pair that stands on the line
can be judged the other way by that much. `python3 scripts/front_files.py --week` names the cells whose front file is not the week's
and the cells where a faster file ran only with an older release.

Other tables show model size, quantization, runtime format and backend. We never compare a 4-bit GGUF and an FP16 CoreML model as if they were the same model running on different runtimes. They are different deployment profiles.

To put a speed gap down to the runtimes, run both with the weights quantized to the same number of bits in every part of the model, embedding tables and output layer included. With the same bits, part by part, no accuracy figure is needed first; the answers of both must still pass the text check (§12). With different bits a speed gap may come from the model files, not the runtimes. The row then gives the accuracy of both files, measured the same way (same questions, prompt, chat-template settings, decoding and scoring), or says that it was not measured (§16.7).

The CPU and WebGPU ONNX files for Qwen3 0.6B, 1.7B and 4B compute vocabulary scores for every prompt token,
even though only the last token's scores are needed to start the reply.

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

Keep the median and name the two ends when their gap exceeds the width for this processor, task and metric
in [widths.tsv](widths.tsv). For the first token the gap must also exceed 10 ms.

## 9. Disclose hardware state  <!-- slug: disclose-hw-state -->

- charging state at start of run
- low-power-mode state at start of run
- thermal state at start of run

Any of these can change measured throughput by 30%+. Hiding them lets a runtime look better than it is.

**The iPhone's CPU rows can rest between their passes (2026-12-23).** Back to back, the CPU rows of every engine fall from pass
to pass on a phone while its thermal state still reads nominal, so the state alone is no gate (the rule is in §16.2). `cool-wait=<seconds>` on a CPU
text row of a cells file makes the app wait at least that long before passes 2 to N, up to twice as long while the state is not
nominal, with the model loaded; `conditions.restBeforeSeconds` is the time it waited. `scripts/validate_cells.py` refuses a
file in which only some CPU text rows rest, or two engines rest for different times on one model. How long is enough is not
settled for every engine.

## 10. Prefer the official runtime SDK  <!-- slug: official-sdk -->

When multiple integration paths exist (e.g., the runtime's own Swift package vs. a community wrapper), prefer the official one and note the version. Wrapper-induced overhead is a real concern but should be documented separately, not silently included.

## 11. Run order is part of the measurement  <!-- slug: interleave-arms -->

Run order is a hardware-state variable, and rule 9 (disclose hardware state) is not enough to neutralize it — disclosing thermal
state does not stop order from deciding the result. A large model heats the GPU within seconds, and absolute decode tok/s on a
Mac swings ~30% with thermal state, so for such a model block ordering measures the order, not the engines.

Worked example (2026-08-15, Muse-Glimmer-30B on M4 Max): in a block-ordered first attempt,
ExecuTorch's decode **fell 26 % inside its own block**, and Core AI — the block that went
second, on the GPU the first block had heated — read **24–43 % below its own true value**.
Both arms read below their own true values. A per-trial spread check catches an arm whose
readings spread, as both did here, but not an arm depressed by the same amount on every run.

Therefore:

- **On a phone's CPU, interleave the arms** and run every second round backwards (A/B/C, C/B/A), never block per arm. So no arm
  always follows the same other arm, whose heat it would then always start with. The Android runner does this by itself, the Mac
  runner with `ROUNDS=N`. Elsewhere the arms of one session may follow one another when each has three counted passes (§16.7),
  except for a model that heats the machine (the 30B class on a Mac): interleave there too.
- **Cool down between launches** (tens of seconds for a 30B-class model on a Mac; §2's guard for warm campaigns). On Android the
  rest before a launch is the longer of its own and the one of the row that ran just before it: a large model's heat is the same
  for whichever row follows. On a Mac and an iPhone the rows of one set rest alike: where one of their files is over 2 GB, all rest longer
  (until 26 December 2026 only the row of that file did). Between the passes of one launch only a phone's CPU rests (§16.2).
- **Publish every round**, so the reader can see the order effects that remain.
- The first pass of a launch is out in any case (§16.1); what follows is about whole rounds. First-position cache effects are
  real too: the first run after another arm has pulled a multi-GB model through the page cache can read far below true
  (measured: 41 % below). Discard such a round only on the strength of the following rounds, and say so in the table.

## 12. A number whose reply fails the text check carries the reason and is in no comparison  <!-- slug: text-check-rule -->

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
  In `./bench compare`, a failed reply takes away the order on its own task. The other tasks keep their own checks.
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

  "In no order": never the fastest, no sentence and no count that says faster, and below the others in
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
- **A reply is garbled** when a small English word comes twice in a row at three places or more, as in "on on the box in in
  room 9 is is" (`next/replies.py`, asked of the replies that `next/run.py` keeps). Its number is treated like one whose reply
  goes round in circles: it stays, "the reply is garbled" stands beside it, and it is in no order.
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

## 13. The 15 % limit on Android CPU clock drops and its exceptions  <!-- slug: cpu-cap-rule -->

A phone can lower a CPU cluster's frequency ceiling (`scaling_max_freq`) during a run while
the thermal status stays at 0. The ceiling can recover before the next check. Sample throughout the launch and use every CPU list the process reports, because an engine can change its own affinity.

- Before each launch on the CPU the Android runner (`android/bench/run_cell.py`) waits up to 20 minutes for every cpufreq
  policy's `scaling_max_freq` to be back at 95 % of its `cpuinfo_max_freq` or more; when the wait runs out the launch runs
  anyway and carries the flag `cpu-capped-at-start` (and a line in `THERMAL_GATE.txt`), as the thermal gate does, and no order
  is read from its number (§16). `conditions.clockWait` says how long it waited. A row that only checks the phone's state
  (`anchor=1`) waits 4 minutes at most. A GPU or NPU launch waits 5 minutes at most (`CPUCAP_WAIT`) for the whole of the
  maximum.
- During the launch the on-device sampler reads every policy's `scaling_max_freq` with the
  engine's RSS (every 0.5 s) and the engine's `Cpus_allowed_list`. The record carries each
  policy's lowest read beside its hardware maximum and CPUs
  (`conditions.cpuMaxFreqMHz = {"policy4": {"min": 1500, "hw": 2500, "cpus": "4-7"}, …}`).
  A run during which a policy of the engine's CPUs (every `Cpus_allowed_list` read during the
  run, else the launch mask, else every CPU) sat below its hardware maximum carries
  `protocolFlags` `cpu-capped`. The flag is a measurement condition, not an engine failure:
  the run counts as completed (no `FAILURES.txt` line), its record, rate and log stay
  (failed-runs-stay).
- `results/summary/device-runs.csv` carries the verdict (`cpu_capped`: `true`, `false`,
  empty = not read; `cpu_max_freq`) and its depth (`cpu_cap_drop_pct`, next item);
  where the line applies, `render_leaderboard.arm_row` keeps a `true` run past the line out
  of every metric pool. A cell in which no other run counts shows the middle of these runs, with a note and in no order
  (below).
- The line (2026-10-08). The flag stays the fact — any fall below the
  hardware maximum. A run that starts at 95 % or more counts at any fall. For a lower or
  unknown start, check the depth and the exceptions below. `cpu_cap_drop_pct` is the largest `(1 − min / hw) × 100` over the policies of the
  engine's CPUs (`conditions.cpusAllowedList`, else the launch mask, else every CPU), one
  decimal (`0.0` = read, none fell). Where the line applies, a flagged run at or below
  `render_leaderboard.CPU_CAP_MAX_DROP_PCT` (15, the one place the line is set) pools like an
  uncapped run and stays marked: `cpu_capped` stays `true` in the summary and in raw, and the
  table's number carries `◇ cpu-capped ≤15 % (k of N runs)`. A run past the line stays
  out, as every flagged run did from 2026-10-07, and so does a flagged row of a summary built
  before the column existed. A counted run's rate is not corrected for its cap; the mark is
  the disclosure. Material: the Galaxy S26 sessions of 2026-10-08 (USB, not charging,
  thermal status 0 at every start; in the ONNX Runtime GenAI session every CPU launch whose
  load lasted beyond about 3 s was capped), where the prime cluster
  (policy6, cpus 6-7, 4742.4 MHz) fell furthest in every capped run. The largest fall of a run
  was 2.8 % in the LiteRT-LM GPU anchor's run 1, 11.7-14.2 % in the ONNX Runtime GenAI Qwen3
  1.7B short-chat runs (policy6 4070-4186 MHz) and 4.9-11.7 % in five ExecuTorch short-chat
  runs (Qwen3 1.7B, Gemma 4 E2B) — inside the line; 18.6 % in the ONNX Runtime GenAI Qwen3 4B
  short-chat runs, an ExecuTorch Gemma 4 E2B short-chat run and an ExecuTorch Qwen3 0.6B 1K
  run, and 34-58 % in the other 1K launches, both clusters capped — past it
  (`results/raw/2026-10-08-dashboard-ortgenai-v1-s26-*-android/`,
  `results/raw/2026-10-08-dashboard-executorch-v1-s26{,-b}-android/`).
- The accelerator arms (2026-10-08). On the Android arms whose engine places
  the model on the NPU or the GPU — `llama.cpp-npu` (Hexagon NPU, `--device HTP0`),
  `llama.cpp-gpu` (Adreno GPU through OpenCL), `litert-lm-npu` (NPU through the Qualcomm
  dispatch), `litert-lm-gpu` (GPU), `executorch-vulkan` (Vulkan delegate, GPU) and
  `executorch-qnn` (QNN delegate, NPU), the set `render_leaderboard.CPU_CAP_EXEMPT_ARMS` — a
  flagged run counts however far the ceiling fell. The dashboard shows
  `◇ cpu-capped, counted (accelerator arm), max drop D % (k of N runs)`, D the largest
  `cpu_cap_drop_pct` among those runs. The CPU arms (`llama.cpp`, `litert-lm-cpu`,
  `executorch-xnnpack`, `onnxruntime-genai-cpu`, `litert-cpu`) keep the line for short-chat
  and other tasks outside the Android long-input exception below unless the start was free. The runner, the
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
  it; and the S26 session of 2026-10-08, where with the line alone the Qwen3 1.7B
  1K cells of both llama.cpp arms (falls of 28-44 %) and every protocol cell (53-63 %) had no
  valid run.
- Android long-input CPU tasks (2026-12-20 for `long-context-*`, extended to the protocol's
  `native-benchmark-*` entries on 2026-12-23). A long-input task is one whose fixed input is
  1,024 tokens or more (`render_leaderboard.LONG_INPUT_TOKENS`, `is_long_input_task`): the
  `long-context-<P>-gen<D>` prompts and `native-benchmark-<P>x<D>` with P at or above it. On
  Android, a capped CPU run of such a task counts at any fall subject to the release limits below. The dashboard shows
  `◇ cpu-capped, counted (long input), max drop D % (k of N runs)`, where D is the
  deepest clock-ceiling fall among the counted runs. For shorter CPU tasks the 15 % line applies unless the start was free.
  - A `native-benchmark-*` run counts so only from a fixed release of its engine on: LiteRT-LM v0.21.0, llama.cpp b13368,
    ExecuTorch v1.5.1, ONNX Runtime GenAI 0.17.0 (`render_leaderboard.PROTOCOL_CAP_FLOOR`). A run of an older release,
    or of a build from a branch, follows the usual CPU rule. The protocol task is measured seldom, so without a floor capped runs
    of an older release would stand as today's number: on the Galaxy S26's CPU Qwen3 1.7B read 10.1 tok/s in this task with
    LiteRT-LM v0.18.0 on 2026-10-18.
  - Evidence, `long-context-*`: on 2026-12-20 a Galaxy S26 ran Qwen3 0.6B
    `long-context-1024-gen256` at context 2048 on llama.cpp and LiteRT-LM CPU, with 10 runs
    in each of three orders: first in the session on a cool phone, immediately after a GPU
    warm-up as in the weekly runs, and after waiting each time for the phone's temperature to
    return to its starting value (up to 905 s). The battery was held at 80 % with charging
    stopped. Every one of the 30 runs (their records are not in this repository) fell past 15 % (big-core ceiling drops of 19-58 %,
    21-28 % in most runs with the wait). Short chats in the same orders had no run past 15 %.
  - Evidence, `native-benchmark-1024x256` (the same 1,024 tokens in, 256 out), from the stored
    sessions in `results/summary/device-runs.csv`, not from a controlled experiment. On the
    Galaxy S26, 117 of 118 CPU runs with their clocks read fell past 15 % (16.2-58.3 %) in the
    18 sessions of 2026-10-15 to 2026-12-01 that had such a fall (LiteRT-LM CPU 66, its
    YNNPACK variant 33, llama.cpp 15, ONNX Runtime GenAI 3 of the 117); in the same sessions
    8 of 48 short-chat CPU runs did (in 3 of them). Fifteen S26 runs of the task in the
    sittings of 2026-11-21, 2026-12-20 and 2026-12-21 stayed within the line. On a lab Galaxy S25 Ultra, 4 of 27 fell past it (56.2 %).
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
  falls afterwards is the engine's own work, and its user gets exactly that speed. The dashboard shows
  `◇ cpu-capped, counted (free at the start), max drop D % (k of N runs)`. The line stays for launches whose start is not on record or was lowered.
- In the tables that our scripts write, no cell stays empty for this line alone (2026-12-23). When no launch of its newest set
  of runs counts and some are out only for the 15 % line, it shows the middle of those (`render_leaderboard.cell_row`), with the
  note "the clock's ceiling fell by more than 15 % during these launches"; for a phone of a device lab that was held down from
  the start the note says so, and at how much of the maximum (`ceiling_note`). When there are none of them either, it shows the
  middle of the launches that built the engine's file cache, with the note "each of these launches also built the engine's file
  cache"; a cell in which another launch failed says that instead. This fallback excludes every CPU weight cache build by the Linux and Windows
  package runners (§2). A number with one of these notes stands in no order.
- With `--include-cpu-capped`, the dashboard also pools capped runs that would otherwise
  be excluded by the 15 % line and marks them with a warning and the deepest fall.
- Phones of a shared lab (2026-12-23): the page of `./bench page` counts every capped CPU
  run of a phone whose device name carries its lab unit (`(DDP <unit>)`,
  `render_leaderboard.on_lab_phone`). In all 963 marked Galaxy S26 lab runs on record on
  27 December 2026, the CPU clock ceiling started at least 28 % below its maximum. The dashboard
  and the leaderboard keep the line.
- In the comparison tables of `./bench page`, ※ beside a number refers to a note below the table. If the CPU clock limit
  fell more than 15 % from its starting level in a counted launch (`render_leaderboard._ceiling_fell`), the note names
  the model, runtime and largest fall. The accelerator arms above are exempt. When most rows of a table with several
  rows have such a number, one sentence names the exceptions. The fall changes neither colours nor order. A limit
  already low at the start has its own note and can prevent an order. The folded runs give the clock readings in words.
- Charging is not stopped to avoid the cap: the weekly job is unattended and a session
  outlasts the battery. A CPU arm's cell subject to the 15 % line whose every run is capped
  past it keeps its note, and has no order, until a session gives it a run that counts. The GPU
  clock is not readable from the shell on the Pixel 8a (devfreq is permission-denied); a GPU
  arm is judged on the CPUs its process may run on, like every arm, and pools as the
  accelerator arms do (above).

## 14. A run that ended badly is not a measurement  <!-- slug: run-ended-rule -->

An engine can print rates and then crash, run other token counts than the cell asks for, or run
on another device. Such a run used to be kept out of a number only where its reader knew that one
sign: the flag was in the record, and `render_leaderboard.arm_row` did not read it.

- The runners keep the record and write what they saw into `conditions.protocolFlags`. `scripts/run_flags.py` is the one table
  of these flags. Each either **ends the run** (an exit other than 0, a timeout, wrong token counts, a missing or cut report,
  another context, another device, a reply that fails the text check) or **tells something** about a run that counts
  (`cpu-capped`, `cpu-capped-at-start`, `end-state-unavailable`, `left-to-cool`, `login-while-running`,
  `engine-part-of-another-build`; for the caps §13 decides).
- llama.cpp picks the library for the phone's CPU as it starts. A run that loaded the one of another build keeps its number,
  with that reason beside it, in no order (`engine-part-of-another-build`). So does a run of a newer release beside the pinned
  one when nothing says whose library computed.
- Runners that write no flag say it in another field, and the table reads that as a flag too:
  `conditions.exitCode`, or `metrics.exitCode` in the image and speech tasks (`engine-exit-<n>`), the apps'
  `metrics.stopReason` other than `stop` and
  `length` (`stop-<reason>`), a record's `status` (`status-failed`), an endurance session's
  `status` (`endurance-<status>`), and token counts other than a `native-benchmark-<P>x<D>` task
  names (`prompt-token-count-mismatch`, `decode-token-count-mismatch`).
- On Windows a launch counts, with all its passes, also when somebody logged into the PC over SSH while it ran
  (`login-while-running`), and the number says so: "somebody logged into the PC during 1 of these 4 launches"
  (`render_leaderboard.login_note`). A login starts programs of its own for some seconds. The number keeps its order, unless the
  cores that other programs kept busy beside the launch are too many for it (16.7, no. 5). The job reads the logins from
  Windows' own OpenSSH log after each launch (`conditions.sshConnections`); where that log is missing the record says nothing of
  them. Until 24 December 2026 such a launch was in no number where another launch counted.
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
  and posts the session on its other runs, and its ledger reason, `SESSION.json`, the session check's
  notes and the post's ledger note name the flag and the record, a lab phone's session included. An
  anchor left with too few runs is still not admitted, and the reason names the flag.
  `build_summary.py` prints it too.
- One flag names an error of the harness that was found later: `prompt-clock-early`. Until
  2026-12-05 22:27 UTC (commit fffa0d85e) the Mac and iPhone app stopped llama.cpp's prompt clock
  before the GPU had finished the prompt, in every task but `native-benchmark-*` (builds b8999 to
  b12359). The prompt rate of such a run is several times too high and is in no number; its decode
  rate is a few percent too low and counts. The summary adds the flag to the run's
  `harness_stamp`, so no series is compared across the fix.
- Such a flag never empties a published row by itself. When a row that has a number would have none
  only because the table does not know a flag, the session check holds the session (`unknown-flag`):
  nothing of it is committed or published until the flag has a line in the table.
- `scripts/test_run_flags.py` collects the flags, the stop reasons and the statuses from the code of
  the runners and fails on one without a line in the table.

## 15. A `native-benchmark` rate is one pass with one whole pass before it, never a mean of later passes  <!-- slug: same-pass-rule -->

Since 2026-12-23, for `native-benchmark-<P>x<D>` on Android and Windows. It says which repetition of llama-bench is the pass
that §16.1 asks for. A phone lowers its CPU clock ceiling while an engine runs, so repetitions in one process are taken in
different states of the phone: on the Galaxy S26 the five prompt repetitions of one llama-bench launch read 154.4, 95.2, 54.2,
57.9 and 108.1 tok/s (Qwen3.5 0.8B, CPU). Until then a llama-bench record held their mean, and a warm LiteRT-LM record one
pass, its second.

- What counts on a phone. llama-bench warms up with the whole prompt, so the prompt launch counts its first repetition (`-r 1`).
  For the generation it warms up with one token only, so the generation launch counts its second (`-r 2`): the first is
  the whole pass before it. LiteRT-LM with `regime=warm`: iteration 2 of 2. One pass per run counts, and a cell is the
  median of its runs. Since 23 December 2026 the Android runner stops at the counted repetition.
  Earlier runs with the default of five repetitions per phase still contribute the same two positions where logged.
- On the Mac, Linux and Windows the number of a launch is the middle one of its passes 2 to 4, for every engine that makes that
  many. llama-bench's passes 2 to 4 are its prompt repetitions 1 to 3 and its reply repetitions 2 to 4, so there the middle one
  of these three counts (`parsers.LLAMA_BENCH_MIDDLE_OF`), and the Windows runner asks for five of each. One repetition alone
  says too much about which one it is: in the 15 launches of llama.cpp's CUDA build on the Windows laptop (2026-12-23, five
  models, five repetitions each) the one that counted until then lay more than 5 % away from the middle of the ones after it in
  8 launches for the prompt and in 6 for the reply. A launch that made fewer repetitions keeps the one that a phone's launch
  counts, its cell says `(one repetition only)`, and it never pools with the others. LiteRT-LM's `--benchmark` rows of two
  iterations keep their second.
- What the engine has done in that process just before the counted pass (on a computer: before the first of the three):

  | | before the prompt is timed | before the generation is timed |
  |---|---|---|
  | LiteRT-LM, `regime=warm` | one iteration: P tokens in, D out | that, and this iteration's P tokens in |
  | LiteRT-LM, cold (no `regime=`) | nothing | this iteration's P tokens in |
  | llama-bench, two launches | the warm-up: P tokens in | one token out, P tokens in (`-d P`), the first repetition: D out |
  | llama-bench, one launch (records without `+llama-bench-d<P>`) | the warm-up: P tokens in | six prompts of P tokens, one token out, the first repetition: D out; the generation starts on an empty context |

  This is as near as llama-bench can come, and it is not equal: before its counted prompt LiteRT-LM has also generated D
  tokens, and before its counted generation it has read one more prompt of P tokens, where llama-bench puts the context of a
  later repetition back from memory. A cold LiteRT-LM row has nothing before its prompt and is not in the same state as a
  llama-bench row.
- In seconds from the start of the launch to the counted pass, the model load included (P 1024, D 256; medians of three
  runs; the launch's elapsed time less its timed passes from the counted one on, for both engines):

  | CPU | prompt: LiteRT-LM warm | llama-bench, 1st | generation: LiteRT-LM warm | llama-bench, 2nd | (1st) |
  |---|---|---|---|---|---|
  | Galaxy S26, Qwen3.5 0.8B (2026-12-23) | 10.0 | 6.6 | 11.6 | 11.0 | (6.5) |
  | Galaxy S26, LFM3 1.7B (2026-12-23) | 12.2 | 10.7 | 15.5 | 18.1 | (10.2) |

  For generation the second repetition is nearer in both cases.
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
  with `(mean of repetitions)`, `(first repetition only)` or `(one repetition only)`, and the regression watch does not compare it with the others.
- The CPU cap of a run (cpu-cap-rule) is read over the whole launch: on a record of five repetitions the fall it states
  can lie after the counted one.
- The spread gate (`scripts/cell_gate.py`) reads decode rates. Android CPU cells and counted text passes skip the 5 % spread
  test. With at least two eligible rates, they trigger `COLLAPSE` if the minimum is under half the median or the median is
  under half the maximum. The runner retries a flagged cell once when retries are enabled. On Android a cell that reads less than half of what it read in its last weekly session, on
  the same phone and with the same version, runs again once too (`LEVEL`).
- Not under this rule: the Mac and iPhone rows (§16.1: passes 2 to 4 of one launch on one loaded engine, for every runtime of
  the app). LiteRT-LM does so since 2026-12-23 (harness stamp `+litert-one-engine`): the app loads the model once with the
  forced token counts and opens a new conversation for each pass, which starts from an empty context. Its rows without that
  stamp called LiteRT-LM's `benchmark()`, which builds a new engine in every call. They keep their numbers, and the two ways
  never share a median (`render_leaderboard.latest_session`).
  - LiteRT-LM's Swift package keeps the method for this internal (`Engine.initializeForBenchmark`), so our copy of the package
    makes it public (`ios/BenchmarkApp/patches/litert-lm-swift-engine-benchmark-public.patch`), and it adds each turn's counters
    to `BenchmarkInfo`. The engine itself is the released binary. Every such record says what was changed
    (`conditions.enginePackage`) and names the binary with its sha256 (`engineArtifact`).
  - LiteRT-LM's Python package needs no change for the same thing: a `Benchmark` keeps its engine while its `with` block is
    open.
  - How big the difference is, both ways alternating on one day (2026-12-23; these records are not in this repository): on the
    iPhone 18 Pro's GPU one engine read the prompt of Qwen3 0.6B at 7,328 tok/s, a new engine for each pass at 6,924, and both
    replied alike (189.3 and 188.7). On the Mac's GPU one engine read the prompt 2.1 to 10.4 % faster (three models), and it
    replied between 1.6 % slower and 4.6 % faster. No line of an order rests on these records (16.11).
- On Android (`matrices/native-benchmark-1024x256-v1.cells`) ONNX Runtime GenAI's row counts the iteration after the tool's own
  warm-up of the same length (`model_benchmark -w 1`). ExecuTorch's XNNPACK row also repeats the full task
  (`et_native_warm --warmup`). Both passes start at position zero on the same loaded model.
- To revert: set both entries of `parsers.LLAMA_BENCH_COUNTED_PASS` to `None` and rebuild the summary. The runners then
  leave llama-bench at its default of five, and the summary holds the mean of the repetitions a record has: the numbers of
  before for every record of five, the mean of one or two for a record made in between. The dashboards still mark each such
  number `(mean of repetitions)`, and `pair.py check` reports every llama-bench pair as `regime-mixed`, since a mean is not
  one pass; for the old behavior there too, make `bench_common.other_pass` return "". A number in place of `None` counts
  another repetition, for one phase or both.

## 16. How a number is made, and when one runtime is called faster  <!-- slug: same-state-rule -->

These ten rules hold for every runtime alike (since 2026-12-23). Under each stands what the published numbers or our
programs do not meet yet. Some of the words in quotation marks that a row has to carry are not in our tables yet. How our
tables read the rules stands in 16.11.

A *pass* is one prompt and its reply. A *launch* is one start of the program. A *session* is one unbroken series of
launches on one device. The *place of compute* is the CPU, the GPU or the NPU.

### 16.1 The first full pass never counts

A counted pass repeats what the same engine has already done once in the same process: the same task, the same text (or
the same number of forced tokens), the same number of output tokens. Nothing of the first pass is reused; the prompt
cache is off.

- Mac, iPhone, Linux and Windows: the number of a launch is the middle one of its passes 2 to 4. A single pass can miss the
  later ones.
- Android phones: one pass after the first, in each of three launches, because the phone rests before each counted pass. Of two
  passes the second one counts.
- The number of a row is the middle one of its launches' numbers (of two launches: their mean). It is never one middle over
  all passes of all launches.
- A launch that builds the engine's file cache is left out with all its passes and is replaced. For LiteRT-LM on a phone's CPU
  and GPU the launch's own log says which launch that was. On the CPU it says that the weight cache was written, or that it was
  loaded. On the GPU every part of the model looks for its stored program and says when it was read back; a part that says
  nothing more was made in this launch. The runner's mark counts only where the log says nothing, because it only means that the
  runner found no note about this file, this build of the engine and this context length on the phone. Some files have a part
  whose stored program never fits, and every launch makes it anew; such a launch counts (`engine_cache` in the summary). On the
  Mac one launch that is not recorded builds LiteRT-LM's weight cache before a row's first launch. In rows from 2026-12-20 to
  2026-12-23 every launch built it again while it loaded, before its first pass, and those launches count (§2).
- llama-bench has a fixed order of its own. Section 15 says which of its repetitions count.
- The counted pass has to be steady. A fifth pass counts in no number. It shows whether the launch was still getting faster:
  where it is more than 5 % faster than the middle of passes 2 to 4, the row says "still rising". A number that this holds back
  is never called the slower one; it may still be called the faster one (16.7, no. 5). On a phone one longer launch shows this,
  once per device, place of compute and engine version. If a later pass is more than 5 % faster there, every runtime of that
  table makes one more pass before the counted one.
- In a run made this way, a cell without a valid counted pass shows no number and says why. It never falls back to the
  first pass. An older row keeps its number until it is measured again, with a mark that names what ran before it (16.11).

Every runtime can do this, and it does not matter where an engine puts its one-time work: while loading, in the first
pass, or in a warm-up of its own.

Not yet, these rows are measured the older way:

- Text rows on Android whose records name no counted pass (`conditions.countedPass`): the only or first pass counts, for every
  runtime. `llama-cli` has run two tokens before it, LiteRT-LM on an NPU each graph of its file once, the others nothing. New
  rows of ExecuTorch on a phone's GPU are still measured so.
- Text tasks on Windows: a row whose launches made fewer than four passes counts the first one (§2). So does every row from
  before 2026-12-23, where llama.cpp has run two tokens before it, and a new one without `--passes`: the runner's default is
  two.
- `native-benchmark` on Android: older ExecuTorch records and LiteRT-LM rows without `regime=warm` are first passes.
- LiteRT-LM's `native-benchmark` rows on the Mac and the iPhones without the stamp `+litert-one-engine` built a new engine for
  every pass (§15).
- On the Mac, ExecuTorch's program is started for every run and counts its second pass. A program that makes all passes in one
  launch is there, and `environment.lock.json` does not name it yet (`scripts/executorch_mac.py`). LiteRT-LM's 2K text on the
  Mac counts the second pass of eight launches.
- LiteRT-LM's older text rows on the iPhones: the engine wrote on, untimed, after the counted tokens, and the next pass
  began at once.
- Some cells have one or two counted passes, not three.
- No longer launch has checked yet that the counted pass is steady on the Android phones.

### 16.2 Engine warm, phone cool, and both sides from the same start

- On a phone's CPU the phone rests for 120 s before each counted pass, while the engine stays loaded. Without
  that rest the distance between two engines changes, and the heat state does not show it: on the iPhone 18 Pro (Qwen3 0.6B, 1K
  text, 2026-12-23; these records are not in this repository) LiteRT-LM replied 1.9 % slower and ONNX Runtime 4.7 %, while the
  phone still said "nominal". GPUs, NPUs, Windows, Linux and the Mac get no such rest, unless their passes show a falling clock.
  This is about a rest to cool down. In “Short question” and “Long text” older runs on an iPhone, and many on a Mac, also waited at least 0.2 seconds between two replies ([measurement.md](measurement.md)).
- The 1,024 / 256 task normally has no rest inside a launch, because llama-bench cannot rest between its repetitions.
  Each launch starts after the phone's rest, and every runtime counts the pass right after one full pass.
  On the Galaxy S26's CPU that pass was slower than the one before it, for both engines: by the median its reply had 0.89
  times the speed for LiteRT-LM (86 launches) and 0.91 times for llama.cpp (54 launches).
  On Android `BENCH_WARM_REST` sets a rest before the second iteration (normally zero). Some iPhone lists also asked
  for a rest (below).
  A row with a rest never stands in one order with a row without it.
- Before a launch on the CPU of our own phones we wait until the clock ceilings of the small and the big cores are back at 95 %
  or more of the hardware's maximum, for at most 20 minutes. After that the launch runs all the same, and its number stands
  without an order. Before a launch on the GPU or the NPU it is 5 minutes at most, for the whole of the maximum (§13). On an
  iPhone no program can read a ceiling; there a launch waits for the heat state "nominal".
- We ask for no start temperature: nobody waits for a cool battery before using a phone. A number of a phone that was left to
  cool first stands only where no other session of that release and file has one, with the words "the phone was left to cool
  before the start" (`left-to-cool`, §14). It has an order only with another number that waited too, and a runtime is not held
  against its own past across such a wait. Where every launch of every engine of a list waited, two runtimes or more, their
  numbers take their rows like those of any other set of runs.
- On Android phones the runner records the battery's temperature when a launch starts (`conditions.batteryTemperatureInitialC`).
  The first records with it are from 20 September 2026, and about half of all Android records have it. No iPhone record has one.
  A comparison on an Android phone's CPU takes this into account. Where the side that is behind started 3 °C or more warmer, by
  the middle one of each side's launches, what 9 of 10 rows on that phone lost at most by such a start is first taken off the
  lead (`devices/warm-start.tsv`), and a side is called faster only if enough is left. On a phone without that count there is no
  order then. Where the launches of one side began as far apart from each other as the two sides did, nothing is taken off: the
  middle ones say too little.
  - Launches of one and the same row, inside one set of runs, gave this line. The warmer one was typically more than 10 % worse
    from 4 °C on a Galaxy S26 (prompt and first token). The CPU rule uses 3 °C for every phone. On GPUs there
    is no such line. Where a record does not say how warm the phone was, an order inside one set of runs stands as it is, and
    such orders are counted apart. An order between two sets of runs then asks for a larger lead (16.7, no. 6).
- A phone in a device lab is another phone. The Galaxy S26 units we use there run an older system and GPU driver and start with
  lowered CPU ceilings (72 % for the big cores). On the GPU they read prompts at 0.84 of our own phone's speed and reply at 0.92
  (LiteRT-LM, the 1K text, the middle of 20 like pairs). So a lab number is marked, and it never stands in one order or one
  median with a number of our own phone. Where the ceiling was lowered from the start, the number stays with words such as "the
  lab's phone started with its big cores' clock ceiling at 66 to 72 % of the maximum" (§13).
- Other work beside a launch, on the Mac, Linux and Windows. From half a core on beside a CPU row (2.5 where the whole Mac is read), from one core on beside
  a GPU or NPU row (`devices/other-programs.tsv`), the number stays with the words "other programs ran beside a launch". What
  that does to an order stands in 16.7, no. 5. Our tables and the weekly page say it beside the number, also where it stands
  alone (`beside_mark`).
  On Linux `./bench compare --now` starts at once and records the load, busy cores and whether the machine was quiet
  (`quietHost`). Otherwise other programs may take at most 10 % of the engine's cores at launch. On a quiet machine with
  eight cores they took 2 to 6 %, up to half a core. Where it looks for an order it first waits up to five minutes for less than
  half a core. The weekly runs on Linux wait for three readings at or below half a core.
- Sometimes something else took the computer during a session, and the records of its launches do not show it. Such a session is
  named in `devices/disturbed-runs.tsv`, with the place of compute and the reason. Its numbers of that place stay and say so,
  and they have no order until they are measured again.
- On the Mac's CPU a row measured since the evening of 22 December 2026 has no order unless its record says how busy the whole
  machine was. Without that reading the number stays and says the load is not known. With it, the order reads the time of
  all processors less the engine's own, over the pass or the launch (`beside_host_cores` in the summary, also
  `beside_cores` with `whole machine` in `beside_read`). Two sets with different readings say nothing about which was busier
  or whether a version changed the speed.
- A run with the system's Low Power Mode on is in no number (`low-power-mode`, §14): the mode holds the processors down.
- A Windows launch counts also when somebody logged in over the network while it ran, and the number says so (§14). A login
  starts programs of its own for some seconds. What they cost is read like any other work beside a launch.
- On a phone every launch must start at "nominal" for an order on the CPU, GPU or NPU. A missing state on Android leaves
  the order alone. If a counted run starts hot, the report gives no order, says why and exits with 2. An iPhone is hot at
  serious or critical, Android at severe or higher. An unknown state counts as hot. Heat that comes during a launch is the
  engine's own work, and its user gets exactly that speed: the order stands, and its line names the heat at the end. An
  iPhone run that started with less than 20 % of the battery has no order either.
  The number says "battery at the start: 15 %". The app stores the level at the
  end of the run and how far it fell, and the start is their sum.
- A device can slow down within a launch. Where a counted pass reads below 0.9 of the pass right before it (the middle one of
  the launches), nobody knows which of the two speeds the runtime has. The prompt speed, the reply speed and the first token are
  each read by themselves, on every place of compute; a first token has to come more than 10 ms later besides. The number stays,
  and the row says that the device slowed down. An order has to hold for the best pass of each launch and for the last counted
  pass of each (`bench_common.slowed_down`). Where it does not, there is none. llama-bench's repetitions are the passes of its
  launch.
- On Linux, if the counted runs of every start are each slower than the one before and the last is at least 3 % slower than the first of them,
  the report names the slowdown and keeps an order only if it holds for both the fastest and the last runs.
- How far the ceiling falls during a launch is recorded and shown. It is not a condition: the engine's own work makes it fall,
  and its user gets exactly that speed. The older line of 15 % (§13) stays only for launches whose start was not recorded or was
  lowered.

Not yet:

- On Android a text row whose records name no counted pass had no rest (16.1), and LiteRT-LM before v0.21.0 cannot rest between two
  passes. On the iPhones a list can ask for a rest in the text tasks since 2026-12-23 (`cool-wait=`, §9). No text row of our
  lists asks for one yet.
- 21 of our 40 iPhone lists with 1,024 / 256 rows let them rest before each pass, for 15 to 240 s.
- On the Mac's GPU and Neural Engine and in older CPU runs, only some launches have a log of other programs with one
  line a second (`devices/beside-counted.tsv`, and `beside-counted.tsv` in a set's own folder, which
  `scripts/beside_log.py` writes when the runs are posted). There the order reads the average over the counted passes (`beside_cores` in the
  summary; `beside_read` says from what). For the seconds that the log misses, the larger of that average and the look just
  before the launch counts. The log has to have at least three seconds, and half of the time. Counted passes of less than three
  seconds are read from up to two seconds before them on. A program below a fifth of a core is not in the log, nor is one that
  lived for a moment only. So the number can be far too low. How long the GPU worked for other programs
  (`beside_gpu_pct`) counts in 16.7, no. 5. An empty column means that nobody measured it.
- Without either reading a launch on a computer has one look. On the Mac and on Linux it is just before the launch. On Windows it is the
  second before and the second after it; the counters over the whole launch hold the engine's own work too. Such a look can miss
  a program that started later, and it can name one that had ended. So the words say when a number is from a look. On Linux the
  runner also reads in every run what other programs took of the engine's cores, and repeats a round in which it was more than
  10 %. A launch without a look on record takes nothing away. A phone's launch has none.
- No table says beside a number that the device slowed down. The answer about an order says it, and `row_notes` has the words.

### 16.3 The first pass is kept, under names of its own

- **Start to first word:** from the start of the program to the first visible word of the first pass, by the wall clock.
  Loading is inside it.
- **Cold prompt** and **cold reply:** the two speeds of the first pass in a new process.
- The time to the first token without loading is neither of these, and it is never called by these names.

Order, color and headline come from the counted pass alone.

Not yet: only the runners for Windows (`startToFirstTextFromLogMS`) and Android (`startToFirstWordMS`) record "start to first
word", and no table shows it. A text row on Android whose records name no counted pass still heads its cell with the first pass
(16.1).

### 16.4 One clock for the prompt, one for the reply

**Prompt speed** is the number of prompt tokens divided by the time from the start of the prompt pass to the first output
token. **Reply speed** is the number of reply steps after the first token divided by the time of those steps. Prompt,
first step and reply of a cell come from one pass.

- Every runtime's prompt speed comes from its engine's own clock. The other runtimes' clocks stop at the first output token, or
  one pick of a token before it, on every device where we compare them. LiteRT-LM's stops one step earlier: it feeds the last
  prompt token with the first reply step. That first step, from the same pass, is added, as far as it lies in the reply's clock.
  What the engine does between its two clocks, such as a copy of the model's state for a later message, is no reading of the
  prompt: the time to the first token holds it, the prompt speed does not. Where the pass has none on record, the number is an
  estimate: we add the median first step of runs that match in device, model file, engine version, task and state (on Windows in
  the program and the cache setting too), or the next best on record. What other runs took does not bound this one. So the speed
  may be anything up to the reported rate, unless the run's own clock says how long its step was at most.
  An order has to hold over the whole span: LiteRT-LM is behind where even the reported rate is, and it is ahead only where
  such a bound leaves it ahead.
- A table prints the prompt speed by this clock, for a first pass too: its first step holds the one-time work of a new process.
  An older first pass on Windows keeps the number of LiteRT-LM, whose prompt clock holds the start of the program there.
- The timers of llama-bench, ONNX Runtime and ExecuTorch's Gemma 4 program stop when the scores of the last prompt token are
  ready. Nothing is added: what is missing is the pick of one token, far less than a millisecond.
- llama-bench times prompt and reply in two separate runs.
- For text on Android and in the Windows matrix, `llama-server` reports `prompt_ms` as `firstTokenLatencyMS`.
  It times the prompt through the first pick. Delivery to the client is outside that time. The older `llama-cli`
  and the Android and Windows `llama-bench` records lack the field.
  The Windows matrix keeps the server's empty warm-up at load. The separate PC comparison and Linux runs
  pass `--no-warmup`. The empty run is separate from the numbered passes.
- The time to the first token is counted from the moment the question is handed over, with the model loaded and after the rest
  (16.2). Whatever a phone needs to wake up is in it, for every runtime alike. On Android that includes what an engine does
  before its own clock starts (`measurement.md`, "One start on Android").
- Two programs that each time themselves have one clock only when `measurement.md` names the same start and the same end for
  both timers. Only the newest reading’s clock enters the median. A package’s prompt time without the start of the call
  (older `mlx-lm` text runs) has no first-text order, even through an older session.
  ExecuTorch's and ONNX Runtime's first tokens on the Mac have not, so they have no order.
- With LiteRT-LM v0.21.0 the first text appears about two reply steps after the reply starts: the first step reads the prompt's
  last token, and the runtime shows each piece of text only when the next token is ready. Qwen3 starts with a hidden think tag,
  so there it is about four. A user waits for these steps too, so the time to the first text holds them, and so does the prompt
  speed that is made from this time. This is counted for plain decoding, on a Mac and an iPhone. Not yet: the three Gemma 4
  files whose names end in `-it-gpu` have not been counted.
- In our Mac and iPhone app the first text of LiteRT-LM can come so late that it says nothing about the first token. It is left
  out when 50 or more tokens were held back, when it comes more than 50 mean steps after the prompt in a later pass, or more
  than a minute after it. Every other record lies far below these three lines (2,928 records up to 2026-12-23).
  The last two lines also hold on a Mac for a program that we time to its first text. mlx-vlm shows a reply of Gemma 4 word by
  word, and Japanese has no spaces: there the text came with the last token.
- Our Mac and iPhone app has a second clock for the prompt. Where the two clocks do not fit together in half of the runs or
  more, the number has no order.
  - In an engine's own benchmark the second clock is the time of the whole call (`wallSeconds`). The engine's prompt time and
    reply time have to add up to it, to a tenth of the time asked about plus 0.02 s. What the call spent before its request is
    taken off first; for Core AI that is a pause of 0.05 s that our app makes, also where the record does not say it
    (`CORE_AI_PAUSE`). LiteRT-LM is asked only where all passes ran on one engine, because the call of the older program also
    made its engine.
  - In a text task it is the time to the first text. That may be twice the engine's prompt time plus 20 steps of its reply and
    0.02 s at most. The side with the higher prompt speed also has to be ahead with its first text by more than 5 %.
  - `./bench compare` on Linux and Windows times every run too (`conditions.runSeconds`). There the engine's prompt time and
    reply time have to add up to that time, within the same limits as in an engine's own benchmark.
  - In December 2026 the first two limits refused none of 111 stored numbers of the benchmark and none of 559 of the long texts.
  - No clock shows a prompt that the engine kept from an earlier run and did not read again: it truly takes that little time.
- `measurement.md` names the line of source where each engine's prompt timer stops ("One clock for a comparison").

Not yet:

- LiteRT-LM's time to the first token is measured where the first step of the pass is on record: the prompt's time and that
  step. That is so on Android and on Windows since v0.21.0. In every older version and in the forced runs on the Mac and the
  iPhones nobody timed that step. There it is chosen in the same way as for the prompt speed beside it, and the number is
  called an estimate. For an order we compare what is sure: it took no less than the prompt, and
  no more than the run's own clock allows, where a run has one. So LiteRT-LM is behind where even its prompt alone takes longer,
  and it is ahead only where such a bound leaves it ahead. Where only an average reply step is known, the page prints the sure
  end alone, "N ms or more", and the calculated number in the note.
- An average reply step nearly always gives a time that is too short. The Mac and the iPhones have no run yet that an estimate
  could be checked with.
- LiteRT-LM's reply speeds hold the first step, with the one-time work of a new process in it. One token more than steps is
  counted in the text tasks of llama.cpp, MLX and Core AI in our Mac and iPhone app, in MLX's 1,024 / 256 rows, in LiteRT-LM's
  Mac and iPhone rows up to v0.19.0, in llama.cpp's 2K text on the Galaxy S26, and by ExecuTorch's Gemma 4 program on the
  phones: 0.4 to 0.8 % too high. The summary has a column that divides every runtime's reply in the same way (`reply_tps`). The
  tables and orders of the Mac and the iPhones read it; those of Android and Windows still show `decode_tps`. llama.cpp up to
  b12359 stays as it was on the Mac and the iPhones: its reply clock starts before the first token there.
- On the Mac, ONNX Runtime, ExecuTorch and LiteRT-LM on the NPU read the first token on other clocks than the runtimes in
  our app.

### 16.5 The same work

The same text or the same number of forced tokens. The same number of output tokens; one more or less is allowed, because some
engines report the steps after the first token. The same context length, as the engine allocated it: 2,048 tokens for the short
chat, the 1K text and the 1,024 / 256 task, and the task's own size above that. llama-bench makes its context from the token
counts. What counts is the length that a file is built for, not the length that was asked for: a LiteRT-LM file built for 4,096
tokens reserves 4,096, and a longer reserve made this engine slower in v0.16.0; for v0.21.0 that is not settled. Where the other
engine is as fast with the longer length, measured or by its design, both did the same work: the order stands, with the words
"compared at a context of N tokens". Where the side with the shorter length is ahead, a longer one might cost it as many times
as the two lengths differ (2,048 beside 4,096: two times), on a CPU 1.4 times that (`LENGTH_COST`). Where that cost was measured
for one of the two engines, the measured cost and a tenth more counts in its place, if it is smaller (`LENGTH_ROOM`). The order
has to hold after that. Where the side with the longer length is ahead, it keeps its order if a longer length is known to make
one of the two engines no faster; a measured gain is taken off. If nobody knows that for either engine, there is no order, and
the reason names the run that would tell. This is the same for every runtime. Two kinds of engine differ:

- An engine whose cache grows with the text (MLX, and Core AI on the GPU) holds the same context in its maker's way. Such a pair
  can have an order.
- Where the file fixes the size, as files for an NPU do (1,024 tokens on the Galaxy S26, 4,096 on the Mac and the Windows
  laptop), the size belongs to the file. An order speaks at most of "each runtime's own file" (16.7).

Equal lengths can use different numbers of bits per cached key or value. llama.cpp keeps its default of 16-bit floats,
MLX uses the types of the keys and values the model produces. A LiteRT-LM file declares the type: 8-bit integers in
`gemma-4-E2B-it.litertlm` and `gemma-4-E4B-it.litertlm`, floats in the other files that have been read (`kv_types` in
`models/litertlm-context.json`). The `-gpu` files of Gemma 4 have not been read. How many bits a GPU stores for them is not recorded.

The length of a LiteRT-LM file is read from the file (`models/litertlm-context.json`), and `context_note` has the words for its
row: "asked for a context of 2,048 tokens, runs with 4,096: its file is built for that length". What a longer length costs the
other engine stands in `devices/reserved-context.json`, each line measured or read in the engine's source. The same three cases
hold for a file whose length is not known; its row says `not on record`:

- **As fast.** The order stands. MLX (both packages) and Core AI on the GPU are as fast by design: their cache grows with the
  text. This section says it for all their rows. For the others the order says so: llama.cpp for the prompt and the reply, and
  for the first token on Android, Linux and Windows; ONNX Runtime on the CPU for the prompt and the reply. Measured besides,
  with llama.cpp's build b8999: its prompt and its reply on the M4 Max's GPU and on the Galaxy S26's CPU.
- **Slower by a measured amount.** The order has to hold after it. So it is for LiteRT-LM on the CPU and the GPU (measured on
  the M4 Max, the iPhone 18 Pro and the Galaxy S26), and for llama.cpp's first token in our app on the Mac's GPU.
- **Not known.** The ratio of the two lengths is taken off the side with the shorter one, as said above. So it is for
  llama.cpp's first token in our iPhone app, for ONNX Runtime's reply on a GPU and for its first token on the iPhone's CPU:
  their code says that a longer length costs something, and nobody has measured how much. An engine, a place or a number that is
  in no line of that file is not known either, for example LiteRT-LM on Windows and on Linux. A measured cost counts only where
  the two lengths lie no further apart than in the measurement.

No prompt cache, and no copies of the state saved for one (llama.cpp: `--ctx-checkpoints 0`): they only serve a later
prompt, and making them cuts the prompt into steps.

Every runtime sends the model's own chat template, with nothing said about thinking. Where one runtime cannot send that text
(`llama-cli` turns thinking on by itself), every runtime of that model gets one explicit setting: the one that the model follows
by itself when nothing is said. In the rows with and without a helper model every program is told not to think, where the
template has a switch for it: 256 tokens of thoughts would be one kind of text for all six questions.
Two prompts may differ by two tokens or by 1 %, whichever is more, for example by a line break
of the template, and the row then names both counts. Beyond that the difference in length is an open question with a size (16.7,
no. 6). In the first token and the reply, the side that read the longer prompt and is ahead keeps its order: it had more to do.
The side with the shorter prompt keeps it only when the gap is larger than the missing tokens can explain: for the first token
the ratio of the two lengths, rounded up to a whole number, because an engine can read a prompt in steps of one length, and 9 %
more; for the reply the largest loss that we measured. For each 100 tokens more that is 2.3 % on the Android GPUs, 23.1 % on
their CPUs, 2.6 % and 5.8 % on the Mac's GPU and CPU, 8.8 % and 12.5 % on the iPhones'. A prompt speed is the other way round.
It can grow with the length of the prompt, by the ratio of the two lengths at most, so there the side with the longer prompt
needs the larger gap. The speed of the side with the shorter one is read 9 % lower, as it might be with more to read. That holds
for one wording whose two prompts are fewer than 100 tokens apart. LiteRT-LM and Core AI have files with graphs for several
prompt lengths, so nobody knows how much longer a longer prompt takes there; with the shorter prompt they are never called
faster in the first token. The same holds for ONNX Runtime on a CPU, there in the prompt speed too: its prompt time grew up to
14 times more than the prompt. Where we have no figure for the loss (Windows, Linux, every NPU), the side with the shorter
prompt is never called faster in the reply. Two different texts, prompts that lie further apart, or a side without a token count
on record, have no order. The two versions of the 1K text count as one text.

The short chat stays at 2,048 tokens of context also where an engine reads its whole reserved context at every reply step, as
LiteRT-LM does on a CPU. The row then says so.

In the text tasks we ask for temperature 0 where a program needs a value from us (llama.cpp, MLX, Core AI, ExecuTorch, ONNX
Runtime), because we check the answers by comparing texts. Where the run sets a temperature above 0 against the
task, the number says, for example, "tokens drawn at temperature 0.8" and has no order. Only the endurance chat draws
them in every run ([endurance.md](endurance.md)). A setting from the model file comes under 16.8.

Every runtime decodes plainly: the model itself makes one token per step. Every row of the tables in this
repository that has a stored record decodes one token at a time, with one exception where this is not known: Core AI 0.2.0 on
the iPhone 17 Pro. That version has no public release tag, and we ran it with a change of our own. A number without a record is
not checked for this. Not yet: the row has not been measured again on a released Core AI. On the phones and on Windows LiteRT-LM
and llama.cpp are told to guess no tokens, and so is llama.cpp on Linux. The records say it (`conditions.speculativeDecoding` is
`false`). Our Mac and iPhone app writes it down only in rows measured with and without such a model. Some files bring a small helper model that guesses the next tokens
(Gemma 4 for LiteRT-LM, for example, whose maker recommends it on GPUs), and other engines can load one. A row with such a
helper stands under a name of its own, in the table of rows with and without a helper. It is never ranked with the rows without one.

A reply that goes round in circles or leaves the question is not the same work. Section 12 says what happens to its number.

A reply that ended by itself before the limit, for example after 93 of 256 tokens, keeps its order, and the row says after how
many tokens it ended. Where the faster side has the shorter reply, its lead in the reply speed has to be more than 10 %: a step
gets slower as the context fills, and a short reply ends before that. A reply of fewer than 32 tokens is too short for a speed.

Right answers are counted on one machine. The same file and engine gave other letters to some questions on two Linux
machines, so two counts stand beside each other only when machine, build and questions are the same.

Not yet:

- llama.cpp's rows of Gemma 4, Qwen3.5 and LFM3 on Linux still read the prompt in extra steps, because copies of the state are
  made. So do those on Android whose records name no counted pass, and those on Windows from before 2026-12-23.
- At 1,024 / 256 on Android, llama.cpp's reply starts from an empty context in the older rows (those whose harness stamp has no
  `+llama-bench-d`).
- Context of the short chat. Android, rows whose records name no counted pass: 4,096 for LiteRT-LM (it was asked for none) and
  llama.cpp; the others have 2,048 (`SHORT_CHAT_CONTEXT`). Mac and iPhones, rows from before 2026-12-23: 672 for LiteRT-LM, 768
  for llama.cpp (§1).
- On the Mac and the iPhones thinking is still set by the family of the model (§1), not by what the model does when nothing is
  said. Qwen3.5 and Ornith 1.5 are told "off" there in every runtime, although Qwen3.5 4B and 9B and Ornith think by themselves.
  In our older rows it is so on every device.
- A reply that ended before its limit has no order of its reply speed, not even beside one that is as short. Nor have two
  replies that are more than one token apart, however long they are.
- The answer of `scripts/compare.py` names both counts where two prompts differ. No table does.
- No row says yet that an engine reads its whole reserved context at every step.
- For about 800 of the LiteRT-LM runs in the summary (2026-12-23) nobody can say which length their file was built for.
- Some rows of the 1K text stand on the wording from before 2026-10-19, which is 17 tokens shorter.
- llama.cpp's Gemma 4 thinks in rows from before 2026-10-19 that are still shown: the 2K texts on the Galaxy S26, and the
  1K text on its GPU and NPU. LiteRT-LM's does not.
- Older short chats of LiteRT-LM on the Android phones ran past 128 tokens, because its plain program had no limit from
  v0.16.0 to v0.19.0. Two older short chats on the iPhone 17 Pro wrote 492 and 652.
- Some replies end early, for example Gemma 4 on the 2K text, and Gemma 4 E4B with Core AI on the iPhone 18 Pro after 58 of 256
  tokens.
- In LiteRT-LM's text rows on the Mac and the iPhones without the stamp `+litert-file-sampler` or `+litert-top1`, our app set the
  sampler (top-k 40 at temperature 0; §1).

### 16.6 Comparing a short chat

The page colors the numbers using the short chat lines in [widths.tsv](widths.tsv).
On the CPU of a published Android phone the widths are 5 % for replies, 80 % for prompts and 40 % for the first token.

A short chat has about 20 prompt tokens. With most model files LiteRT-LM fills a step of 128 tokens, so 2 tokens take
as long as 100, and a single reply step can take half the prompt's time. Below 128 tokens, the prompt speed alone cannot
prove one runtime faster. An order then says "too few prompt tokens for a speed". The first token can still give an order.

For the published records of Android CPUs the short-chat widths correspond to ratios of 1.80 for prompt speed
and 1.40 for time to the first token. On the Galaxy S26 GPU the ratios are 1.15 for reply speed, 1.20 for
prompt speed and 1.15 for time to the first token. The prompt width describes variation only (16.11).

### 16.7 When one runtime is called faster

We compare only rows of the same place of compute: CPU with CPU, GPU with GPU, NPU with NPU. A view that shows each runtime at
its fastest place has a name of its own, and no sentence says there that a runtime is faster. Two numbers are compared there
only when both ran on the same kind of processor, and the name of the processor stands beside every number of such a row.

One row stands for each runtime in such a view, and all numbers shown together come from that row: prompt, reply, first token,
memory and start time. The prompt speed of the GPU beside the reply speed of the CPU is a pair that nobody gets. It is the row
with the smallest sum of the whole task and the first token, in seconds. So another row than the quickest one stands there only
when it starts to speak sooner by more seconds than it finishes later. Before that, a row from our own device comes before one
from a device lab, and a file that any reader can get comes before an export of ours. A row whose reply fails the text check
never stands there. This is the same for every runtime.

One runtime is called faster only when all of these hold:

1. **One device, enough passes.** A number from one single counted pass has no order.
   - On a phone's CPU, iPhones included: one session, at least two launches for each side, alternating, and every second round
     backwards (A B C, C B A, A B C), so that no runtime always runs right after the same other one.
   - Everywhere else: one session and at least three counted passes for each side, from one launch (Mac, iPhone) or from three
     (GPUs and NPUs of Android phones, Windows). On the Mac's CPU, on Linux and on the iPhone 17 Pro it takes two launches for
     each side; the passes of one launch are never counted as launches. On the Mac's GPU an order of the prompt speeds of the 1K
     text takes two launches for each side or a gap of more than 10 %. The runtimes may follow one another. With a model that
     heats the machine (a file of 12 GB or more, or of a size nobody knows) they alternate there too. Where they did not, there
     is no order, except on a Mac's GPU. There the slower side might be up to 1.75 times better (`HEAVY_COST`), and an order has
     to hold with that. This size comes from the one case that is written down, a number 43 % below its own true value (§11).
     Its records are not in this repository.
   - The number of a row comes from the release of its engine that 16.9 names (a build that is in no release stands only where
     no release has a row), and within that release and with the same model file from the newest session with three counted
     passes (on a phone's CPU: two launches, on Windows: three); the next point says when an older one stands in its place.
     Counted means after the launches that are left out. A launch that built the engine's cache is one of those, so three
     launches of which the first one built it are two counted launches and no full session. Where every launch of a session
     built it, the number stays, in the tables and in the histories, with a note that says so. It is in no order, and it never
     takes the place of a session of the same release and file that has a launch that counts. A shorter check run never replaces
     it. A newest session whose passes were all made stays the row's, also where they failed: an older number would hide the
     failure. A phone session that compares just two versions of an engine gives way to a full weekly session of the
     same version and file. The other engines took no turns in the comparison.
   - A runner may repeat a row the same night if the launches were too far apart, began warm or failed. When the second
     attempt leaves a record, the number uses the launches of both attempts (`made_again`). On a repeated row, a launch that began hot does not
     count if another one of the row did not. Hot means the heat state "serious" or worse. On an Android phone whose clock
     ceiling was read, it means that ceiling more than 5 % down instead. The extra launches give the session no more weight.
   - Where one release has two such sessions that ran in the same way, one of them gives the number (`latest_session`). A
     session that alone waited for the phone to cool never replaces one that did not (16.2). A list of two or more runtimes
     counts like any other if every launch of every runtime waited. On a phone's CPU
     the clock comes next: a session in which the ceiling of the clock fell by more than 15 % during a launch that counts never
     stands before one in which it held (§13). One launch with the ceiling held stands before three without, for more launches
     do not give back the speed that the phone took away. The other session stays in the history. After that the
     counted launches decide, whenever the session ran: first come sessions with as many as our lists plan (three on phones,
     Windows and Linux, two on the Mac), then those with fewer launches but three counted passes or more, then the rest. Where
     two are equal and at most 36 hours apart, the session in which another runtime took turns stands, else the newer one. First
     passes and later ones never stand in for each other. A session without a pass of the kind that counts at its place gives no
     number, whatever its release; the one launch right after an install on an iPhone is such a session. The row's data name a
     newer session that does not give the number, and why (`newer_set`).
   - One file has one session for each device, place of compute and task. Neither another wording of a text nor another context
     length gives it a second one. Older sessions stay in the history and are in no order. Where the chosen session ran several
     context lengths, each of them keeps a number of its own, and the one that counts is the smallest that holds the question
     and the answer (`one_sitting`). The passes of one length never make another one full.
   - Numbers from different sessions are ordered only off a phone's CPU, only when the rows of each side come from one and the
     same build of its engine and one version of the system, and only when they lie more than 10 % apart and further apart than
     two sessions of one and the same row have done on that device, place of compute and task (`devices/sittings-differ.json`).
     With fewer than five such pairs of sessions on record there is no order between sessions, but for the case in no. 6. Where
     one side was measured again alone, and the newer numbers neither give an order nor are about the same, the newest session
     in which both ran gives the order: with the releases, the model files and the context lengths that the rows show (or
     one other length, for an engine whose three numbers move by at most 2 % between lengths: `devices/reserved-context.json`), full on
     both sides, neither of them from before a repair, and only if the newer numbers point the same way. The order says from
     which session it is. A side from before a repair of this bench (`devices/repairs.tsv`) is held to the largest difference of
     all pairs, those from before the repair too. Where the repair moved the number itself, it has no order with another
     session.
2. **The same start,** on a phone's CPU. Both clock ceilings were recorded at the start of every launch and stood at 95 %
   or more. No record, no order.
   - Lab phones start with lowered ceilings that move, and two of them can differ by up to 1.6 times on the CPU. So there both
     sides alternate inside one job on one phone, and two neighboring launches are a pair. A pair counts when both started at
     the same ceilings, within 2 points, and neither built the engine's file cache. The order inside a pair changes from pair to
     pair. At least three pairs of one session must remain, all of them must point the same way, and the middle one of their
     ratios (the faster side over the slower one) must be above 1.05.
   - On an iPhone no program can read a ceiling. There both sides start with the heat state "nominal" after the same rest, and
     that is the record.
   - Both sides run on the same cores: the same core mask of ours, or none, on both sides (`cpu_mask`). Each runs with the
     number of threads that its maker names for phones (`cpu_threads`, 16.8). Otherwise there is no order. Cores that an engine
     picks by itself are its maker's setting and take no order away: where the record of LiteRT-LM on a Pixel shows that it ran
     on others than our mask gives (`conditions.cpusAllowedList`), our mask, or a missing one, is not compared. Without that
     list the masks are compared. An engine that never picks its cores and yet ran on others than its mask gives was bound by
     somebody else, and has no order. A record whose runner names both (`conditions.cpuSetupForm`) and that lacks one of them
     has none either; an older record is not held to it.
   - All counted launches of one side ran the same build of the engine and the same file.
3. **The same state, the same clock, the same work** (16.1, 16.3, 16.4, 16.5). A token count or a context length that is not
   recorded on one side gives no order. Two rows whose engines had done different things before the counted pass have an order
   only where the lead is larger than 1.5 times the largest effect of that difference on record here, and none where nobody has
   timed that runtime both ways (`state_line`; 16.11 names the states).
4. **The bits of the weights,** part by part (body, embedding, output), decide what an order means. The label of a file is
   not enough.
   - *Same bits*: only such a pair says something about the runtimes. A file that is an older export of its model does not count
     as this kind when the same weights are known, from runs in turn, to run more than 5 % faster, in the prompt or the reply,
     in a newer export for the same engine and place of compute. Where the newer one is not published, the row says so, without
     its number.
   - *With each runtime's own file*: the bits differ, because each runtime runs the file published for it or, where nobody
     publishes one (Core AI, ExecuTorch), the file we exported with the maker's own tool. The results page lists both files and their bits in the model entry.
     The row gives the accuracy of both, or says that it was not measured. Such a pair has an order by the same six conditions, but it
     says which pair of file and runtime is faster, not which runtime. Where a reply step reads more than 1.25 times as many
     bits a weight from the one file as from the other, the order names the heavier file. 16.11 says how the two kinds are
     counted.
   - <a id="own-file-rule"></a>*Several public files of one runtime.* The results page shows one file per runtime across all sizes.
     The fastest whole task plus the first token wait wins among files that pass the
     [rule for right answers](../docs/right-answers.md#right-answers-beside-the-speeds).
     Open Other files to see the rows by size. Elsewhere each file keeps a row of its own. An order of the second kind then reads the file with the
     smallest sum of that kind, the whole task plus the first token wait, among those that any reader can get and whose replies pass the text check (§12). Where one of the two parts was
     not measured, the other part alone counts, and the row says so. It is the same for every runtime. Where that file has no
     order, no other one stands in for it. The other files say which one is read, for example "a heavier file of this model; the
     comparison reads gemma-4-e2b-it-4bit", and they keep their orders between equal bits. Between two runtimes the order stands
     also when one file has 4 bits and the other one 8, with the bits of both beside it. Two files of one runtime with two sizes
     are in no order. The size is the width of the middle weight of the body; a file that was never read has the size that its
     label or its name says, and one that says none is held against either. A file that a newer row of the same runtime and size
     has replaced is in no order at all: it had not been run on that platform for more than 7 days before that row
     (`read_files`). All these numbers stay.
     A file first measured on any device on or after 2026-12-25 that reads more than 1 % fewer bits per weight in a reply step
     than the lightest MLX file of the same model and size in the model list keeps its row but has no order until both files
     have answered the same questions with the same token limit and room, and the exact McNemar test finds no gap or favours
     the lighter file. Where MLX has no file of that size, the lightest MLX file of the model in any size counts.
     The test decides only where that MLX file has at least 60 of the shared questions right. Below that the lighter file waits. It also waits where the model is made for one other job and is not asked (`models/not-asked.tsv`). Two files whose weights all have 8 bits count as equally heavy: only the scales beside the weights
     differ. This holds even for a runtime's only file and does not apply to `./bench compare`.
   - The bits of a file stand beside its number and take no order away. Counting the scales, a weight takes
     8.01 bits in LiteRT-LM's 8-bit files, 8.25 or 8.50 in MLX's and 8.50 in llama.cpp's Q8_0. In 4-bit files it takes 4.0 to
     4.5 bits. A reply step reads every weight of the body and the output head. A mixture of experts uses only a few
     experts per step. Where their weights have several widths, the bits per step are unknown.
   - <a id="public-file-rule"></a>Any reader can get both files. Either the file can be downloaded, under the repository, the
     revision and the sha256 that we name (a repository that opens after a click on its license counts, one where a person has
     to approve each reader does not). Or it can be made from public files with public tools by a command that we give, and a
     second, separate build with that command gave the same sha256. The command names the public release of the tool, and the
     list says on which day and on what kind of computer the second build was made. The list is `models/public-files.tsv`.
     Where the table has no entry, a file also counts if a list in `matrices/` or the run itself gives the repository,
     file path, revision and matching SHA-256 for its download.
     A record without a sha256 is read as the content that its repository had under that name on its day. The number of any other
     file stays, with the words "this file is not published", and so does that of a file which the list does not know. It has no
     order and no place in a count until the file is published, or the row is measured again with a file that readers can get.
     Where the publisher calls a file a test file or says it is no replacement for the stock file, no list measures it and
     no comparison reads it. A stored number stays in its row with the words "its own page calls it a test file", without order or colour.
     This is the same for every runtime, LiteRT-LM too. `./bench compare` on your own machine asks nothing about files.
5. **A real gap.** The slowest launch of the faster side is above the fastest launch of the slower side (a side with one launch:
   its counted passes). In one session the medians must differ by more than the width for that test. For the time to the
   first token they must also differ by more than 10 ms. For texts the width is 5 % outside Android. On the published Android phones it is
   10 % on the CPU and, on the GPU and NPU, 20 % for replies and 30 % for prompts and the first token. A short chat has
   widths of its own on every device. For the first token the width on the GPU is 20 % on a Mac or an iPhone and 15 % on
   Windows. For public Android records it is 15 % on the GPU and 40 % on the CPU. The CPU of a Mac or Windows PC takes 10 %.
   On the Windows CPU the short chat widths for replies and prompts are 5 % and 10 %. Where `methodology/widths.tsv` has a
   line for the device, the code takes the width from it, so that line decides if a number here differs from it. Without a line
   it takes 5 %, and on Android phones the widths of a text named above.
   Each group of phones has its own table (see Colors of a row). Each of these distances is read at the far end of
   the span of no. 6.
   - Where a clock timed the whole call, add to the faster side's time what its own prompt and reply leave over, the
     middle of its counted calls, never less than zero. Leave out the time before the request and what the program itself
     was measured to take (`CALL_COST`). For a text reply timed both ways on both sides, the lead by the wall clocks must
     clear the same line too.
   - Where passes without a rest get slower one by one in more than half the slower side's launches, divide the lead by
     the fall. For each launch divide its fastest speed by its counted speed, then take the middle ratio. Include the first
     pass when it was fastest. A fall common to both sides cancels out. On 24 December 2026 these two checks took away
     2 of 443 orders, both of prompt speeds on Windows, both from a fall. All 319 orders that count stood.
   - Three things can hold a number back: its launches were still getting faster (16.1), other programs ran beside them (16.2),
     or a known fault holds a phone's number down.
   - A number that was still getting faster is never called the slower one, because it could have been the faster one. It may
     still be called the faster one, with the words "it was faster all the same".
   - Where other programs ran beside a row on a Mac's GPU or Neural Engine, an order takes a lead of more than 10 %, and of
     more than 16 % where two to four cores ran beside the slower row. For the prompt speed and the first token of a short chat
     it takes more than 25 % beside the slower row. Other programs slow a launch down, and they can also keep a chip's clocks
     up.
   - There, where the log has the counted passes of both rows and both are of one session, the difference counts: what ran
     beside both held back both. A difference of less than one core asks for no larger lead. A faster row with one core more
     beside it needs its 10 % too: it may owe its lead to the clocks that the other programs held up. Beyond four cores beside
     the slower row there is no order, whatever the other row had.
   - Another program on a Mac's GPU takes time from the engine there. From 1 % of the time on, the number of a GPU row is in
     no order, however large the lead is (`beside_gpu_pct`, `render_leaderboard.BESIDE_GPU_PCT`). What a small share costs,
     nobody has measured. macOS draws the screen with the GPU too. On 24 December 2026 an M4 Max showed 0.01 to 0.19 % GPU use
     over five minutes without a model running.
     These readings are not in this repository. The
     share is a lower bound because the time of a program that ended in between is lost. A record without a reading keeps
     its order.
   - On the GPU of another computer than a Mac, and beyond four cores, it is not known how much they can cost. There no lead is
     enough beside the slower row, and beside the faster one it has to be more than 10 %.
   - On a CPU only the slower row owes something, whatever ran beside the faster one. The order stands where the lead is
     larger than the usual distance and the largest loss that was ever seen with so much other work, taken together: 5 % and a
     loss of 7 % ask for 1.05 x 1.07, a lead of 12.4 %. And the slowest launch of the faster row still has to beat the fastest
     one of the slower row with that loss added. The loss goes by the machine, the engine, its number of threads, the number
     and the task (`devices/beside-cost.tsv`), and it counts from five launches on. Where no such loss is on record, the row is
     never called the slower one.
   - Newer records of a Mac's CPU say how busy the whole machine was in each pass (`whole machine` in `beside_read`). There every
     pass of the slower row is first raised by the loss at its own load that nineteen of twenty passes stayed within, or by the
     largest one where there are fewer than twenty ([how it was counted](../results/trials/2026-12-29-other-work-whole-mac-cpu/)).
     So a runtime that is measured more often gets no more room than another one. Below 2.5 cores a pass counts as it was timed,
     and where no loss is on record there is no limit. The middle of the launches, raised like this, still has to stay behind by
     the usual distance. In the comparison of the slowest launch with the fastest one a launch without a known loss counts as it
     was timed.
   - Where the load comes from a list of programs and fewer than half of a number's launches had other programs beside them,
     nobody has to know what those cost. The order
     also stands if it holds with those launches taken as infinitely fast on the slower side, and as infinitely slow on the
     faster one: the number is the middle one of its launches, and with fewer than half of them taken so it is still read from
     launches that ran alone. A launch without a reading counts among them. The lead is then the usual distance. On a CPU
     the faster side owes nothing, as above.
   - The lines for the GPU come from launches on the Mac's GPU, each read against the quiet launches of its row. Of 79 launches
     of LiteRT-LM, MLX and llama.cpp with a prompt of 1K tokens or more and one to 2.3 cores beside them, one read its prompt
     8.6 % slower. Of 15 launches of ExecuTorch and ONNX Runtime with two to four cores beside them, one replied 10.6 % slower.
     In 47 launches of the short chat a first token came up to 13.3 % later (MLX with Qwen3 0.6B, 17.0 ms in place of 15.0);
     quiet launches of the short chat lie as far apart there, up to 24 %, so this is no measured cost. In one session of 72
     launches of LiteRT-LM, MLX, llama.cpp and Core AI on the Mac's GPU on 24 December 2026 one core more of other programs
     beside a launch cost at most about half a percent of the reply speed. A cost for the prompt could not be told from the
     scatter between two launches. The largest steps between two launches there (6 % in a prompt, 5 % in a reply) stood in rows
     where the load did not explain them.
   - In [a separate M4 Max trial](../results/trials/2026-12-24-other-work-m4max/), two busy processes slowed GPU
     replies by up to 10.5 %. Allowing another 5 % gives the 16 % margin above. Eight processes slowed individual
     GPU replies by up to 39.5 %. On the CPU, one extra process changed speeds by less than 1 %. With eight,
     the median reply without added work was 1.55 times as fast for LiteRT-LM and 2.59 times for llama.cpp.
     The median load in the rests was about two cores, so these launches supply no quiet baseline.
   - The cost depends on the CPU, the runtime and its thread count (`devices/beside-cost.tsv`). On an eight-core Linux CPU,
     other work used one to two cores. With six threads, LiteRT-LM read prompts up to 11.1 % faster when it ran alone.
     With four threads it once replied 21.3 % faster alone. With eight threads, llama.cpp gained up to 21 % in prompt
     speed and 7 % in reply speed when it ran alone.
     The Linux runs behind these figures are not in this repository. The first token of a short chat differs
     by up to 28.9 % between quiet launches on the Mac's CPU. The prompt line stands for it too.
   - A phone's number that a known fault of a release or a setting of ours holds down says so. It is never called the slower
     one, because nobody knows how much faster the row would be. It may still be called the faster one. Two cases are known
     (`known_low`), both on the CPU: ONNX Runtime 1.30.0 reads a prompt of 1,024 tokens or more too slowly, and ExecuTorch ran
     with more threads than cores.
   - Each number stands by itself. A prompt that was still getting faster holds back the prompt speed and the time to the first
     token, a reply only the reply speed. Other programs and a known fault hold back all three.
   - Where a record has the reply speed by the engine's clock and by the wall clock, and the two are more than 10 % apart, one
     of them is wrong, and the reply has no order.
6. **It survives every open question.** An open question is something that could move a number by a known amount, for example a
   faster public file or a newer build that was measured beside it, a public flag that helps only this model, or a step that is
   only estimated. It makes a number a span, not a point. An order or a sentence is given only when it holds over the whole span
   of both sides. Where the two sides differ in a condition whose size nobody has measured, or stand in two sessions that nobody
   can compare, there is an order only where the lead is larger by a fifth than the largest change that this bench has seen
   between two sessions of one and the same row (a change of 1.30 times asks for a lead of more than 1.56 times). Two unlike
   states of the engine are no such condition: they have a line of their own or no order (no. 3). That change is counted for the
   device, the kind of processor, the task and the kind of number, over five pairs of sessions or more, whatever was not alike
   between them; there is no size for each condition alone. Sessions on a phone in a device lab are no part of this count, because
   that is another phone (16.2). So a number from there has no order of this kind, on either side, also where it is only read in
   place of the number shown. Ordinary same-session orders still follow the same rules. A task with fewer pairs uses the count for its kind.
   Each difference handled by the table (`devices/conditions-differ.tsv`, written by `scripts/count_conditions.py`) must appear in at least two rows.
   Warm starts and heavy models have separate allowances. Only the kinds of difference are compared, not how large each one is, so a
   difference larger than any on record is not covered by this count. Where no record says how warm an Android phone was, or how
   high its clock stood, when a launch on its CPU began, the lead also has to be larger by a tenth than what the warmest starts
   were measured to cost on that phone (9 of 10 rows lost no more, `devices/warm-start.tsv`); on a phone without that count, and
   on an iPhone, there is no order then. The count of changes leaves out two sessions timed in two known states of the engine,
   replies that failed the check, sessions that something
   disturbed, sessions from before a repair that moved the number, LiteRT-LM's sessions with the GPU library linked into the
   engine (these and others stand with their reasons in `devices/conditions-left-out.tsv`), and on a phone's CPU the sessions of
   llama.cpp in which a run fell below 0.15 of the best reply speed of that phone, release and file
   (`devices/collapsed-replies.tsv`). A number from a session that this count leaves out has no order of this kind either. Each
   row was also held against itself in this way. With `results/raw/` in the checkout and each row left out of its own reference count,
   5 of 82,164 metric pairs with a usable line received an order (27 December 2026). These were in 2 of 675 rows, all on the CPU of the
   Galaxy S26, where 12,783 of the pairs were held. The order says what was not alike and how large that change was. It is never given past a reply that repeats itself, ended early, ran longer or drew its
   tokens at random against the task, another number of threads, another context length, a number timed in another way, or a build of our own
   that lacks something. A heavy model that was not measured in turn has to pass its own cost too. A file or a build that may be
   faster by nobody knows how much is no such condition: it takes no order away. It is said beside the number and behind the
   order. An order must hold against gains in `methodology/fastest-forms.tsv` measured on this device, model, task and release.
   For a lighter public file, `most` also covers unmeasured replies if the same file change gained here. It uses the ratio of
   bytes read per step or a larger gain measured on this model. With no gain measured on this model, say only that the file is untried in this task.
   Other estimates and newer releases get a note only.

Where the rows do not say it already, the words beside an order give the number of launches and counted passes on each side when they differ,
and the two context lengths when llama-bench took its length from the task. They also give different starting battery levels on an iPhone
and say when other programs kept a core or more busy just before a launch on one side alone, or at least one core more on the busier of two busy sides.

An order speaks about the versions that the two rows name. The words faster and slower stand only where the order function gives
an order; elsewhere the words are "by the numbers". A sentence that calls one runtime faster than another names the form and the
version of both sides: which package or program ran, and whether its maker built it or we did (16.8). Each side ran the release
that our files of pins named on the day of the session. A release that comes later does not take the order away by itself; it
does when it is known to change one of the two numbers by more than 5 %, until that row is measured again.

"About the same speed" is a result, not an open question, and it needs a proof of its own: that no order is possible does not
show that two numbers are alike. We say it only of two numbers that meet every other condition, in two cases:

- **In one session,** when the gap is within the width of no. 5. For example, on the CPU of a published Android phone the reply speeds
  must be within 10 % for a text or 5 % for a short chat. Where the width exceeds 10 %, as for a text on an Android GPU or a
  short chat's reply speed on the Windows laptop's CPU, no two numbers are called the same. Every run of both sides has to lie
  as near to the middle between the two numbers. Where a single launch or other programs beside a launch made the pair's line
  wider, the pair stays open.
- **Between two sessions,** when the gap and what one and the same program differs by between sessions there stay within 10 %
  together: "about the same speed (within 10 %)". Every run has to lie within 10 % of that middle.

Two first tokens that are 10 ms or less apart have no order, and the reason says so. They are never called the same: 42 ms
beside 32 is not the same to a reader. "About the same" has no place in a count of faster ones. Everything else is not known
yet, with the reason. So a reader sees one of four things: faster, slower, about the same, not known yet.

Otherwise both numbers stand without an order, with a few words on what differs. The side that was measured in the worse state
and is ahead gets nothing for that: it takes the same line (no. 3).

The numbers in no. 1 and no. 5 come from our own records of October to December 2026: pairs of launches of one and the same
row, which no rule should order. On the GPUs of the Mac and the iPhone 18 Pro one launch for each side gave no false order
of the reply speed in 77 such pairs of one day (1K text and 1,024 / 256). On the iPhone 17 Pro it gave 8 in 60 (short chat).
For the first token of the short chat 5 % alone gave 79 false orders in 318 pairs on the Mac's GPU, with the 10 ms none.
On the CPU of the Galaxy S26 two sessions of the same row read more than 10 % apart in 46 of 161 pairs
(reply, 1K text, first passes), so different days say nothing there.

How far two sessions of one and the same row have lain apart in those records stands in `devices/sittings-differ.json`, by
device, place of compute, task and state. It is the largest difference of all pairs, and from 100 pairs on the one that 99 of
100 stay under. On the GPUs, for the 1K text, it goes from under 1 % (the reply on the iPhone 18 Pro) to about 58 % (the prompt
and the first token of a second pass on the Galaxy S26).

For llama.cpp on a phone's CPU the file to compare with is the public Q4_0 file. It runs faster there than Q4_K_M. Whether it
has the bits of LiteRT-LM's file is read part by part (no. 4): yes for Qwen3 0.6B, 1.7B and 4B, no for Gemma 4 E2B, LFM3 1.7B
and Qwen3.5 0.8B. Until such a pair is measured, the Q4_K_M row stands with the measured factor as its span where there is one.
Where nobody measured the gain, the row keeps its orders and says that a Q4_0 file was not tried.

Not yet, our tables ask for less than this:

- Two rows of lab phones are not read pair by pair. The order asks for one job on one phone, two alternating launches a side,
  all of them started at ceilings within 2 points. The program that reads the pairs is there (`scripts/lab_pairs.py`), and no
  order asks it yet.
- The line of no. 5 is the same for every number of launches. By our own records it is too low on a phone's CPU, where two sets
  of two launches of one and the same program can lie 14 to 55 % apart. The code can read a table instead
  (`devices/order-lines.tsv`): by device, place, task, number and count of launches, counted so that two sides of one program
  get an order in at most 1 of 100 comparisons. It is switched off (`ORDER_LINES`), and the table is not in this repository.
- The table that `scripts/render_leaderboard.py` writes keeps MLX's two files of Gemma 4 E2B, and those of E4B, under model
  names of their own (`bench_common.LOGICAL_MODELS`), so it does not set them beside the other runtimes.
- The answer about an order says that a file is not published. The tables do not say it beside the number of a runtime's only
  file.
- The table that `scripts/render_leaderboard.py` writes gives a score on GSM8K where one was measured for that model and
  runtime. No row says that it was not measured, or for which file.
- Many pairs have no order, because their rows come from different sessions or differ in what ran before, and because
  llama.cpp's phone rows are Q4_K_M.
- The Android runner turns every second round by itself since 2026-12-23. In older rows the runtimes of a round ran in the same
  order each time, unless a list asked for turns.
- `devices/sittings-differ.json` says on which day it was counted, and it is not counted again by itself.
- The sentence that our programs print for an order names the two runtimes, not their versions and forms (`order_words`).
- The words of an order ("it was faster all the same", or why there is none) stand in the answer of `scripts/compare.py`, not
  beside the numbers of a table.

### 16.8 Settings: the maker's default, and one way to leave it

- A setting belongs to an engine, a device and a place of compute. It is never chosen for one model or one task, with one
  exception (the variable below). Which of a maker's public release files is used is a setting too.
- A public flag or a public file replaces the default there when runs in turn show the whole task, prompt and reply together,
  taking more than 5 % less time for two tested models or more, each in at least one task, and "not slower" for every tested
  model and task. The answers must still pass their check for every model. The row names the setting, and its note names what
  got worse by more than 5 % (the memory or the first token, for example). Where a setting has replaced the default already,
  the next one is compared with that setting, and "the default" below means it. A newer release follows 16.9. Which public
  file of one model leads is decided with that model alone (16.7).
- The models and tasks are written down before the runs. The tasks are those in which the runtime has weekly rows there: the
  short chat, the 1K text and the fixed 1,024 / 256. For a tested model that this runtime has in the long-context report on
  that device, the longest prompt there is a task too.
- Each tested model and task gets one of three answers. They compare the middle of each side's counted starts. A start is one
  launch of the program: it gives one time, however many passes it makes. Where a benchmark measures the prompt and the reply
  in two launches, the two are one start. A start that does not count (§14) is named with its reason and made again.
  - **Not slower:** the whole task takes at most 2 % longer, or at most 5 ms longer.
  - **Slower:** it takes longer than that, and every start took longer than every start of the default.
  - **Open:** it takes longer than that, but the starts overlap. Each side then gets three more counted starts, once, and the
    middle is taken over all of them. If the answer is still open, the default stays.

  The page of a new trial under `results/trials` gives the answer for each model and task. Starts scatter, so a form that is a
  few percent slower can still pass. A setting that was chosen before with fewer starts or tasks keeps its place until a new
  trial has decided.
- A setting that changes what the app gets (for example, how much of the conversation it keeps in memory) leaves the maker's
  default in place. Trials of such settings belong under `results/trials` and change no number in the tables.
- "In turn", for a setting or a release, means that both sides alternate inside one session (A B, B A, A B), with three starts
  or more for each side. A pair with one start for each side, always in the same order, is read by the line between two
  sessions (16.7, no. 1).
- A setting that helps only one model changes nothing, but for the variable below. It is an open question on that number (16.7).
- "The fastest public form" is always said together with the range that was tried. The kinds of trial are the same for every
  runtime: the release (16.9); on a CPU the threads and the cores they run on; the flags and start settings that the maker
  recommends; and the file that the maker publishes for this place of compute. When a place of compute is measured again, every
  runtime there gets the same kinds. Where only one side of a pair was tried, the pair says so.
  [fastest-forms.tsv](fastest-forms.tsv) names for each fastest form what was tried of each kind, with the day and the records,
  or "not tried". On the page, "What was tried to find each runtime's fastest form" links to the records, and the folded
  reasons under each model name the trials made for one side only.
- Which of the maker's forms of one release runs is a setting too: the released binary, a package, or a build of the release tag
  after the maker's own recipe. The form that people get first is the default. Another one that people can download replaces it
  by the same test, and the slower form then keeps a row under a name of its own. A form that is in no released file never
  replaces the released one, however fast it is: a nightly build, our own build with an option that the maker documents, a
  repair that no release has yet. It is measured in one session with the released form, in turn, and stands beside it under its
  own name. On `./bench page` the full comparison folds away when a numbered release stands beside an unnumbered
  build or when a column forces the default CPU library. The open table colours the remaining numbers together.
  If the unnumbered build beats the release by the table's margin for that measure, the release gets ※ and the note
  "another form measured faster". Forcing the default library does not count as another form.
- A run that differs from the program's row only in a setting that [engine-settings.tsv](engine-settings.tsv) knows (the number of
  threads, for example) is a trial and gets no column on `./bench page`. This is the same for every runtime. A column stands for
  another product, another build, another library on the CPU or another processor. The trial stays in the fold below the table
  with both speeds, the time of the whole task and its day. It has no colour and is in no order. Where it took at
  least 5 % less time for the whole task than the same program with its present setting, its line says so. The last line of
  `scripts/front_files.py` counts these trials. A run that names another setting in its list row (`set=`) appears on its
  trial's own page under `results/trials` and stays out of this fold.
- <a id="second-form-rule"></a>A runtime whose maker publishes it as two programs is one runtime, and one of the two forms is
  the counted one. For MLX on the Mac that is the Swift package. Where a pair run in turn has shown the other form more than 5 %
  faster on the whole task for one model, both forms count for that model (`methodology/second-forms.tsv`), and the comparison
  reads the one that is faster there. No order stands between the two forms. A row of the form that is not read keeps its
  number, says which one is read, and is in no order. A second form comes in and goes out only by such a pair, never by the
  numbers of one week. The pair is run once for all the models that we follow when either form has a new official release. This
  is the same for every runtime. `mlx-vlm` is no form of MLX in this sense: others have
  built it on MLX. It is measured only with and without a helper model, and stands there under its own name.
  Both halves of a Mac llama.cpp pair run in the same pinned `llama-server`, outside the app,
  so its half without a helper can differ from the llama.cpp number in the main tables.
- An environment variable is set only in three cases. The maker's own start script sets it. Or the maker's own documentation
  names it, and it passes the test above like a public flag. Or it stands in the released source of the maker's own library and
  passes the test above for a model. The row names it in every case. In the last case it holds for every task of that model, and
  it goes when the release that we have pinned does the same by itself. One of this last kind is known:
  `MLX_SDPA_D512_MIN_KL=1000000` of MLX's own core, for Gemma 4 E2B and 26B A4B on the Mac, in the Swift and Python packages
  (harness stamp `+mlx-sdpa-d512-min-kl-1000000`). The attention heads of 512 then stay on the path that MLX had for them up to
  0.32.2. On an M4 Max the reply was about 10 % faster with it for E2B (181 and 180 tok/s against 162 and 165; 23 December 2026,
  two launches each; `results/trials/2026-12-23-mlx-forms-m4max-gpu/`, settings F and A) and about 7 % for 26B A4B (117 and 116
  against 109 and 108; 25 December 2026; `results/trials/2026-12-25-mlx-forms-m4max-gpu/`). Gemma 4 E4B and 12B have such heads too,
  but no gain was seen for either (within 0.4 %; 26 December 2026; `results/trials/2026-12-26-mlx-forms-m4max-gpu/`), so they run without it.
  The Mac runner sets it for the models in `engine_settings.MLX_VARIABLE`. The iPhone runner
  leaves it unset because nobody has measured it there.
- LiteRT-LM v0.21.0 has two libraries for the CPU, XNNPACK and YNNPACK, and by default the model file decides. In a build that
  contains YNNPACK, this one is asked first when the file has attention operations (SDPA) and none of them is fused with the
  cache update; what it does not take goes to XNNPACK. For every Gemma model, and on iOS, it stays off. A user can set the
  choice by hand (`enable_ynnpack`).
- We make no change to an engine's code. (In LiteRT-LM's Swift package we make one internal method public and add each turn's
  counters to its report, §15; the engine is the released binary.) We run what the maker ships: a released program, a Python
  package, a library for apps. Our own build of the release's tag counts only where the maker ships nothing for that place of
  compute, or where one pair for the place and the release, the package and our build in one session and in turn, has shown the
  two to be the same. Until that pair has run, the row keeps its orders, and the row and the sentence of an order say "our own
  build; the maker's package has not been measured here yet". Where the package was measured and is faster than our build, an
  order in which our build is behind falls only when the lead over it is not larger than the measured gain of the package and a
  tenth (`PACKAGE_ROOM`). That needs a gain measured for that very model and task. With any other model or task there is no
  order until the package has been measured (`devices/our-builds.tsv`). A LiteRT-LM program for Windows that this file does not
  name counts as our own build, unless `windows/engine-pins.json` names it as a part of the package. The file of pins says how
  we build. LiteRT-LM's GPU rows on Android run with the GPU library that its maker publishes for apps
  (`com.google.ai.edge.litert:litert-gpu`, in the version that the release's own Android package names).
- How the next token is picked is a setting too: each engine keeps what its maker or its model file sets (for temperature 0 see
  16.5). LiteRT-LM keeps the sampler that its model file names, or takes the most likely token where it names none, in
  `native-benchmark` and in the text tasks (`+litert-file-sampler`). `conditions.sampler` says what it was, read from the file.
  The engine starts it anew for each conversation, with the file's seed or with 0 where it has none. `--litert-sampler top1`
  takes the most likely token instead (`+litert-top1`).
  Where the file asks for a temperature above 0 and the run uses it, the table says so and the row gives the setting.
  If only one side drew its tokens and it is behind, allow for the time it took before asking for an order.
  Divide the reply speed ratio by 1.05. For the prompt and the first token, subtract just 5 % of the time of one reply
  token of that side. If one file ran both ways in turn, use the largest difference for this device, processor,
  runtime, task and number in [widths.tsv](widths.tsv) in place of 5 %. Those runs fill no cell. A lead by the side that drew stands.
- On Windows, each LiteRT-LM number comes from one program and one weight cache setting.
  Within a release we prefer a full set of runs of Google's package with the weight cache kept, then a full
  set with it off, then our build. A full set needs three counted launches. Two trials ran both programs, one on the CPU
  (`results/trials/2026-12-24-litert-lm-package-windows-cpu/`) and one on an NVIDIA GPU
  (`results/trials/2026-12-24-litert-lm-package-windows-gpu/`).
  The `package` column of [fastest-forms.tsv](fastest-forms.tsv) also covers LiteRT-LM on Android
  and ExecuTorch on Android and the Mac.
- What our own tools add is not a setting. A core mask, a number of threads, a cache size or a sampler of our app is ours
  to repair. What belongs to the same work (16.5) is not a setting either.
- On a phone's CPU every engine gets the number of threads that its maker names for phones: four for LiteRT-LM (its default),
  llama.cpp (its own Android script and app) and ExecuTorch (its documentation). ONNX Runtime chooses by itself
  (`android/bench/phone_settings.py`). On the Galaxy S26 ExecuTorch runs with 8 threads: in runs in turn the whole task took
  less time than with 4 (`results/trials/2026-12-27-executorch-threads-s26-cpu/`). We set no core mask; an engine that picks
  its cores itself keeps that. A mask stays on one phone, the same for every engine that does not pick its own cores, only
  when runs in turn show the whole task more than 5 % faster with it.
  The Pixel 8a setting selects the four middle cores (`taskset f0`), as LiteRT-LM's guide
  `docs/getting-started/build-and-run.md` advises for benchmarks on Android.
- On the CPU of the Mac Studio (M4 Max) ExecuTorch runs with 8 threads, half of the cores as its guide suggests. In runs in
  turn the whole task took less time than with the 16 it takes by itself, while the 1K text is read 10 to 18 % more slowly
  (`results/trials/2026-12-28-executorch-threads-mac-cpu/`).
- On a phone's CPU llama.cpp runs its maker's file for Snapdragon chips on the Galaxy S26, the Pixel 11 Pro and the Pixel 8a,
  and its general Android file on any other phone (`android/phone-settings.json`). On a phone's GPU and NPU that file gets the
  number of threads and the poll value that the start script of its own release sets.
- LiteRT-LM is measured at its defaults, like the others. Where one of our tools still sets something for an engine, the list
  below names it.

Not yet, our tools still add:

- in older rows of the Pixel 11 Pro a core mask that kept every runtime, LiteRT-LM too, off the fastest core. New rows run without it;
- on Linux (`./bench compare`) one thread for each core, for both engines. That is llama.cpp's own number, and its fastest.
  LiteRT-LM's own number is 4, and it did the whole 1,024 / 256 task faster with 6: alternating on one machine with 8 cores in
  7.8 s in place of 8.7 with Qwen3 0.6B, and in 8.8 s in place of 9.2 with Gemma 4 E2B; with 8 it took 7.9 and 8.7 s
  (2026-12-23; these records are not in this repository). A weekly Linux list with 6 threads is prepared;
- a text as the prompt of LiteRT-LM's `native-benchmark-PxD` (`native-prompt=text`). Without it LiteRT-LM fills the message "How
  are you" up to P tokens with token zero. A mixture of experts sends that one token to the same few experts and reads it faster
  than a text. With it LiteRT-LM gets the text of `long-context-N-gen256` and cuts it at P tokens. N is the smallest length of
  the catalog that is at least P, or its longest one. The text is repeated until it has 2P words, so even a tokenizer that puts
  two words into a token has enough. Check a new tokenizer before adding one, because LiteRT-LM's count cannot tell a cut text
  from a filled one. `conditions.nativePrompt` is `text` and the stamp ends in `+text-prompt`. The two prompts are two ways of
  measuring, for every model: they never share a median, and a difference between them is never told as a change of the version.
  Where one set of runs has both, the text gives the number. A mixture of experts takes its text prompt even from an older set
  of runs of the same release. A text without a whole set of runs takes no number away. Without the text the prompt speed and
  the time to its first token stay grey and have no order against another runtime (`render_leaderboard.one_token_prompt`). For
  other models we run both prompts in turns and take 1.5 times the largest gain from repetition for each device, processor,
  program, task and number, counting at least the wider spread of the two sets of passes unless the text was faster, when we
  count zero (`two prompts` in [widths.tsv](widths.tsv)). An order or a tie of a prompt speed or a time to the first token that
  comes from the repeated token holds only where it does with that percentage taken off too. From no gain to the full measured
  gain, a LiteRT-LM number is grey if it can be green at one reading and ordinary at another, ordinary if it can never be green,
  and green if it is green at every reading. If another runtime's green depends on the gain, its number is ordinary and a note
  below the table says why. The reply speed is left alone. Without such a line for the device nothing is taken off. The gain
  is read from LiteRT-LM's own prompt time. The first token in a table also holds an
  upper bound of the first step, and that bound counts the time in which the message is made into tokens: 2 to 3 ms more with
  the text on the GPU of the Mac Studio (M4 Max). There, with LiteRT-LM v0.21.0 and 1,024 / 256, the prompt itself took the
  same time within 0.4 % for Gemma 4 E2B and E4B, Qwen3 0.6B, 1.7B and 4B and LFM3 1.7B.
- in our Mac and iPhone app a prompt step for MLX in `native-benchmark`. The usual row of the 1,024 / 256 task is the one whose
  stamp says `+mlx-default-step`: the prompt read in the package's own step, 512 tokens for most models. A row whose stamp names
  no step was read in a step that our program set: 1,024 tokens as 1,023+1 on the Mac; on the iPhone at once by a text class,
  and as 1,023+1 by Gemma's class with pictures (`conditions.mlxPrefillSplit`). Such a row stays in the tables until a newer one
  replaces it. A step of n tokens (`--mlx-native-step <n>`, `+mlx-step-<n>`) is a trial. The three never share a median
  (`render_leaderboard.latest_session`), and every table says beside the number which one it is. The Mac and iPhone runners
  pass `--mlx-native-step package` unless the list names a step. Invoked without this option, our programs use our step.
- in the rows of that app from before 2026-12-23 a sampler for LiteRT-LM's text tasks and a full-size cache for llama.cpp's
  Gemma 4 (§1).

Known faster forms that are not settled yet, so each of these numbers is a span (16.7, no. 6):

- LiteRT-LM on the Mac's GPU: the released package runs on WebGPU. A Metal form of the same release can be built from its
  public source. Which of the two is faster has to be measured in turn.
- MLX on the Mac. In two alternating launches a side the maker's Python package
  (`mlx-lm`) replied about 1.15 times as fast with Qwen3 0.6B and 1.09 times as fast with Qwen3 1.7B in 8 bits (23 December
  2026; the logs are in `results/trials/2026-12-23-mlx-forms-m4max-gpu/`). With Gemma 4 E2B it was no faster on MLX 0.32.5, and
  1.06 times as fast on MLX 0.33.0. Both packages count for Qwen3 0.6B, 1.7B and 4B. For 4B the 1K text took
  2.540 s in Python and 2.714 s in Swift. Only Swift runs on iPhones.
- llama.cpp on phone CPUs: the released Android files are built without KleidiAI, an option its maker documents.
- llama.cpp's files for Android. Rows of llama.cpp on phone CPUs from before 24 December 2026 ran its general Android file. The
  maker's file for Snapdragon chips, kept on the CPU, reads a long prompt much faster, and new rows run it (above). It was
  measured with b13368 and the 1K text in two alternating launches a side, on 23 and 24 December 2026 (the logs are in
  `results/trials/`). On a Galaxy S26 it read the prompt 5.0 and 6.8 times as fast with Qwen3 0.6B and 4.2 times with Gemma 4
  E2B. On the Galaxy S26 the replies were 20.0 and 20.7 against 6.8 and 14.1 tok/s with Gemma 4 E2B,
  39.4 and 39.9 against 39.1 and 28.5 with Qwen3 0.6B.
  How large the gain in the reply is stays open. These are two launches a side. Those on the Galaxy S26 ran on a lowered clock,
  and in this phone's records of that morning the general file replied at 20.6, 14.5 and 20.1 tok/s with Gemma 4 E2B.
- Gemma 4 E2B and E4B with llama.cpp: public GGUF files made from the mobile checkpoint of the model
  (`unsloth/gemma-4-E2B-it-qat-mobile-GGUF` and its E4B sibling) are lighter than the other files we run. They first ran on
  25 December 2026, on an M4 Max. They have no order until their right answers are counted
  ([several public files of one runtime](#own-file-rule)).

In older rows ExecuTorch ran with its own count of threads on the phones, 8 on the Galaxy S26.
Since 23 December 2026 the Android CPU runner asks for 4, and since 27 December for 8 on the Galaxy S26, after trials in turns.
The older numbers stay with their dates and have no order. The older Galaxy S26 runs meet today's thread count,
but their model files were never published (§16.7). A change from 8 threads to 4 also changes the setting, so the
difference between those numbers alone says nothing about a version of ExecuTorch.

And LiteRT-LM on the Galaxy S26's NPU and two cells at 1,024 / 256 run builds of the main branch, not of a release.

#### What we pass to the engine

[The settings table](engine-settings.tsv) groups each runtime's choices by reason. A blank `where` means all tools. Comma-separated record fields follow the order of `names`. The summary rejects unknown names in `conditions.engineSettings`. Below the tables, `./bench compare --report` on either phone names each engine's recorded version, the maker's package or our own build, the CPU threads and the settings this table shows differ from the maker's defaults. Missing details say "not recorded". Lists follow launch order, with `null` for an omitted setting. The choices below can affect speed.

| Runtime | Setting | What we pass | Maker's default | Why |
|---|---|---|---|---|
| LiteRT-LM | CPU threads | one per core in Linux comparisons, 4 or requested count on Windows | 4 (Python None, command line 0) | same for all - match core budgets or compare thread counts |
| LiteRT-LM | drafting | off, on or adaptive only in paired tests | off | trial - change only drafting between runs |
| LiteRT-LM | weight and program cache | CPU and Mac NPU folders, a private one per Windows job, Swift temporary or staged, Kotlin per file and processor | beside model if writable | place - reuse cached files and separate numbered app builds |
| LiteRT-LM | weight and program cache | no cache (:nocache) in the GPU Python packages on Linux, Windows and Mac | beside model if writable | open - not compared yet with a kept cache |
| LiteRT-LM | passes and rest | normally 2 text passes, Android CPU rests 120 s unless changed, warm native CPU runs rest only with BENCH_WARM_REST | one pass, no rest | same for all - let the CPU cool before repeating the prompt |
| llama.cpp | CPU cores | Android mask f0 on Pixel 8a, otherwise as configured | no mask | same for all - give each runtime the same cores |
| llama.cpp | CPU threads | Android CPU 4, Snapdragon GPU and NPU follow the release script (6 in b11469, 4 in b13368), Swift logical CPUs minus 2 clamped to 1–8 | tools detect cores, C API 4 | maker - follow Android and Swift examples for prompt and reply |
| llama.cpp | prompt reuse | off for server and request, 0 MiB and 0 checkpoints where set except Windows trials | on, requests inherit server, 8192 MiB, 32 checkpoints | same for all - process every prompt in full |
| llama.cpp | flash attention | on for Snapdragon GPU and NPU chat | auto in tools, on in script | maker - follow the Snapdragon chat command |
| llama.cpp | flash attention | on for Windows Vulkan and CUDA chat | auto | open - not compared yet with auto |
| llama.cpp | micro-batch | Snapdragon accelerator chat and NPU bench 1024, Swift 512, GPU bench keeps 512 | 512, Snapdragon script 1024 for chat and NPU bench | maker - follow the Snapdragon script and Swift library defaults |
| MLX | prompt step | Swift package step unless a trial names 1 to 1023 tokens | model chooses step, balanced chunks | maker - let each model choose its prompt step |
| ONNX Runtime | passes and rest | Android CPU normally 2 passes with 120 s rest | local runner 1 pass, no rest | same for all - let the CPU cool before repeating the prompt |
| ExecuTorch | CPU threads | Android CPU 4, on the Galaxy S26 8, on the Mac Studio (M4 Max) 8 | -1 (automatic: one per core, without the slow cores it knows by name. On the Mac Studio (M4 Max) it knows none and takes 16) | maker - follow the mobile recommendation, or a count that was faster in turns |

### 16.9 Versions: official releases, named in our files of pins

- This holds on every device and place of compute. The build of an engine is named in our files of pins:
  `android/engine-pins.json`, `windows/engine-pins.json` and `environment.lock.json`. A row whose build is behind them is
  measured again or carries the reason.
- Only a numbered release published with files for download counts on the platforms it covers. A build between releases,
  a tag without a published release or a nightly keeps its colour and has a `*` and a note.
  It has no order and counts in none. Where the maker publishes no package for this device, a build of the released
  source counts (16.8).
- For LiteRT-LM the newest official release counts, with the model file that is public on that day, also where it is slower than
  the one before. For every other runtime it is the fastest official release that was measured here. A newer one takes its place
  when runs of the two in turn show that it is not slower; until then the row says "a newer release exists, not measured here
  yet". The reason for the difference: this page follows LiteRT-LM release by release, and the others are the measure, so they
  stand in the best form that their makers ship. Only model files that any reader can get count (16.7, no. 4).
- "Version X became slower" or "faster" is said only of two versions measured in turn on the same day: same file, same
  options, built the same way.
- A step of a row against its own past gets a color, and the words faster or slower, in two cases only. Either both versions ran
  in one session, in turn, with three starts or more of each, and no run of the one overlaps the other's. Or each was measured
  on two nights or more, and every number of the newer version (of its newest three nights) lies beyond every one of the older
  version (of its newest three) by more than the line of that place. Both sides were measured in the same way and with the same
  kind of build (§2). Every other step is gray: "changed between two measurements, not confirmed". And no step is called faster
  or slower across an update of the device's system (Android patch, iOS, macOS, Windows build, GPU driver); the words there are
  "cannot be said yet: the phone's system was updated in between", until the older version has run on the new system too
  (`scripts/same_way.py`). On a phone's CPU no step between two sessions is called faster or slower when their starts lie more
  than 2 °C of battery temperature apart, and both temperatures are printed. A start without a recorded temperature is judged by
  the row's own line. This holds for the history page, the Regression tab and the table "What changed" alike.
- When a maker has repaired a defect in a release, we take that release for every row of that engine.
- Both sides move on the same day. When a new LiteRT-LM is measured beside other engines, each of them runs its newest official
  release of that day too. Between such days the others move once a week, and on the next night when a release is known to
  change a number by more than 5 %.
- Once a week the newest public build of each engine runs in turn with ours, for one or two models on each place of compute.

Not yet:

- Our tables take the highest eligible release of each runtime (`latest_session`). A newer release than the pin stands
  only where there is no other, even when the pin has moved back. The head of the
  table that `scripts/render_leaderboard.py` writes says that a newer version of an engine may exist, and no row says it of its
  own engine.
- Older builds still stand in some rows: LiteRT-LM v0.16.0 to v0.20.1 on the phones, the Mac and the Windows laptop, a nightly
  build of it in a few Mac rows, and llama.cpp builds from b8999 on.
- No program compares the battery temperatures of two sessions.
- Our lists of cells still name some builds by hand.
- No program moves both sides on the same day or starts the weekly look. `scripts/release_watch.py` prints which releases are
  newer than our pins. `scripts/version_trigger.py` prepares the phone rows of a new LiteRT-LM or llama.cpp release, and they
  change only when somebody applies them. `scripts/release_road.py` puts a new release beside the pinned one on the weekly
  lists, one version of a runtime a week, once a person has said so; it has a switch to do that alone, which is off. It moves no
  pin.

### 16.10 Memory has no order

The peak, the highest reading, is what a device has to have. A change of a row against its own past is better read from
the steady number, because that one moves less by itself. It is the middle of the reads between the end
of the load and the last token, from launches that found the engine's file cache ready. Only where a row has no steady number,
a peak is held against a peak. `./bench page`, `./bench digest` and `scripts/regression_watch.py` still judge every change by
the peak. The counter is named beside the number. No runtime is called better by its memory, because each keeps its weights in
another place, and no counter sees all of them. [memory.md](memory.md), "The number in the tables", has the rule and says
which counter sees what.

### 16.11 How our tables read these rules

- One place says which of two numbers is better: `scripts/render_leaderboard.py`. `order` names the better one and the kind of
  the order (16.7, no. 4). `not_ranked` gives the reasons why neither runtime may be called faster. `ranks` gives the best number
  of a line. `scripts/compare.py` prints the order under each ratio, and `scripts/pair_orders.py` writes every pair with its order,
  or the reasons why it has none, as one line of JSON. The dashboards put `≠` and a number's own part (`≠ first pass`) on
  every number of a line that was not timed like another one of it (`unlike_marks`).
- `pass_state` reads from a row of the summary what the engine had done in the process before the counted pass:

  | State | What ran before | Runs |
  |---|---|---|
  | `first pass` | nothing | Android: LiteRT-LM on the CPU and the GPU, ExecuTorch, ONNX Runtime GenAI, each without a warm-up pass and in its first pass. Windows: LiteRT-LM's first pass. Linux: run 1 of both engines (llama-server runs with `--no-warmup`). On Linux and Windows the LiteRT-LM CPU package keeps its weight cache. Run 1 is cold after a load. The launch that wrote the cache does not count |
  | `after a start-up run` | the engine's own run at load, at most two tokens | Android and Windows: `llama-cli` (its "empty run" of the start and end tokens, `common.cpp`); LiteRT-LM on the NPU (one inference of each signature) |
  | `after a full pass` | one pass of the task's length or more, on the same engine | llama-bench; LiteRT-LM, ONNX Runtime GenAI or ExecuTorch with `regime=warm`; passes 2 to 4 of a text task on Windows; the second pass of a text launch on Android whose records name it (`conditions.countedPass`); runs 2 to N on the Mac, the iPhone and Linux, those of LiteRT-LM's `native-benchmark` where the harness stamp has `+litert-one-engine` (one engine for all passes of a launch); ExecuTorch on the Mac (passes 2 to N of one launch, or launches with `--warmup`) |
  | `new engine in a used process` | passes of the task's length, each on an engine object of its own | LiteRT-LM's `native-benchmark` runs 2 to N on the Mac and the iPhone without that stamp (`benchmark()` loads the model for every call) |

  Anything else is `state not recorded`, and is marked beside any other number. One earlier pass and three count as the same
  state. Where a record says its state itself, in one of the four words (summary column `pass_state`), that word counts.
  Stored records need no new field and keep their numbers.
- The passes of a launch are put together in one place (`bench_common.launch_rows`): the middle one of passes 2 to 4, for the
  prompt speed, the reply speed and the first token each. On Windows a launch in which one of the three is missing or failed
  gives no number, and a cell whose launches made fewer than four passes reads the first one. On Android the second of two
  passes counts, and a cell whose records name it shows no number where no launch has a valid one. `still_rising` says where a
  fifth pass was more than 5 % faster, in the middle one of the cell's launches. Where ExecuTorch's program on the Mac is
  started for every run, each of its runs is a launch.
- Two numbers that were timed in two states have an order only past a line (`state_line`). The line is 1.5 times the largest
  effect of that difference on record here: one model file of the runtime in the earlier state, in one version, timed both
  ways on the same device, kind of processor and task, the faster number over the slower one, whichever way it went. The lead
  is made smaller by the line first, and what is left has to be an order by all the other rules. Such an order stands with the
  words "taken in unlike states", and it is not a proven one (`unlike_states` in `scripts/pair_orders.py`). This is the same
  for every runtime, ahead or behind. Where nobody has timed a file of that runtime both ways there, the two have no order,
  however large the lead is. No other runtime, task or device stands in for it, and `scripts/pair_orders.py --to-time` lists
  what has to be timed.
  On Windows, Google's package of LiteRT-LM and our build have separate lines. Neither can stand in for the other.
  - The lines stand in `methodology/widths.tsv`, each with the sets of runs behind its largest effect. The count takes both
    kinds of passes where the launches of one set of runs made both. A set of runs without the file's sha256 on record is held
    against one that has it only where `models/public-files.tsv` has that one content of the file for the days of both. A mixture
    of experts that read one repeated token (`one_token_prompt`) gives these lines its reply speed alone.
    `scripts/widths.py --moves` writes every move behind the lines. With 1,024 tokens in and 256 out, four files of LiteRT-LM on the GPU of the Mac with M4 Max were timed with a new
    engine for each pass and after a full pass. The prompt speed and the first token moved by up to 9.8 %, the reply by up to
    3.8 %, so the lines are 14.7 % and 5.7 %. Between a first pass and a new engine in a used process, the lines there are
    481.3 % for the prompt speed and first token, and 102.3 % for the reply. For that same native benchmark on the Galaxy S26's GPU, one LiteRT-LM file was
    timed in a first pass and after a full one. The moves were 42.2 % in the prompt speed, 39.1 % in the first token and 6.5 %
    in the reply, so the lines are 63.3 %, 58.6 % and 9.8 %. There is no record of a new engine beside a full pass with longer
    prompts on the Mac or on an iPhone.
  - The number that is timed in the earlier state keeps its value and its mark. A mark is not a correction, and no factor is
    applied to a number.
- "The same work" is the same wording of the text (`prompt_version`; a record without one had the task's first text), prompt
  tokens at most two or 1 % apart, whichever is more (a line break or a start mark of the chat template), reply tokens the same
  or one apart, and the same context length on record as the engine made it. llama.cpp rounds the length it is asked for up to a
  multiple of 256, so the 672 of an older short chat are 768 there.
- A reply that thinks before it answers keeps its orders: a speed counts tokens, and both sides have the same counts. In our app
  the time to the first token is that of the first text. Where one side thinks before it answers and the other answers at once,
  an order stands and says so: a token of a thought takes an engine as long as one of the answer. Only where the two prompts
  also differ by more than two tokens and 1 % has that time no order. Where one engine keeps the tag of the thought back and the
  other does not, its first token may have come up to four steps earlier, and an order has to hold after that. A side of which
  no reply can be read (none is stored, or this copy of the repository lacks the records) counts as one that may keep the tag
  back. `thinking_note` has the words that say which side thinks first.
- The sentences that a reader needs beside a row come from one place (`row_notes`): how the reply thinks, what a build of ours
  lacks, other programs, a file that is not published, the battery, the heat and the clock ceiling at the start, and the runs
  that are left out. `scripts/pair_orders.py --notes` writes them out, one line for each row. Not yet: no table and no page
  prints them from there.
- A number whose reply repeats itself or is off the question is in no order, unless every engine's reply does the same (§12).
  Where no whole reply is stored, nobody can say, and nothing is taken away.
- Four pairs of numbers stand on unlike clocks and have no order: the time to the first token of our app beside that of an
  engine's own program; a mean of repetitions beside one counted pass; a llama.cpp number that our app timed before its
  clock was repaired; and a reply timed from an empty context (older llama-bench records) beside one that starts after the
  prompt. The time to the first token of a LiteRT-LM `native-benchmark` pass whose first step nobody timed is a span: from the
  prompt's time alone to that time plus the longest first step that the run's own clock allows. Without such a clock nobody
  knows its upper end.
- The bits of a file are read from the file, group by group (`models/file-bits.json`, `scripts/model_bits.py`). A name is not
  enough: a file called Q4_K_M has a body of several widths and an embedding of 4, 6 or 8 bits, and files are replaced under
  the same name. Where a record has the sha256 of its file (`model_sha256`), that alone says which bits it has. ExecuTorch's
  `.pte` files are made for one context length, so an order with them is of the kind "with each runtime's own file".
- One comparison is one model, one class of file size (4 or 8 bits), one device, one kind of processor, one task and one kind of
  number between two runtimes. Each comparison counts once, for its strongest order: files of the same bits come before others
  of that class (`counts` in `scripts/pair_orders.py`). Files of different classes count, once, only where the two runtimes have
  no files of one class. Where two files of one class name different runtimes as the faster one, none counts
  (`depends_on_file`).
- Where orders are counted, a pair is two runtimes with a number of one device, place of compute, task and base model
  (`bench_common.logical_model`). A runtime is one engine, whatever its arm is called. Its number is the one of the session that
  no. 1 names (`latest_session`), with the file that the comparison reads (`read_files`), and it counts once.
- `about_the_same` says whether two numbers are about the same. `scripts/pair_orders.py` writes it as `same`, and the reasons of
  a pair (`not_ranked`) say "about the same (within 5 %)". Not yet: no table shows it.
- `ranks` names no best number by an order "with each runtime's own file". A table that does so (`RANK_AS_PUBLISHED`) carries
  `AS_PUBLISHED_NOTE` above it and the bits of each file in its row (`bits_words`), and today every count keeps the two kinds
  apart.
- Colors of a row. A row is one model, one device, one kind of processor, one task
  and one kind of number (prompt speed, reply speed or time to the first token). Each runtime has one number.
  A number whose order uses another file or form stays visible with a note. Where two builds of the same
  runtime qualify, the faster whole task supplies all three numbers for colour. If their times cannot be
  compared, the main column supplies them. The other build's note names the one used.
  An integrated GPU is a processor of its own. The colors go by the numbers. Two numbers within the width for that
  kind of device, processor, task and number count as about the same. Every runtime in the row uses the same width.
  A width over 100 % gives no green.
  The public widths and counts are in `methodology/widths.tsv`. An NPU of a published phone without a line there uses the GPU line.
  For Android phones listed in `devices/unpublished.tsv` the widths come from `methodology/widths-local.tsv` in your own checkout.
  If the table or line is missing, Android phones use 10 % on the CPU. On the GPU and NPU they use 20 % for replies
  and 30 % for prompts and the first word. The default elsewhere is 5 %.
  The count compares launches of the same model file in one session. It uses only the last attempt for these widths.
  Otherwise a repeated row could qualify with six launches while a steady row with three would fall short.
  The comparison itself uses both attempts (16.7, no. 1).
  For texts of 1,000 tokens or more the count uses files of LiteRT-LM and llama.cpp. The table gives the largest differences, including those beyond the width.
  For the short chat the count takes the smallest multiple of 5 % that at most one set in twenty exceeds.
  In the published Android records the widths for reply speed, prompt speed and time to the first token are
  5 %, 80 % and 40 % on the CPU and 15 %, 20 % and 15 % on the Galaxy S26 GPU. The NPU uses 30 %, 25 % and 40 % respectively.
  Most devices start the short chat too seldom in one session, so the count compares one session with the next.
  On the GPU of a Galaxy S26 the speed depends on what ran before. The Windows counts come from one laptop and include llama.cpp on its CPU.
  Linux and most NPUs use the widest measured neighbor below 100 % when there are too few sets.
  Both `./bench page` and `./bench compare` use `scripts/row_colours.py`. An order has more conditions (16.7, no. 5).
  On the results page a speed of a row has colours only where they do not depend on the file. A runtime can have another public file that is faster in one speed
  than its file in front, as printed, and that could stand in front itself, by the same rules for the file, its answers, its release and the week's runs.
  The colours are read for every combination of the files in front and the fastest such file of each runtime, with its number from a set of runs of the row
  where there is one, else from its newest set. If one combination changes which runtimes would be green, that speed of the row has no green.
  Grey stays, and a ※ at the model's name leads to the files and their numbers. Folded rows use their own files.
  A table that leaves a runtime out is read for the others alone.
  - Green and bold: the fastest number of the row, and every number too close to it to call. How close depends on the machine and the task.
    A row with one number has no green.
    See the [table of widths](widths.tsv).
  - Green goes by the numbers shown. The measurements here can allow other values for a number.
    Where a combination of them takes a green away, the number keeps its green and gets a ※.
    The evidence is for the same machine, processor, task and speed. A value is the middle of a whole
    set of runs: one pass or one launch is no value of its own, because the width covers how far they
    lie apart. A form trial uses the same content
    and the release shown on its unchanged side. A paired state comparison uses runs that differ only
    in the named state or condition, with neither run under a lowered clock. The printed number and
    its own clock limits count at display precision, along with [bounds from its records](number-bounds.tsv)
    and [directly measured endpoints](direct-colour-bounds.tsv). A companion anchor uses the same content,
    release, task and state. If the prompt speed uses the clock to the first token, a change to that clock
    changes both readings together. A reply count above the task budget supplies no reply-clock range.
    A measured setting supplies one measured value. Separate corrections reach only as far
    as the furthest one measured. If a fault can only slow a number down, the correction can only make it faster.
    A number gets no green if nobody knows how much slower it may be.
    If another build, setting or form of another runtime was measured here and would take a green away by itself, that number gets no green.
    A green that rests on the numbers shown alone is not given either where such a form was measured here with another file of the same model.
  - The note below the table gives the runtime, speed and value that can take the green away, and what run would settle it.
    “An estimated” means we applied a ratio or difference from another set of runs to the number shown.
    Where several readings must change together, it names the one farthest from the displayed value.
    A doubt with no size measured here also gets a ※, beside the number that it concerns, green or not. That holds for every
    speed that has a green number on the same processor. A difference between two numbers is said where one of the two is green.
  - A mark beside the model applies to the whole row. A mark beside a number applies to that number.
    The note below the table names the models it belongs to. A reason shared by more than half the rows
    may be stated once with its exceptions. A difference in file bits alone adds no mark to a front row.
  - Gray, and out of the colors, with the reason in a note below the table: the reply was broken (it is empty, it is no
    language, or it does not come from the question at all), or the number is known to belong to another file or to be another
    number than the row says. A gray number takes no color from the others.
  - A prompt speed that is only known as a range (LiteRT-LM where a run did not time its first step, 16.4) shows one estimate
    inside that range in large type, marked "estimate". The range and the engine's own number stand small
    beside it. The estimate uses the first step that is usual for such a run. Where the run's own record says how long that step
    was at most, it uses this longest step; otherwise it is the usual step of that kind of device, processor and pass. Where the
    first step of the same file was timed in other launches on the same phone, it uses their median, and the page says "first
    step from another run".
  - Where a faster public form of a runtime has been measured, the row shows the number of that form and is colored by it.
  - Memory has no color between two runtimes. Nothing is counted from colors.
- A number that was typed in from a report, for every runtime alike: where nobody can download the report's file, a stored
  record with a public file takes its place. A record of an older version takes it only when it is faster. A typed number that
  stays says "its file is not public" where that is so.
- In the Markdown tables, `ranks` calls a number the best of its row when it has an order ahead of every other number of
  the same place of compute. An order that is read from an older session, or
  that holds only by the counted size of 16.7, no. 6, gives no color there. A number whose reply fails the check of §12 is left
  out first, and so is a second file of the same runtime. No note beside the number says which ones were left out.
- A program can hand over open questions in a file (`read_questions` has the format, `question_cell` the words for a cell). A
  line, key or filter that is not known here stops the reader. A line that asks what a rule of this section answers from the
  records (`ANSWERED_BY_A_RULE`: the state, the clocks, the launches in turns) has no say there. What nobody has measured takes
  no order away. On a phone's CPU llama.cpp may be faster with a Q4_0 file than with the file of the row: the row and the order
  say that this file was not tried (`UNTRIED_FILE`).
- A number has the mark `⇡` in the leaderboard and dashboard when its runtime has a faster public form than
  the one it ran in, and a note names that form (`faster_form`). A form counts when somebody measured its gain or its maker
  names it. The forms come from `methodology/fastest-forms.tsv`. The mark itself changes no order. The measured size of the form
  behind it can (16.7, no. 6).
- `scripts/pair.py` compares by `regime` and does not read these rules yet.
- To revert: let `unlike` return an empty list; the marks go with it.

## 17. A speed at a long input is shown only with a sound answer at that length  <!-- slug: long-context-rule -->

Since 2026-12-23, for inputs of 3,072 tokens and more (`render_leaderboard.LONG_CONTEXT_TOKENS`), where a run lasts
minutes on a phone's CPU and a file or an engine that answers a short prompt can fail on a long one. The lists are
`matrices/dashboard-longinput-v1-*.cells` (`scripts/long_inputs.py`). It adds to cpu-cap-rule (§13), it does not replace
it: a phone lowers its CPU clock during such a prompt as a rule, so a run counts at any fall, with the deepest fall
beside the number (a protocol run from the engine release on that §13 names).

A page that shows these lists has to follow this section.

- **The answer.** A `native-benchmark-<P>x<D>` run forces its token counts and prints no text. Its number stands with a
  `long-context-<N K>-gen256` answer: the same real text for every engine. An answer speaks only for a speed of the same
  device, arm, model file, engine version and context. Where it failed, the speed is not shown and has no order
  (`text-check-rule`). Example: on the Galaxy S26 GPU LiteRT-LM v0.16.0 answered Qwen3 1.7B (4-bit) with blank lines after
  a 2K prompt, at a normal-looking rate (§12). Where the answer is missing, comes from another file, context or version, was not checked, or
  its run ended badly (`run-ended-rule`) or on another device, the speed is shown with these words. Where a text row was made again,
  the replies of the second try are the ones that are read, and they speak for the speed. A page may colour it like the
  numbers beside it, and no order is read from it.
  On Android the runner checks the text of every engine these lists run, llama.cpp's on the CPU included.
- **Who is faster is not decided here.** `render_leaderboard.long_context_answer` says what is open about the answer, as an
  open question on the number; the one function that orders two numbers reads it with everything else it asks for
  (`same-state-rule`). A list file is one session and holds every runtime of its comparisons.
- **The context is the same for every runtime**, for the answer and for the speed, and is stated: N K for (N-1)K tokens in
  and 256 out. `long-context-4096-gen256` with its answer needs about 4,207 tokens, so the answer of a 4K context is
  `long-context-3072-gen256`. A LiteRT-LM file whose cache is shorter than a row needs keeps its row, excluded, with the
  length it holds (`scripts/litertlm_context.py` reads it from the file). The lists run one file per runtime at every length:
  on the Mac its own file from `matrices/mac-weekly-v1.cells`, on the phone the file from the weekly same-bits lists. Where
  another file of a runtime has run at a length too, the page shows the faster one there (16.7).
- **Every build is a release the pin tables pin**: on a phone the GPU builds are the ones `android/engine-pins.json` has for
  the release its CPU rows run. llama.cpp's CPU rows run that release's file for Snapdragon phones too, kept on the CPU
  (`-ngl 0 --device none`). No list names a build by hand.
- **A length that is not measured says why.** Its rows stay in the list, excluded, with the reason that belongs in the empty
  place (on the Galaxy S26: 16K and 32K).
- What stays different and is stated, not corrected: the pieces in which a prompt is read. LiteRT-LM takes the lengths
  that its file has graphs for (Qwen3 0.6B: 128 and 1,024 tokens). In the text tasks MLX's Swift package takes its own step,
  512 tokens for most models (Gemma 3's text class 128), and our runs of its Python package pass 2,048; the 1,024 / 256 task
  has a rule of its own (16.8). llama.cpp takes 512, and its Snapdragon build 1,024 in the text rows on the GPU and the NPU.
  Nor is the room for tokens the same: llama-bench sizes its context to the test (P + D), LiteRT-LM allocates all N K; MLX
  grows its cache.
- Not settled: a slower engine works longer, gets hotter and meets a deeper fall. That is part of what a user sees and is
  not corrected. How deep the mean ceiling lay over the counted pass is not recorded yet.
- To revert, stop reading `long_context_answer`; no stored record or summary column depends on it.
