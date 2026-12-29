#!/usr/bin/env python3
"""Run a Mac helper pair in llama.cpp's pinned server. Only --prepare can download the program."""
import argparse
import contextlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time

import bench_setup
import compare
import drafters
from engine_settings import settings
import llama_server
import mac_program
import mlxlm_mac as mac
import model_bits
import model_list

sys.path.insert(0, str(mac.REPO / "android/bench"))
import parsers  # noqa: E402


def release():
    index = mac_program.release_index()
    tag = index["upstream"]["llama.cpp"]
    archives = index["upstream_releases"]["llama.cpp"][tag]["archives"]
    archive, = (a for a in archives if a["platform"] == "macos-arm64")
    return tag, archive


def cache():
    return mac_program.release_root() / "llama-server"


def fetch(tag, archive, stage):
    name = archive["name"]
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}"
    again = "the Mac list"
    bench_setup.need_disk(stage, archive["bytes"], again)
    for attempt in range(model_bits.TRIES):
        try:
            return bench_setup.fetch(url, name, archive["bytes"], archive["sha256"], stage, again)
        except bench_setup.Stop as exc:
            cause = exc.__cause__
            if attempt + 1 == model_bits.TRIES or isinstance(cause, ValueError) or model_bits.lasting(cause):
                raise
            (stage / name).unlink(missing_ok=True)
            print(f"{exc} Trying again ({attempt + 2} of {model_bits.TRIES}).", flush=True)
            time.sleep(2 ** attempt)


def install(tag, archive, download):
    """Keep the checked archive and its libraries between lists. Publish the folder in one rename."""
    folder = cache() / tag
    packed = folder / archive["name"]
    if download and not folder.exists():
        with bench_setup.staging(cache(), name="server", command="Mac list") as stage:
            downloaded = fetch(tag, archive, stage)
            fresh = stage / tag
            fresh.mkdir()
            downloaded.rename(fresh / packed.name)
            llama_server.unpack(fresh / packed.name, fresh)
            fresh.rename(folder)
    if not packed.is_file():
        raise mac.NotStaged(f"{packed.name} is missing. Run the Mac list to fetch it.")
    if packed.stat().st_size != archive["bytes"] or bench_setup.wrong_file(folder, {packed.name: archive["sha256"]}):
        raise mac.NotStaged(f"{packed.name}: size or SHA-256 differs from index. Delete {folder} and run the list again.")


def binary(tag, archive, *, download=False):
    path = Path(os.environ.get("LLAMA_SERVER") or cache() / tag / f"llama-{tag}/llama-server").expanduser().resolve()
    if not download and os.environ.get("BENCH_LLAMA_SERVER_READY") == "1":
        return path
    if not os.environ.get("LLAMA_SERVER"):
        install(tag, archive, download)
    try:
        version = llama_server.version(path, environment())
    except (OSError, subprocess.SubprocessError) as exc:
        raise mac.NotStaged(f"llama-server {tag} could not start: {exc}") from exc
    if not re.search(rf"\b(?:build |version:\s*)b?{tag[1:]}\b|\b{tag}\b", version, re.I):
        raise mac.NotStaged(f"expected llama-server {tag}, got {' '.join(version.split())[:300]}")
    return path


def environment():
    return {k: v for k, v in os.environ.items() if not k.startswith(("LLAMA_ARG_", "GGML_", "DYLD_"))}


def prepare():
    try:
        tag, archive = release()
        binary(tag, archive, download=True)
        return tag
    except (bench_setup.Stop, mac.NotStaged, ValueError, OSError, tarfile.TarError) as exc:
        raise mac.NotStaged(mac.without_home(str(exc))) from exc


def staged(file):
    folder = compare.published_source(file)
    if folder is None:
        raise mac.NotStaged(f"{file['repo']}/{file['file']} at {file['revision']} is missing or its sha256 differs")
    return str(folder / file["file"])


def record(args, ctx, index, res, text, first_stop, wall, before, after):
    metrics = res.get("metrics", {})
    metrics["contextTokensConfigured"] = ctx["context"]
    flags = res.get("flags", [])
    flags.extend(parsers.pass_flags(index, metrics, ctx["context"], ctx["budget"]))
    conditions = dict(program="llama-server", sampler="greedy", stopTokensIgnored=False, thinking=ctx["thinking"],
                      firstTokenClock="prompt pass and first pick", speculativeDecoding=args.drafter == "on",
                      drafter={**ctx["helper"], **res.get("drafter", {})})
    rec = mac.pass_record(args, ctx, index, res, text, wall, before, after, metrics, flags, conditions,
                          "llama-server-mac-v1", mac.FOOTPRINT_BASIS)
    rec["modelRevision"] = ctx["model"]["hfRevision"]
    rec["provenance"]["modelShaSource"] = "host"
    return rec


@contextlib.contextmanager
def server_process(command, raw):
    """Defer a stop during spawn and let only the first signal interrupt the driver."""
    child = stopped = None

    def stop(number, frame):
        nonlocal stopped
        if stopped is None:
            stopped = number
            if child is not None:
                raise SystemExit(128 + number)

    signals = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)
    before = {n: signal.signal(n, stop) for n in signals if signal.getsignal(n) != signal.SIG_IGN}
    try:
        child = subprocess.Popen(command, env=environment(), stdout=raw, stderr=subprocess.STDOUT)
        if stopped:
            raise SystemExit(128 + stopped)
        yield child
    finally:
        # A stop can also interrupt the normal shutdown in llama_server.running.
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
        for number, handler in before.items():
            signal.signal(number, handler)


