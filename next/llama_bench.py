"""One fixed-length run starts twice. Each decode needs a full prompt before its timer."""
import bisect
import itertools
import json
import math
import re
if __package__:
    from .places import add_cards, cores_of, window
else:
    from places import add_cards, cores_of, window


def prefill(base, prompt, repetitions):
    return base + ["-p", str(prompt), "-n", "0", "-r", str(repetitions)]


def commands(base, prompt, tokens, replies, phone, rest=0):
    # Warm-up reads a whole prompt but writes only one token.
    n = max(2, replies)
    pre = prefill(base, prompt, n - 1 if phone else n)
    gen = base + ["-p", "0", "-n", str(tokens), "-d"]
    if phone and rest:
        return pre, gen + [",".join(map(str, depths(prompt, n))), "-r", "1", "--delay", f"{rest:g}"]
    return pre, gen + [str(prompt), "-r", str(n)]


def depths(prompt, n):
    """A second test at the same depth restores the first one's prompt instead of reading it, so its decode would start on a cool phone."""
    return range(prompt - n + 1, prompt + 1)


def samples(done, counts, repetitions, device, separate=False):
    text = (done.out or done.err).decode("utf-8", "replace")
    # OpenCL can log between lines. Registry messages contain brackets too.
    text = re.sub(r"(?m)^.*ggml_opencl: (?:cache |fa_cache |compiling kernel_).*", "", text)
    match = re.search(r"(?ms)^\s*(\[\s*\{.*\}\s*\])\s*$", text)
    try:
        tests = json.loads(match[1]) if match else None
    except ValueError:
        tests = None
    if not isinstance(tests, list) or len(tests) != (repetitions if separate else 1) or not all(isinstance(t, dict) for t in tests):
        if separate: raise ValueError(f"Expected {repetitions} llama-bench decode tests with --delay.")
        raise ValueError("Expected one llama-bench test.")
    rates, threads = [], None
    for row, depth in zip(tests, depths(counts[2], repetitions) if separate else counts[2:]):
        values, count = sample(row, (*counts[:2], depth), 1 if separate else repetitions, device)
        if threads is not None and count != threads:
            raise ValueError("The llama-bench thread counts do not match.")
        rates.extend(values)
        threads = count
    return rates, threads


def sample(row, counts, repetitions, device):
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


def passes(entry, cpu, tests, prompt, tokens, replies, threads=None, rests=0):
    if len(tests) != 2:
        raise ValueError("The prefill test failed.")
    n = max(replies, 2)
    device = entry["processors"][cpu]["device"]
    phone = "android-arm64" in entry["programs"]
    pre, pre_threads = samples(tests[0], (prompt, 0, 0), n - 1 if phone else n, device)
    if phone and tests[1].ended - tests[1].started < rests:
        raise ValueError(f"llama-bench did not wait {rests:g} seconds for --delay.")
    gen, gen_threads = samples(tests[1], (0, tokens, prompt), n, device, separate=phone and rests > 0)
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


def steady(done, tokens, speed):
    """The memory during the last decode, or None. llama-bench tells no times, but it prints a test as soon as that is over, and how fast it was."""
    last = done.out.rfind(b"}")
    if last < 0 or not done.samples: return None
    ends = list(itertools.accumulate(length for length, _ in done.pieces))
    numbers = {"decode_tps": speed}
    window(done._replace(windows=None), numbers, tokens + 1, None, done.pieces[bisect.bisect_right(ends, last)][1])
    return numbers.get("memory_steady_mb")


def together(first, last):
    limits = [p.clock_limit for p in (first, last) if p.clock_limit]
    ran_on = [p.ran_on for p in (first, last) if p.ran_on]
    others = [p.gpu_others for p in (first, last) if p.gpu_others is not None]
    times = [p.ended - p.started for p in (first, last)]        # other work is a mean over the launch, as where one program does both tests
    return last._replace(out=first.out + b"\n" + last.out, err=first.err + b"\n" + last.err,
                         clock_limit=(limits[0][0], min(low for _, low in limits)) if limits else None,
                         gpu_others=max(others, default=None), ran_on=min(ran_on, key=lambda r: len(cores_of(r[0])), default=None),
                         clock_mhz=(*first.clock_mhz, *last.clock_mhz), cards=add_cards(first.cards, last.cards),
                         busy=round((first.busy * times[0] + last.busy * times[1]) / sum(times), 3) if None not in (first.busy, last.busy) and sum(times) else None,
                         started=first.started, peak_mb=max(first.peak_mb or 0, last.peak_mb or 0) or None)
