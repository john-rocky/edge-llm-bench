"""One fixed-length run is two tests. The decode test needs a full prompt before its timer."""
import json
import math
import re


def prefill(base, prompt, repetitions):
    return base + ["-p", str(prompt), "-n", "0", "-r", str(repetitions)]


def commands(base, prompt, tokens, replies, phone):
    # Warm-up reads a whole prompt but writes only one token.
    n = max(2, replies)
    return (prefill(base, prompt, n - 1 if phone else n),
            base + ["-p", "0", "-n", str(tokens), "-d", str(prompt), "-r", str(n)])


def samples(done, counts, repetitions, device):
    text = (done.out or done.err).decode("utf-8", "replace")
    # OpenCL can log between lines. Registry messages contain brackets too.
    text = re.sub(r"(?m)^.*ggml_opencl: (?:cache |fa_cache |compiling kernel_).*", "", text)
    match = re.search(r"(?ms)^\s*(\[\s*\{.*\}\s*\])\s*$", text)
    try:
        tests = json.loads(match[1]) if match else None
    except ValueError:
        tests = None
    if not isinstance(tests, list) or len(tests) != 1 or not isinstance(tests[0], dict):
        raise ValueError("Expected one llama-bench test.")
    row = tests[0]
    got = row.get("n_prompt"), row.get("n_gen"), row.get("n_depth", 0)
    if got != counts or not all(type(v) is int for v in got):
        raise ValueError("The llama-bench token counts or depth were wrong.")
    backend = {"HTP0":"HTP", "GPUOpenCL":"OpenCL", "Vulkan0":"Vulkan", "CUDA0":"CUDA"}.get(device)
    cpu = device == "auto" and row.get("backends") == "CPU" and row.get("devices") == "auto" and row.get("n_gpu_layers") == -1
    if device == "auto": device = "none"
    if not cpu and (row.get("devices") != device or row.get("n_gpu_layers") != (99 if backend else 0)
                    or backend and backend not in str(row.get("backends")).split(",")):
        raise ValueError(f"llama-bench did not confirm device {device}.")
    rates = row.get("samples_ts")
    if (not isinstance(rates, list) or len(rates) != repetitions or
            not all(type(v) in (float, int) and 0 < v < math.inf for v in rates)):
        raise ValueError("Missing or invalid llama-bench samples.")
    threads = row.get("n_threads")
    if type(threads) is not int or threads < 1:
        raise ValueError("Missing or invalid llama-bench thread count.")
    return rates, threads


def passes(entry, cpu, tests, prompt, tokens, replies, threads=None):
    if len(tests) != 2:
        raise ValueError("The prefill test failed.")
    n = max(replies, 2)
    device = entry["processors"][cpu]["device"]
    phone = "android-arm64" in entry["programs"]
    pre, pre_threads = samples(tests[0], (prompt, 0, 0), n - 1 if phone else n, device)
    gen, gen_threads = samples(tests[1], (0, tokens, prompt), n, device)
    if isinstance(threads, str): threads = int(threads)
    if pre_threads != gen_threads or threads is not None and pre_threads != threads:
        raise ValueError("The llama-bench thread counts do not match.")
    # Pass 1 has a decode clock alone. Pass 2 pairs prompt sample 1 with decode sample 2.
    result = []
    for i, speed in enumerate(gen):
        values = dict(decode_tps=dict(v=speed, how="timed"))
        if i: values["prefill_tps"] = dict(v=pre[i-1], how="timed")
        result.append(dict(values=values, prompt_tokens=prompt if i else None, reply_tokens=tokens, reply=None))
    return result[-replies:]


def together(first, last):
    limits = [p.clock_limit for p in (first, last) if p.clock_limit]
    others = [p.gpu_others for p in (first, last) if p.gpu_others is not None]
    times = [p.ended - p.started for p in (first, last)]        # other work is a mean over the launch, as where one program does both tests
    return last._replace(out=first.out + b"\n" + last.out, err=first.err + b"\n" + last.err,
                         clock_limit=(limits[0][0], min(low for _, low in limits)) if limits else None,
                         gpu_others=max(others, default=None),
                         busy=round((first.busy * times[0] + last.busy * times[1]) / sum(times), 3) if None not in (first.busy, last.busy) and sum(times) else None,
                         started=first.started, peak_mb=max(first.peak_mb or 0, last.peak_mb or 0) or None)
