"""Build, check and publish the missing ExecuTorch packages."""
from datetime import datetime, timezone
from functools import cache
import hashlib, io, json, os
from pathlib import Path
import re, shutil, stat, struct, subprocess, sys, tarfile, time, zipfile
from tempfile import mkdtemp, TemporaryDirectory
import xml.etree.ElementTree as xml

sys.dont_write_bytecode = True
import release_runners as rr
from release_runners import require, sha

env = os.environ
repo = env.get("GITHUB_REPOSITORY", rr.common.REPO)
api = "repos/" + repo + "/"
upstream = "repos/pytorch/executorch/"
here = Path(__file__).parent
workflow = "runner-releases.yml"
model = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
mlx_model = "Qwen3-0.6B-ET1.5.1-mlx-4w-g64-bf16-ctx2048"
android_check = "All packed arm64 programs passed the Android API 23 NDK stubs check. No phone result supplied."
mac_check = ("The packed llama_main generated text from a short prompt with Qwen3-0.6B on Apple silicon. "
             "gemma4_e2e_runner ran with --help.")
mlx_check = "The unpacked llama_main generated text from a short prompt with the MLX export of Qwen3-0.6B on Apple silicon."
pass_checks = {"et_llama_passes": " In one process, et_llama_passes generated two readable texts within the requested 128-token limit.",
               "et_gemma4_passes": " et_gemma4_passes ran with --help."}

def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)

def get(*args, raw=False):
    def read():
        text = subprocess.check_output(["gh", "api", *args], text=True, stderr=subprocess.PIPE, timeout=30)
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
        if not job["name"].startswith("build "):
            continue
        result = job["conclusion"]
        if result == "cancelled":
            # Jobs have no cancel reason. A stopped job with a runner may be a manual stop.
            steps = job.get("steps")
            if (steps == [] and job.get("runner_name", "unknown") in (None, "") and not job.get("runner_id")
                    or any(s.get("conclusion") == "timed_out" for s in steps or [])):
                result = "failure"
        key = job["name"].removeprefix("build "), job["run_attempt"]
        # Conflicting pages leave just this build undecided.
        results[key] = result if results.get(key, result) == result else None
    return results

def package(artifacts, label, rev, runs, attempt=None):
    """Only a live artifact from a successful build of this revision counts."""
    choices = {}
    for a in artifacts:
        source = (a.get("workflow_run") or {}).get("id")
        match = re.fullmatch(re.escape(f"{label}-{rev}-")+r"([1-9][0-9]*)(?:-([0-9a-f]{64}))?", a["name"])
        if a["expired"] or not match or source not in runs:
            continue
        key = int(match[1])
        if attempt is not None and (key != attempt or not match[2]):
            continue
        choices.setdefault((source, key), []).append(a)
    for (source, key), matches in sorted(choices.items(), reverse=True):
        if builds(source).get((label, key)) == "success":
            require(len(matches) == 1, f"Two artifacts for {label} in run {source}, attempt {key}")
            return matches[0]

def attempts(label, rev, runs, artifacts):
    # Successful scheduled checks normally have no build. Include expired packages,
    # failed publications without artifacts and all attempts of reruns.
    sources = {(a.get("workflow_run") or {}).get("id") for a in artifacts if a["name"].startswith(label+"-"+rev+"-")}
    for number in sorted(runs, reverse=True):
        run = runs[number]
        if (run.get("conclusion") == "success" and run["event"] == "schedule"
                and run.get("run_attempt", 1) == 1 and number not in sources):
            continue
        for (key, attempt), result in sorted(builds(number).items(), reverse=True):
            if key != label or result not in ("failure", "timed_out", "success"):
                continue
            completed = next(j.get("completed_at") for j in jobs(number)
                             if j["name"] == "build "+label and j["run_attempt"] == attempt)
            yield result, completed, run["event"]

