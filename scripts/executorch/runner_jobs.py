"""Build, check and publish the missing ExecuTorch packages."""
from datetime import datetime, timezone
from functools import cache
import hashlib, io, json, os
from pathlib import Path
from types import SimpleNamespace
import re, shutil, stat, struct, subprocess, sys, tarfile, time, zipfile
from tempfile import mkdtemp, NamedTemporaryFile, TemporaryDirectory
import xml.etree.ElementTree as xml

sys.dont_write_bytecode = True
import release_runners as rr
from release_runners import require

env = os.environ
repo = env.get("GITHUB_REPOSITORY", rr.common.REPO)
api = "repos/" + repo + "/"
upstream = "repos/pytorch/executorch/"
here = Path(__file__).parent
workflow = "runner-releases.yml"
CHECKS = "checks.json"
model = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
mlx_model = "Qwen3-0.6B-ET1.5.1-mlx-4w-g64-bf16-ctx2048"
android_check = "All packed arm64 programs passed the Android API 23 NDK stubs check. No phone result supplied."
mac_check = ("The packed llama_main generated text from a short prompt with Qwen3-0.6B on Apple silicon. "
             "gemma4_e2e_runner ran with --help.")
linux_check = "The unpacked llama_main generated text from a short prompt with Qwen3-0.6B on Linux x86-64."
mlx_check = "The unpacked llama_main generated text from a short prompt with the MLX export of Qwen3-0.6B on Apple silicon."
pass_checks = {"et_llama_passes": " In one process, et_llama_passes generated two readable texts within the requested 128-token limit.",
               "et_gemma4_passes": " et_gemma4_passes ran with --help."}

def run(*args, model_dir=None):
    child = rr.git_env()
    if model_dir:
        child["ET_MODEL_DIR"] = str(model_dir)
    return subprocess.check_output(args, env=child, text=True, stderr=subprocess.STDOUT)

def gh(args, **options):
    return subprocess.check_output(["gh", "api", *args], env=rr.gh_env(), **options)

def get(*args, raw=False):
    def read():
        # At most twelve job lists in look, each with up to three tries.
        timeout = 5 if "/jobs?" in args[-1] else 30
        text = gh(args, text=True, stderr=subprocess.PIPE, timeout=timeout)
        return text if raw else json.loads(text)
    return rr.github_read(read)

def pages(path, key=None, filters=""):
    query = "?per_page=100" + ("&filter=all" if key == "jobs" else filters)
    data = get("--paginate", "--slurp", path+query)
    return [row for page in data for row in (page[key] if key else page)]

def output(key, value):
    with open(env["GITHUB_OUTPUT"], "a") as f:
        print(key, value, sep="=", file=f)

def summary(text):
    with open(env["GITHUB_STEP_SUMMARY"], "a") as f:
        print(text, file=f)

def age(date):
    return (datetime.now(timezone.utc) - datetime.fromisoformat(date.replace("Z", "+00:00"))).total_seconds()/3600

def stable(path):
    return {r["tag_name"]: r for r in pages(path+"releases") if not r["draft"] and not r["prerelease"]}

def download(number, name):
    summary(f"To get the checked package in an empty directory, run `gh run download {number} --repo {repo} --name {name}`.")

@cache
def jobs(number):
    return pages(api+f"actions/runs/{number}/jobs", "jobs")

@cache
def builds(number):
    results = {}
    for job in jobs(number):
        if not (job.get("name") or "").startswith("build "):
            continue
        result = job["conclusion"]
        if result == "cancelled":
            # Jobs have no cancel reason. A stopped job with a runner may be a manual stop.
            steps = job.get("steps")
            if steps == [] and job.get("runner_name", "unknown") in (None, "") and not job.get("runner_id"):
                result = "no runner"        # says nothing of the build
            elif any(s.get("conclusion") == "timed_out" for s in steps or []):
                result = "failure"
        key = job["name"].removeprefix("build "), job["run_attempt"]
        # Conflicting pages leave just this build undecided.
        results[key] = result if results.get(key, result) == result else None
    return results

def package(artifacts, label, rev, runs):
    """Only a live artifact from a successful build of this revision counts."""
    choices = {}
    for a in artifacts:
        source = (a.get("workflow_run") or {}).get("id")
        match = re.fullmatch(re.escape(f"{label}-{rev}-")+r"([1-9][0-9]*)(?:-([0-9a-f]{64}))?", a["name"])
        if a["expired"] or not match or source not in runs:
            continue
        key = int(match[1])
        choices.setdefault((source, key), []).append(a)
    for (source, key), matches in sorted(choices.items(), reverse=True):
        if builds(source).get((label, key)) == "success":
            require(len(matches) == 1, f"Two artifacts for {label} in run {source}, attempt {key}")
            return matches[0]

looks = "schedule", "repository_dispatch"      # a start by the clock here or elsewhere: it chooses the release itself

