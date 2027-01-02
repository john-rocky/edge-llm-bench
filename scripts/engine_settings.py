"""Build the arguments and the record together, before starting the engine.

The Windows package worker also runs from a copy of this module beside the wheel.
Keep imports in the standard library and load the table only on the summary host.
"""
from dataclasses import dataclass, field
import functools
import json
import os
import re
import shlex


@dataclass
class Settings:
    record: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    batch: dict = field(default_factory=dict)
    args: list = field(default_factory=list)
    env: dict = field(default_factory=dict)
    template: dict = field(default_factory=dict)
    encode: dict = field(default_factory=dict)
    load: dict = field(default_factory=dict)
    send: dict = field(default_factory=dict)
    endpoint: str = ""
    command: object = None

    def flag(self, name, value=True):
        self.args.append(name)
        if value is not True:
            self.args.append(value)
        self.record[name] = value

    def keywords(self, **values):
        self.record.update(values)
        return values

    def environment(self, **values):
        self.env.update(self.keywords(**values))


def settings(route, *args, **kwargs):
    """Choose one route. Only the record crosses a process boundary as JSON."""
    return ROUTES[route](*args, **kwargs)


def package(lm, backend, context, cache=None, threads=None, ynnpack="auto",
            prefill=None, decode=None, api="shared", device=None, prompt=None, drafter=None):
    """The three package interfaces take different backend objects and drafting switches."""
    s = Settings(dict(backend=backend))
    if device is None:
        if api in ("mac", "check"):
            device = getattr(lm.Backend, backend.upper())()
        elif backend == "gpu":
            device = lm.interfaces.GPU()
        else:
            device = lm.interfaces.CPU(**s.keywords(thread_count=threads))
    elif backend == "cpu":
        s.record["thread_count"] = threads
    s.options = dict(backend=device)
    native = prefill is not None
    if prompt is not None:
        if not native:
            raise ValueError("a native prompt needs --prefill")
        s.options["prompt"] = prompt
        s.record["prompt"] = "text"
    if native and api == "shared":
        s.options.update(s.keywords(prefill_tokens=prefill, decode_tokens=decode))
    s.options.update(s.keywords(max_num_tokens=context))
    if api in ("windows", "shared") and backend == "gpu":
        cache = ":nocache"
    if cache is not None:
        s.options["cache_dir"] = cache
        s.record["cache_dir"] = ":nocache" if cache == ":nocache" else "directory"
    if ynnpack != "auto":
        s.options.update(s.keywords(enable_ynnpack=ynnpack == "on"))
    if native and api != "shared":
        s.options.update(s.keywords(prefill_tokens=prefill, decode_tokens=decode))
    if not native:
        s.options["enable_benchmark"] = True  # counters only
    if api == "shared" or drafter:
        mode = lm.SpeculativeDecodingMode[drafter.upper()] if drafter else lm.SpeculativeDecodingMode.OFF
        s.options["speculative_decoding_config"] = lm.SpeculativeDecodingConfig(mode=mode)
        s.record["speculative_decoding_config.mode"] = getattr(mode, "name", mode)
    elif native and api == "mac":
        s.options.update(s.keywords(enable_speculative_decoding=False))
    if api == "windows":
        # The standalone worker supplies its mode before the common options.
        first = ("prefill_tokens", "decode_tokens") if native else ("enable_benchmark",)
        s.options = {**{k: s.options.pop(k) for k in first}, **s.options}
    return s


def litert_mac(lm, context, ring, drafter, prefill, budget):
    s = package(lm, "gpu", context, ":nocache", prefill=prefill, decode=budget, api="mac-gpu", device=lm.Backend.GPU(), drafter=drafter)
    if ring:
        s.options.update(s.keywords(use_ringbuffers_local_attention=True))
    return s


def conversation(lm, budget, kind="stream", thinking=None):
    s = Settings()
    if kind == "mac-gpu":
        s.options.update(s.keywords(filter_channel_content_from_kv_cache=False))
        s.options["sampler_config"] = lm.SamplerConfig(**s.keywords(top_k=1, top_p=1.0, temperature=1.0, seed=0))
    elif kind in ("answers", "check", "mac"):
        s.options["sampler_config"] = lm.SamplerConfig(**s.keywords(top_k=1, temperature=0.0))
    if kind == "check":
        s.options["thinking_config"] = lm.ThinkingConfig(**s.keywords(enable_thinking=False))
        s.send = s.keywords(max_output_tokens=budget)
        return s
    s.options.update(s.keywords(max_output_tokens=budget))
    if kind == "mac":
        s.options.update(s.keywords(enable_speculative_decoding=False))
    elif kind in ("answers", "file"):
        s.options["extra_context"] = (s.keywords(enable_thinking=False) if kind == "answers" else
                                      None if thinking is None else s.keywords(enable_thinking=thinking))
    elif thinking is not None:
        option = s.keywords(enable_thinking=thinking)
        if kind == "mac-gpu":
            s.options["extra_context"] = option
        else:
            s.options["thinking_config"] = lm.interfaces.ThinkingConfig(**option)
    return s


def reported(output, mark):
    """Forward only a worker's explicit choices. Older workers sent no such object."""
    for line in output.splitlines():
        if line.startswith(mark):
            row = json.loads(line[len(mark):])
            if "engineSettings" in row:
                return {"engineSettings": row["engineSettings"]}
    return {}


def server(platform, model=None, host=None, port=None, threads=None, context=None, gpu=None, prefix=(), together=1,
           helper=None, spec_type="draft-mtp", draft_max=None, inside=False, log=None):
    """Keep the Windows PC, Linux comparison, weekly run and answer check in their own argument order."""
    s = Settings(args=list(prefix))
    if model is not None:
        s.args.extend(["-m", model])
    if platform == "linux":
        # Skip taskset's own -c. Only options after the model belong to llama-server.
        prefix = prefix[prefix.index("-m") + 2:] if "-m" in prefix else []
        for flag, value in zip(prefix, prefix[1:]):
            if flag in ("-t", "-tb", "-c"):
                s.record[flag] = value
    if platform == "prefix":
        s.flag("-t", str(threads))
        s.flag("-tb", str(threads))
        if context is not None:
            s.flag("-c", str(context))
        return s
    s.args.extend(["--host", str(host)])
    if port is not None:
        s.args.extend(["--port", port])
    if platform == "check":
        # llama-server divides -c among the questions it answers at a time.
        s.flag("-c", str((context or 2048) * together))
        s.flag("-np", str(together))
        s.flag("-t", str(threads))
        s.flag("--cache-ram", "0")     # by default the server keeps up to 8 GiB of old prompts, and no question here comes twice
        s.flag("--jinja")
        s.flag("-ngl", "99" if gpu else "0")
        if log:
            s.args.extend(["-lv", log])
        return s
    s.flag("--offline")
    if platform != "mac":
        s.flag("--device", gpu or "none")
    s.flag("-ngl", "99" if gpu or platform == "mac" else "0")
    if threads:
        s.flag("-t", threads)
        s.flag("-tb", threads)
    s.flag("-np", "1")
    if context is not None:
        s.flag("-c", context)
    s.flag("--no-warmup")
    s.flag("--no-cache-prompt")
    s.flag("--cache-ram", "0")
    s.flag("--no-context-shift")
    if platform == "mac":
        s.flag("--ctx-checkpoints", "0")
    s.flag("--jinja")
    s.flag("--reasoning-format", "none")
    server_drafting(s, helper, spec_type, draft_max, inside)
    if platform == "mac":
        return s
    if platform == "linux" and context is not None:
        s.flag("--ctx-checkpoints", "0")
    if platform == "pc" or context is not None:
        s.args.extend(["-lv", "4"])
    return s


