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
            prefill=None, decode=None, api="shared", device=None):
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
    if native and api == "shared":
        s.options.update(s.keywords(prefill_tokens=prefill, decode_tokens=decode))
    s.options.update(s.keywords(max_num_tokens=context))
    if api == "windows" or api == "shared" and backend == "gpu":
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
    if api == "shared":
        mode = lm.SpeculativeDecodingMode.OFF
        s.options["speculative_decoding_config"] = lm.SpeculativeDecodingConfig(mode=mode)
        s.record["speculative_decoding_config.mode"] = getattr(mode, "name", mode)
    elif native and api == "mac":
        s.options.update(s.keywords(enable_speculative_decoding=False))
    if api == "windows":
        # The standalone worker supplies its mode before the common options.
        first = ("prefill_tokens", "decode_tokens") if native else ("enable_benchmark",)
        s.options = {**{k: s.options.pop(k) for k in first}, **s.options}
    return s


def conversation(lm, budget, kind="stream", thinking=None):
    s = Settings()
    if kind in ("answers", "check", "mac"):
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
        s.options["thinking_config"] = lm.interfaces.ThinkingConfig(**s.keywords(enable_thinking=thinking))
    return s


def reported(output, mark):
    """Forward only a worker's explicit choices. Older workers sent no such object."""
    for line in output.splitlines():
        if line.startswith(mark):
            row = json.loads(line[len(mark):])
            if "engineSettings" in row:
                return {"engineSettings": row["engineSettings"]}
    return {}


def server(platform, model=None, host=None, port=None, threads=None, context=None, gpu=None, prefix=()):
    """Keep the Windows PC, Linux comparison, weekly run and answer check in their own argument order."""
    s = Settings(args=list(prefix))
    if model is not None:
        s.args.extend(["-m", model])
    if platform == "linux":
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
        s.flag("-c", "2048")
        s.flag("-np", "1")
        s.flag("-t", str(threads))
        s.flag("--jinja")
        s.flag("-ngl", "99" if gpu else "0")
        return s
    s.flag("--offline")
    s.flag("--device", gpu or "none")
    s.flag("-ngl", "99" if gpu else "0")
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
    s.flag("--jinja")
    s.flag("--reasoning-format", "none")
    s.flag("--spec-type", "none")
    if platform == "linux" and context is not None:
        s.flag("--ctx-checkpoints", "0")
    if platform == "pc" or context is not None:
        s.args.extend(["-lv", "4"])
    return s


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


def mlx(budget, step=None, trust=None):
    s = Settings()
    if trust is not None:
        s.load = s.keywords(trust_remote_code=trust)
        s.template = s.keywords(add_generation_prompt=True, enable_thinking=False)
    else:
        s.environment(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        s.record["_eos_token_ids"] = []
    s.options = s.keywords(max_tokens=budget)
    if step is not None:
        s.options.update(s.keywords(prefill_step_size=step))
    return s


def mlx_template():
    s = Settings()
    s.template = s.keywords(tokenize=False, add_generation_prompt=True)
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


ROUTES = {"mlx": mlx, "mlx-template": mlx_template, "ort": ort, "ort-host": ort_host,
          "executorch": executorch, "uzu": uzu,
          "server": server, "request": request, "package": package, "conversation": conversation}
