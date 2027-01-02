# Measurement methodology

How every number in [`results/summary/`](../results/summary/) is defined, sampled, and reported.

## Wall clock

All time measurements use `Date.timeIntervalSinceReferenceDate` (a `CFAbsoluteTime` snapshot) on the same thread that drives generation. We **do not** use `DispatchTime.now()` because we want elapsed wall time across thread hops, and we **do not** use `Process.systemUptime` because it pauses while the device is asleep, which we want to capture as a real anomaly.

### TTFT (time to first token)

`TTFT = t_first_token_decoded - t_generate_called`

Includes prefill of the prompt. Reported in **milliseconds**, not seconds, because for short prompts on fast runtimes the value is dominated by sub-second prefill.

In the text tasks on the Mac and iPhone this is the test app's own clock. It stops at the first streamed text. LiteRT-LM hands a text over one or more tokens late, so for it the value is an upper bound. With LiteRT-LM v0.21.0 the first text appears about two reply steps after the reply starts: the first step reads the prompt's last token, and the runtime shows each piece of text only when the next token is ready. Qwen3 starts with a hidden think tag, so there it is about four. The other records carry what the engine or its tool reports:

| record | `firstTokenLatencyMS` | a clock? |
|---|---|---|
| LiteRT-LM on Android and Windows, and every LiteRT-LM native benchmark | the engine's "Time to first token" = the prompt's time + one **mean** decode step (`runtime/engine/io_types.cc`, `GetTimeToFirstToken`, v0.19.0 to v0.21.0) | no, computed; the tables show another number, below |
| ONNX Runtime GenAI | the prompt + the first `GenerateNextToken` | yes; on Android the tables add what lies before, below |
| ExecuTorch | `first_token_ms - inference_start_ms`, taken when the prompt call returns | yes; same window as prefill. The clock of its Gemma 4 runner starts after the question is cut into tokens, below |
| MLX, llama.cpp and Core AI native benchmarks in the Mac and iPhone app | the prompt's time | yes; same window as prefill |
| `llama-server` on Android and in the Windows matrix | `timings.prompt_ms` in the reply stream (`android/bench/parsers.py`, `parse_llama_server`) | yes, from the start of the server's prompt pass through the first pick, excluding delivery to the client |
| `llama-cli` and `llama-bench` on Android and Windows | absent | - |

LiteRT-LM leaves the prompt's last token to the first decode step. On the Galaxy S26 GPU this step can include sampler setup in a new process. For v0.21.0 text tasks through 2026-12-23 UTC, the attached SM-S942Q and the SM-S942U1 lab pool together had 198 first passes and 111 second passes with an explicit `conditions.iterationIndex`. Each pass covered 15 model IDs. The first step took 181 to 378 ms on pass one and 15 to 170 ms on pass two. On 27 December 2026 the summary held 260 first passes of v0.21.0 text tasks on this GPU. Their first token came 151 to 367 ms later than the time that LiteRT-LM reports, with a median of 216 ms.

In v0.21.0 the engine logs a clock that covers this step ("Init to first token"). `android/bench/parsers.py` derives `firstStepMS` from it. In the summary, `first_step_ms` is this pass's value. For launches with multiple passes, `first_step_warm_ms` gives pass two for the first record and the record's own pass thereafter (`scripts/build_summary.py`, `first_step_of`). Added to the prompt's clock `firstStepMS` is an upper bound, because a part of it can lie before the prompt. On the Mac and iPhone the first streamed text gives an upper bound (`first_step_max_ms`). `./bench compare` on Linux takes the bound from the engine's clock, less the time from the engine's opening to the run.

A first text can also come so late that it says nothing about the first token: LiteRT-LM v0.16.0 held back the first 401 to 476 tokens of Qwen3-1.7B's short chat and about 72 of MiniCPM5-1B's, and in three records the program stood still for ten minutes. In four records of gemma-3-270m (v0.18.0) no text was handed over and the time is 0 ms. The summary leaves `ttft_ms` and `first_step_max_ms` of such a run empty and gives the reason in `ttft_left_out` (`scripts/build_summary.py`, `first_text_late`); a table that then has no time prints it. The records keep their numbers.