def recent(history):
    # The last scheduled look lists the runs that still matter. Re-read their
    # actual jobs and reruns. Without that list use the newest twelve runs.
    # A hand start has no list, nor has a run that the next one replaced while it waited.
    selected, previous, looked = {}, None, False
    for run in sorted(history, key=lambda r: r["id"], reverse=True):
        number = run["id"]
        if run["head_branch"] != "main" or run["event"] not in (*looks, "workflow_dispatch"):
            continue
        if run.get("run_attempt", 1) == 1 and (run.get("conclusion") == "skipped"
                or previous is not None and number not in previous):
            continue
        if len(selected) == 12:
            break
        selected[number] = run
        if not looked and run["event"] in looks and run.get("run_attempt", 1) == 1:
            looked = run.get("conclusion") != "cancelled" or bool(jobs(number))
            for job in jobs(number):
                if job.get("name") == "look" and job.get("conclusion") == "success":
                    for step in job.get("steps") or []:
                        match = re.fullmatch(r"Previous builds((?: [0-9]+)*) end", step.get("name") or "")
                        if match and step.get("conclusion") == "success":
                            previous = set(map(int, match[1].split()))
    return selected

def attempts(label, runs, keep):
    for number in sorted(runs, reverse=True):
        for (key, attempt), result in sorted(builds(number).items(), reverse=True):
            if key != label or result not in ("failure", "timed_out", "success"):
                continue
            keep.add(number)
            rows = [j for j in jobs(number) if j.get("run_attempt") == attempt]
            completed = next(j.get("completed_at") for j in rows if j.get("name") == "build "+label)
            tried = any(j.get("name") == "publish "+label and j["conclusion"] in ("success", "failure", "timed_out")
                        for j in rows)
            yield result, completed or runs[number]["created_at"], tried, runs[number]["event"]

def schedule(label, rev, runs, artifacts, red, keep):
    auto = env.get("PUBLISH_RUNNERS", "").lower() == "yes"
    waiting = package(artifacts, label, rev, runs)
    if waiting:
        download(waiting["workflow_run"]["id"], waiting["name"])
    hours = age(waiting["created_at"]) if waiting else 0
    passed, overdue, tries = False, hours >= 24, 0
    for count, (result, completed, attempted, event) in enumerate(attempts(label, runs, keep), 1):
        if result == "success":
            passed = True
            if age(completed) >= 24:
                overdue = True
            if not attempted:
                # An early deletion can leave a younger replacement. Keep the original wait.
                if not auto and not overdue and count < 3 and event != "workflow_dispatch":
                    continue
                break
            tries += 1
            if not auto:
                break
            if count >= 3:
                red.append(label+" is still unpublished after two retries")
                return False
            if event == "workflow_dispatch":
                break
        elif count == 2 and not passed:
            red.append(label+" failed twice")
            return False
    if overdue:
        red.append(label+" has waited over a day for publication")
    if not auto:
        return not waiting and not (overdue and passed and not tries)
    return not tries or not waiting or hours >= (1 if tries == 1 else 16)

def plan(todo, tags, wanted, linux, matrix, red, keep):
    if todo and not wanted:
        since = min(tags[tag] for _, tag, _ in todo)[:10]
        history = pages(api+"actions/workflows/"+workflow+"/runs", "workflow_runs", "&branch=main&created=%3E%3D"+since)
        history = recent(r for r in history if str(r["id"]) != env["GITHUB_RUN_ID"] or r.get("run_attempt", 1) > 1)
        artifacts = pages(api+"actions/artifacts", "artifacts")
    revs = {}
    for tag in dict.fromkeys(tag for _, tag, _ in todo):
        try:
            revs[tag] = rr.resolve_tag(tag)
        except (OSError, subprocess.SubprocessError, rr.common.ReleaseError) as error:
            print(f"Cannot resolve {tag}. {error}", flush=True)
            red.append(f"{tag} cannot be resolved upstream")
    require(revs or not todo, ", ".join(red))
    for label, tag, host in todo:
        if not wanted:
            runs = {i: r for i, r in history.items() if r["created_at"] >= tags[tag]}
        if tag not in revs:
            # Its earlier builds still count once the tag can be read again.
            list(attempts(label, runs, keep))
            continue
        rev = revs[tag]
        if not wanted:
            # Keep history for all tags, but build only the oldest eligible MLX and Linux package.
            told = len(red)
            ready = schedule(label, rev, runs, artifacts, red, keep)
            idle = []
            for n in sorted(runs, reverse=True):
                results = {v for (k, _), v in builds(n).items() if k == label}
                if results - {"no runner"}:
                    keep.add(n)
                    break       # it got a machine here, so what came before is over
                if results:
                    idle.append(n)
            keep.update(idle[:3])       # enough to tell, and older failures keep their place
            if len(idle) >= 3:
                red.append(f"{label} got no machine in {len(idle)} runs")
            later = host == "linux" and linux and tag != linux[0]
            if host == "linux" and not later and any("failed twice" in r or "two retries" in r for r in red[told:]):
                linux = linux[1:]
            if not ready or later or (host in ("mlx", "linux") and matrix[host]):
                continue
        matrix[host].append(dict(label=label, rev=rev))