def server_drafting(s, helper, spec_type, draft_max, inside):
    s.flag("--spec-type", spec_type if helper or inside else "none")
    if helper:
        s.args.extend(["-md", helper])
        s.flag("-ngld", "99")
    if (helper or inside) and draft_max is not None:
        s.flag("--spec-draft-n-max", str(draft_max))


def request(kind, prompt, budget=None, thinking=None, stream=True, top_1=False):
    """JSON keys stay in wire order. Only the settings go into the record."""
    s = Settings(endpoint="/v1/chat/completions")
    if kind == "matrix":
        for _ in range(2):
            prompt = prompt.removesuffix("\n")
    messages = [dict(role="user", content=prompt)]
    if kind == "matrix":
        s.options = dict(messages=messages, **s.keywords(stream=stream), timings_per_token=stream,
                         **s.keywords(cache_prompt=False))
        if budget is not None:
            s.options.update(s.keywords(max_tokens=budget))
        if top_1:
            s.options.update(s.keywords(temperature=0, top_k=1, repeat_penalty=1.0))
    elif kind in ("answers", "check"):
        s.options = dict(messages=messages, **s.keywords(temperature=0, max_tokens=budget))
        if kind == "answers":
            s.options.update(s.keywords(cache_prompt=False))
        thinking = False
    else:
        s.options = s.keywords(temperature=0, cache_prompt=False, stream=False)
        if kind == "native":
            s.endpoint = "/completion"
            s.options.update(prompt=[1] * 1024, **s.keywords(n_predict=budget, ignore_eos=True))
            return s
    if thinking is not None:
        s.options["chat_template_kwargs"] = s.keywords(enable_thinking=thinking)
    if kind == "text":
        s.options.update(messages=messages, **s.keywords(max_tokens=budget))
    return s


# The Mac runners and the leaderboard use the same model names and harness suffixes (fairness-rules.md §15).
MLX_SDPA_STAMP = "+mlx-sdpa-d512-min-kl-"
MLX_VARIABLE = {name: MLX_SDPA_STAMP + "1000000" for name in ("gemma-4-e2b", "gemma-4-26b")}


def mlx_variable(model_id):
    return next((stamp for name, stamp in MLX_VARIABLE.items() if name in model_id.lower()), None)


def mlx_mac(model_id):
    """The MLX core reads this environment at launch. Keep an explicit trial value."""
    s = Settings()
    stamp = mlx_variable(model_id)
    value = os.environ.get("MLX_SDPA_D512_MIN_KL", stamp.removeprefix(MLX_SDPA_STAMP) if stamp else None)
    if value is not None:
        s.environment(MLX_SDPA_D512_MIN_KL=value)
    return s