`llama-cli` runs an empty pass while it loads and sets its clock back afterwards (llama.cpp b13368, `common/common.cpp`, `params.warmup`), and `llama-bench` warms up too. LiteRT-LM's command line has no such pass on CPU and GPU. So a comparison of prompt speed up to the first output token adds the first step of the same pass ("One clock for a comparison" below): the number of a first pass holds LiteRT-LM's start-up, that of a second pass does not. Where a comparison needs a first token that a run did not measure, it says that the value is estimated.

**One start on Android.** The time counts from the opening of a new conversation with the question at hand, for every engine. What an engine does before its own clock starts belongs to it; the summary has that part in `ttft_before_ms`, and the engine's own number stays in `ttft_engine_ms` (`scripts/build_summary.py`, `before_its_clock`).

- LiteRT-LM: from the log line "Creating conversation" to "Running single-turn conversation", 0.4 to 8 ms in the short chats of 2026-12.
- ONNX Runtime GenAI: the making of the generator (`generator_ms`), 58 to 179 ms in the same task. It sets the room for the context aside, which LiteRT-LM does while it loads. An app can make the generator before the question arrives; then the engine's own, shorter number is the right one, and the row names it. The time to cut the question into tokens is not on record and not in it.
- ExecuTorch: its Qwen3 runner reads the clock before it cuts the question into tokens. The one for Gemma 4 does so afterwards.
- A record with `metrics.questionToFirstTokenMS` has the whole time. One whose clock started late and that does not say by how much keeps its number as an estimate without an upper end.

**What the tables show for LiteRT-LM.** Where the engine only computed the number, the summary puts the time that was measured in its place: the prompt's time + the first step of the same pass (`first_step_ms`). Where no first step of the pass is on record (every version before v0.21.0, and the forced runs on the Mac and iPhone), the number is an estimate: the prompt's time + a first step chosen as for the prompt speed of the same row (that of runs that are alike, else the longest that the run's own clock allows, else that of a file of the same name in another version, else the usual one in `first-steps.tsv`; LiteRT-LM's own sum where nobody ever timed one). The least it may be is the prompt's time alone. The most is the prompt's time + the longest first step that the run's own clock allows; without such a clock there is no upper end, because what other runs took does not bound this one. Green goes by the estimate shown when both ends are known. An order must hold between the two ends. Where the opening of the conversation is on record, the number and its ends hold it. The columns are `ttft_ms`, `ttft_how`, `ttft_least_ms` and `ttft_most_ms` (`scripts/prompt_clock.py`, `shown_first_token`). Two versions of LiteRT-LM are compared by `ttft_engine_ms`, the engine's own sum for both, because the older one has no first step on record. A row also says what its time is (`ttft_about`). "First answer in a new process", for every runtime alike: it holds the engine's one-time set-up, for LiteRT-LM on a phone's GPU about 0.15 to 0.45 s, and it has no order against a number taken after a warm-up. And how much of it LiteRT-LM spends on a copy of the model's state for a later message (Qwen3.5 and LFM3 on phones' GPUs): that is the engine's default and a person waits for it, so it stays in the time.

### Prefill tok/s

`prefill_tok_s = prompt_token_count / prefill_time`

Where `prefill_time` is the wall time from `generate(...)` being called to the moment the first generated token's logits are produced. For runtimes that do not expose a separate prefill timer, we infer it as `TTFT - 1 / decode_tok_s` (i.e., subtract one decoded-token's worth of time).

**One clock for a comparison.** The tables show the rate each engine reports. An order between two runtimes is read from another number, the same for all: prompt tokens / (time from the start of the prompt to the first output token) (`scripts/prompt_clock.py`). For most engines the two are the same, because their prompt clock stops at the first output token or when the scores it is picked from are ready:

| runtime | where its prompt clock stops | source |
|---|---|---|
| LiteRT-LM | one step before the first output token | v0.21.0 `runtime/core/tasks.cc:740-742` |
| llama.cpp, server and app | after the first token is picked | b13368 `tools/server/server-context.cpp:4884-4892`; `LlamaCppRuntime.swift` |
| llama.cpp, `llama-bench` | when the scores are ready | b13368 `tools/llama-bench/llama-bench.cpp:2471-2501` |
| MLX | at the first token | mlx-swift-lm ca661dc6 `Libraries/MLXLMCommon/Evaluate.swift:3106-3109` |
| MLX, the Python package | at the first token | mlx-lm 0.32.2 `mlx_lm/generate.py:733-737`; `scripts/mlxlm_mac.py` records its `prompt_tps` |
| Core AI | at the first token | `CoreAIRuntime.swift` |
| ExecuTorch | at the first token; its Gemma 4 runner when the scores are ready | v1.5.1 `extension/llm/runner/text_llm_runner.cpp:215-216`, `examples/models/gemma4/runner/gemma4_runner.cpp:672-684` |
| ONNX Runtime GenAI | when the scores are ready | v0.17.0 `benchmark/c/main.cpp:373-375`; `scripts/ortgenai_mac.py`, `android/ortgenai/ortgenai_run.cpp` |