def schedule(label, rev, runs, artifacts, red):
    auto = env.get("PUBLISH_RUNNERS", "").lower() == "yes"
    waiting = package(artifacts, label, rev, runs)
    if waiting:
        download(waiting["workflow_run"]["id"], waiting["name"])
    hours = age(waiting["created_at"]) if waiting else 0
    passed, overdue = False, hours >= 24
    if auto or not waiting:
        for count, (result, completed, event) in enumerate(attempts(label, rev, runs, artifacts), 1):
            if result == "success":
                if auto and count >= 3:  # Two newer builds have already tried to replace this one.
                    red.append(label+" is still unpublished after two retries")
                    return False
                passed = True
                if completed and age(completed) >= 24:
                    overdue = True
                if not auto or event == "workflow_dispatch":
                    break
            elif count == 2 and not passed:
                red.append(label+" failed twice")
                return False
    if overdue:
        red.append(label+" has waited over a day for publication")
    # Checks are eight hours apart. Order a fresh build within a day.
    return not waiting or auto and hours >= 16

def look():
    require(env["GITHUB_REF"] == "refs/heads/main", "Run on main")
    wanted = env["TAG"]
    tags = {t: r["published_at"] for t, r in stable(upstream).items()
            if re.fullmatch(rr.VERSION, t) and 0 <= age(r["published_at"]) <= 1440}
    require(not wanted or wanted in tags, "Choose a stable ExecuTorch release published in the last 60 days")
    matrix, red = {"android": [], "macos": [], "mlx": []}, []
    published = stable(api)
    # Wait for the oldest missing MLX package to be published before comparing the next one.
    first = min((t for t in tags if rr.release_label(t, False, True) not in published), key=rr.number, default=None)
    todo = [(label, tag, host) for tag in tags if not wanted or tag == wanted for host in matrix
            if host != "mlx" or tag == first
            if (label := rr.release_label(tag, host == "android", host == "mlx")) not in published]
    if todo and not wanted:
        since = min(tags[tag] for _, tag, _ in todo)[:10]
        history = pages(api+"actions/workflows/"+workflow+"/runs", "workflow_runs", "&branch=main&created=%3E%3D"+since)
        artifacts = pages(api+"actions/artifacts", "artifacts")
    resolve = cache(rr.resolve_tag)
    for label, tag, host in todo:
        rev = resolve(tag)
        if not wanted:
            runs = {r["id"]: r for r in history if r["head_branch"] == "main"
                    and r["event"] in ("schedule", "workflow_dispatch") and r["created_at"] >= tags[tag]}
            if not schedule(label, rev, runs, artifacts, red):
                continue
        matrix[host].append(dict(label=label, rev=rev))
    for host, entries in matrix.items():
        output(host, json.dumps(entries))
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
                       text=True, errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    with open(root/"job"/(program.name+".log"), "x", opener=rr.open_log) as log:
        log.write(scrub(p.stdout+"\n===== stderr =====\n"+p.stderr))
    # The parser counts decode steps. Prefill already produced the first token of each reply.
    _, checks, passes, _ = parsers.executorch_two_pass_results(p.stdout, p.stderr, rr.PASSES[program.name], prompt.read_text(),
                                                               2048, 128-1, logged=False)
    wrong = checks["protocolFlags"] + [f for one in passes for f in parsers.text_integrity(one["reply"])["flags"]]
    require(p.returncode == 0 and len(passes) == 2 and not wrong,
            f"Check the two passes of {program.name}. Exit {p.returncode} {' '.join(wrong)}")

