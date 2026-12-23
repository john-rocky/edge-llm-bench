# Measurement methodology

How every number in [`results/summary/`](../results/summary/) is defined, sampled, and reported.

## Wall clock

All time measurements use `Date.timeIntervalSinceReferenceDate` (a `CFAbsoluteTime` snapshot) on the same thread that drives generation. We **do not** use `DispatchTime.now()` because we want elapsed wall time across thread hops, and we **do not** use `Process.systemUptime` because it pauses while the device is asleep, which we want to capture as a real anomaly.

### TTFT (time to first token)

`TTFT = t_first_token_decoded - t_generate_called`

Includes prefill of the prompt. Reported in **milliseconds**, not seconds, because for short prompts on fast runtimes the value is dominated by sub-second prefill.

In the text tasks on the Mac and iPhone this is the test app's own clock. It stops at the first streamed text. LiteRT-LM hands a text over one or more tokens late, so for it the value is an upper bound. The other records carry what the engine or its tool reports:

| record | `firstTokenLatencyMS` | a clock? |
|---|---|---|
| LiteRT-LM on Android and Windows, and every LiteRT-LM native benchmark | the engine's "Time to first token" = the prompt's time + one **mean** decode step (`runtime/engine/io_types.cc`, `GetTimeToFirstToken`, v0.19.0 to v0.21.0) | no, computed |
| ONNX Runtime GenAI | the prompt + the first `GenerateNextToken` | yes |
| ExecuTorch | `first_token_ms - inference_start_ms`, taken when the prompt call returns | yes; same window as prefill |
| MLX, llama.cpp and Core AI native benchmarks | the prompt's time | yes; same window as prefill |
| llama.cpp's own tools on Android and Windows | absent | - |

LiteRT-LM leaves the prompt's last token to the first decode step, so its first output token comes one step after its prompt clock stops. That step is not a mean one. In a new process on a phone's GPU it also sets up the sampler. In the stored logs of the Galaxy S26's GPU to 2026-12-23 (v0.21.0, 15 models, two phones) it takes 181 ms (Xiaomi-OCR-0) to 378 ms (Qwen3.5-0.8B) in the first pass of a process, and 15 ms (Qwen3-0.6B) to 170 ms (Qwen3.5-0.8B) in the second one, against a mean step of 9 to 59 ms. From v0.21.0 on the engine logs a clock that covers the step ("Init to first token"). `firstStepMS` and the summary columns `first_step_ms` (this run's) and `first_step_warm_ms` (the second pass of the same process) are taken from it (`android/bench/parsers.py`, `litert_first_steps`; `scripts/build_summary.py`, `first_step_of`). Added to the prompt's clock `firstStepMS` is an upper bound, because a part of it can lie before the prompt: 1 to 30 ms for most models, 0.8 s for Qwen3.5-0.8B on the Pixel 11 Pro's GPU. On the Mac and iPhone the first streamed text gives an upper bound (`first_step_max_ms`). `./bench compare` on Linux takes the bound from the engine's clock, less the time from the engine's opening to the run.

A first text can also come so late that it says nothing about the first token: LiteRT-LM v0.16.0 held back the first 401 to 476 tokens of Qwen3-1.7B's short chat and about 72 of MiniCPM5-1B's, and in three records the program stood still for ten minutes. In four records of gemma-3-270m (v0.18.0) no text was handed over and the time is 0 ms. The summary leaves `ttft_ms` and `first_step_max_ms` of such a run empty and gives the reason in `ttft_left_out` (`scripts/build_summary.py`, `first_text_late`); a table that then has no time prints it. The records keep their numbers.

`llama-cli` runs an empty pass while it loads and sets its clock back afterwards (llama.cpp b13368, `common/common.cpp`, `params.warmup`), and `llama-bench` warms up too. LiteRT-LM's command line has no such pass on CPU and GPU. So a comparison of prompt speed up to the first output token adds the first step of the same pass ("One clock for a comparison" below): the number of a first pass holds LiteRT-LM's start-up, that of a second pass does not. Where a comparison needs a first token that a run did not measure, it says that the value is estimated.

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
| Core AI | at the first token | `CoreAIRuntime.swift` |
| ExecuTorch | at the first token; its Gemma 4 runner when the scores are ready | v1.5.1 `extension/llm/runner/text_llm_runner.cpp:215-216`, `examples/models/gemma4/runner/gemma4_runner.cpp:672-684` |
| ONNX Runtime GenAI | when the scores are ready | v0.17.0 `benchmark/c/main.cpp:373-375`; `scripts/ortgenai_mac.py`, `android/ortgenai/ortgenai_run.cpp` |

LiteRT-LM's first step is added to its prompt time. It is the measured step of the same pass (an upper bound: for most models 1 to 30 ms of it can lie outside both clocks, for Qwen3.5-0.8B on the Pixel 11 Pro's GPU 0.8 s); where the run has none, the median of the measured steps of runs that are alike in device, model file, engine version, task and state. Where nobody measured it, the speed is a span and is called an estimate: at most the engine's own rate, at least the rate with the longest first step the records allow. On the Mac and iPhone that is the run's own upper bound (`first_step_max_ms`). An older 1,024 / 256 record there has none; every pass of it ran on a new engine, and it takes the longest bound of any pass of the text tasks on the same device and model. An order has to hold over the whole span. With no step and no bound on record there is no order. A runtime whose prompt clock is not known has none either.

### Decode tok/s

`decode_tok_s = generated_token_count / generate_time`

Where `generate_time` excludes the prefill window. This is the steady-state generation rate the user feels.

### Total time

Wall clock from `generate(...)` call to the runtime returning a final completion event. Includes prefill + decode + any internal teardown.

## Memory

Sampled with `task_info(TASK_VM_INFO)`: `phys_footprint`, the number iOS limits an app by, with `resident_size` beside it.
[memory.md](memory.md) says what each counts. We track:

- `baseline` — sampled before the model is loaded
- `after_load` — sampled after the runtime reports the model is ready
- `peak_during_decode` — peak observed during the generation loop, sampled every 100 ms on a background queue
- `after_generation` — sampled 200 ms after generation completes (gives MLX/Metal a chance to release transient buffers)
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

## Reporting precision

- Times in seconds: 2 decimal places.
- Times in milliseconds: integer.
- Tokens/sec: 1 decimal place.
- Memory: integer MB.

We don't pretend to more precision than the underlying sampling supports.