LiteRT-LM's first step is added to its prompt time. It is the measured step of the same pass as far as it lies in the reply's clock (`first_step_in_reply_ms`). What the engine does between its two clocks is no reading of the prompt: LiteRT-LM copies the state of a recurrent model there for a later message (v0.21.0 `runtime/conversation/conversation.cc:1295-1302`). The time to the first token holds it, the prompt speed does not. After a reply that held a thinking part the engine copies the state back and reads the reply again without that part (`:1151-1160`, `:1624`). The log shows that by a second prompt turn, but not how long the copy took, so the step is short by it: at least 25 ms for LFM3-1.7B in a second pass on the Galaxy S26's GPU. Where less than half an average reply step is left, an average step is added, and the speed is called an estimate, between the whole first step and what is left of it; where the run has none, the median of the measured steps of runs that are alike in device, model file, engine version, task and state. Where the pass did not time it, the speed is a span and is called an estimate: at most the engine's own rate, at least the rate with the longest first step that the run's own clock allows. On the Mac and iPhone that is `first_step_max_ms`. An older 1,024 / 256 record there has none, and nobody knows its lower end. An order has to hold over the whole span. In the short chat and the 1K text on the Mac and the iPhones the time from the call to the first text was read the same way for every runtime (`ttft_clock` is `call to first text`). A table prints and colours the prompt over that time there, for all of them. Elsewhere it prints one number inside the span and colors it if the slow end is known and the number is among the fastest (`up_to_first_token` in `scripts/prompt_clock.py`): the speed with the run's own upper bound, else with the step that another version or text measured with the same file, else with the first step that is usual for the device, the processor and what came before the pass (`methodology/first-steps.tsv`, counted on the runs that timed it). That file has two sizes of the step: `whole`, and `in_reply`, the part of it in the reply's clock. The number has the part, as a speed with a measured step has; the whole belongs to the time to the first token. The lines of the Mac and the iPhones have no part: they are upper bounds of both. Where nobody ever timed such a pass, it is the engine's own rate with "or less", and the note names the speed with one average reply step. With no bound on record LiteRT-LM can be behind and never ahead. A runtime whose prompt clock is not known has none either.

### Decode tok/s

`decode_tok_s = generated_token_count / generate_time`

Where `generate_time` excludes the prefill window. This is the steady-state generation rate the user feels. The records hold what each engine or program counts, and they do not all count alike:

| who | divides |
|---|---|
| llama.cpp's own tools from b11469 on (`tools/server/server-common.h`, `n_gen_steps`), ONNX Runtime, ExecuTorch's `llama_main`, the forced runs of llama.cpp and Core AI in our program | the steps after the first token by their time |
| llama.cpp, MLX and Core AI in the Mac and iPhone program's text tasks, MLX's forced runs, MLX's Python package (`mlx_lm/generate.py`), ExecuTorch's Gemma 4 runner, `llama-cli` b8999 (its records hold no token count, so `reply_tps` cannot correct them) | all N tokens by the time of N - 1 steps: 0.8 % too high for 128 tokens, 0.4 % for 256. A reply of llama.cpp or MLX that ended by its stop token has N steps for its N tokens and is right |
| LiteRT-LM | N tokens by N steps. The first one makes the first output token. In a new process on a phone's GPU it also sets up the sampler and takes 200 to 900 ms, so the rate reads too low; v0.16.0 to v0.19.0 on the Mac and iPhone: as the line above, where our program timed the reply |

For fixed lengths on Android and in the Windows matrix, llama.cpp's `llama-bench` feeds a random token after each step. The other reply loops time the choice of the next token from the scores. In an [M4 Max GPU trial](../results/trials/2026-12-25-llama.cpp-reply-step-m4max-gpu/), `llama-bench` reported 1.5 % more reply tokens per second than the app's greedy loop for Qwen3 1.7B and 1.3 % more for Gemma 4 E2B.