def run(args, tag, archive, program, files, model, draft, question):
    file, helper = files[0], files[-1]
    enabled = args.drafter == "on"
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        address = port.getsockname()
    plan = settings("server", "mac", model, address[0], str(address[1]), context=str(args.context_tokens),
                    prefix=[str(program)], helper=draft if enabled else None, inside=enabled and not draft,
                    spec_type=helper.get("specType", "draft-mtp"), draft_max=helper.get("draftMax"))
    budget = mac.task_budget(args.task)
    body = parsers.llama_server_request(question, file["thinking"], top_1=True, budget=budget, plan=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    log = args.output.with_suffix(".log")
    bits = Path(os.environ[drafters.WEEK_TABLE]).with_name("file-bits.json") if os.environ.get(drafters.WEEK_TABLE) else model_list.model_files.BITS_FILE
    known = json.loads(bits.read_text())
    if file["sha256"] not in known:
        known[file["sha256"]] = model_bits.read_model(model)
    if os.environ.get("LLAMA_SERVER"):     # a server of your own, not the one in the archive
        archive = {"name": program.name, "sha256": mac.sha256(program)}
    ctx = dict(harness="scripts/llama_server_mac.py", memory_basis=mac.FOOTPRINT_BASIS,
               definitions="llama-server timings: prompt_ms to first token, prompt_per_second and predicted_per_second",
               engineSettings={**plan.record, **body.record}, budget=budget, engine_version=tag, pinned_version=tag,
               engines={"llama.cpp": tag}, libraries={archive["name"]: archive["sha256"]},
               artifact=f"{archive['name']} sha256:{archive['sha256']}", log=log, device=mac.device_info(),
               folder=file["file"], weights=[dict(name=f["file"], bytes=f["bytes"]) for f in files],
               model=dict(hfRepoId=file["repo"], hfRevision=file["revision"], sha256=file["sha256"]),
               quantization=model_list.quant_label(file, known), chat_template="jinja", prompt_version=mac.prompt_version(args.task),
               thinking=file["thinking"] if file["thinking"] is not None else "template-default",
               helper={k: helper[k] for k in ("repo", "file", "revision", "sha256")} if draft else {"where": "inside"})

    def generate():
        return llama_server.request(address, body.endpoint, body.options, stream=True)

    def log_size():
        return os.fstat(raw.fileno()).st_size

    def finish(answer, offset, tic):
        counts = {}
        metrics, text, flags = parsers.parse_llama_server(answer, draft=counts)
        stats = mac.helper_stats(0, counts.get("acceptedTokens"), counts.get("guessedTokens"))
        if stats["guessedTokens"]:
            lines = os.pread(raw.fileno(), log_size() - offset, offset)
            logged = parsers.drafted(lines.decode(errors="replace"))[0]
            stats["tokensPerRound"] = logged["tokensPerRound"] if logged else None
        return dict(metrics=metrics, flags=flags, drafter=stats), text, None

    # llama-server writes absolute paths. Keep its output private and store only the scrubbed log.
    with tempfile.TemporaryFile() as raw, log.open("a", encoding="utf-8") as stream:
        began = time.perf_counter()
        try:
            with server_process(plan.args, raw) as child, llama_server.running(child, lambda: llama_server.request(address, "/health")):
                ctx["load_seconds"] = round(time.perf_counter() - began, 3)
                ctx["context"] = llama_server.request(address, "/props")["default_generation_settings"]["n_ctx"]
                return mac.passes(args, ctx, stream, generate, finish, record, prepare=log_size, pid=child.pid)
        finally:
            raw.seek(0)
            lines = mac.without_home(raw.read().decode(errors="replace"))
            stream.write(lines)
            if "context" not in ctx:
                print(lines[-1000:], file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--context-tokens", type=int, default=4096)
    mac.pass_arguments(parser, 4)
    args = parser.parse_args(argv)
    args.package = "llama.cpp"
    try:
        if args.prepare:
            prepare()
            return 0
        if not all((args.model_id, args.task, args.output, args.drafter)):
            parser.error("provide the model id, task, output and drafter mode")
        if args.runs < 1 or args.pause < 0 or args.context_tokens < 1 or not mac.drafter_text_task(args.task):
            parser.error("expected a text task, positive runs and context, and a nonnegative pause")
        if args.task not in mac.TEXT_BUDGETS:
            raise mac.NotStaged(f"{args.task} has no budget in prompts/text/budgets.tsv")
        question = mac.task_text(args.task)
        mac.pass_output(args)
        tag, archive = release()
        program = binary(tag, archive)
        files = drafters.mac_pair(args.model_id, args.drafter_file)
        model = staged(files[0])
        draft = staged(files[1]) if len(files) > 1 else None
        if args.dry_run:
            print(f"DRY-RUN llama-server {tag} {args.model_id} drafter={args.drafter}")
            return 0
    except (mac.NotStaged, OSError, ValueError) as exc:
        print(mac.without_home(f"NOT STAGED llama-server: {exc}"), file=sys.stderr)
        return mac.EXIT_NOT_STAGED
    try:
        return run(args, tag, archive, program, files, model, draft, question)
    except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
        print(mac.without_home(f"FAILED llama-server: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