def look():
    require(env["GITHUB_REF"] == "refs/heads/main", "Run on main")
    wanted = env["TAG"]
    tags = {t: r["published_at"] for t, r in stable(upstream).items()
            if re.fullmatch(rr.VERSION, t) and age(r["published_at"]) >= 0 and (t == wanted or age(r["published_at"]) <= 1440)}
    require(not wanted or wanted in tags, "Choose a stable ExecuTorch release")
    matrix, red = {"android": [], "macos": [], "mlx": [], "linux": []}, []
    published = stable(api)
    todo = [(label, tag, host) for host in matrix for tag in (sorted(tags, key=rr.number) if host in ("mlx", "linux") else tags)
            if not wanted or tag == wanted
            if host != "linux" or wanted or rr.number(tag) >= (1, 7, 0)
            if (label := rr.release_label(tag, "macos" if host == "mlx" else host, host == "mlx")) not in published]
    linux = [tag for _, tag, host in todo if host == "linux"]
    # The first Linux package has none before it to be compared with. Until it is out or paused, no later one is built.
    if any(label.startswith("linux-") for label in published):
        linux = []
    keep = set()
    plan([t for t in todo if t[2] != "linux"], tags, wanted, linux, matrix, red, keep)
    # Linux needs older runs than the others. Whatever fails here stops only Linux.
    try:
        plan([t for t in todo if t[2] == "linux"], tags, wanted, linux, matrix, red, keep)
    except Exception as error:
        if wanted:
            raise
        print(f"Cannot look for Linux. {error}", flush=True)
        red.append("the Linux builds cannot be read")
        matrix["linux"] = []
    for host, entries in matrix.items():
        output(host, json.dumps(entries))
    if not wanted:
        output("previous", " ".join(map(str, sorted(keep))) or "0")
    red = list(dict.fromkeys(red))
    output("red", ", ".join(red))
    if red:
        summary(", ".join(red)+". To build it anew, start this workflow by hand with its tag.")
    labels = [m["label"] for entries in matrix.values() for m in entries]
    print("Building "+", ".join(labels) if labels else "No new builds.")

def ndk(temp):
    site = "https://dl.google.com/android/repository/"
    version, name = "28.2.13676358", "android-ndk-r28c-linux.zip"
    def correct(home):
        props = home/"source.properties"
        return props.is_file() and "Pkg.Revision = "+version in props.read_text().splitlines()
    homes = [Path(env[k]) for k in ("ANDROID_NDK", "ANDROID_NDK_HOME", "ANDROID_NDK_ROOT") if env.get(k)]
    homes += [Path(env[k])/"ndk"/version for k in ("ANDROID_HOME", "ANDROID_SDK_ROOT") if env.get(k)]
    for home in homes:
        if correct(home) and (home/"build/cmake/android.toolchain.cmake").is_file():
            return home
    index = xml.fromstring(run("curl", "-fsSL", site+"repository2-3.xml"))
    archive, = index.findall(f".//remotePackage[@path='ndk;{version}']//complete[url='{name}']")
    path = temp/name
    run("curl", "-fsSL", site+name, "-o", path)
    require(hashlib.sha1(path.read_bytes()).hexdigest() == archive.findtext("checksum"), "Wrong NDK download checksum")
    run("unzip", "-q", path, "-d", temp)
    path.unlink()
    home = temp/version
    (temp/"android-ndk-r28c").rename(home)
    require(correct(home), "Wrong NDK revision")
    return home

def stubs(home, folder, runners):
    llvm = home/"toolchains/llvm/prebuilt/linux-x86_64"
    def symbols(path):
        out = run(llvm/"bin/llvm-readelf", "-W", "-d", "--dyn-syms", path)
        rows = [line.split() for line in out.splitlines() if re.match(r"\s*\d+:\s", line) and len(line.split()) >= 8]
        return out, rows
    for name in runners:
        out, rows = symbols(folder/name)
        needs = {r[7] for r in rows if r[6] == "UND" and r[4] != "WEAK"}
        exports = set()
        for lib in re.findall(r"\(NEEDED\).*?\[(.*?)\]", out):
            stub = llvm/"sysroot/usr/lib/aarch64-linux-android/23"/lib
            require(re.fullmatch(r"lib\w+\.so", lib) and stub.is_file(), f"{name} needs {lib}, absent at API 23")
            for r in symbols(stub)[1]:
                if r[6] != "UND" and r[4] in ("WEAK", "GLOBAL") and r[5] in ("DEFAULT", "PROTECTED"):
                    exports.update((r[7].replace("@@", "@"), r[7].split("@@")[0]))
        require(needs and needs <= exports, f"Check {name} imports against API 23: {sorted(needs-exports)}")