The summary column `reply_tps` holds one number for all of them: the steps after the first output token over the time of those steps. `decode_tps` stays what the record holds. In the text tasks on the Mac and iPhone the number of LiteRT-LM is the steps between the first text and the last over the time that our program's clock read between them (`reply_by_our_clock`). From v0.17.0 on LiteRT-LM hands each text over one step late, and at the token limit the last two together, so N texts are N - 2 steps there; our program's own number for them, which counts N - 1, reads 0.8 % too high for 128 tokens and 0.4 % for 256. The corrected numbers of the other runtimes there are the same as that clock. On Android LiteRT-LM's first step is taken out where the log has it; `reply_least_tps` and `reply_most_tps` say how far the number may be off where the log does not say how much of the step lies inside the reply's clock, or where nobody timed it (`scripts/prompt_clock.py`, `reply_speed`; `scripts/build_summary.py`, `reply_counts_first_token`).

The tables and the orders of the Mac and the iPhones read `reply_tps` (`scripts/prompt_clock.py`, `one_clock`). Those of Android and Windows still show `decode_tps`. llama.cpp up to b12359 keeps its own number on the Mac and the iPhones: its reply clock starts before the first token there, so it reads up to 14 % lower than our program's clock of the same run.

### Launch settings that affect the clocks

- The Mac repeats a launch once if other programs used at least six cores in half or more of the readable passes or at least 10% of GPU time in any pass or launch.
  A zero CPU reading or one below the engine's own use has no vote. A launch without readings stands. One that stays busy keeps its number with the words "other programs ran beside a launch" (§16.2).
- The Windows matrix keeps the empty warm-up of `llama-server` at load, before pass one. The separate Windows PC comparison and Linux runs pass `--no-warmup`.
- Since 23 December 2026 the Android runner asks `llama-bench` for one prompt repetition and two reply repetitions. Earlier runs with five each count the first prompt and second reply where the log gives them.
- There is normally no rest inside a 1,024 / 256 launch. Some iPhone lists asked for one, and on Android `BENCH_WARM_REST` sets one.
- On Android llama.cpp uses four threads on the CPU. Its Snapdragon GPU and NPU runs follow the release script (six for b11469, four for b13368). The Android runner asks ExecuTorch for four CPU threads by default and eight on the Galaxy S26 (SM-S942Q).

### Total time

Wall clock from `generate(...)` call to the runtime returning a final completion event. Includes prefill + decode + any internal teardown.

Where a record holds no clock that runs from the call to its return, the table in `next/` adds the engine's own times of the same pass, up to the last token. Where the log of the run gives a limit for that pass, a sum beyond it is not used. The table says beside the number that it was added up. Where nobody knows whether the first step is already part of the engine's reply time, the total is an estimate, the middle between the sum with it and the sum without it.

In earlier text runs on the Mac and the iPhone our program gave LiteRT-LM no limit. It stopped its own clock at the last token asked for and let the engine write on until it stopped by itself or reached the end of its context (`ios/BenchmarkApp/Sources/Runtimes/MediaPipeRuntime.swift`, `cappedAt`). The return of such a call belongs to a longer reply, and nobody knows when the reply that was asked for would have come back. The table shows no total time for these runs and says why. Their other values stand.

## Memory

The number of an iPhone or Mac row is `phys_footprint` (`task_info(TASK_VM_INFO)`), in runs before 2026-06 `resident_size`; Android, Windows and ExecuTorch on the Mac read the resident memory of the engine's process. [memory.md](memory.md) names the counter and the window of every row; no order between runtimes is read from them. We track:

- `baseline` — sampled before the model is loaded
- `after_load` — sampled after the runtime reports the model is ready
- `peak_during_decode` — peak observed during the generation loop, sampled every 100 ms on a background queue
- `after_generation` — sampled 200 ms after generation completes (gives MLX/Metal a chance to release transient buffers)
  In “Short question” and “Long text” our Mac and iPhone app made this wait after every reply, outside the timed part, so it was also a pause before the next reply.
  The fixed-length tasks skip it. New runs on a Mac have no pause between replies, so that anyone can repeat them with the released programs of each runtime.
  Those on Linux and Windows and the fixed-length tasks have no such pause either, and only the other runtimes' Decode was lower after it.
  In [a trial on an M5 Max](../results/trials/2027-01-02-reply-pause-m5max-gpu/) Decode after 0.2 seconds was 17 to 20% lower for llama.cpp with Qwen3 0.6B and Qwen3.5 0.8B,
  13% lower with Qwen3 1.7B and the short question, and 4% or less with Qwen3 4B. With Qwen3 0.6B and the short question it was 17% lower for ONNX Runtime GenAI and 9% for MLX.
  LiteRT-LM's changed by less than 1%.
  In [one on an M4 Max](../results/trials/2027-01-02-reply-pause-m4max-gpu/) Decode moved by 2% or less, and the prompt speed of a short question was 16% lower for LiteRT-LM,
  38% for llama.cpp and 33% for MLX, that of a long text 3 to 5%.
  A number with the pause says so. On the M5 Max and on an iPhone it is not ranked against one without. An iPhone's record gives `reply_wait: 0` where there was none.
  The first reply of a launch has no such pause before it. On a Mac its prompt speed, time to first token and total time also depend on which programs ran before it.
  So on a Mac the same program is now started once before every launch, with the same file and question, for one token and without counting it. The usual rest
  lies between the two. Such a first reply is not the wait of someone who opens the program for the first time that day.
- `after_unload` — only reported when the runtime exposes an unload API

We **do not** use `os_proc_available_memory()` because it reports a different number on different iOS versions and is not directly comparable to historical data.

## Thermal

`ProcessInfo.processInfo.thermalState` enum values, sampled every 1 s during the run. Reported:

- `before` — value at the moment the user taps **Run**
- `peak` — worst (highest) state observed
- `after` — value when the generation ends

The records of the Mac and iPhone runners also hold `decodeRateRollingWindow`: decode tok/s over the last 5 s, one value a
second, empty for a reply under 5 s. The app draws it; no table here shows it.

## Storage

The Android records hold the model file's size in bytes (`model.bytes`). App and tokenizer sizes are not measured.

## Charging / low-power state

Both can dramatically change measured throughput. We record:

- `UIDevice.current.batteryState`
- `UIDevice.current.batteryLevel`
- `ProcessInfo.processInfo.isLowPowerModeEnabled`

The record keeps all three. Only `./bench pair` uses the battery state: its table names the arms that were charging, and it
gives no number when the counted runs differ in it. No other table marks such a run.

## Cancellation latency

The interval between calling the runtime's `cancel()` (or task cancellation) and the runtime acknowledging stop (final `.info` event or completion handler). Critical for chat-style apps. Not measured yet: `cancellationLatencyMS` is always empty.

## Which records count

Every number in the tables comes from files under `results/raw/`. `scripts/build_summary.py` looks in the root of that folder and one session folder down.

- It reads `.json` records directly inside `app-path*` and `device-jsonl` folders.
- It reads `.jsonl` files directly in the root or a session folder.
- When a runner repeated a row the same night, it also reads the first launches (`build_summary.made_again`).
  They are in `*.json.attempt1` on Android, `device-jsonl-flagged/` on an iPhone and `*.jsonl.attempt1` on a Mac.

A record that is there twice (the same `id`) counts once.

Console logs, profiles and probes are not separate runs. Some logs supply missing measurements.
Launches set aside by hand stay in the repository for inspection.
A session made with `./bench compare` (it has a `compare.json`) gives its own report and does not change the public tables.

A record that is read can still be left out of a number, for example when its launch ended badly or built the engine's caches.
[fairness-rules.md](fairness-rules.md) says which ones.

On 24 December 2026, 1,016 of the 19,081 summary rows had `first` in `made_again`. They came from the first attempts above.
The other records lay directly in a session folder or in its `app-path-android`, `app-path-native`, `app-path-cli` or `device-jsonl` folder.
No row came from `incomplete-*`, `quarantined-*` or `results/trials`.

Runs on lab phones (`ddp` in the name) are never mixed with those of our own phones.

## Reporting precision

- Times in seconds: 2 decimal places.
- Times in milliseconds: integer.
- Tokens/sec: 1 decimal place.
- Memory: integer MB.

We don't pretend to more precision than the underlying sampling supports.