def mlx(budget, step=None, trust=None, model_id=None, together=1):
    s = mlx_mac(model_id) if model_id and trust is None else Settings()
    if trust is not None:
        s.load = s.keywords(trust_remote_code=trust)
        s.template = s.keywords(add_generation_prompt=True, enable_thinking=False)
    else:
        s.environment(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        s.record["_eos_token_ids"] = []
    s.options = s.keywords(max_tokens=budget)
    if step is not None:
        s.options.update(s.keywords(prefill_step_size=step))
    if together > 1:    # each question is read alone, as without a batch, and the replies are written together
        s.batch = dict(s.options, **s.keywords(completion_batch_size=together, prefill_batch_size=1))
    return s


def mlx_vlm(budget, model_id, helper=None, kind=None, block_size=None):
    """mlx-vlm, a Python tool on MLX. It ends a reply at the model's own stop. helper: the loaded helper model of a paired run, or None."""
    s = mlx_mac(model_id)
    s.environment(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    s.options = s.keywords(max_tokens=budget, temperature=0.0)
    s.template = s.keywords(tokenize=False, add_generation_prompt=True, enable_thinking=False)
    if helper is not None:
        s.options.update(s.keywords(draft_kind=kind), draft_model=helper)
        if block_size:      # as the helper's own page asks for; without it the helper's config decides
            s.options.update(s.keywords(draft_block_size=block_size))
    return s


def mlx_native(runtime, args):
    """Complete an iPhone launch, keeping an explicit step from the list or --app-arg."""
    s = Settings(args=list(args))
    task = next((v for k, v in zip(args, args[1:]) if k == "--task"), "")
    if runtime == "mlx-swift" and task.startswith("native-benchmark-"):
        if "--mlx-native-step" in args:
            s.record["--mlx-native-step"] = next((v for k, v in zip(args, args[1:]) if k == "--mlx-native-step"), "")
        else:
            s.flag("--mlx-native-step", "package")
    return s


def mlx_template(thinking=None):
    s = Settings()
    s.template = s.keywords(tokenize=False, add_generation_prompt=True)
    if thinking is not None:
        s.template.update(s.keywords(enable_thinking=thinking))
    s.encode = s.keywords(add_special_tokens=False)
    return s


def ort(context, telemetry, backend):
    s = Settings()
    s.template = s.keywords(add_generation_prompt=True)
    s.options = s.keywords(max_length=context, do_sample=False)
    if telemetry == "off":
        s.record["disable_telemetry_events"] = True
    if backend == "webgpu":
        s.record["register_execution_provider_library"] = backend
    return s


def ort_host(telemetry, overlay):
    s = Settings()
    s.environment(HF_HUB_OFFLINE="1")
    if telemetry == "off":
        s.environment(ORT_DISABLE_TELEMETRY="1")
    if overlay is not None:
        s.options = s.keywords(genaiConfigOverlay=overlay)
    return s


def executorch(binary, inputs, budget, warm, passes=1, threads=None):
    s = Settings(args=[str(binary), "--model_path", inputs["pte"], "--tokenizer_path", inputs["tokenizer"]])
    if inputs["runner"] == "llama_main":
        s.args.extend(["--prompt_file", inputs["prompt"]])
    else:
        s.args.extend(["--prompt", inputs["promptText"]])
    s.flag("--temperature", "0")
    s.flag("--max_new_tokens", str(budget))
    if threads:
        s.flag("--cpu_threads", str(threads))
    if passes > 1:
        s.flag("--passes", str(passes))
    elif warm:
        s.flag("--warmup")
    return s


def uzu(sdk, context, thinking, budget):
    s = Settings()
    r = s.record
    r.update(allow_ollama_usage=False, allow_lmstudio_usage=False, token_limit=budget)
    s.load = (sdk.EngineConfig.create().with_allow_ollama_usage(r["allow_ollama_usage"])
              .with_allow_lmstudio_usage(r["allow_lmstudio_usage"]))
    s.options = sdk.ChatConfig.create()
    if context:
        r["context_length"] = context
        s.options = s.options.with_context_length(sdk.ContextLength.Custom(context))
    r["sampling_method"] = "Greedy"
    s.send = sdk.ChatReplyConfig.create().with_token_limit(budget).with_sampling_method(sdk.SamplingMethod.Greedy())
    if thinking == "off":
        r["reasoning_effort"] = "Disabled"
        s.template = [sdk.ChatMessage.system().with_reasoning_effort(sdk.ReasoningEffort.Disabled)]
    return s


# Preserve quoting and option order in the phone shell and Windows job. The
# option tokens themselves are the names in the table. Paths, prompt inputs
# and reporting switches are the only exceptions.
INPUTS = {"--prompts_file", "-m", "-md", "-f", "-i", "-o", "-lv", "--model_path", "--prompt_file", "--tokenizer_path",
          "--input_prompt_file", "--prompt", "--litert_dispatch_lib_dir", "--host", "--port"}
SWITCHES = {"--warmup", "--benchmark", "--use_random_tokens", "-st", "--no-cache-prompt", "--no-context-shift"}


def flags(words):
    s = Settings(args=words)
    tokens = iter(words)
    for word in tokens:
        if not word.startswith("-"):
            continue
        key, equals, value = word.partition("=")
        if not equals:
            value = True if key in SWITCHES else next(tokens)
        if key not in INPUTS:
            s.record[key] = value
    return s


def phases(parts):
    """Keep distinct arguments in launch order, including a flag absent from one phase."""
    if len(parts) == 1:
        return parts[0]
    s = Settings()
    for key in dict.fromkeys(k for p in parts for k in p.record):
        values = [p.record.get(key) for p in parts]
        s.record[key] = values[0] if all(v == values[0] for v in values) else values
    return s


def with_settings(d, cmd, runtime, settings, flags):
    """Replace the flags a command already has and add any missing ones."""
    if not flags:
        return cmd
    if runtime == "executorch":
        end = f" 2>{d.EXECUTORCH_STDERR}"
        if "/llama_main " not in cmd or cmd.count(end) != 1:
            raise SystemExit(f"set={settings}: only ExecuTorch's llama_main takes it")
        for flag in flags.values():
            cmd, n = re.subn(rf" {flag.partition('=')[0]}=\d+(?= )", f" {flag}", cmd)
            cmd = cmd if n else cmd.replace(end, f" {flag}{end}")
        return cmd
    for flag in flags.values():
        name = re.escape(flag.split()[0])
        cmd, n = re.subn(rf"(?<= ){name} \d+(?= |$)", flag, cmd)
        cmd += "" if n else f" {flag}"
    return cmd


def android(d, *args, settings=None, **kwargs):
    command = _phone(d, *args, **kwargs)
    cmd, binname, *rest = command
    runtime = args[0] if args else kwargs["runtime"]
    backend = args[1] if len(args) > 1 else kwargs["backend"]
    # Both sides of a release comparison use the phone's setting for the build they run.
    default_onchip = "1" if d.phone_settings.llama_gpu_onchip(runtime, backend, kwargs.get("phone"),
                                                            kwargs.get("engine_build")) else None
    onchip = default_onchip
    if settings:
        task = args[3] if len(args) > 3 else kwargs["task"]
        options = d.settings_of("android", runtime, task, settings, backend)
        if problem := d.phone_settings.onchip_problem(options, kwargs.get("engine_build")):
            raise SystemExit(problem)
        onchip = options.pop("onchip", default_onchip)
        cmd = with_settings(d, cmd, runtime, settings, options)
        if cmd == command[0] and (onchip or "0") == (default_onchip or "0"):
            raise SystemExit(f"set={settings}: the row runs with that already, so there is nothing to compare")
    words = shlex.split(cmd)
    if words[:2] == ["sh", "-c"]:
        words = shlex.split(words[2])
    s = flags(words)
    if onchip is not None:
        s.environment(GGML_OPENCL_FA_GMEM=onchip, GGML_OPENCL_KERNEL_CACHE_DEBUG="1")
    s.command = (cmd, binname, *rest)
    return s


def ddp_et(d, model, task, prompt, binary, et, budget, backend, two_pass, warm=False):
    tokenizer, rendered = d.executorch_device_paths(model, task)
    source = f"--prompt_file={rendered}" if et["runner"] == "llama_main" else f'--prompt="$(cat {prompt})"'
    command = (f"./{binary} --model_path={model} --tokenizer_path={tokenizer} "
               + (f"--prefill_tokens={et['native'][0]} --decode_tokens={et['native'][1]}" if et["native"] else
                  f"{source} --temperature=0 --max_new_tokens={budget}")
               + (" --warmup" if warm else "")
               + d.executorch_threads_flag(backend)
               + (d.own_pass_flags("executorch", backend) if two_pass else ""))
    s = flags(shlex.split(command))
    s.command = command
    return s


def adapter(preference=None, visible=None):
    s = Settings()
    if preference is not None:
        s.record["GpuPreference"] = preference
    if visible:
        s.environment(GGML_VK_VISIBLE_DEVICES=visible)
    return s


def android_env(d, *args, extra=None):
    env = _environment(d, *args)
    if extra:
        env += "".join(f" {name}={value}" for name, value in extra.items())
    s = Settings(command=env)
    for pair in shlex.split(s.command):
        name, _, value = pair.partition("=")
        if name.startswith(("GGML_", "ORT_DISABLE_")):
            s.record[name] = "directory" if name.endswith("_DIR") else value
    return s


def _guessing(make):
    """engine_command's commands with GUESSING_OFF's flag at their end. The flat build is the pinned one; a side build older
    than the flag, or with no release in its tag, gets none (it refuses unknown words). drafter names the mode for a half of a
    pair, None for every other row; drafter_dev = llama.cpp's helper model on the phone where it is a file of its own."""
    @functools.wraps(make)
    def command(d, *args, engine_build=None, drafter=None, drafter_dev=None, **options):
        cmd, binname, *rest = make(d, *args, engine_build=engine_build, **({"pair": True} if drafter else {}), **options)
        flag, since, tag = d.GUESSING_OFF.get(binname, ("", (), ""))
        release = re.search(tag, engine_build or "")
        takes = flag and (not engine_build or release and tuple(map(int, release.groups())) >= since)
        if drafter:
            llama = binname in ("llama-cli", "llama-server")
            if drafter == "adaptive" and binname != "litert_lm_advanced_main":
                raise SystemExit("drafter=adaptive is for LiteRT-LM only")
            if binname not in d.DRAFTER_ON or not d.drafter_build(args[0], engine_build) or not llama and "--benchmark_prefill_tokens=0" not in cmd:
                raise SystemExit(f"drafter={drafter}: no helper model with {binname}{f' of {engine_build}' if engine_build else ''} "
                                 "in this task (matrices/README.md)")
            if llama and " -lv " not in cmd:
                cmd = cmd.replace(" -m ", " -lv 4 -m ", 1)
            if not llama:
                if d.LITERT_GREEDY_FLAG not in cmd:
                    cmd += f" {d.LITERT_GREEDY_FLAG}"
                rest[0] = "greedy"
            if drafter == "on":
                flag = (f"-md {drafter_dev} " if drafter_dev else "") + d.DRAFTER_ON[binname]
            elif drafter == "adaptive":
                flag = d.DRAFTER_ADAPTIVE
        if takes:
            cmd += f" {flag}"
        return (cmd, binname, *rest)
    return command


@_guessing
def _phone(d, runtime, backend, model_dev, task, prompt_dev, budget, max_tokens,
                   context_tokens, engine_dir=None, ynnpack=None, engine_build=None, bench_phase=None,
                   regime="cold", two_pass=False, ubatch=None, side_threads=None, phone=None, passes=None, native_prompt=None, pair=False):
    """The on-device command line for one run. Returns (cmd, binname, sampler, ctx_note).
    engine_dir = a side build ({ENGINES_DIR}/<tag>): the tool by absolute path; llama.cpp
    with every layer on the backend's device, LiteRT-LM on the NPU, or LiteRT-LM on cpu / gpu
    with the flat build's commands; its env comes from launch_env. ynnpack = True / False for
    --enable_ynnpack=true / false, None for no flag. bench_phase = one launch of a llama-bench run
    (LLAMA_BENCH_PHASES: its count flags, llama_bench_counts; a side build's flags on both);
    None = the one-process form. regime = "cold" (every row's default: one measured iteration in a
    fresh process, the command unchanged byte for byte) or "warm" (warm_capable rows only: the same
    command with --num_iterations=2 appended, one process, main() records iteration 2). two_pass =
    the text task twice in one process (counts_second_pass); without it llama-cli's one pass and
    LiteRT-LM's iterations as before; passes = how many it makes, None = PASSES. ubatch = -ub of llama.cpp's plain file on the CPU (ubatch_problem);
    None = no flag, the engine's own 512. side_threads = the -t of a build that is no Snapdragon one (a Windows row, which
    drops the flag); None = what the Snapdragon build's own script passes. pair = a row with drafter=: neither half thinks."""
    prompt_flag = ""
    if native_prompt == "text":
        if runtime != "litert-lm" or not task.startswith("native-benchmark-") or not prompt_dev:
            raise ValueError("native-prompt=text needs a LiteRT-LM native benchmark and a prompt file")
        prompt_flag = f"--input_prompt_file={prompt_dev} "
    passes = passes or d.PASSES
    if ubatch and d.ubatch_problem(runtime, backend, engine_build):
        raise SystemExit(d.ubatch_problem(runtime, backend, engine_build))
    if regime not in ("cold", "warm"):
        raise SystemExit(f"regime {regime!r}: cold or warm")
    if two_pass and task == "short-chat" and context_tokens is None and not (runtime == "litert-lm" and backend == "npu"):
        context_tokens = d.SHORT_CHAT_CONTEXT
    if regime == "warm" and not d.warm_capable(runtime, backend, task):
        raise SystemExit(f"--regime warm is a litert-lm native-benchmark-<P>x<D> row on cpu / gpu, onnxruntime-genai or executorch xnnpack "
                         f"(got {runtime} backend {backend} task {task}): the NPU build, llama.cpp and the "
                         "other runtimes have no in-process warmup iteration here")
    if runtime.startswith("litert-lm") and engine_dir and backend == "npu":
        # The NPU side build runs on the bundle's own KV cache: an AOT bundle's cache length is
        # fixed at export (no --max_num_tokens; main() names it from the bundle, ctx_note here
        # is the placeholder). The dispatch library is the build's own
        # (--litert_dispatch_lib_dir; unset, LiteRT-LM looks beside the model).
        if context_tokens is not None or task.startswith("endurance-"):
            raise SystemExit(f"litert-lm on the NPU runs on the bundle's own KV cache (task {task!r}, "
                             f"context-tokens {context_tokens}): an AOT bundle's cache is fixed at "
                             "export, and the endurance path is not wired")
        if task.startswith("native-benchmark-"):
            # Forced counts (advanced_main's benchmark mode, LiteRT-LM v0.19.1): P token ids with
            # no template (the default prompt's ids, resized to P with zeros), decoded for exactly
            # D tokens whatever they are (stop tokens are not read while a benchmark decode count
            # is set). The NPU executor splits the P ids over the bundle's prefill signatures, so
            # a bundle whose only prefill signature is P takes them in one call. Its
            # BenchmarkInfo is the count check (parsers.litert_native_counts). The hardware KV-cache
            # update keeps the build's default, on, said in the command (the prompt path's off
            # is the 2026-08-21 build's, below). No text: none is printed with P > 0.
            p, decode = task[len("native-benchmark-"):].split("x")
            core = (f"{engine_dir}/{d.LITERT_NPU_TOOL} --backend={backend} --model_path={model_dev} "
                    f"{prompt_flag}--benchmark --benchmark_prefill_tokens={p} --benchmark_decode_tokens={decode} "
                    "--async=false --use_hw_cache_update_for_npu=true "
                    f"--litert_dispatch_lib_dir={engine_dir}")
            return core, d.LITERT_NPU_TOOL, "engine-default", "aot-fixed"
        # A prompt task: --benchmark with no synthetic token counts keeps the real prompt and
        # prints BenchmarkInfo (without it advanced_main prints no rate; the reply is printed
        # whenever benchmark_prefill_tokens is 0 — LiteRT-LM main b12c62c7
        # runtime/engine/litert_lm_lib.cc).
        core = (f"{engine_dir}/{d.LITERT_NPU_TOOL} --backend={backend} --model_path={model_dev} "
                f"--input_prompt_file={prompt_dev} --max_output_tokens={max_tokens or budget} "
                "--async=false --benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 "
                f"--use_hw_cache_update_for_npu=false --litert_dispatch_lib_dir={engine_dir}"
                + (f" --num_iterations={passes}" if two_pass else ""))
        greedy = two_pass and d.SAMPLER_TOP_1 and d.litert_at_least(engine_build, 0, 19)
        return (core + (f" {d.LITERT_GREEDY_FLAG}" if greedy else ""), d.LITERT_NPU_TOOL,
                d.LITERT_GREEDY if greedy else "engine-default", "aot-fixed")
    if runtime.startswith("litert-lm"):
        ctx_note = context_tokens or "bundle-default"
        # the flat pinned build from the cwd; a cpu / gpu side build by absolute path
        tools = engine_dir or "."
        ynn = "" if ynnpack is None else f" --enable_ynnpack={str(ynnpack).lower()}"
        if task.startswith("native-benchmark-"):
            ctx = f" --max_num_tokens={context_tokens}" if context_tokens else ""
            # ONLY advanced_main consumes the benchmark token counts (verified
            # in v0.16.0 sources AND on device: the plain main ran its default
            # ~20-token prompt regardless of the flags).
            p, decode = task[len("native-benchmark-"):].split("x")
            # warm: advanced_main runs the benchmark --num_iterations times in one process, each in a
            # fresh Conversation with its own BenchmarkInfo (parsers.parse_litert_iterations), then an
            # Aggregated block that is not an iteration; appended last so the cold command is unchanged
            rest = f" --sleep_between_iterations={d.WARM_REST}s" if d.WARM_REST and backend == "cpu" else ""
            iters = f" --num_iterations={d.WARM_ITERATIONS}{rest}" if regime == "warm" else ""
            core = (f"{tools}/litert_lm_advanced_main --backend={backend} --model_path={model_dev} "
                    f"{prompt_flag}--benchmark --benchmark_prefill_tokens={p} "
                    f"--benchmark_decode_tokens={decode} --async=false{ctx}{ynn}{iters}")
            return core, "litert_lm_advanced_main", "engine-default", ctx_note
        # Zero synthetic counts keep the real prompt. advanced_main prints the thought
        # channel even when the cap cuts the reply short (v0.21.0).
        iterations = passes if two_pass else 2 if d.context_prompt(runtime, task, context_tokens) else 1
        ctx = f" --max_num_tokens={context_tokens}" if context_tokens is not None else ""
        core = (f"{tools}/litert_lm_advanced_main --backend={backend} --model_path={model_dev} "
                f"--input_prompt_file={prompt_dev}{ctx} --max_output_tokens={max_tokens or budget} "
                f"--num_iterations={iterations} --async=false --benchmark --benchmark_prefill_tokens=0 "
                f"--benchmark_decode_tokens=0 --use_session=false{ynn}")
        if d.litert_thinking_flag_ok(engine_build):
            core += f" {d.litert_thinking_flag(model_dev, pair)}".rstrip()
        if not two_pass:
            return core, "litert_lm_advanced_main", "engine-default", ctx_note
        rest = d.second_pass_rest(runtime, backend, engine_build)
        core += f" --sleep_between_iterations={rest}s" if rest else ""
        greedy = d.SAMPLER_TOP_1 and d.litert_at_least(engine_build, 0, 19)
        core += f" {d.LITERT_GREEDY_FLAG}" if greedy else ""
        return core, "litert_lm_advanced_main", d.LITERT_GREEDY if greedy else "engine-default", ctx_note
    if runtime == "llama.cpp":
        # The maker's number for phones (phone_settings.THREADS). It also matches the
        # taskset f0 mask (4 mid cores): llama-bench defaults to 9 threads, which busy-poll
        # against a 4-core mask and hang (measured: >5 min without output; -t 4 completes in
        # seconds).
        cpu_threads = f"-t {d.phone_settings.THREADS['llama.cpp']}" + (f" -ub {ubatch}" if ubatch else "")
        ctx = context_tokens or d.DEFAULT_LLAMA_CTX
        pick, sampler = ((d.parsers.LLAMA_GREEDY_FLAGS, d.LLAMA_GREEDY) if d.SAMPLER_TOP_1 else
                         (d.parsers.LLAMA_SAMPLER_FLAGS, d.LLAMA_SAMPLER))
        cpu_flags = f"-m {model_dev} {cpu_threads} -c {ctx} -n {max_tokens or budget} {pick}"
        if backend and not engine_dir:
            raise SystemExit(f"llama.cpp backend={backend} runs a side build: the cell needs "
                             "engine-build=<tag> (the pinned flat build is CPU-only)")
        if engine_dir and not backend:
            # A CPU side build (cells engine-build= without backend=; arm llama.cpp): another
            # build of the CPU arm, e.g. one built from source, laid out as a side build
            # ({ENGINES_DIR}/<tag>/{bin,lib}) so it never touches the flat pinned build. It runs
            # exactly as the flat build does (-t 4 under the CPU mask, the same flags); only
            # the tools' path and the libraries' dir (launch_env) differ, and the Snapdragon
            # file is told to stay on the CPU.
            tool_dir = f"{engine_dir}/bin"
            log, stay = (d.SNAPDRAGON_CPU_LOG, d.SNAPDRAGON_CPU_FLAGS) if engine_dir.endswith("-snapdragon") else ("", "")
            if task.startswith("native-benchmark-"):
                return (f"{tool_dir}/llama-bench -m {model_dev} {cpu_threads} {d.llama_bench_counts(task, bench_phase)} "
                        f"-o json{stay}"), "llama-bench", d.parsers.LLAMA_BENCH_SAMPLER, d.llama_bench_context(task, bench_phase)
            if two_pass:
                return d.llama_two_pass_command(tool_dir, cpu_flags + log + stay, prompt_dev, model_dev, backend, passes, pair), \
                    "llama-server", sampler, ctx
            think = f" {d.llama_thinking_flags(d.thinking(model_dev, pair))}".rstrip()
            return (f"{tool_dir}/llama-cli{'' if log else d.llama_log_flag(engine_dir)} -m {model_dev} {cpu_threads} -c {ctx} -f {prompt_dev} "
                    f"-n {max_tokens or budget} --temp 0 --top-p 1 -st{think}{log}{stay}"), \
                "llama-cli", d.llama_sampler(model_dev), ctx
        if engine_dir:
            # Side build, the wrapper's defaults (script_settings). -lv 4 comes before
            # --device: b11469's llama-cli logs errors only by default, ggml / llama INFO lines
            # sit at verbosity 4 in its logger (common_log_get_verbosity: INFO -> TRACE), and
            # it loads the backends while it parses --device, so the registry lines need the
            # level set first (2026-10-07 S26 smoke: -lv 4 after --device lost them, -lv 3
            # printed none of the device lines). llama-bench silences llama's log whatever
            # its flags: its records carry the JSON's devices / backends fields instead.
            tool_dir, device = f"{engine_dir}/bin", d.LLAMA_DEVICES[backend]
            threads = side_threads or d.script_settings(engine_dir)["threads"]
            if task.startswith("native-benchmark-"):
                ub = f" -ub {d.SIDE_UBATCH}" if backend == "npu" else ""
                return (f"{tool_dir}/llama-bench -m {model_dev} -t {threads} "
                        f"{d.llama_bench_counts(task, bench_phase)} -o json -ngl 99{ub} --device {device}"), \
                    "llama-bench", d.parsers.LLAMA_BENCH_SAMPLER, d.llama_bench_context(task, bench_phase)
            flags = f" {d.SNAPDRAGON_CHAT_FLAGS}" if d.SNAPDRAGON_CHAT_FLAGS else ""
            if two_pass:
                return d.llama_two_pass_command(
                    tool_dir, f"-lv 4{flags} -m {model_dev} -t {threads} -c {ctx} -n {max_tokens or budget} "
                    f"{pick} -ngl 99 -fa on -ub {d.SIDE_UBATCH} --device {device}",
                    prompt_dev, model_dev, backend, passes, pair), "llama-server", sampler, ctx
            think = f" {d.llama_thinking_flags(d.thinking(model_dev, pair))}".rstrip()
            return (f"{tool_dir}/{d.SNAPDRAGON_CHAT_TOOL} -lv 4{flags} -m {model_dev} -t {threads} "
                    f"-c {ctx} -f {prompt_dev} -n {max_tokens or budget} --temp 0 --top-p 1 -st{think} "
                    f"-ngl 99 -fa on -ub {d.SIDE_UBATCH} --device {device}"), d.SNAPDRAGON_CHAT_TOOL, d.llama_sampler(model_dev), ctx
        if task.startswith("native-benchmark-"):
            return (f"./llama-bench -m {model_dev} {cpu_threads} {d.llama_bench_counts(task, bench_phase)} -o json"), \
                "llama-bench", d.parsers.LLAMA_BENCH_SAMPLER, d.llama_bench_context(task, bench_phase)
        if two_pass:
            return d.llama_two_pass_command(d.DEV_DIR, cpu_flags, prompt_dev, model_dev, backend, passes, pair), "llama-server", sampler, ctx
        # -st (single-turn): b8999's llama-cli REJECTS --no-conversation ("not
        # supported") and then loops forever echoing "> " on stdin EOF —
        # measured as a silent 1800 s hang. Single-turn chat runs the template
        # once and exits; the model's template defaults apply (Qwen3: thinking
        # ON), the models of THINKING with their setting said aloud, disclosed
        # via conditions.chatMode / thinking.
        think = f" {d.llama_thinking_flags(d.thinking(model_dev, pair))}".rstrip()
        return (f"./llama-cli{d.llama_log_flag()} -m {model_dev} {cpu_threads} -c {ctx} -f {prompt_dev} "
                f"-n {max_tokens or budget} --temp 0 --top-p 1 -st{think}"), \
            "llama-cli", d.llama_sampler(model_dev), ctx
    if runtime == "executorch":
        # The family's runner (parsers.executorch_runner_for: the name; the recipe.json must
        # agree, run_cell main), run through sh -c so that its stderr goes to its own file
        # (EXECUTORCH_STDERR) while run_once takes its stdout; exec makes the runner the
        # process run_once's pgrep and timeout see. llama_main reads the prompt the host
        # rendered with the model's chat template, pushed beside the .pte
        # (executorch_device_paths; prompt_dev is the unrendered one);
        # gemma4_e2e_runner takes the unrendered prompt as --prompt and applies its own
        # turn template.
        runner = d.parsers.executorch_runner_for(model_dev)
        threads = d.executorch_threads_flag(backend, phone)
        if runner is None:
            raise SystemExit(f"executorch: no runner for {os.path.basename(model_dev)} "
                             "(parsers.executorch_runner_for knows Qwen 3 and Gemma 4)")
        if task.startswith("native-benchmark-"):
            # forced counts: et_native_bench (scripts/executorch/native_bench) drives the tag's
            # runner components with P token ids in one prefill call and D - 1 decode steps that
            # ignore EOS; no prompt file. Qwen 3 only: it builds llama_main's components.
            if runner != "llama_main":
                raise SystemExit(f"executorch: {task} runs {d.parsers.EXECUTORCH_NATIVE_RUNNER} over "
                                 f"llama_main's components, Qwen 3 exports only "
                                 f"(not {os.path.basename(model_dev)})")
            p, decode = task[len("native-benchmark-"):].split("x")
            binname = d.executorch_binname(backend, d.parsers.native_program(regime), engine_build)
            tokenizer_dev, _ = d.executorch_device_paths(model_dev, task)
            inner = (f"exec ./{binname} --model_path={model_dev} --tokenizer_path={tokenizer_dev} "
                     f"--prefill_tokens={p} --decode_tokens={decode}{' --warmup' if regime == 'warm' else ''}{threads} 2>{d.EXECUTORCH_STDERR}")
            return f"sh -c {shlex.quote(inner)}", binname, d.parsers.EXECUTORCH_NATIVE_SAMPLER, \
                context_tokens or "export-fixed"
        binname = d.executorch_binname(backend, d.parsers.EXECUTORCH_PASS_PROGRAMS[runner] if two_pass else runner, engine_build)
        tokenizer_dev, rendered_dev = d.executorch_device_paths(model_dev, task)
        prompt_arg = (f"--prompt_file={rendered_dev}" if runner == "llama_main"
                      else f'--prompt="$(cat {prompt_dev})"')
        inner = (f"exec ./{binname} --model_path={model_dev} --tokenizer_path={tokenizer_dev} "
                 f"{prompt_arg} --temperature=0 --max_new_tokens={max_tokens or budget}{threads}"
                 f"{d.own_pass_flags(runtime, backend) if two_pass else ''} 2>{d.EXECUTORCH_STDERR}")
        return f"sh -c {shlex.quote(inner)}", binname, d.parsers.EXECUTORCH_SAMPLER, \
            context_tokens or "export-fixed"
    if runtime == "onnxruntime-genai":
        if task.startswith("endurance-"):
            raise SystemExit("onnxruntime-genai has no endurance path (docs/ortgenai-arm-v1.md)")
        if not context_tokens:
            raise SystemExit("onnxruntime-genai needs --context-tokens: max_length, the KV cache it "
                             "allocates up front (cells context-tokens=)")
        if task.startswith("native-benchmark-"):
            # the engine's own benchmark tool, upstream benchmark/c v0.17.0 unchanged (pinned:
            # model_benchmark_sha256): P token ids drawn in [0, 99] (--use_random_tokens, no text,
            # no tokenizer, no earlier model run) appended in one AppendTokenSequences call, then
            # GenerateNextToken until P + D tokens with min_length = P + D, so EOS cannot end the
            # decode; one measured iteration per process, after no warmup, or after one (regime
            # "warm", -w 1: benchmark/c/main.cpp runs the same ids and the same number of tokens
            # on a generator of its own); -ml = the KV allocation every ORT row pins. The sampler is the folder's
            # genai_config.json search block (the tool sets only max_length / min_length).
            p, decode = task[len("native-benchmark-"):].split("x")
            core = (f"{d.ORTGENAI_DIR}/model_benchmark -i {model_dev} -e cpu -l {p} --use_random_tokens "
                    f"-g {decode} -r 1 -w {int(regime == 'warm')} -ml {context_tokens}")
            return core, f"{d.ORTGENAI_FOLDER}/model_benchmark", "genai_config.json search (model_benchmark sets none)", \
                context_tokens
        # the tool by absolute path (run_once's mksh note), its env from launch_env;
        # ortgenai_run applies the folder's chat_template.jinja, greedy, no min_length
        core = (f"{d.ORTGENAI_DIR}/ortgenai_run -i {model_dev} --prompt_file {prompt_dev} "
                f"-g {max_tokens or budget} -ml {context_tokens}"
                + (d.own_pass_flags(runtime, backend) if two_pass else ""))
        return core, f"{d.ORTGENAI_FOLDER}/ortgenai_run", "greedy", context_tokens
    raise SystemExit(f"unknown android runtime {runtime!r}")


def _environment(d, engine_dir=None, backend=None, runtime="llama.cpp", phone=None):
    """The env assignments in front of the engine command. The flat {DEV_DIR} build finds
    its shared libs in the cwd. A llama.cpp side build gets its own lib/ for them and for
    the Hexagon session's DSP libs, and the wrapper's Hexagon settings, in the official
    scripts/snapdragon/run.py order (for either device: the build loads every backend it
    ships), plus an OpenCL program cache of its own (unset, b11469 keeps one cache for
    every build under $TMPDIR/llama.cpp/cl-cache). The LiteRT-LM NPU build finds its
    dispatch and QNN libs in its own dir and the Hexagon skel in its dsp/, the system's
    DSP library dirs after it (the form of the build's own deploy script).
    onnxruntime-genai: its runtime dir holds the release AAR's libonnxruntime-genai.so +
    libmat.so and Maven's libonnxruntime.so, which GenAI dlopens from ORT_LIB_PATH;
    ORT_DISABLE_TELEMETRY=1 before the engine starts keeps the official build's telemetry
    off for the process (ortgenai_run refuses to start without it)."""
    if runtime == "onnxruntime-genai":
        return (f"LD_LIBRARY_PATH={d.ORTGENAI_DIR} ORT_LIB_PATH={d.ORTGENAI_DIR}/libonnxruntime.so "
                "ORT_DISABLE_TELEMETRY=1")
    if not engine_dir:
        return "LD_LIBRARY_PATH=."
    if runtime == "litert-lm" and backend != "npu":
        # a cpu / gpu side build: its tools load the accelerator and sampler libraries by
        # name (gpu_registry's "Dynamically loaded GPU accelerator(<file>)"), from here first
        return f"LD_LIBRARY_PATH={engine_dir}"
    if runtime == "litert-lm":
        return (f'LD_LIBRARY_PATH={engine_dir} '
                f'ADSP_LIBRARY_PATH="{engine_dir}/dsp;/system/lib/rfsa/adsp;/vendor/lib/rfsa/adsp;/dsp"')
    if not backend:
        # a llama.cpp CPU side build: its own lib/, no device settings; the Snapdragon file loads the Hexagon backend at its
        # start whatever runs where, and looks for the DSP's library here. It is linked to libOpenCL.so, which some phones have in
        # a folder that a shell's program does not search (phone_settings.library_folder)
        if not engine_dir.endswith("-snapdragon"):
            return f"LD_LIBRARY_PATH={engine_dir}/lib"
        more = d.phone_settings.library_folder(phone)
        return f"LD_LIBRARY_PATH={engine_dir}/lib{more and ':' + more} ADSP_LIBRARY_PATH={engine_dir}/lib"
    env = f"LD_LIBRARY_PATH={engine_dir}/lib ADSP_LIBRARY_PATH={engine_dir}/lib"
    if backend == "npu":
        env += f" GGML_HEXAGON_DEVICES={d.LLAMA_DEVICES[backend]}"
    poll = d.script_settings(engine_dir)["GGML_HEXAGON_OPPOLL"]
    return env + (f" GGML_HEXAGON_OPPOLL={poll}" if poll is not None else "") + f" GGML_OPENCL_KERNEL_CACHE_DIR={engine_dir}/clcache"


def _windows(d, row, model_filename, budget, gpu_substr, bench_phase, passes, native_passes):
    """run_cell.engine_command's argv for a Windows row, less Android-specific flags. The CUDA row takes the GPU
    row's line (every layer on the device, flash attention on): the --device it names is an Android device and is
    dropped here, and each release asset loads one GPU backend, so both GPU rows run the same words on their own asset.
    bench_phase names one launch of a llama-bench run; its GPU launches get their own asset's --device back
    (LLAMA_BENCH_DEVICE), which their JSON then states."""
    cmd = d.run_cell.engine_command(
        row.runtime,
        ("gpu" if row.backend == "cuda" else row.backend) or None,
        f"{{model:{model_filename}}}",
        row.task,
        f"{{job}}\\prompts\\{row.task}.txt",
        budget,
        None,
        row.ctx or None,
        engine_dir="E",
        side_threads=d.CPU_THREADS_DROPPED,
        ynnpack=row.ynnpack or None,
        bench_phase=bench_phase,
        regime=row.regime, native_prompt=row.native_prompt, drafter=row.drafter or None,
    )[0]
    if row.drafter:
        cmd = cmd.replace("--enable_thinking=true", "--enable_thinking=false")
        if row.server:
            cmd = cmd.replace(d.parsers.LLAMA_SAMPLER_FLAGS, d.parsers.LLAMA_GREEDY_FLAGS)
            if row.drafter == "on":
                draft = Settings()
                helper = f"{{model:{row.drafter_file}}}" if row.drafter_file else None
                server_drafting(draft, helper, row.spec_type, row.draft_max, not helper)
                cmd = cmd.replace(d.run_cell.DRAFTER_ON["llama-cli"], " ".join(draft.args))
    for shell, dos in d.THINKING_WORDS.items():
        cmd = cmd.replace(shell, dos)
    words, out = cmd.split()[1:], []
    while words:
        word = words.pop(0)
        if row.runtime == "llama.cpp" and (word in d.ANDROID_FLAGS or word == "-lv" and not row.backend and not row.drafter):
            words.pop(0)    # on the CPU -lv comes from BENCH_LLAMA_LENGTHS, a switch for the phones
        else:
            out.append(word)
    if row.native and row.regime == "warm":
        out = [f"--num_iterations={native_passes}" if w.startswith("--num_iterations=") else w for w in out]
    if row.two_launch:  # said out loud, whatever number of repetitions the phones' command line has
        while "-r" in out:
            del out[out.index("-r"):out.index("-r") + 2]
        out += ["-r", str(native_passes)]
    if row.two_launch and row.backend:
        out += ["--device", d.LLAMA_BENCH_DEVICE[row.backend]]
    if row.cpu_threads or row.threads and row.runtime == "litert-lm":
        out.append(f"--num_cpu_threads={row.asked_threads()}")
    elif row.two_launch and row.threads:  # each of the two launches takes one count
        out += ["-t", str(row.asked_threads(bench_phase))]
    elif row.threads:
        out += ["-t", str(row.threads), "-tb", str(row.asked_threads("prefill"))]
    if (row.runtime, row.backend) == ("litert-lm", "gpu"):
        # the flag reaches no adapter choice at this tag (ADAPTERS); each row still names the GPU it asks for
        out.append(f"--preferred_device_substr={d.ADAPTERS[row.adapter]['substr'] if row.adapter else gpu_substr}")
    if row.arm == "litert-lm-npu":
        # run_cell's NPU line carries a Qualcomm setting and a phone's dispatch dir: on the Intel dispatch the
        # engine's defaults (Google's page runs none of its NPU flags), the dispatch DLL beside the tool, and the
        # two iterations of the cpu / gpu rows, so that all three arms read the same regimes
        out = [w for w in out if not w.startswith(("--use_hw_cache_update_for_npu=", "--litert_dispatch_lib_dir="))]
        out += ["--litert_dispatch_lib_dir={tool_dir}", "--num_iterations=2", "--use_session=false"]
    if row.runtime == "litert-lm" and not row.native:
        out[out.index("--num_iterations=2")] = f"--num_iterations={passes}"
    for a in out:
        if a not in d.THINKING_WORDS.values() and d.UNSAFE & set(a):
            raise ValueError(f"{row.stem}: {a!r} contains a cmd.exe metacharacter")
    return out


def _server_args(d, args, ctx_checkpoints):
    """The llama-server words of a text row, from its llama-cli words (lab_args): every setting stays, the prompt file, the
    single turn and the template switch go into the request (server_request). Added: the flags the phones' server has too
    (parsers.LLAMA_SERVER_FLAGS: one slot as in llama-cli, no reuse of a prompt, no checkpoints of the cache inside the
    prompt), and a port the system picks, named in the server's log. ctx_checkpoints: another number of them, to measure
    what they cost (llama.cpp's own default is 32)."""
    out, words = [], list(args)
    while words:
        word = words.pop(0)
        if word in ("-f", "--chat-template-kwargs"):
            words.pop(0)
        elif word != "-st":
            out.append(word)
    flags = d.parsers.LLAMA_SERVER_FLAGS.split()
    if ctx_checkpoints is not None:
        flags[flags.index("--ctx-checkpoints") + 1] = str(ctx_checkpoints)
    return [*out, *flags, "--host", "127.0.0.1", "--port", "0"]


def endurance(backend, model, prompts, minutes, cap, context, stall, turn, mask):
    s = Settings()
    if mask:
        s.record["taskset"] = mask
    s.args = ["./litert_lm_endurance_main", f"--backend={backend}", f"--model_path={model}", f"--prompts_file={prompts}",
              f"--minutes={minutes}", f"--turn_cap={cap}", f"--context_tokens={context}",
              f"--stall_seconds={stall}", f"--turn_seconds={turn}"]
    s.record.update(flags(s.args).record)
    return s


def asr(backend, ctx):
    s = Settings()
    for name, value in (("backend", backend), ("num_threads", ctx["num_threads"]),
                        ("overlap_ratio", ctx["overlap_ratio"]), ("text_merger_type", ctx["text_merger"])):
        s.flag("--" + name, str(value))
    return s


def vision(backend, model, prompt, budget, cache):
    args = [f"--backend={backend}", f"--vision_backend={backend}", f"--model_path={model}",
            f"--input_prompt={prompt}", "--benchmark", f"--max_output_tokens={budget}", f"--cache_dir={cache}"]
    return Settings(dict(flags(args[:2] + args[5:6]).record), args=args)


def speech(args):
    s = Settings()
    s.load = dict(talker_file=args.talker_file, **s.keywords(num_threads=args.threads))
    s.options = s.keywords(language=args.language, do_sample=not args.greedy, seed=args.seed)
    return s


def quality(arm, budget, thinking=False, greedy=False, backend=None, torch=None, tokenizer=None, template="chat"):
    """GSM8K uses a total context for the verifier and an output limit elsewhere."""
    s = Settings()
    if arm == "int4":
        s.flag("--max-tokens", str(budget))
        if greedy:
            s.flag("--greedy")
        if thinking:
            s.flag("--thinking")
    elif arm == "cactus":
        s.record["backend"] = backend
        s.options = s.keywords(max_tokens=budget, temperature=0.0, top_p=1.0, top_k=1,
                               stop_sequences=["<|im_end|>", "<end_of_turn>"], telemetry_enabled=False,
                               auto_handoff=False, enable_thinking_if_supported=thinking)
    elif arm == "bf16":
        s.record.update(device=os.environ.get("PARITY_DEVICE", "mps"), dtype=str(torch.bfloat16),
                        prompt_template=template)
        s.load = dict(dtype=torch.bfloat16)
        if template == "chat":
            s.template = s.keywords(tokenize=False, add_generation_prompt=True)
        eos = tokenizer.eos_token_id
        pad = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else eos
        s.options = s.keywords(max_new_tokens=budget, do_sample=False, eos_token_id=eos, pad_token_id=pad)
    elif arm == "mlx":
        s.template = s.keywords(tokenize=False, add_generation_prompt=True)
        if thinking is not None:
            s.template.update(s.keywords(enable_thinking=thinking))
        s.options = s.keywords(max_tokens=budget)
    elif arm == "coreai":
        s.environment(COREAI_CHUNK_THRESHOLD="1")
        s.flag("--max-tokens", str(budget))
        s.flag("--sampling-strategy", "greedy")
        s.flag("--warmup", "exact")
        s.flag("--warmup-length", "1")
        if thinking:
            s.template = s.keywords(tokenize=False, add_generation_prompt=True, enable_thinking=True)
            s.encode = s.keywords(add_special_tokens=False)
    else:
        raise ValueError(arm)
    return s


ROUTES = {"quality": quality, "endurance": endurance, "asr": asr, "vision": vision, "speech": speech,
          "android": android, "android-env": android_env, "ddp-et": ddp_et, "adapter": adapter, "phases": phases,
          "windows": lambda *a: flags(_windows(*a)),
          "windows-server": lambda *a: flags(_server_args(*a)),
          "mlx": mlx, "mlx-vlm": mlx_vlm, "mlx-native": mlx_native, "mlx-template": mlx_template, "ort": ort, "ort-host": ort_host,
          "executorch": executorch, "uzu": uzu,
          "server": server, "request": request, "package": package, "conversation": conversation, "litert-lm-python": litert_mac}