def two_passes(root, program, export=model):
    """Read both passes of a short prompt as the scheduled benchmark runs do."""
    sys.path.insert(0, str(rr.TOP/"android/bench"))
    import parsers
    prompt = Path("android/bench/testdata/executorch/short-chat.qwen3-chat.txt")
    p = subprocess.run([program, "--model_path", root/(export+".pte"), "--tokenizer_path", root/(export+".tokenizer.json"),
                        "--prompt_file", prompt, "--temperature", "0", "--max_new_tokens", "128", "--passes", "2", "--rest", "1"],
                       env=rr.git_env(), text=True, errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    with open(root/"job"/(program.name+".log"), "x", opener=rr.open_log) as log:
        log.write(scrub(p.stdout+"\n===== stderr =====\n"+p.stderr))
    # The parser counts decode steps. Prefill already produced the first token of each reply.
    _, checks, passes, _ = parsers.executorch_two_pass_results(p.stdout, p.stderr, rr.PASSES[program.name], prompt.read_text(),
                                                               2048, 128-1, logged=False)
    wrong = checks["protocolFlags"] + [f for one in passes for f in parsers.text_integrity(one["reply"])["flags"]]
    require(p.returncode == 0 and len(passes) == 2 and not wrong,
            f"Check the two passes of {program.name}. Exit {p.returncode} {' '.join(wrong)}")

def smoke(root, folder, mlx=False, linux=False):
    export = mlx_model if mlx else model
    for name in (("et_llama_passes",) if mlx or linux else ("gemma4_e2e_runner", *rr.PASSES)):
        if not (mlx or linux) and name in rr.PASSES and not (folder/name).exists():
            continue
        help_run = subprocess.run([folder/name, "--help"], env=rr.git_env(), text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        # gflags can exit 1 after printing the options.
        text = help_run.stdout
        require(help_run.returncode == 0 or (help_run.returncode == 1 and "Flags from " in text
                and "-model_path" in text), f"{name} --help failed\n"+text)
        for flag in rr.executorch_flags(name):
            require(re.search(rf"(?m)^\s*--?{re.escape(flag)}(?=\s|=|$)", text), f"{name} --help lacks --{flag}")
    try:
        run(sys.executable, here/"smoke_mac.py", "--llama-main", folder/"llama_main", "--pte", root/(export+".pte"),
            "--tokenizer", root/(export+".tokenizer.json"), "--prompts-dir", "android/bench/testdata/executorch",
            "--suffix", "qwen3-chat", "--tasks", "short-chat", "--regimes", "cold", "--runs", "1", "--out-dir", root,
            *(["--max-new-tokens", "128"] if mlx or linux else []))
    finally:
        for log in root.glob("short-chat-*.log"):
            with open(log, errors="replace", opener=rr.open_log) as raw, open(root/"job"/log.name, "x", opener=rr.open_log) as copy:
                copy.write(scrub(raw.read()))
    row = rr.read_json(root/"runs.jsonl")
    require(row["status"] == "ok" and row["stats"]["generated_tokens"] > 0 and row["textIntegrity"]["status"] == "PASS",
            f"Check the short-chat reply from llama_main. {row['status']} {row.get('textIntegrity', '')}")
    if mlx or linux or (folder/"et_llama_passes").exists():
        two_passes(root, folder/"et_llama_passes", export)

def check(folder, tag, host, rev, temp, mlx, data):
    import release_manifest
    from next import releases
    android, linux = host == "android", host == "linux"
    name = rr.stem(tag, android, mlx, linux)
    records = temp/rr.release_label(tag, host, mlx)
    records.mkdir()
    new, runners = rr.unpack_runners(folder/(name+".tar.gz"), records/name, android, mlx, data.get, linux)
    version, commit, info = rr.package_info(new, runners, android, mlx, linux)
    require((version, commit) == (tag, rev), "Wrong packaged source")
    require(info.get("bench_commit") == env["GITHUB_SHA"], "Wrong benchmark commit")
    if android:
        rr.unpack_symbols(folder/(name+"-symbols.tar.gz"), temp/"symbols", new, runners, data.get)
    assets = rr.asset_paths(folder, tag, android, mlx, linux)
    try:
        entry = release_manifest.derive(dict(tag_name=records.name), [dict(name=p.name) for p in assets])
        release_manifest.add_executorch_records(entry, records)
        require(entry["engines"]["executorch"]["commit"] == rev, "Wrong indexed commit")
        if not mlx:
            platform = "mac-arm64" if host == "macos" else entry["platform"]
            spec = rr.read_json(rr.RUNTIME)["programs"][platform]
            releases.archives(spec, tag, [(p.name,) for p in assets])
            require(spec["program"] in runners, "Missing benchmark program")
    except ValueError as error:
        raise rr.common.ReleaseError(str(error)) from error
    return new, info["runners"]

def record(data):
    checked = dict(run_id=int(env["GITHUB_RUN_ID"]), attempt=int(env["GITHUB_RUN_ATTEMPT"]), label=env["LABEL"],
                   commit=env["REV"], head_sha=env["GITHUB_SHA"], files=rr.inventory(data))
    return json.dumps(checked, sort_keys=True).encode()

def artifact_name(checked):
    # A replacement of both the files and their record would change the upload name.
    return f"{env['LABEL']}-{env['REV']}-{env['GITHUB_RUN_ATTEMPT']}-{hashlib.sha256(checked).hexdigest()}"

def evidence(android, runners, mlx=False, linux=False):
    if android:
        return android_check
    result = linux_check if linux else mlx_check if mlx else mac_check
    return result + "".join(pass_checks[n] for n in rr.PASSES if n in runners)

def missing(tag, runners):
    absent = {n for n, maker in rr.PASSES.items() if maker in runners and n not in runners}
    if absent:
        summary(f"Automatic publication waits for {', '.join(sorted(absent))}. Check the build and start the workflow "
                f"again with `{tag}`, or download the package and review it for a manual release.")
    return absent

def scrub(text):
    for word in (env.get("GH_TOKEN"), env["RUNNER_TEMP"], env.get("GITHUB_WORKSPACE"), str(Path.home())):
        if word:
            text = text.replace(word, "...")
    for _, pattern in rr.SECRET_RES:
        text = pattern.sub("...", text)
    # A trial on a shared runner is no measurement: the runners' own times stay out of the public log.
    text = re.sub(r"(?m)^.*(PyTorchObserver|tokens/second|\(seconds\)).*$", "...", text)
    return re.sub(r"(?m)^# (host|command).*", "", text)

def logs():
    temp = Path(env["RUNNER_TEMP"])
    for path in temp.glob("*/job/*.log"):
        rr.check_path(temp, path)
        if path.is_file():
            dest = temp/"logs"/path.name
            with open(path, errors="replace", opener=rr.open_log) as raw, open(dest, "x", opener=rr.open_log) as out:
                out.write(scrub(raw.read()))

def target():
    match = rr.EXECUTORCH_TAG.fullmatch(env["LABEL"])
    require(match and (not match[3] or match[1] == "macos") and rr.common.COMMIT.fullmatch(env["REV"]),
            "Wrong build label or revision")
    return match[1], match[2], bool(match[3])

def before():
    host, tag, mlx = target()
    temp = Path(env["RUNNER_TEMP"])
    if not rr.previous(temp, tag, host, None, mlx) and host == "linux":
        with (temp/"first-linux").open("x") as marker:
            marker.write(tag)

def build():
    env.pop("GH_TOKEN", None)
    previous = Path(env["RUNNER_TEMP"])/"before"
    label, rev, temp = env["LABEL"], env["REV"], Path(mkdtemp(dir=env["RUNNER_TEMP"]))
    host, tag, mlx = target()
    android, linux = host == "android", host == "linux"
    if linux and not previous.exists():
        previous = previous.with_name("first-linux")
    if mlx and not previous.exists():
        previous = rr.TOP/"environment.lock.json"
    root = temp/"job"
    rr.prepare_root(root)
    free = shutil.disk_usage(temp).free/1024**3
    print(f"{free:.1f} GiB free, {'with the' if (rr.TOP/'results').exists() else 'no'} results folder", flush=True)
    with rr.step(root, "setup"):
        print(f"Preparing {label} at {rev}", flush=True)
        require(free >= 11, f"Need 11 GiB free, found {free:.1f}. Check df -h")
        require(rr.resolve_tag(tag) == rev, "Upstream tag moved")
        require(host != "macos" or run("xcodebuild", "-version").startswith("Xcode 27."), "Select Xcode 27 for macOS 27")
        home = ndk(temp) if android else None
        if mlx:
            run("xcrun", "-sdk", "macosx", "metal", "--version")
        if not android:
            run(sys.executable, here/"fetch_models.py", mlx_model if mlx else model, model_dir=temp)
    options = ["--ndk", home] if home else ["--backend", "mlx"] if mlx else []
    if linux:
        options = ["--target", "linux"]
    report = run(sys.executable, here/"release_runners.py", tag, "--root", root, "--build-only", "--before", previous, *options)
    folder = root/rr.package_dir(tag, android, mlx, linux)
    notes = folder/"release.md"
    files = [*rr.asset_paths(folder, tag, android, mlx, linux), folder/rr.SOURCES, notes]
    for path in files:
        rr.check_path(root, path)
    data = {p: p.read_bytes() for p in files}
    require(rr.inventory(data) == json.loads(report.splitlines()[-1]), "Package changed after local checks")
    new, runners = check(folder, tag, host, rev, temp, mlx, data)
    rr.check_flags(new, runners)
    if android:
        stubs(home, new, runners)
    else:
        smoke(temp, new, mlx, linux)
    result = evidence(android, runners, mlx, linux)
    rr.check_path(root, notes)
    require(all(p.read_bytes() == raw for p, raw in data.items()), "Package changed during checks")
    again, _ = rr.unpack_runners(folder/(rr.stem(tag, android, mlx, linux)+".tar.gz"), temp/"again", android, mlx, data.get, linux)
    require(all((new/p.relative_to(again)).read_bytes() == p.read_bytes() for p in again.rglob("*") if p.is_file()),
            "Package changed while its programs were checked")
    data[notes] = data[notes].replace(rr.NO_RUN[host].encode(), result.encode())
    notes.write_bytes(data[notes])
    old = rr.previous(root, tag, host, previous, mlx)
    if old:
        before, names = rr.unpack_runners(old, temp/"old", android, mlx, None, linux)
        prior = rr.package_info(before, names, android, mlx, linux)[2]["runners"]
        extra = "" if linux else ", except for new macOS frameworks named in the notes"
        summary(f"### {label} vs {old.name}\n\nRecorded options and library names match{extra}. Sizes in bytes\n")
        for n, runner in runners.items():
            size = prior[n]["size_bytes"] if n in prior else "new"
            summary(f"- {n} {size} → {runner['size_bytes']}")
    elif linux:
        summary(f"### {label}\n\n"+rr.FIRST_LINUX)
    else:
        summary(f"### {label}\n\n"+rr.mlx_comparison(rr.read_json(new/rr.INFO), rr.TOP))
    for n in missing(tag, runners):
        summary("\n**"+rr.omitted(n)+"**")
    summary("\n"+result)
    require(all(p.read_bytes() == raw for p, raw in data.items()), "Package changed after checks")
    checked = record(data)
    artifact = artifact_name(checked)
    download(env["GITHUB_RUN_ID"], artifact)
    output("artifact", artifact)
    output("folder", folder)
    with (folder/CHECKS).open("xb") as out:
        out.write(checked)


def receive(artifact, temp, files):
    """Read the ZIP by immutable ID. Never let a member supply a path on the write runner."""
    path = temp/"artifact.zip"
    with path.open("xb") as out:
        def fetch():
            out.seek(0)
            out.truncate()
            subprocess.run(["gh", "api", api+f"actions/artifacts/{int(artifact['id'])}/zip"], env=rr.gh_env(),
                           stdout=out, check=True, timeout=120)
        rr.github_read(fetch)
    raw = path.read_bytes()
    require(artifact["digest"] == "sha256:"+hashlib.sha256(raw).hexdigest(), "Wrong Actions artifact digest")
    data = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        require(sorted(m.orig_filename for m in members) == sorted([CHECKS, *(p.name for p in files)]), "Wrong artifact files")
        for m in members:
            require(stat.S_IFMT(m.external_attr >> 16) in (0, stat.S_IFREG), "Linked or special artifact member")
            data[temp/m.filename] = archive.read(m)
    checked = data.pop(temp/CHECKS)
    require(checked == record(data) and artifact["name"] == artifact_name(checked),
            "Wrong build record or files changed since the build checks")
    return data


def request(path, method="GET", **fields):
    if method == "GET":
        return get(api+path, "--method", method)
    args = [api+path, "--method", method]
    if fields:
        args += ["--input", "-"]
    result = gh(args, input=json.dumps(fields) if fields else None, text=True)
    return json.loads(result) if result else None


def write(send, *args, **fields):
    """A lost reply leaves the same readback to do as an acknowledged write."""
    try:
        return send(*args, **fields)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(f"Checking GitHub after {error}", flush=True)


def wait(read, message):
    """Allow GitHub to catch up. Retry reads only."""
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        value = read()
        if value is not None:
            return value
    if message:
        raise rr.common.ReleaseError(message)


def lines(body):
    # GitHub can change the line endings or drop the final newline.
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    return text if text.endswith("\n") else text+"\n"


def check_source(tag, rev, head):
    require(rr.resolve_tag(tag) == rev and tag in stable(upstream),
            "Upstream tag moved or is no longer a stable release")
    require(request(f"compare/{head}...main")["status"] in ("identical", "ahead"), "Run commit is off main")


def taggable(head):
    """The commit for the tag. GitHub refuses a run's token (HTTP 403) a commit whose workflow files differ from those of main now, and
    main can change them during a build. Then it is main's newest commit. The release text names the source in either case."""
    newest = request("commits/main")["sha"]
    def workflows(commit):
        return next(r["sha"] for r in request(f"contents/.github?ref={commit}") if r["name"] == "workflows")
    return head if workflows(head) == workflows(newest) else newest


def release(label, tag, rev, head, assets, notes, data):
    bot = 41898282  # github-actions[bot]
    body = f"<!-- {repo}/{workflow} run {env['GITHUB_RUN_ID']} attempt {env['GITHUB_RUN_ATTEMPT']} -->\n"+notes

    def releases():
        return [r for r in pages(api+"releases") if r["tag_name"] == label]

    def destination():
        matches = releases()
        require(all(r["draft"] for r in matches), f"Release for {label} already exists")
        rr.check_tag(label, repo)
        return matches

    old = {r["id"] for r in destination()}
    place = taggable(head)
    for other in sorted(old):
        summary(f"Left draft {other} for {label} alone. You can delete it if its run stopped.")

    def find():
        ids = [r["id"] for r in destination() if r["id"] not in old and lines(r["body"]) == body]
        require(len(ids) <= 1, f"Two drafts for this attempt of {label}")
        return ids[0] if ids else None

    created = write(request, "releases", "POST", tag_name=label, name=label, target_commitish=place,
                    body=body, draft=True, prerelease=False, make_latest="false")
    number = created["id"] if created else wait(find, f"Draft creation unconfirmed for {label}")
    require(number not in old, "GitHub returned an existing draft")
    path = f"releases/{int(number)}"
    summary(f"Created draft {number} for {label}. If this run stops, check it before deleting it.")
    sent, verified = [], []

    def valid(row, draft):
        return (row["id"] == number and row["draft"] is draft and not row["prerelease"] and row["author"]["id"] == bot
                and row["name"] == row["tag_name"] == label and row["target_commitish"] == place
                and lines(row["body"]) == (body if draft else notes))

    def uploads(rows):
        return sorted((a["name"], a["state"], a["size"], a.get("digest"), a["uploader"]["id"], a["id"]) for a in rows)

    def read():
        row = request(path)
        if not valid(row, True):
            return
        actual = uploads(row["assets"])
        if (actual == uploads(pages(api+path+"/assets")) and [a[:-1] for a in actual] == sorted(sent)
                and set(verified) <= set(actual)):
            return actual

    for p in assets:
        verified = wait(read, "Draft changed or missing an upload")
        rr.check_tag(label, repo)
        # gh sends no length for standard input, and GitHub refuses such an upload.
        with NamedTemporaryFile(dir=env["RUNNER_TEMP"]) as file:
            file.write(data[p])
            file.flush()
            write(gh, [f"https://uploads.github.com/{api}{path}/assets?name={p.name}",
                  "--method", "POST", "-H", "Content-Type: application/octet-stream", "--input", file.name])
        sent.append((p.name, "uploaded", len(data[p]), "sha256:"+hashlib.sha256(data[p]).hexdigest(), bot))
    verified = wait(read, "Draft changed or missing an upload")
    check_source(tag, rev, head)
    wait(read, "Draft changed before publication")

    def ready():
        # This listing also shows releases by others, so it comes last.
        return any(r["id"] == number and valid(r, True) and uploads(r["assets"]) == verified for r in destination()) or None

    wait(ready, "Draft changed before publication")
    result = write(request, path, "PATCH", body=notes, target_commitish=place, draft=False, make_latest="false")

    def published(row):
        return valid(row, False) and uploads(row["assets"]) == verified

    def public():
        matches = [r for r in releases() if not r["draft"]]
        if matches:
            require(len(matches) == 1 and matches[0]["id"] == number, f"Another release won the race for {label}")
            if published(matches[0]) and verified == uploads(pages(api+path+"/assets")):
                return True

    def tagged():
        # GitHub ignores target_commitish when somebody has just made the tag.
        lookup = rr.common.tag_lookup(label, f"https://github.com/{repo}.git")
        refs = rr.github_read(rr.common.run, lookup, capture=True, env=rr.git_env()).split()
        if refs:
            require(refs[-2] == place, f"{label} is public but its tag is not at {place}. Check the release")
            return True

    wait(public, f"Publication unconfirmed for {label}")
    wait(tagged, f"{label} is public but its tag is missing. Check the release")
    require(not result or published(result), f"Check publication of {label} on GitHub")
    summary(f"Published [{label}](https://github.com/{repo}/releases/tag/{label}).")


def mlx_licences(commit):
    # Read the kernel sources at the submodule commit without unpacking them on the publisher.
    archive = rr.github_read(gh, [f"repos/ml-explore/mlx/tarball/{commit}"], timeout=60)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            name = rr.pack.MLX+"/"+member.name.partition("/")[2]
            if member.isfile() and (name == rr.pack.MLX+"/LICENSE" or name.startswith(rr.pack.MLX_KERNELS)):
                text = tar.extractfile(member).read().decode()
                if name.startswith(rr.pack.MLX_KERNELS):
                    text = rr.pack.kernel_notice(text)
                if text:
                    yield name, text.strip()


def check_macos(path, major=14):
    """Read the minimum version directly from a thin arm64 executable on Linux."""
    data = path.read_bytes()
    error = f"Expected an arm64 Mach-O for macOS {major}.0 in {path.name}"
    require(len(data) >= 32 and struct.unpack_from("<II4xI", data) == (0xfeedfacf, 0x100000c, 2), error)
    count, size = struct.unpack_from("<II", data, 16)
    pos, end, versions = 32, 32+size, []
    require(end <= len(data), error)
    for _ in range(count):
        require(pos+8 <= end, error)
        cmd, size = struct.unpack_from("<II", data, pos)
        require(cmd != 0xd, error)  # LC_ID_DYLIB
        require(size >= 8 and size % 8 == 0 and pos+size <= end, error)
        if cmd == 0x32:  # LC_BUILD_VERSION
            require(size >= 24, error)
            platform, minimum, _, tools = struct.unpack_from("<IIII", data, pos+8)
            require(platform == 1 and size == 24+8*tools, error)
            versions.append(minimum)
        elif cmd == 0x24:  # LC_VERSION_MIN_MACOSX
            require(size == 16, error)
            versions.append(struct.unpack_from("<I", data, pos+8)[0])
        pos += size
    require(pos == end and versions == [major << 16], error)


def publish():
    label, rev, head = env["LABEL"], env["REV"], env["GITHUB_SHA"]
    number, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    host, tag, mlx = target()
    android, linux = host == "android", host == "linux"
    require(env["GITHUB_REF"] == "refs/heads/main" and rr.common.COMMIT.fullmatch(head)
            and rr.common.run(rr.common.git(rr.TOP, "rev-parse", "HEAD"), capture=True, env=rr.git_env()).strip() == head,
            "Use this run's checkout of main")
    def current(need_digest=False):
        artifacts = pages(api+f"actions/runs/{number}/artifacts", "artifacts")
        prefix = f"{label}-{rev}-{attempt}-"
        matches = [a for a in artifacts if a["name"].startswith(prefix) and not a["expired"]]
        require(len(matches) <= 1, f"Two artifacts for {label} in this attempt")
        if matches and (not need_digest or matches[0].get("digest")):
            return matches[0]
    retry = f"To retry, start the workflow with `{tag}`."
    artifact = wait(current, None)
    if not artifact:
        message = f"No checked package for {label} in this attempt. {retry}"
        # Without a machine scripts/ask_again.py asks for one again, as long as nothing else is red.
        require(attempt == 1 or builds(number).get((label, attempt)) == "no runner", message)
        summary(message)
        return
    if not artifact.get("digest"):
        artifact = wait(lambda: current(need_digest=True), f"Missing artifact digest for {label}")
    require(artifact["workflow_run"]["id"] == number and artifact["workflow_run"]["head_sha"] == head
            and artifact["workflow_run"]["head_branch"] == "main", f"Wrong source run for {label}")
    with TemporaryDirectory(dir=env["RUNNER_TEMP"]) as tmp:
        folder = Path(tmp)
        assets, notes = rr.asset_paths(folder, tag, android, mlx, linux), folder/"release.md"
        sources = folder/rr.SOURCES
        data = receive(artifact, folder, [*assets, sources, notes])
        new, runners = check(folder, tag, host, rev, folder, mlx, data)
        privacy = SimpleNamespace(root=folder, ndk=None, private_word=[])
        for p in new.iterdir():
            rr.public(p.name, p.read_bytes(), privacy, p.name in runners or p.name == rr.METALLIB)
        if android:
            for p in (folder/"symbols").iterdir():
                rr.public(p.name, p.read_bytes(), privacy)
        rr.public(notes.name, data[notes], privacy)
        rr.public(sources.name, data[sources], privacy)
        if host == "macos":
            for name in runners:
                check_macos(new/name, 14 if mlx else 27)
        rr.check_flags(new, runners)
        if missing(tag, runners):
            download(number, artifact["name"])
            return
        check_source(tag, rev, head)
        def source(name):
            return get(upstream+f"contents/{name}?ref={rev}", "-H", "Accept: application/vnd.github.raw+json", raw=True)
        eigen = get(upstream+f"contents/{rr.pack.EIGEN}?ref={rev}")["sha"]
        terms = json.loads(data[sources])
        for name in ("LICENSE", rr.LLAMA_LICENCE):
            require(terms.get(name) == source(name).strip(), f"Wrong source licence {name}")
        mlx_commit = None
        if mlx:
            mlx_commit = get(upstream+f"contents/{rr.pack.MLX}?ref={rev}")["sha"]
            require(mlx_commit == rr.read_json(new/rr.INFO)["mlx_commit"], "Wrong MLX commit")
            upstream_terms = dict(mlx_licences(mlx_commit))
            rr.pack.check_mlx_texts(upstream_terms, (new/"THIRD_PARTY_LICENSES.txt").read_text(), require)
            for name, text in upstream_terms.items():
                require(terms.get(name) == text, f"Wrong source licence {name}")
        rr.check_licences(new, tag, rev, eigen, terms, rr.TOP, mlx_commit, rr.read_json(new/rr.INFO)["gcc_version"] if linux else None)
        body = lines(data[notes].decode())
        if linux:
            name = assets[0].name
            require(rr.linux_requirement(runners) in body and f"sha256sum -c {name}.sha256 && tar xzf {name}" in body.splitlines(),
                    "Wrong Linux requirements or checksum command")
        template = rr.LINUX_HEADING if linux else rr.HEADING
        heading = template.format(tag=tag, commit=rev, host=host, backend="MLX" if mlx else "XNNPACK")
        hashes = rr.hashes(assets, (new/rr.SUMS).read_text(), data.get)
        rows = body.splitlines()
        require(body.startswith(heading+"\n") and body.count("Source at ") == 1 and rr.SOURCE.format(head=head) in rows
                and re.findall(r"(?m)^MLX (\w+)\.", body) == ([mlx_commit] if mlx else [])
                and evidence(android, runners, mlx, linux) in rows and body.endswith("```\n"+hashes+"```\n")
                and re.findall(r"(?m)^[0-9a-fA-F]{64} .*", body) == hashes.splitlines(),
                "Release notes disagree with the checks or hashes")
        release(label, tag, rev, head, assets, body, data)


if __name__ == "__main__":
    try:
        {"look": look, "before": before, "build": build, "logs": logs, "publish": publish}[sys.argv[1]]()
    except Exception as error:
        detail = str(getattr(error, "stderr", None) or getattr(error, "output", None) or error).strip()
        if len(sys.argv) > 1 and sys.argv[1] in ("before", "build", "logs"):
            detail = scrub(detail)
            try:
                folder = Path(mkdtemp(dir=env["RUNNER_TEMP"]))/"job"
                folder.mkdir()
                with open(folder/"failure.log", "x", opener=rr.open_log) as log:
                    print(env["LABEL"], detail, file=log)
            except OSError as failure:
                print(f"Could not save the log: {failure}", file=sys.stderr)
        number = env["GITHUB_RUN_ID"]
        message = detail if ". Check " in detail else f"{detail}\nSee gh run view {number} --log-failed"
        if "GITHUB_STEP_SUMMARY" in env:
            summary("\n    "+message.replace("\n", "\n    "))
        first = re.search(r"(?im)^.*(?:cmake error|error:|fatal:|failed:).*", detail)
        if first:
            message = first[0]+"\n"+message
        sys.exit("::error::"+message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"))