def smoke(root, folder, mlx=False):
    export = mlx_model if mlx else model
    for name in (("et_llama_passes",) if mlx else ("gemma4_e2e_runner", *rr.PASSES)):
        if not mlx and name in rr.PASSES and not (folder/name).exists():
            continue
        help_run = subprocess.run([folder/name, "--help"], text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        # gflags can exit 1 after printing the options.
        text = help_run.stdout
        require(help_run.returncode == 0 or (help_run.returncode == 1 and "Flags from " in text
                and "-model_path" in text), f"{name} --help failed\n"+text)
        if name in rr.PASSES:
            for flag in rr.executorch_flags(name):
                require(re.search(rf"(?m)^\s*--?{flag}\b", text), f"{name} --help lacks --{flag}")
    try:
        run(sys.executable, here/"smoke_mac.py", "--llama-main", folder/"llama_main", "--pte", root/(export+".pte"),
            "--tokenizer", root/(export+".tokenizer.json"), "--prompts-dir", "android/bench/testdata/executorch",
            "--suffix", "qwen3-chat", "--tasks", "short-chat", "--regimes", "cold", "--runs", "1", "--out-dir", root,
            *(["--max-new-tokens", "128"] if mlx else []))
    finally:
        for log in root.glob("short-chat-*.log"):
            with open(log, errors="replace", opener=rr.open_log) as raw, open(root/"job"/log.name, "x", opener=rr.open_log) as copy:
                copy.write(scrub(raw.read()))
    row = rr.read_json(root/"runs.jsonl")
    require(row["status"] == "ok" and row["stats"]["generated_tokens"] > 0 and row["textIntegrity"]["status"] == "PASS",
            f"Check the short-chat reply from llama_main. {row['status']} {row.get('textIntegrity', '')}")
    if mlx or (folder/"et_llama_passes").exists():
        two_passes(root, folder/"et_llama_passes", export)

def check(folder, tag, android, rev, temp, mlx=False):
    name = rr.stem(tag, android, mlx)
    new, runners = rr.unpack_runners(folder/(name+".tar.gz"), temp/"new", android, mlx)
    version, commit, info = rr.package_info(new, runners, android, mlx)
    require((version, commit) == (tag, rev), "Wrong packaged source")
    require(info.get("bench_commit") == env["GITHUB_SHA"], "Wrong benchmark commit")
    if android:
        rr.unpack_symbols(folder/(name+"-symbols.tar.gz"), temp/"symbols", new, runners)
    return new, info["runners"]

def combined(hashes):
    """Bind the Actions artifact name to all checked bytes, including the notes and every licence."""
    return hashlib.sha256("".join(hashes).encode()).hexdigest()

def fingerprint(files):
    return combined(map(sha, files))

def evidence(android, runners, mlx=False):
    if android:
        return android_check
    return (mlx_check if mlx else mac_check) + "".join(pass_checks[n] for n in rr.PASSES if n in runners)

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
    rr.previous(Path(env["RUNNER_TEMP"]), tag, host, None, mlx)

def build():
    env.pop("GH_TOKEN", None)
    previous = Path(env["RUNNER_TEMP"])/"before"
    label, rev, temp = env["LABEL"], env["REV"], Path(mkdtemp(dir=env["RUNNER_TEMP"]))
    host, tag, mlx = target()
    android = host == "android"
    if mlx and not previous.exists():
        previous = rr.TOP/"environment.lock.json"
    root = temp/"job"
    rr.prepare_root(root)
    with rr.step(root, "setup"):
        print(f"Preparing {label} at {rev}", flush=True)
        require(shutil.disk_usage(temp).free >= 11*1024**3, "Need 11 GiB free. Check df -h")
        require(rr.resolve_tag(tag) == rev, "Upstream tag moved")
        require(android or run("xcodebuild", "-version").startswith("Xcode 27."), "Select Xcode 27 for macOS 27")
        home = ndk(temp) if android else None
        if mlx:
            run("xcrun", "-sdk", "macosx", "metal", "--version")
        if not android:
            env["ET_MODEL_DIR"] = str(temp)
            run(sys.executable, here/"fetch_models.py", mlx_model if mlx else model)
    run(sys.executable, here/"release_runners.py", tag, "--root", root, "--build-only", "--before", previous,
        *(["--ndk", home] if home else ["--backend", "mlx"] if mlx else []))
    folder = root/rr.package_dir(tag, android, mlx)
    new, runners = check(folder, tag, android, rev, temp, mlx)
    assets, notes = rr.asset_paths(folder, tag, android, mlx), folder/"release.md"
    rr.check_path(root, notes)
    checked, original = [sha(p) for p in assets], notes.read_bytes()
    if android:
        stubs(home, new, runners)
    else:
        smoke(temp, new, mlx)
    result = evidence(android, runners, mlx)
    rr.check_path(root, notes)
    require(checked == [sha(p) for p in assets] and notes.read_bytes() == original, "Package changed during checks")
    text = original.decode().replace("No phone result supplied." if android else
                                     "No Mac run has been recorded for this archive yet.", result).encode()
    notes.write_bytes(text)
    old = rr.previous(root, tag, host, previous, mlx)
    if old:
        before, names = rr.unpack_runners(old, temp/"old", android, mlx)
        prior = rr.package_info(before, names, android, mlx)[2]["runners"]
        summary(f"### {label} vs {old.name}\n\nRecorded options and library names match, except for new macOS frameworks named in the notes. Sizes in bytes\n")
        for n, data in runners.items():
            size = prior[n]["size_bytes"] if n in prior else "new"
            summary(f"- {n} {size} → {data['size_bytes']}")
    else:
        summary(f"### {label}\n\n"+rr.mlx_comparison(rr.read_json(new/rr.INFO), rr.TOP))
    for n in missing(tag, runners):
        summary("\n**"+rr.omitted(n)+"**")
    summary("\n"+result)
    digest = combined([*checked, hashlib.sha256(text).hexdigest()])
    require(digest == fingerprint([*assets, notes]), "Package changed after checks")
    artifact = f"{label}-{rev}-{env['GITHUB_RUN_ATTEMPT']}-{digest}"
    download(env["GITHUB_RUN_ID"], artifact)
    output("artifact", artifact)
    output("folder", folder)


def receive(artifact, temp, files):
    """Read the ZIP by immutable ID. Never let a member supply a path on the write runner."""
    path = temp/"artifact.zip"
    with path.open("xb") as out:
        def fetch():
            out.seek(0)
            out.truncate()
            subprocess.run(["gh", "api", api+f"actions/artifacts/{int(artifact['id'])}/zip"], stdout=out, check=True, timeout=120)
        rr.github_read(fetch)
    require(artifact["digest"] == "sha256:"+sha(path), "Wrong Actions artifact digest")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(sorted(m.orig_filename for m in members) == sorted(p.name for p in files), "Wrong artifact files")
        for m in members:
            require(stat.S_IFMT(m.external_attr >> 16) in (0, stat.S_IFREG), "Linked or special artifact member")
            with archive.open(m) as source, (temp/m.filename).open("xb") as out:
                shutil.copyfileobj(source, out)
    require(artifact["name"].endswith("-"+fingerprint(files)), "Files changed since the build checks")


def request(path, method="GET", **fields):
    if method == "GET":
        return get(api+path, "--method", method)
    args = ["gh", "api", api+path, "--method", method]
    if fields:
        args += ["--input", "-"]
    result = subprocess.check_output(args, input=json.dumps(fields) if fields else None, text=True)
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
    raise rr.common.ReleaseError(message)


def lines(body):
    # GitHub can change the line endings or drop the final newline.
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    return text if text.endswith("\n") else text+"\n"


def draft_body(label, head, files, notes, run_id):
    # Only the draft carries this record. Bind it to the destination, exact notes and expected uploads.
    record = json.dumps(files, sort_keys=True)
    digest = hashlib.sha256((record+"\n"+notes).encode()).hexdigest()
    return f"<!-- {repo}/{workflow} {run_id} {label} {head} {digest} {record} -->\n"+notes


@cache
def origin(run_id):
    return request(f"actions/runs/{int(run_id)}")


def owned(draft, label, names):
    """A title or even a matching filename is not evidence that we uploaded it."""
    bot = 41898282  # github-actions[bot]
    head = draft["target_commitish"]
    mark, _, notes = (draft["body"] or "").partition("\n")
    require(draft["draft"] is True and not draft["prerelease"] and draft["author"]["id"] == bot
            and draft["name"] == draft["tag_name"] == label and rr.common.COMMIT.fullmatch(head)
            and mark.startswith(f"<!-- {repo}/{workflow} "), f"Leave the existing release or draft for {label} alone")
    run_id = mark.split()[2]
    files = json.loads(mark[mark.index("{"):-4])
    require(files.keys() == names and draft["body"] == draft_body(label, head, files, notes, run_id),
            f"Draft for {label} was edited")
    if run_id == env["GITHUB_RUN_ID"]:
        require(head == env["GITHUB_SHA"], "Wrong draft target")
    else:
        prior = origin(run_id)
        require(prior["path"] == ".github/workflows/"+workflow and prior["head_branch"] == "main"
                and prior["event"] in ("schedule", "workflow_dispatch")
                and prior["head_sha"] == head and any(j["name"] == "publish "+label for j in jobs(int(run_id))),
                f"Cannot verify the job that made the draft for {label}")
    present = {}
    for a in draft["assets"]:
        name = a["name"]
        require(name in files and name not in present and a["uploader"]["id"] == bot
                and (a["state"] == "uploaded" and [a["size"], a["digest"]] == files[name]
                     or a["state"] == "starter" and not a["size"] and not a.get("digest")),
                f"Unexpected or changed draft asset {name}")
        present[name] = a
    return files, present


def check_source(tag, rev, head):
    require(rr.resolve_tag(tag) == rev and tag in stable(upstream),
            "Upstream tag moved or is no longer a stable release")
    require(request(f"compare/{head}...main")["status"] in ("identical", "ahead"), "Run commit is off main")


def release(label, tag, rev, head, assets, notes):
    # Workflow concurrency serializes runs. Address one draft by ID, never clobber by name.
    files = {p.name: [p.stat().st_size, "sha256:"+sha(p)] for p in assets}
    body = draft_body(label, head, files, notes, env["GITHUB_RUN_ID"])
    fields = dict(tag_name=label, name=label, target_commitish=head, body=body, draft=True,
                  prerelease=False, make_latest="false")
    def destination():
        matches = [r for r in pages(api+"releases") if r["tag_name"] == label]
        require(not matches or len(matches) == 1 and matches[0]["draft"], f"Check existing releases for {label}")
        rr.check_tag(label, repo)
        return matches[0]["id"] if matches else None

    def uploads(rows):
        return sorted((a["id"], a["name"], a["state"], a["size"], a.get("digest"), a["uploader"]["id"]) for a in rows)

    def read():
        draft = request(path)
        require(draft["id"] == number, "Wrong release")
        draft["body"] = lines(draft["body"])
        if expected is not None and draft["body"] != expected:
            return
        rows = draft["assets"]
        if uploads(rows) != uploads(pages(api+path+"/assets")) or any(a["id"] in removed for a in rows):
            return
        if sent <= {a["name"] for a in rows if a["state"] == "uploaded" and a.get("digest")}:
            return draft

    # A previous run's draft may not have reached the list yet.
    number = destination()
    if number is None:
        time.sleep(2)
        number = destination()
    expected = None
    if number is None:
        created = write(request, "releases", "POST", **fields)
        number = created["id"] if created else wait(destination, "Draft creation unconfirmed")
        expected = body
    path = f"releases/{int(number)}"
    sent, removed = set(), set()
    # At most one removal and upload per file, one change of build, then publication.
    for _ in range(2*len(files)+2):
        draft = wait(read, "Draft changed or missing an upload")
        expected = draft["body"]
        before, present = owned(draft, label, files.keys())
        rr.check_tag(label, repo)
        # A rebuild may have different bytes. Remove only verified old uploads or our empty
        # interrupted uploads, leaving the old record in place until the last removal succeeds.
        stale = next((a for n, a in present.items() if before[n] != files[n] or a["state"] == "starter"), None)
        if stale:
            write(request, f"releases/assets/{int(stale['id'])}", "DELETE")
            removed.add(stale["id"])
        elif draft["body"] != body:
            write(request, path, "PATCH", **fields)
            expected = body
        elif present.keys() != files.keys():
            p = next(p for p in assets if p.name not in present)
            write(run, "gh", "api", f"https://uploads.github.com/{api}{path}/assets?name={p.name}",
                  "--method", "POST", "-H", "Content-Type: application/octet-stream", "--input", p)
            sent.add(p.name)
        else:
            check_source(tag, rev, head)
            require(wait(destination, "Draft missing") == number, "Draft changed")
            latest = wait(read, "Draft changed")
            owned(latest, label, files.keys())
            require(uploads(latest["assets"]) == uploads(draft["assets"]), "Draft assets changed")
            rr.check_tag(label, repo)
            result = write(request, path, "PATCH", body=notes, target_commitish=head, draft=False, make_latest="false")
            if not result:
                expected = notes
                result = wait(read, "Publication unconfirmed")
            require(result["id"] == number and not result["draft"] and not result["prerelease"]
                    and result["tag_name"] == result["name"] == label and result["target_commitish"] == head
                    and lines(result["body"]) == notes and uploads(result["assets"]) == uploads(draft["assets"]),
                    f"Check publication of {label} on GitHub")
            summary(f"Published [{label}](https://github.com/{repo}/releases/tag/{label}).")
            return
    raise rr.common.ReleaseError(f"Draft for {label} kept changing")


def mlx_licences(commit):
    # Read the kernel sources at the submodule commit without unpacking them on the publisher.
    archive = rr.github_read(subprocess.check_output, ["gh", "api", f"repos/ml-explore/mlx/tarball/{commit}"], timeout=60)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            name = rr.pack.MLX+"/"+member.name.partition("/")[2]
            if member.isfile() and (name == rr.pack.MLX+"/LICENSE" or name.startswith(rr.pack.MLX_KERNELS)):
                text = tar.extractfile(member).read().decode()
                if name.startswith(rr.pack.MLX_KERNELS):
                    text = rr.pack.kernel_notice(text)
                if text:
                    yield name, text.strip()


def check_macos(path):
    """Read the minimum version directly from a thin arm64 executable on Linux."""
    data = path.read_bytes()
    error = f"Expected an arm64 Mach-O for macOS 14.0 in {path.name}"
    require(len(data) >= 32 and struct.unpack_from("<II4xI", data) == (0xfeedfacf, 0x100000c, 2), error)
    count, size = struct.unpack_from("<II", data, 16)
    pos, end, versions = 32, 32+size, []
    require(end <= len(data), error)
    for _ in range(count):
        require(pos+8 <= end, error)
        cmd, size = struct.unpack_from("<II", data, pos)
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
    require(pos == end and versions == [14 << 16], error)


def publish():
    label, rev, head = env["LABEL"], env["REV"], env["GITHUB_SHA"]
    number, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    host, tag, mlx = target()
    android = host == "android"
    require(env["GITHUB_REF"] == "refs/heads/main" and rr.common.COMMIT.fullmatch(head)
            and rr.pack.git(rr.TOP, "rev-parse", "HEAD") == head, "Use this run's checkout of main")
    def conclusion():
        jobs.cache_clear()
        builds.cache_clear()
        return builds(number).get((label, attempt))
    retry = f"To retry, start the workflow with `{tag}`."
    if wait(conclusion, f"No completed build of {label} in this attempt. {retry}") != "success":
        summary(f"No successful build of {label} in this attempt. {retry}")
        return
    def current():
        artifacts = pages(api+f"actions/runs/{number}/artifacts", "artifacts")
        found = package(artifacts, label, rev, [number], attempt)
        if found and found.get("digest"):
            return found
    artifact = wait(current, f"Missing artifact or digest for {label} in this attempt. {retry}")
    require(artifact["workflow_run"]["head_sha"] == head and artifact["workflow_run"]["head_branch"] == "main",
            f"Missing artifact for {label} in this run")
    with TemporaryDirectory(dir=env["RUNNER_TEMP"]) as tmp:
        folder = Path(tmp)
        assets, notes = rr.asset_paths(folder, tag, android, mlx), folder/"release.md"
        receive(artifact, folder, [*assets, notes])
        new, runners = check(folder, tag, android, rev, folder, mlx)
        if mlx:
            for name in runners:
                check_macos(new/name)
        if missing(tag, runners):
            download(number, artifact["name"])
            return
        check_source(tag, rev, head)
        def source(name):
            return get(upstream+f"contents/{name}?ref={rev}", "-H", "Accept: application/vnd.github.raw+json", raw=True)
        eigen = get(upstream+f"contents/{rr.pack.EIGEN}?ref={rev}")["sha"]
        terms = [(n, source(n).strip()) for n in ("LICENSE", rr.LLAMA_LICENCE)]
        mlx_commit = None
        if mlx:
            mlx_commit = get(upstream+f"contents/{rr.pack.MLX}?ref={rev}")["sha"]
            require(mlx_commit == rr.read_json(new/rr.INFO)["mlx_commit"], "Wrong MLX commit")
            terms.extend(mlx_licences(mlx_commit))
        rr.check_licences(new, tag, rev, eigen, terms, rr.TOP, mlx_commit)
        body = lines(notes.read_text())
        require(evidence(android, runners, mlx) in body and body.endswith(rr.hashes(assets, (new/rr.SUMS).read_text())+"```\n"),
                "Release notes disagree with the checks or hashes")
        release(label, tag, rev, head, assets, body)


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
