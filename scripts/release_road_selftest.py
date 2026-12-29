#!/usr/bin/env python3
"""Offline tests of the release road (scripts/release_road.py), against a bare origin, a page repository and a page host made here.

  python3 scripts/release_road_selftest.py [CASE ...]     # default: every case; they do not depend on each other
"""
import contextlib
import csv
import datetime
import fcntl
import io
import json
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

import beside_failures  # noqa: E402
import published_devices  # noqa: E402
import push_hours  # noqa: E402
import release_road as rr
import version_trigger_selftest as vts
from version_trigger_selftest import CPU, GPU, commit, git, put, read

SCRIPTS = Path(__file__).resolve().parent
NEW, OLD = "v0.21.0", "v0.19.0"
NAME = f"litert-lm-{NEW}"
TODAY = datetime.date.today()
CELLS = "matrices/android.cells"
SWITCH = "ops/autopilot/switch.local.json"      # this checkout's own file: a clone has none, so nothing lands from one
SCHEDULE = "ops/dashboard-v1/schedule.json"
WORKFLOW = """jobs:
  test:
    steps:
      - name: older trouble
        run: test ! -e older-trouble
      - run: python3 -B scripts/validate_cells.py matrices/android.cells
      - name: planted
        run: |
          ! grep -q "beside=v0.21.0" matrices/android.cells || test ! -e planted
"""
BUMP = """import json
from pathlib import Path
import sys
REAL = Path({scripts!r}) / 'pin_bump.py'
if __name__ != '__main__':      # the weekly job imports the real one
    exec(compile(REAL.read_text(), str(REAL), 'exec'))
else:
    sys.path.insert(0, {scripts!r})
    import pin_bump
    pins = json.loads(Path({recorded!r}).read_text())
    if '--beside' not in sys.argv:
        pins['android_pins']['litert-lm'] = sys.argv[1]
    Path('android/engine-pins.json').write_text(json.dumps(pins, indent=2) + '\\n')
    if '--beside' not in sys.argv:
        for file in Path('matrices').glob('*.cells'):
            text, taken = pin_bump.without_beside(file.read_bytes().decode(), sys.argv[1])
            if taken:
                file.write_bytes(text.encode())
        Path('pin-bump-report.md').write_text('report\\n')
"""
# the finder: what the test says is the newest, or no answer; imported it is the real one
FINDER = """import json
from pathlib import Path
import sys
if __name__ != "__main__":
    sys.argv = ["", "--json", "/dev/null", "--llama-builds"]
newest = Path({newest!r})
found = json.loads(newest.read_text()) if newest.exists() else dict(not_read={{"llama.cpp": "no answer in 60 s"}}, llama_builds=dict(not_read={{"the newest build": "no answer in 60 s"}}))
found.setdefault("releases", {{"llama.cpp": dict(release="v1.2.0", published_at="2026-01-01T00:00:00Z", archives={{}})}} if newest.exists() else {{}})
asked = sys.argv[sys.argv.index("--llama-builds") + 1:]
tags = [found["llama.cpp"], *asked] if newest.exists() else []
found.setdefault("llama_builds", dict(newest=tags and tags[0], builds={{tag: dict(archives={{}}, release=None) for tag in tags}}, not_read={{}}))
# a build's files stand in its answer only when it was asked for that build
found["llama_builds"].setdefault("builds", {{}}).update({{tag: dict(archives=found.get("on_page", {{}}).get(tag, {{}}), release=None) for tag in asked
                                                   if tag not in found["llama_builds"].get("not_read", ())}})
Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(found))
if __name__ == "__main__":
    sys.exit(int(not newest.exists()))
exec(compile(Path({real!r}).read_text(encoding="utf-8"), {real!r}, "exec"))
"""
# the page host: the command line runs here, in a home of its own
SSH = """#!/bin/bash
while [ $# -gt 2 ]; do shift; done
here=$(dirname "$0")
test ! -e "$here/ssh.off" || exit 255
test "$1" = stand-in && there=$here/host || there=$here/$1
test ! -e "$there.off" || exit 255
export BENCH_ROAD_MEMINFO=$there/meminfo
cd "$there" && HOME="$there" exec bash -c "$2"
"""
SECTION = """<html><!-- versions --><div id="versions"><h3>New versions</h3>
<div class="card"><h4 id="h-0">MLX (mlx-swift)</h4><p>No change.</p><p class="vs-line"><b>0.33.0 → 0.33.1</b> · measured 2026-12-20</p></div>
<div class="card"><h4 id="h-1">{name}</h4><p>No change.</p><p class="vs-line"><b>v0.19.0 → v0.21.0</b>{rest}</p></div></div>
<!-- /versions --></html>
"""


class World:
    """origin.git, the checkout `top` whose lists the nights use, `other` (everybody else who pushes), the page's repository."""

    def __init__(self, temp, host=False):
        self.temp, self.bin = temp, temp / "bin"
        root, _ = vts.fixture(temp)
        # Only the cases that call mac_lines have LiteRT-LM in the Mac's week.
        for name in ("mac", "mac-r1"):
            path = root / f"matrices/{name}.cells"
            path.write_text(path.read_text().replace("mac litert-lm example/mac short-chat\n", ""))
        shutil.copy(SCRIPTS.parent / "bench", root / "bench")
        put(root, "methodology/widths.tsv", (SCRIPTS.parent / "methodology/widths.tsv").read_text(encoding="utf-8"))
        for folder in ("scripts", "android/bench", "android/ddp", "android/scripts"):
            (root / folder).mkdir(parents=True, exist_ok=True)
            for file in (SCRIPTS.parent / folder).glob("*.py"):
                shutil.copyfile(file, root / folder / file.name)
        shutil.copyfile(SCRIPTS.parent / "android/phone-settings.json", root / "android/phone-settings.json")
        for table in ("devices/unpublished.tsv", "methodology/first-steps.tsv"):
            (root / table).parent.mkdir(exist_ok=True)
            shutil.copyfile(SCRIPTS.parent / table, root / table)
        put(root / "scripts/data", "version_moves.json", dict(places=MOVES))
        recorded = put(temp, "recorded.json", vts.engine_pins(NEW))
        self.newest = put(temp, "newest.json", {"llama.cpp": "b100", "executorch": "v1.5.1", "mlx-swift": "0.33.0", "mlx-swift-lm": "3.33.0"})
        put(root, "scripts/release_watch.py", FINDER.format(newest=str(self.newest), real=str(SCRIPTS / "release_watch.py")))
        put(root, "scripts/pin_bump.py", BUMP.format(scripts=str(SCRIPTS), recorded=str(recorded)))
        put(root, "releases/index.json", vts.index_data())
        put(root, "ops/beside-pins.json", {"executorch": {"v1.6.0": {"mac_llama_main_sha256": "b" * 64}}})
        put(root, ".github/workflows/data-pipeline.yml", WORKFLOW)
        put(root, ".gitignore", "/logs/\n__pycache__/\n/ops/local-paths.json\n/ops/autopilot/switch.local.json\n")
        put(root, "ops/autopilot/switch.json", dict(push_bench=False, push_page=False, publish=False, beside_auto=False, export_versions=False))
        put(root, "results/summary/device-runs.csv", "platform,engine_version,source,campaign\n")
        put(root, "results/summary/beside-failures.csv", ",".join(beside_failures.FIELDS) + "\n")
        put(root, "results/raw/README", "records\n")
        commit(root, "Whole tree")
        git(root, "branch", "-M", "main")
        self.origin, self.top, self.other = temp / "origin.git", temp / "top", temp / "other"
        git(temp, "clone", "-q", "--bare", str(root), str(self.origin))
        for clone in (self.top, self.other):
            git(temp, "clone", "-q", str(self.origin), str(clone))
            git(clone, "config", "user.name", "tester")
            git(clone, "config", "user.email", "tester@localhost")
        self.bin.mkdir()
        (self.bin / "host").mkdir()
        put(self.bin, "ssh", SSH).chmod(0o755)
        self.page_origin, self.page = temp / "page.git", temp / "page"
        git(temp, "init", "-q", "--bare", "-b", "main", str(self.page_origin))
        git(temp, "clone", "-q", str(self.page_origin), str(self.page))
        git(self.page, "checkout", "-q", "-B", "main")
        self.build("<html>no part on versions</html>")
        put(self.top, SWITCH, dict(push_bench=True, push_page=True, page_repo=str(self.page)))
        self.paths(**(dict(page_host="stand-in", page_host_dir="~/page") if host else {}))
        self.env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", BENCH_ROAD_HOME=str(temp / "here"),
                        BENCH_ROAD_POLL_S="0.2")

    # what else gets pushed ------------------------------------------------------------------------------
    def paths(self, **keys):
        put(self.top, "ops/local-paths.json", keys)

    def switch(self, **keys):
        put(self.top, SWITCH, {**read(self.top / SWITCH), **keys})

    def push(self, files, message="Another commit"):
        git(self.other, "reset", "-q", "--hard")
        git(self.other, "pull", "-q", "--rebase")
        for name, content in files.items():
            put(self.other, name, content)
        sha = commit(self.other, message)
        git(self.other, "push", "-q", "origin", "HEAD:main")
        return sha

    def build(self, page, files=()):
        put(self.page, "dist/index.html", page)
        for name in files:
            put(self.page, name, "")
        commit(self.page, "A build")
        git(self.page, "push", "-q", "origin", "main")

    # the road ------------------------------------------------------------------------------------------
    def road(self, *args, rc=0):
        return vts.run([sys.executable, "-B", str(SCRIPTS / "release_road.py"), "--root", str(self.top), *map(str, args)], self.temp, rc, self.env)

    def tick(self, rc=0, *more):
        self.road("tick", *more, rc=rc)
        return self.ledger()[-1]["reason"]

    def ledger(self):
        text = (self.top / rr.LEDGER_REL).read_text(encoding="utf-8")
        return list(csv.DictReader(io.StringIO(text), delimiter="\t"))

    @property
    def folder(self):
        return self.top / rr.STATES_REL / NAME

    @property
    def state(self):
        return read(self.folder / "STATE.json")

    def approve(self):
        vts.run([sys.executable, "-B", str(SCRIPTS / "version_trigger.py"), "approve", str(self.folder / "request"), "--by", "Somebody"],
                self.temp)

    @property
    def tip(self):
        return git(self.origin, "rev-parse", "main")

    def on_main(self, path, commit="main"):
        return subprocess.run(["git", "-C", str(self.origin), "show", f"{commit}:{path}"], stdout=subprocess.PIPE, check=True).stdout.decode()

    def beside(self):
        return len(rr.rows_out(self.on_main(CELLS), "litert-lm", NEW)[1])

    def runs(self):
        """How many preparations were started."""
        folder = (self.bin / "host/page/road/runs") if "page_host" in read(self.top / "ops/local-paths.json") else self.temp / "here/runs"
        return sum(not p.name.endswith(rr.AWAY) for p in folder.iterdir()) if folder.is_dir() else 0

    def session(self, day, name="phone", have=0, failed=0, admitted=True, rows=(), said=None, at="02:00:00"):
        """A night's records on main: HAVE records of the new release, which SAID another name of it, FAILED launches of it."""
        campaign = f"results/raw/{day}-{name}-{len(self.on_main('results/summary/device-runs.csv'))}-android"
        files = {f"{campaign}/SESSION.json": dict(campaign=campaign, phase="payload", device_key="phone", admitted=admitted, started=f"{day} {at}")}
        if failed:
            files[f"{campaign}/app-path-android/FAILURES.txt"] = f"litert-lm example/cpu short-chat beside={NEW} rc=134\n" * failed
        table = [dict(platform="android", engine_version=said or NEW, campaign=campaign,
                      source=f"{campaign}/app-path-android/litert-lm-cpu_example_cpu_short-chat__beside{NEW}_{n}.json") for n in range(have)]
        table += [dict(row, campaign=campaign, source=f"{campaign}/app-path-android/{row['source']}") for row in rows]
        old = list(csv.DictReader(io.StringIO(self.on_main("results/summary/device-runs.csv"))))
        out = io.StringIO()
        writer = csv.DictWriter(out, FIELDS, lineterminator="\n", restval="")
        writer.writeheader()
        writer.writerows([{k: v for k, v in r.items() if k in FIELDS} for r in old] + table)
        files["results/summary/device-runs.csv"] = out.getvalue()
        self.push(files, f"results {day}")


FIELDS = ["source", "campaign", "platform", "timestamp", "runtime", "engine_version", "model_id", "model_file", "quantization", "task",
          "prompt_version", "decode_tps", "prefill_tps", "ttft_ms", "mem_footprint_median_mb", "mem_resident_median_mb", "energy_j_per_tok",
          "thermal_initial", "thermal_final", "cold_run", "first_ever", "context_tokens", "device", "text_check", "cpu_capped", "cpu_max_freq",
          "backend_registered", "cpu_cap_drop_pct", "mem_total_median_mb", "mem_total_peak_mb", "cpu_cap_start_drop_pct",
          "mem_footprint_peak_mb", "mem_resident_peak_mb", "prompt_tokens", "gen_tokens", "run_flags"]
# how far the numbers of one version move by themselves, made up: a known device, whose CPU prefill shows few losses, and one that moves more
MOVES = [dict(device=device, processor=processor, runtime="LiteRT-LM", prompt="short", metric=metric, pairs=20, sizes=sizes, seen={"20": seen},
              apart={"20": seen})
         for device, processor, metric, sizes, seen in (("Known", "GPU", "decode", [], 20), ("Known", "GPU", "prefill", [], 20),
                                                        ("Known", "CPU", "decode", [], 20), ("Known", "CPU", "prefill", [30, 25], 2),
                                                        ("Other", "GPU", "decode", [20, 15], 20), ("Other", "GPU", "prefill", [20, 15], 20))]
# and long prompts, whose speed doubles by itself from one night to the next: one night judges nothing there
MOVES += [{**MOVES[0], "prompt": "long", "metric": metric, "sizes": [150, 130]} for metric in ("decode", "prefill")]
CASES = {}


def case(host=False):
    def add(function):
        def run():
            with tempfile.TemporaryDirectory(prefix="release-road-selftest-") as tmp:
                function(*[World(Path(tmp).resolve(), host)] * function.__code__.co_argcount)
            print(f"PASS {function.__doc__}", flush=True)
        CASES[function.__name__] = run
        return function
    return add


# ---------------------------------------------------------------- what the change may be

@case()
def bytes_only():
    """only lines beside the pin and the new release's own builds pass, and they come out byte for byte"""
    note = vts.HEADER
    twin = CPU + vts.LITERT_SUFFIX
    pins = json.dumps(vts.engine_pins(), indent=2) + "\n"
    more = json.dumps(vts.engine_pins(NEW), indent=2) + "\n"
    for end in ("\n", "\r\n"):
        for last in ("", end):          # with and without an end of line at the end of the file
            old = end.join(["# header", CPU, GPU]) + last
            new = end.join(["# header", note, CPU, twin, GPU, vts.GPU_TWIN]) + last
            assert rr.rows_out(new, "litert-lm", NEW) == (old, [twin + end, vts.GPU_TWIN + last]), (end, last)
            assert rr.only_beside({CELLS: old, rr.PINS: pins}, {CELLS: new, rr.PINS: more}, "litert-lm", NEW) is None
    # llama.cpp's build for Snapdragon phones says its own name, and no other build of the release says that name
    snap = lambda **names: json.dumps({"llama.cpp": {label: {"engine_version": of} for label, of in names.items()}})       # noqa: E731
    assert rr.only_beside({rr.PINS: snap(b1="b1")}, {rr.PINS: snap(b1="b1", b2="b2", **{"b2-snapdragon": "b2-snapdragon"})}, "llama.cpp", "b2") is None
    for wrong in ({"b2-snapdragon": "b3-snapdragon"}, {"b2": "b2-snapdragon"}, {"b2-gpu": "b2-gpu"}):
        assert "names b" in rr.only_beside({rr.PINS: snap(b1="b1")}, {rr.PINS: snap(b1="b1", **wrong)}, "llama.cpp", "b2"), wrong
    old = f"# header\n{CPU}\n{GPU}\n"
    good = f"# header\n{note}\n{CPU}\n{twin}\n{GPU}\n"
    moved = json.loads(more)
    moved["android_pins"]["litert-lm"] = NEW
    rebuilt = json.loads(more)
    rebuilt["litert-lm"][OLD]["litert_lm_main_sha256"] = "0" * 64
    foreign = json.loads(more)
    foreign["litert-lm"][NEW + "-pregpu"]["engine_version"] = "v0.22.0"
    another = json.loads(more)
    another["litert-lm"]["v0.22.0"] = vts.build("v0.22.0")
    for label, a, b in (
            ("a pinned line's number", {CELLS: old}, {CELLS: good.replace("file=cpu.litertlm\n", "file=cpu.litertlm runs=9\n", 1)}),
            ("a pinned line gone", {CELLS: old}, {CELLS: good.replace(GPU + "\n", "")}),
            ("a line that is not beside", {CELLS: old}, {CELLS: good + LINE + "\n"}),
            ("another release beside", {CELLS: old}, {CELLS: good + twin.replace(NEW, "v0.22.0") + "\n"}),
            ("another runtime's line", {CELLS: old}, {CELLS: good + twin.replace("litert-lm", "llama.cpp") + "\n"}),
            ("a comment", {CELLS: old}, {CELLS: good.replace("# header", "# another header")}),
            ("the pin", {rr.PINS: pins}, {rr.PINS: json.dumps(moved)}),
            ("a build of the pinned release", {rr.PINS: pins}, {rr.PINS: json.dumps(rebuilt)}),
            ("a build with another version in it", {rr.PINS: pins}, {rr.PINS: json.dumps(foreign)}),
            ("a build of another release", {rr.PINS: pins}, {rr.PINS: json.dumps(another)}),
            ("another file", {"environment.lock.json": "{}"}, {"environment.lock.json": "{ }"}),
            ("a new file", {CELLS: None}, {CELLS: good}), ("a file gone", {CELLS: old}, {CELLS: None})):
        assert rr.only_beside(a, b, "litert-lm", NEW), label


LINE = "android litert-lm example/more short-chat backend=cpu file=more.litertlm"
SIZES = "scripts/testdata/phone-week.json"


def with_size(w):
    """{SIZES: the sizes with that of LINE's file}: the validator asks for the size of every file on a phone"""
    sizes = json.loads(w.on_main(SIZES))
    return {SIZES: {**sizes, "sizes": {**sizes["sizes"], "example_more.litertlm": 1_000_000_000}}}


# ---------------------------------------------------------------- the road

@case()
def word(w):
    """a release is prepared once and waits for a word; with it, exactly the prepared lines go onto main, and the checkout follows"""
    before, base = w.on_main(CELLS), w.push({"older-trouble": "x\n"})
    said = w.tick()
    assert f"{NAME}: waits for a person's word: 3 lines beside the pin" in said and "approve logs/releases/" in said, said
    assert w.tip == base and w.state["person"] and [*w.state["steps"]] == ["found", "prepared"] and w.runs() == 1
    line = w.ledger()[-1]
    assert (line["device"], line["verdict"], line["exit"], line["attempt"]) == ("release-road", "OK", "0", "1") and len(line) == 9
    assert w.tick() == f"{NAME}: as before" and w.runs() == 1, w.ledger()[-1]
    w.approve()
    said = w.tick()
    assert (f"{NAME}: 3 lines that run it beside the pin went onto main ({w.tip[:9]}) by Somebody, 2 of 3 checks passed; `python3 scripts/"
            f"release_road.py drop {NAME}` takes them out; beside the pin since") in said, said
    assert git(w.origin, "rev-parse", "main^") == base and w.beside() == 3
    assert git(w.origin, "diff", "--name-only", base, "main").split() == [rr.PINS, CELLS]
    assert w.on_main(CELLS, base) == before and rr.rows_out(w.on_main(CELLS), "litert-lm", NEW)[0] == before
    assert json.loads(w.on_main(rr.PINS))["android_pins"] == json.loads(w.on_main(rr.PINS, base))["android_pins"]
    assert git(w.top, "rev-parse", "HEAD") == w.tip and f"beside={NEW}" in (w.top / CELLS).read_bytes().decode()
    assert w.state["steps"]["landed"]["by"] == "Somebody" and w.state["person"] is None
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert message.startswith(f"Weekly lists: litert-lm {NEW} beside the pinned {OLD}"), message
    assert "The checks ran with these lines, and none fails because of them.\nSome fail without them too." in message, message
    # nothing in it counts: the words of the next landing are these again
    said = " ".join(x for x in message.replace(NEW, "").replace(OLD, "").replace("python3", "").split("\n") if not x.startswith("Phone: "))
    assert not re.search(r"\d", said), message
    tip = w.tip
    assert "as before" in w.tick() and w.tip == tip


@case()
def switch(w):
    """the switch beside_auto stands for a word, for lines on the phones only, and never writes one"""
    w.switch(beside_auto="yes")         # only true is on
    assert "waits for a person's word" in w.tick() and not w.beside()
    own = read(w.top / SWITCH)
    (w.top / SWITCH).unlink()           # a clone: the committed file turns nothing on
    assert "as before" in w.tick() and not w.beside()
    put(w.top, SWITCH, {**own, "beside_auto": True})
    path = w.folder / "request/REQUEST.json"
    request = read(path)
    put(w.folder, "request/REQUEST.json", {**request, "on": ["android"], "platforms": {**request["platforms"], "mac": dict(twins=1, reasons={})}})
    put(w.top, SWITCH, {**own, "beside_auto": ["android"]})
    assert "does not cover it, it has lines for mac, which the switch does not name; waits" in w.tick() and not w.beside()
    put(w.folder, "request/REQUEST.json", {**request, "on": ["android"], "platforms": {**request["platforms"], "linux": dict(twins=1, reasons={})}})
    put(w.top, SWITCH, {**own, "beside_auto": ["android"]})
    assert "does not cover it, it has lines for linux, which the switch does not name; waits" in w.tick() and not w.beside()
    put(w.top, SWITCH, {**own, "beside_auto": True})
    put(w.folder, "request/REQUEST.json", request)
    said = w.tick()
    assert "went onto main" in said and "by the switch beside_auto, 3 of 3 checks passed" in said, said
    assert w.beside() == 3 and w.state["steps"]["landed"]["by"] == "the switch beside_auto"
    assert not (w.folder / "request/WORD.json").exists()


def two_phones(w):
    """A second phone with the same lists."""
    schedule = json.loads(w.on_main(SCHEDULE))
    schedule["devices"]["second"] = {**schedule["devices"]["phone"], "display": "Second"}
    w.push({SCHEDULE: schedule})
    git(w.top, "pull", "-q")


@case()
def phone_without_public_numbers(w):
    """a phone whose numbers are not published gets its lines like every other, and the commit names it"""
    named = published_devices.names()[0]
    schedule = json.loads(w.on_main(SCHEDULE))
    schedule["devices"]["phone"]["display"] = named
    w.push({SCHEDULE: schedule})
    git(w.top, "pull", "-q")
    w.switch(beside_auto=["android"])
    said = w.tick()
    assert "went onto main" in said and w.beside() == 3, said
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert f"Phone: {named}\n" in message, message


@case()
def one_phone(w):
    """beside_auto may name one phone: its lines land, the other phone stands in their exclude-on=; a request made before is made again"""
    two_phones(w)
    assert "waits for a person's word" in w.tick() and not w.beside()
    assert {k for k, p in read(w.folder / "request/REQUEST.json")["beside"]["phones"].items() if p["lines"]} == {"phone", "second"}
    w.switch(beside_auto=["android:phone"])
    said = w.tick()
    lines = rr.rows_out(w.on_main(CELLS), "litert-lm", NEW)[1]
    assert "went onto main" in said and "by the switch beside_auto" in said and len(lines) == 3, said
    assert all("exclude-on=second:new-release-not-measured-on-this-phone" in line for line in lines), lines
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert "Phone: phone\n" in message and "Second" not in message, message
    assert w.state["nights"].keys() == {"phone"} and not (w.folder / "request/WORD.json").exists()
    runs, tip = w.runs(), w.tip
    w.switch(beside_auto=["android"])       # a longer list counts from the next version on
    w.tick()
    assert (w.runs(), w.tip) == (runs, tip)
    w.road("drop", NAME, "--why", "it answers nonsense")
    assert w.beside() == 0 and NEW not in w.on_main(rr.PINS)


@case()
def all_or_one(w):
    """a request with lines for a phone that the switch does not name does not land by it"""
    two_phones(w)
    w.switch(beside_auto=["android:phone"], push_bench=False)
    w.tick()
    path = w.folder / "request/REQUEST.json"
    request = read(path)
    request["beside"]["phones"]["second"] = dict(request["beside"]["phones"]["phone"])
    put(w.folder, "request/REQUEST.json", request)
    w.switch(push_bench=True)
    assert "it has lines for second, which the switch does not name" in w.tick() and not w.beside()


@case()
def wrong_name(w):
    """a name in beside_auto that is not known lands nothing, and the line says which"""
    for name in ("androod", "android:other", "ios"):
        w.switch(beside_auto=["android", name])
        w.tick()
        said = " ".join(row["reason"] for row in w.ledger())
        assert f"nothing lands by itself: beside_auto names {name!r}, which is none of android, iphone, mac, windows, linux" in said, said
        assert not w.beside() and "waits for a person's word" in w.state["next"]
    w.switch(beside_auto=[])
    w.tick()
    assert not w.beside()
    w.switch(beside_auto=["mac", "android"])
    w.tick()
    assert w.beside() == 3


@case()
def by_hand_alone(w):
    """ExecuTorch waits for the Mac runners by hand while LiteRT-LM lands on both platforms by the switch"""
    mac = mac_lines(w, ANDROID, MAC, IPHONE)
    put(w.temp, "newest.json", {**read(w.newest), "executorch": "v1.6.0"})
    w.switch(beside_auto=True)
    said = w.tick()
    assert "3 lines that run it beside the pin went onto main" in said and (w.beside(), mac()) == (3, 2), said
    assert "executorch-v1.6.0: the switch beside_auto does not cover it, the mac lines need a hand before the push" in said, said
    assert "before that the Mac (mac) step in it, by hand" in said and "beside=v1.6.0" not in w.on_main("matrices/mac.cells")
    request = read(w.folder / "request/REQUEST.json")
    assert request["on"] == ["android"] and request["platforms"]["mac"]["twins"] == 0 and any(
        "switched off" in reason for reason in request["platforms"]["mac"]["reasons"]), request["platforms"]
    second = f"{NAME}-round2"
    assert read(w.top / rr.STATES_REL / second / "request/REQUEST.json")["on"] == ["mac"]
    assert f"{second}: 2 lines that run it beside the pin went onto main" in said and said.count("by the switch") == 2, said
    runs = w.runs()
    w.tick()
    assert w.runs() == runs and not w.folder.with_name(f"{NAME}-round3").exists()
    w.tick()
    assert (w.beside(), mac()) == (3, 2)
    w.road("drop", NAME, "--platform", "android", "--why", "the phones get too hot")
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert (w.beside(), mac()) == (0, 2) and message.startswith(f"Weekly lists: litert-lm {NEW} leaves the android lists\n\nThe reason (litert-lm): "
                                                              "the phones get too hot.\nThe pinned lines and the records do not change."), message
    assert w.state["closed"] == "its android lines were taken out: the phones get too hot"
    tip = w.tip
    said = w.tick()                 # the Mac's lines stay and are followed; the phones' do not come back
    assert w.tip == tip and "closed" not in read(w.top / rr.STATES_REL / second / "STATE.json") and not w.folder.with_name(f"{NAME}-round3").exists(), said
    w.road("drop", NAME, "--platform", "mac", "--why", "enough")
    assert (w.beside(), mac()) == (0, 0) and read(w.top / rr.STATES_REL / second / "STATE.json")["closed"] == "its mac lines were taken out: enough"
    tip = w.tip
    w.tick()
    assert w.tip == tip


TROUBLE = "python3 trouble.py"


def with_trouble(w, lists="", said="  FAIL old one\n  FAIL older one\n2 failed", **more):
    """A step on main that says SAID and is red, whatever the lists hold; LISTS: the file of the two lists of steps."""
    w.push({".github/workflows/data-pipeline.yml": WORKFLOW + f"      - run: {TROUBLE}\n", rr.STEP_LISTS: lists,
            "trouble.py": f"import sys\nprint({said!r})\nsys.exit(1)\n", **more})


@case()
def main_is_red(w):
    """a step that is red on main itself, with the same cases, does not keep the lines off: the summary names it and a person is told once"""
    w.switch(beside_auto=True)
    with_trouble(w)
    said = w.tick()
    assert f"by the switch beside_auto, 3 of 4 checks passed; 1 check is red on main itself: {TROUBLE}; `python3" in said and w.beside() == 3, said
    assert f"red on main itself, with no other case here: {TROUBLE}: old one, older one\n" in (w.folder / "request/SUMMARY.md").read_text()
    told, = calls(w)
    assert told["why"].startswith(f"1 check is red on main itself: {TROUBLE}. The lines of {NEW} are not the cause") and "SUMMARY.md" in told["step"], told
    w.tick()
    day = datetime.date.fromisoformat(told["since"][:10])
    assert calls(w) == [told] and not [x for x in rr.news(str(w.top), f"{day + datetime.timedelta(days=1)} 00:00:00") if x["person"]]
    put(w.folder, "STATE.json", {**w.state, "call": dict(at=f"{day} 23:59:59", why="GitHub's", step="-")})
    assert [x["why"] for x in calls(w)] == ["GitHub's", told["why"]], "neither takes the other's place"


@case()
def main_is_red_for_the_nights(w):
    """a step that the nights rely on holds the lines when it is red on main itself, and the line says what it is for"""
    w.switch(beside_auto=True)
    with_trouble(w, lists=f"always-holds\t{TROUBLE}\tthe plan of a night\n")
    said = w.tick()
    assert (f"does not cover it, 3 of its 4 checks ran and passed; red on main itself, where it always holds (the plan of a night): {TROUBLE}; "
            "waits for a person's word" in said) and not w.beside() and len(calls(w)) == 1, said


@case()
def step_in_groups(w):
    """a step that ran by its groups counts as all of them, and one that came close to a limit is named once and holds nothing"""
    w.push({"scripts/version_trigger.py": w.on_main("scripts/version_trigger.py").replace("\nNEAR = 0.7 ", "\nNEAR = -1 "),
            rr.STEP_LISTS: "always-holds\tpython3 -B scripts/validate_cells.py matrices/android.cells\tthe lists\n"})
    w.switch(beside_auto=True, push_bench=False)
    said = w.tick()
    words = "3 checks came close to a limit, past which no release goes onto main: test ! -e older-trouble ("
    assert words in said and not w.beside(), said
    named = lambda: [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if "came close to a limit" in x["what"]]       # noqa: E731
    assert len(named()) == 1 and not named()[0]["person"]
    path, step = w.folder / "request/REQUEST.json", "python3 -B scripts/validate_cells.py matrices/android.cells"
    request, alone = read(path), [f"{step} --group a", f"{step} --group b"]
    w.switch(push_bench=True)
    whole = dict(total=4, passed=4, failed=0, failed_steps=[], new_failures=[], groups={step: alone})
    red = dict(whole, passed=3, failed=1, failed_steps=alone[1:], on_main=[dict(step=alone[1], cases=["x"])])
    for checks, words in ((dict(whole, total=3, passed=3), "3 of its 4 checks ran and passed"), (dict(whole, groups={}), "4 of its 3 checks ran and passed"),
                          (red, f"red on main itself, where it always holds (the lists): {alone[1]}"), (whole, None)):
        put(w.folder, "request/REQUEST.json", {**request, "checks": dict(base=checks, beside=checks, move=None)})
        w.road("retry", NAME)
        said = w.tick()
        assert (words is None or words in said) and bool(w.beside()) == (words is None), (words, said)
    assert len(named()) == 1
    road, rel = rr.Road(str(w.top)), rr.Release(str(w.top), "litert-lm", NEW)
    road.near_limits(rel, request["checks"]["beside"])          # the next request says the same
    rel.save()
    assert len(named()) == 1


@case()
def main_breaks_off(w):
    """a step that is red on main itself and does not come to its end holds the lines"""
    w.switch(beside_auto=True)
    with_trouble(w, said="  FAIL old one\n  ok another one")
    assert "does not cover it, 3 of its 4 checks ran and passed; waits for a person's word" in w.tick() and not w.beside()


@case()
def lists_of_steps():
    """which red or missing checks the switch covers, by made-up steps, and the two lists of this repository beside its workflow"""
    steps = ["a", "b", "c", "a"]
    lists = {rr.NEEDS_A_MAC: {"b": "it needs macOS"}, rr.NEEDS_POWERSHELL: {"a": "a script"}, rr.ALWAYS_HOLDS: {"c": "the post"}}
    whole = dict(passed=4, failed=0, failed_steps=[])
    red = lambda *names, **more: dict(passed=4 - len(names) - len(more.get("not_here", [])), failed=len(names), failed_steps=list(names), **more)      # noqa: E731
    own = lambda *names: [dict(step=name, cases=["x"]) for name in names]       # noqa: E731
    chance = dict(step="a", **{"with it": ["FAIL(1)", "PASS"], "without it": ["PASS"]})
    for found, mine, words in (
            (whole, lists, None), (whole, None, None),
            (red(not_here=["b"]), lists, None),
            (red(not_here=["b", "a"]), lists, None),
            (red(not_here=["c"]), lists, "it did not run here, and is not on record as one for another computer: c"),
            (red(not_here=["b"]), None, "is not there; it did not run here"),
            (dict(red(not_here=["b"]), passed=2), lists, "2 of its 4 checks ran and passed"),
            (red("a", on_main=own("a")), lists, None),
            (red("a", on_main=own("a")), None, f"{rr.STEP_LISTS} is not there"),
            (red("a", "a", on_main=own("a", "a")), lists, None),
            (red("a", "a", on_main=own("a")), lists, "2 of its 4 checks ran and passed"),
            (red("a"), lists, "3 of its 4 checks ran and passed"),
            (red("c", on_main=own("c")), lists, "3 of its 4 checks ran and passed; red on main itself, where it always holds (the post): c"),
            (red("c"), lists, "where it always holds (the post): c"),
            (red("a", unsteady=[chance]), lists, None),
            (red("c", unsteady=[dict(chance, step="c")]), lists, None),
            (red("a", "c", unsteady=[chance], on_main=own("c")), lists, "(the post): c"),
            (red("a", unsteady=[dict(chance, cases=["y"])]), lists, "3 of its 4 checks ran and passed"),
            (whole, {**lists, rr.ALWAYS_HOLDS: {"d": "gone"}}, "names what is no step of the workflow: d")):
        said = rr.uncovered(found, steps, mine)
        assert said is None if words is None else said and words in said, (found, mine, said)
    assert rr.step_lists(None) is None and rr.step_lists("# x\n\nneeds-a-mac\tb\tit needs macOS\n")[rr.NEEDS_A_MAC] == {"b": "it needs macOS"}
    for bad in ("needs-a-mac\tb\n", "needs-a-mac\tb\t \n", "another\tb\tc\n", "always-holds b c\n"):
        try:
            rr.step_lists(bad)
        except rr.Held as held:
            assert held.person and "is no list, step and reason" in str(held)
        else:
            raise AssertionError(bad)
    import version_trigger as vt
    workflow = SCRIPTS.parent / rr.WORKFLOW
    jobs, macs = {vt.title(step): job for job, step in vt.workflow_steps(workflow)}, vt.mac_jobs(workflow)
    real = rr.step_lists((SCRIPTS.parent / rr.STEP_LISTS).read_text(encoding="utf-8"))
    assert not {step for rows in real.values() for step in rows} - set(jobs), "a step has another name in the workflow"
    # each test of the Mac's jobs that ends red without a Mac: ios/ddp/test_launch.sh passes over itself where there is no Swift compiler
    assert set(real[rr.NEEDS_A_MAC]) == {step for step, job in jobs.items() if job in macs and " scripts/test_" in step}
    assert {f"python scripts/{name}" for name in ("validate_cells.py matrices/*.cells", "dashboard_job_selftest.py", "dashboard_post_selftest.py",
            "version_trigger_selftest.py", "release_road_selftest.py", "test_list_builds.py", "model_list.py check")} <= set(real[rr.ALWAYS_HOLDS])
    assert len({step for rows in real.values() for step in rows}) == sum(map(len, real.values())), "a step stands in two lists"
    # these two end red without PowerShell when CI is set
    assert {step.split()[1] for step in real[rr.NEEDS_POWERSHELL]} == {"scripts/windows_week_selftest.py", "scripts/windows_week_others_selftest.py"}


@case()
def limit_checks(w):
    """the switch lands nothing while a check fails, is missing or did not finish, whoever is to blame for it"""
    w.switch(beside_auto=True)
    w.push({"older-trouble": "x\n"})
    said = w.tick()                      # it fails without the lines too: a person may still say yes, the switch may not
    assert "the switch beside_auto does not cover it, 2 of its 3 checks ran and passed; waits for a person's word" in said and not w.beside(), said
    path = w.folder / "request/REQUEST.json"
    request = read(path)
    whole = dict(total=3, passed=3, failed=0, failed_steps=[], new_failures=[])
    slow = dict(whole, passed=2, failed=1, failed_steps=["planted"], unfinished=["planted"])
    # red on main too, which the switch never covers, whatever else was red by chance
    red = dict(whole, passed=2, failed=1, failed_steps=["planted"])
    chance = {"step": "sometimes", "with it": ["FAIL(1)", "PASS"], "without it": ["PASS"]}
    one_more = {"step": "planted", "cases": ["b"], "with it": ["FAIL(1)", "FAIL(1)"], "without it": ["FAIL(1)", "FAIL(1)"]}
    for checks, words in ((dict(base=whole, beside=dict(whole, total=2, passed=2)), "speak against the new lines: 1 of 3 checks did not run"),
                          (dict(base=whole, beside=dict(whole, passed=2)), "2 of its 3 checks ran and passed"),
                          (dict(base=red, beside=dict(red, unsteady=[chance])), "2 of its 3 checks ran and passed"),
                          (dict(base=red, beside=dict(red, unsteady=[one_more])), "2 of its 3 checks ran and passed"),
                          (dict(base=red, beside=dict(red, passed=1, failed=2, failed_steps=["planted", "sometimes"], unsteady=[chance, one_more])),
                           "1 of its 3 checks ran and passed"),
                          (dict(base=slow, beside=slow), "speak against the new lines: did not finish: planted"),
                          # one that only a Mac can run holds nothing, one that is missing and one that is red do
                          (dict(base=whole, beside=dict(whole, passed=1, not_here=["a Mac's"])), "1 of its 3 checks ran and passed"),
                          (dict(base=red, beside=dict(red, passed=1, not_here=["a Mac's"])), "1 of its 3 checks ran and passed"),
                          (dict(base=whole, beside=dict(whole, total=0, passed=0)), "speak against the new lines: no check of the beside part ran"),
                          (dict(base=whole, beside=None), "the request was made without checks"),
                          (dict(base="skipped", beside="skipped", move="skipped"), "the request was made without checks")):
        put(w.folder, "request/REQUEST.json", {**request, "checks": {"move": None, **checks}})
        w.road("retry", NAME)
        put(w.folder, "STATE.json", {**w.state, "checked": dict(base=request["base"], look=w.state.get("look", 0))})      # nothing has run since
        w.road("tick", rc=int(not words[0].isdigit()))
        assert words in w.ledger()[-1]["reason"] and not w.beside(), (words, w.ledger()[-1])
    # main is whole again: the patch is checked again there, and lands
    put(w.folder, "request/REQUEST.json", request)
    git(w.other, "rm", "-q", "older-trouble")
    w.push({"docs/notes.md": "whole again\n"})
    w.road("retry", NAME)
    w.approve()
    (w.folder / "request/WORD.json").unlink()
    w.tick()
    assert w.beside() == 3 or "2 of its 3 checks" in w.state["next"]


def on_github(w):
    """The made-up origin is called by a name on GitHub, and `gh` answers what `answers` says: {path: answer}. What it is asked to run
    again stands in the file `asked`; with a file `refuse` it does not."""
    url = "https://github.com/example/lists"
    for clone in (w.top, w.other):
        git(clone, "config", f"url.{w.origin}.insteadOf", url)
        git(clone, "config", "remote.origin.url", url)
    put(w.bin, "gh", f"""#!{sys.executable}
import json, pathlib, sys
here = pathlib.Path({str(w.temp)!r})
if sys.argv[1] == "run":
    if (here / "refuse").exists():
        sys.exit("the run is too old")
    with open(here / "asked", "a") as fh:
        print(*sys.argv[1:], file=fh)
    sys.exit()
found = json.load(open(here / "github.json")).get(sys.argv[2].partition("repos/example/lists/actions/runs")[2])
sys.exit("no answer") if found is None else print(json.dumps(found))
""").chmod(0o755)
    answers = {}

    def run(commit, *jobs, status="completed", attempt=1, end=None):
        """GitHub's run of a commit, JOBS: (name, conclusion, [step that failed], or None for a job that never began); a job with "mac"
        in its name runs on a Mac. END: how the whole of it ended, when its jobs do not say it."""
        end = end or ("success" if all(how in ("success", "skipped") for _, how, _ in jobs) else "failure")
        number = int(commit[:7], 16)
        answers[f"?event=push&head_sha={commit}"] = dict(workflow_runs=[
            dict(id=2 ** 40, path="other.yml", status="completed", run_attempt=1),
            dict(id=number, path=".github/workflows/data-pipeline.yml", status=status, run_attempt=attempt,
                 conclusion=end if status == "completed" else None)])
        answers[f"/{number}/jobs?per_page=100"] = dict(jobs=[
            dict(name=name, id=job_number(commit, k), conclusion=end, labels=["macos-15" if "mac" in name else "ubuntu-latest"],
                 steps=[] if red is None else [dict(name="Set up job", conclusion="success"), *(dict(name=s, conclusion="failure") for s in red)])
            for k, (name, end, red) in enumerate(jobs)])
        put(w.temp, "github.json", answers)
    put(w.temp, "github.json", answers)
    return run


def job_number(commit, k):
    return 1000 * int(commit[:7], 16) + k


def calls(w):
    return [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if x["person"]]


def anew(w, yesterday=False):
    """The road has read nothing on GitHub yet; YESTERDAY: the lines landed the day before."""
    state = w.state
    state.update(github={}, call=None)
    if yesterday:
        state["steps"]["landed"]["at"] = f"{TODAY - datetime.timedelta(days=1)} 12:00:00"
    put(w.folder, "STATE.json", state)


MAC_STEP = "true the tests of a Mac"        # green wherever these cases run; they say of it what they need


def landed_with_a_mac(w):
    """The lines on main, after checks of which one can only run on a Mac -> (GitHub's side, the commit of the lines, the one before)."""
    run = on_github(w)
    w.push({".github/workflows/data-pipeline.yml": WORKFLOW + f"      - run: {MAC_STEP}\n# name: mac\n# name: the later mac\n",
            rr.STEP_LISTS: f"# made up\n\nneeds-a-mac\t{MAC_STEP}\tit starts a program for macOS\n"})
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    request = read(w.folder / "request/REQUEST.json")
    for part in ("base", "beside"):
        request["checks"][part].update(passed=3, not_here=[MAC_STEP])
    put(w.folder, "request/REQUEST.json", request)
    w.switch(push_bench=True)
    before, said = w.tip, w.tick()
    assert f"by the switch beside_auto, 3 of 4 checks passed, 1 cannot run on this computer: {MAC_STEP}; `python3" in said, said
    assert "passed: " not in said and w.beside() == 3
    text = git(w.origin, "log", "-1", "--format=%B", "main")
    assert "none fails because of them.\nCI runs those that need another computer." in text and MAC_STEP not in text, text
    return run, w.tip, before


@case()
def github_green(w):
    """a check that only a Mac can run holds no landing, and GitHub's own run of the commit is read until it is at its end"""
    run, commit, before = landed_with_a_mac(w)
    assert w.tick() == f"{NAME}: as before" and w.beside() == 3         # it has not begun
    run(commit, status="in_progress")
    assert w.tick() == f"{NAME}: as before" and not w.state.get("github")
    run(commit, ("linux", "success", ()), ("mac", "success", ()), ("only on a pull request", "skipped", ()))
    assert f"GitHub's own run of {commit[:9]} is green" in w.tick() and w.state["github"] == {"said": "green"}
    run(commit, ("mac", "failure", ["later"]))
    run(before, ("mac", "success", ()))
    assert "GitHub" not in w.tick() and not (w.temp / "asked").exists()
    assert w.beside() == 3 and not w.state.get("closed")                # said once, and not asked again


RED_MAC = ("mac", "failure", ["the tests of a Mac"])        # GitHub's name of the step
GREEN_LINUX = ("linux", "success", ())


@case()
def github_red(w):
    """a Mac's step that was green before the lines and is red twice in GitHub's own run takes them out, and a person is told once"""
    run, commit, before = landed_with_a_mac(w)
    later = ("the later mac", "failure", ["a step"])
    run(before, GREEN_LINUX, ("mac", "success", ()), ("the later mac", "success", ()))
    run(commit, GREEN_LINUX, later, RED_MAC)
    said = w.tick()
    assert "is red, so GitHub runs the failed jobs once more: the later mac: a step; mac: the tests of a Mac" in said and w.beside() == 3, said
    w.tick()                                                            # GitHub still shows the first answer
    run(commit, status="in_progress", attempt=2)
    w.tick()
    assert (w.temp / "asked").read_text() == f"run rerun {int(commit[:7], 16)} --failed --repo example/lists\n" and w.beside() == 3
    assert not calls(w)
    run(commit, GREEN_LINUX, later, RED_MAC, attempt=2)
    w.paths(no_push=[quiet_hours()])
    assert "held: nothing is pushed from" in w.tick() and w.beside() == 3
    w.paths()
    said = w.tick()                                                     # and it is not forgotten
    assert "went out of the lists" in said and "is red, twice: the later mac: a step; mac: the tests of a Mac" in said and w.beside() == 0, said
    # the words of the commit are the same whatever the step and the sha, and its job is the first one in the workflow
    assert "\n\nThe reason (litert-lm): GitHub's own run is red: mac.\nThe pinned lines" in git(w.origin, "log", "-1", "--format=%B", "main")
    assert w.state["closed"].startswith("taken out: GitHub's own run of ") and w.state["steps"]["dropped"]["by"] == "GitHub's own run"
    told = calls(w)
    assert len(told) == 1 and "mac: the tests of a Mac" in told[0]["why"] and commit[:9] in told[0]["why"] and f"retry {NAME}" in told[0]["step"], told
    day = datetime.date.fromisoformat(told[0]["since"][:10])
    assert not [x for x in rr.news(str(w.top), f"{day + datetime.timedelta(days=1)} 00:00:00") if x["person"]]


@case()
def github_elsewhere(w):
    """a step that could not run where the checks ran counts like a Mac's, whatever computer GitHub runs it on"""
    assert rr.names_on_github("""
    steps:
      - uses: actions/checkout@v4
      - name: "The Windows scripts"
        run: python a.py --jobs 8
      - run: python b.py
      - name: another
        run: python c.py
      - run: |
          python a.py
""", ["python a.py --jobs 8", "python b.py", "python d.py"]) == {"The Windows scripts", "Run python b.py"}
    run, commit, before = landed_with_a_mac(w)
    red, green = ("linux", "failure", [f"Run {MAC_STEP}"]), ("mac", "success", ())
    run(before, GREEN_LINUX, green)
    run(commit, red, green)
    said = w.tick()
    assert f"is red, so GitHub runs the failed jobs once more: linux: Run {MAC_STEP}" in said and w.beside() == 3, said
    run(commit, red, green, attempt=2)
    said = w.tick()
    assert f"is red, twice: linux: Run {MAC_STEP}" in said and w.beside() == 0, said


@case()
def github_again(w):
    """red once takes nothing out: green the second time, without a second answer, and when GitHub does not run it again"""
    run, commit, before = landed_with_a_mac(w)
    run(before, GREEN_LINUX, ("mac", "success", ()))
    run(commit, GREEN_LINUX, RED_MAC)
    w.tick()
    run(commit, GREEN_LINUX, ("mac", "success", ()), attempt=2)
    said = w.tick()
    assert "is green the second time, the first time it was red: mac: the tests of a Mac" in said and w.beside() == 3 and not calls(w), said
    # nothing is asked of GitHub while this checkout may not push
    anew(w)
    run(commit, GREEN_LINUX, RED_MAC)
    asked = (w.temp / "asked").read_text()
    w.switch(push_bench=False)
    assert "(GitHub did not run it again: push_bench is off)" in w.tick() and (w.temp / "asked").read_text() == asked
    w.switch(push_bench=True)
    # it does not run it again: a person is told at once
    anew(w)
    put(w.temp, "refuse", "")
    said = w.tick()
    assert "is red, the lines stay: mac: the tests of a Mac (GitHub did not run it again: the run is too old); https://github.com/" in said, said
    assert len(calls(w)) == 1 and w.beside() == 3
    (w.temp / "refuse").unlink()
    # no second answer by the evening: a person is told, once; the answer still counts when it comes
    anew(w, yesterday=True)
    w.tick()
    assert not calls(w)
    run(commit, status="in_progress", attempt=2)
    said = w.tick()
    assert "is red, the lines stay: mac: the tests of a Mac (GitHub has not answered the second time)" in said and len(calls(w)) == 1, said
    assert "GitHub" not in w.tick() and w.beside() == 3
    run(commit, GREEN_LINUX, RED_MAC, attempt=2)
    assert "is red, twice: mac: the tests of a Mac" in w.tick() and w.beside() == 0


@case()
def github_stays(w):
    """what is red on another computer than a Mac, was red before, or is not known to have been green takes nothing out; a person is told once"""
    run, commit, before = landed_with_a_mac(w)
    red_linux = ("linux", "failure", ["another one"])
    run(commit, red_linux, RED_MAC)
    run(before, GREEN_LINUX, RED_MAC)
    said = w.tick()                                                     # it was green where the checks ran: one more run first
    assert "is red, so GitHub runs the failed jobs once more: linux: another one" in said and "mac:" not in said and not calls(w), said
    assert "GitHub" not in w.tick() and not calls(w)
    run(commit, red_linux, RED_MAC, attempt=2)
    said = w.tick()
    assert ("is red, the lines stay: linux: another one (not a Mac's job); mac: the tests of a Mac (red on the commit before too); "
            f"https://github.com/example/lists/actions/runs/{int(commit[:7], 16)}") in said and w.beside() == 3 and not w.state.get("closed"), said
    told = calls(w)
    assert len(told) == 1 and told[0]["step"].startswith("python3 scripts/release_road.py status   or   ") and "/actions/runs/" in told[0]["why"], told
    assert "GitHub" not in w.tick() and len(calls(w)) == 1
    # no answer about the commit before: waited for, then a person is told; nothing is assumed
    anew(w)
    run(commit, GREEN_LINUX, RED_MAC)
    run(before, GREEN_LINUX, ("mac", "cancelled", ()))
    assert "GitHub" not in w.tick() and not calls(w)
    anew(w, yesterday=True)
    asked = (w.temp / "asked").read_text()
    assert "mac: the tests of a Mac (GitHub has no answer about the commit before)" in w.tick() and len(calls(w)) == 1 and w.beside() == 3
    assert (w.temp / "asked").read_text() == asked
    # red on Linux alone: green the second time, so nobody hears of it; red again, so a person does; and GitHub does not run it again
    for second in (GREEN_LINUX, red_linux, None):
        anew(w)
        if second is None:
            put(w.temp, "refuse", "")
        run(commit, red_linux, ("mac", "success", ()))
        said = w.tick()
        if second:
            assert "is red, so GitHub runs the failed jobs once more: linux: another one" in said and not calls(w), said
            run(commit, second, ("mac", "success", ()), attempt=2)
            said = w.tick()
        if second is GREEN_LINUX:
            assert "is green the second time, the first time it was red: linux: another one" in said and not calls(w), said
        else:
            assert "the lines stay: linux: another one (not a Mac's job); " in said and len(calls(w)) == 1 and w.beside() == 3, said
    (w.temp / "refuse").unlink()
    anew(w)
    run(commit, GREEN_LINUX, RED_MAC)
    # one job without an answer says nothing of another
    run(before, GREEN_LINUX, ("mac", "success", ()), ("the later mac", "cancelled", ()))
    assert "GitHub runs the failed jobs once more: mac: the tests of a Mac" in w.tick() and (w.temp / "asked").read_text() != asked


JOBS_OF_THAT_DAY = ["every test file is run by one of these jobs",
                    "bench on your own computer (setup, compare, profile; stand-in engines)",
                    "matrix cell files validate",
                    "the iPhones of the weekly cloud run, and from an alert to the commit (made-up phones and reposito...",
                    "android driver selftest (fake adb)",
                    "the cloud week (stand-in lab, bucket and chat)",
                    "every script parses",
                    "the page job",
                    "the recurring job and what follows it (stand-in phones, repositories and page)",
                    "bench on Python 3.9, the oldest one it runs on",
                    "Mac and iPhone drivers (stand-in engines and phones)",
                    "results/summary matches the raw tree",
                    "LiteRT-LM Android release selftest",
                    "leaderboard renders from shipped raw"]
# a run of this repository on a day when GitHub had no Mac for a quarter of an hour: fourteen jobs green, the last one cancelled without a
# step, and the whole run a failure
NO_MAC = [*((name, "success", ()) for name in JOBS_OF_THAT_DAY), ("tests that need macOS", "cancelled", None)]


@case()
def github_no_mac(w):
    """a job that GitHub had no Mac for is no answer: it is asked for again three times, ten minutes apart; then the lines stay and the
    morning sheet says it once, for nobody to do anything"""
    run, commit, before = landed_with_a_mac(w)
    asked = lambda: (w.temp / "asked").read_text().splitlines() if (w.temp / "asked").exists() else []      # noqa: E731
    job = lambda commit: f"run rerun --job {job_number(commit, len(NO_MAC) - 1)} --repo example/lists"      # noqa: E731
    mac = lambda how, steps: [*NO_MAC[:-1], ("tests that need macOS", how, steps)]                          # noqa: E731

    def later(minutes=10):
        state = w.state
        state["github"]["asked"]["at"] = str(datetime.datetime.fromisoformat(state["github"]["asked"]["at"]) - datetime.timedelta(minutes=minutes))
        put(w.folder, "STATE.json", state)
    run(before, *mac("success", ()), end="success")
    for n in (1, 2, 3):
        run(commit, *(mac("cancelled", ()) if n == 2 else NO_MAC), attempt=n)      # one time it had begun
        said = w.tick()
        assert f"GitHub's own run of {commit[:9]}: no answer of tests that need macOS, GitHub is asked to run that again ({n} of 3)" in said, said
        assert asked() == [job(commit)] * n and w.beside() == 3 and not calls(w)
        later(4)
        assert "GitHub" not in w.tick() and len(asked()) == n           # not ten minutes later, and it shows no second run yet
        later(6)
    run(commit, *mac(None, None), status="queued", attempt=4)           # however long it waits for a machine, that is no answer
    assert "asked" not in w.tick() and len(asked()) == 3 and not calls(w)
    run(commit, *NO_MAC, attempt=4)
    said, words = w.tick(), f"the Mac tests of {NEW} have not run yet: GitHub was asked 3 times; the lines stay; https://github.com/example/lists/"
    sheet = [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if words in x["what"]]
    assert words in said and len(sheet) == 1 and not sheet[0]["person"] and not calls(w) and w.beside() == 3, said
    assert "GitHub" not in w.tick() and len(asked()) == 3
    run(commit, *mac("success", ()), attempt=5, end="success")          # somebody started it again there
    assert f"GitHub's own run of {commit[:9]} is green" in w.tick()
    # it does not take that
    anew(w)
    run(commit, *NO_MAC)
    put(w.temp, "refuse", "")
    assert "GitHub is asked to run that again (1 of 3), and does not: the run is too old" in w.tick() and not calls(w)
    (w.temp / "refuse").unlink()
    # a later commit has the lines too: its run counts, and its job is asked for
    w.push({"results/raw/2026-01-01-x/README": "records\n"}, "results of a night")
    top = w.tip
    anew(w)
    run(top, *mac("skipped", ()), end="success")
    assert f"GitHub's own run of {top[:9]}: no answer of" in w.tick() and asked()[-1] == job(top)
    run(top, *mac("success", ()), end="success")
    assert f"GitHub's own run of {top[:9]} is green" in w.tick() and not calls(w)
    # two of them in one run are asked for together
    anew(w)
    run(top, GREEN_LINUX, ("mac", "cancelled", None), ("the later mac", "cancelled", None))
    assert "no answer of mac, the later mac, GitHub is asked" in w.tick() and asked()[-1] == f"run rerun {int(top[:7], 16)} --failed --repo example/lists"
    # red once it has run is red once, and takes the lines out only when it is red again
    anew(w)
    run(top, *NO_MAC)
    w.tick()
    run(top, *mac("failure", ["a step"]), attempt=2)
    assert "is red, so GitHub runs the failed jobs once more: tests that need macOS: a step" in w.tick() and w.beside() == 3 and not calls(w)
    run(top, *mac("failure", ["a step"]), attempt=3)
    assert "is red, twice: tests that need macOS: a step" in w.tick() and w.beside() == 0


@case()
def github_replaced(w):
    """a run that was cancelled because a newer push took its place says nothing, and the newer one counts"""
    run, commit, before = landed_with_a_mac(w)
    run(before, GREEN_LINUX, ("mac", "success", ()), end="success")
    run(commit, GREEN_LINUX, ("mac", "cancelled", None), end="cancelled")
    w.push({"results/raw/2026-01-01-x/README": "records\n"}, "results of a night")
    later = w.tip
    run(later, status="in_progress")
    assert "GitHub" not in w.tick() and not (w.temp / "asked").exists()
    run(later, GREEN_LINUX, ("mac", "success", ()), end="success")
    assert f"GitHub's own run of {later[:9]} is green" in w.tick()
    # red twice there, and only results came in between: the lines
    anew(w)
    run(later, GREEN_LINUX, RED_MAC)
    assert "GitHub runs the failed jobs once more" in w.tick() and w.beside() == 3
    # the results of another night took its place before it ran again: the run of those is a first one, and is asked for anew
    w.push({"results/raw/2026-01-02-x/README": "records\n"}, "results of a night")
    newest = w.tip
    run(later, GREEN_LINUX, ("mac", "cancelled", None), end="cancelled", attempt=2)
    run(newest, GREEN_LINUX, RED_MAC)
    said = w.tick()
    assert f"GitHub's own run of {newest[:9]}" in said and "GitHub runs the failed jobs once more" in said and w.beside() == 3, said
    # by then somebody's commit is on top: that run is another one
    w.push({"docs/notes.md": "words\n"})
    top = w.tip
    run(newest, GREEN_LINUX, ("mac", "cancelled", None), end="cancelled", attempt=2)
    run(top, GREEN_LINUX, RED_MAC)
    said = w.tick()
    assert "mac: the tests of a Mac (other commits came in between)" in said and len(calls(w)) == 1 and w.beside() == 3, said
    anew(w)
    run(later, GREEN_LINUX, RED_MAC)
    w.tick()
    run(later, GREEN_LINUX, RED_MAC, attempt=2)
    said = w.tick()
    assert f"GitHub's own run of {later[:9]} is red, twice: mac: the tests of a Mac" in said and w.beside() == 0, said


@case()
def github_silent(w):
    """without an answer of GitHub's the lines stay, and the evening says so once; a job that met its time limit is no answer"""
    run, commit, _ = landed_with_a_mac(w)
    run(commit, end="startup_failure")                                  # not one job of it began
    assert w.tick() == f"{NAME}: as before" and not w.state.get("github")
    run(commit, ("linux", "success", ()), ("mac", "timed_out", ()))
    assert w.tick() == f"{NAME}: as before" and not w.state.get("github")
    state = w.state
    state["steps"]["landed"]["at"] = f"{TODAY - datetime.timedelta(days=1)} 12:00:00"
    put(w.folder, "STATE.json", state)
    said = w.tick()
    assert f"GitHub has not answered about {commit[:9]}, its lines stay: mac: timed_out" in said and w.beside() == 3, said
    assert [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if "GitHub has not answered" in x["what"] and not x["person"]]
    assert "GitHub" not in w.tick()
    run(commit, ("linux", "success", ()), ("mac", "success", ()))       # it was started again there
    assert "is green" in w.tick()
    # with an answer of another shape, and with no server at all
    state = w.state
    state["github"] = {}
    put(w.folder, "STATE.json", state)
    put(w.temp, "github.json", {f"?event=push&head_sha={commit}": [1]})
    assert "GitHub has not answered" in w.tick() and w.beside() == 3 and not w.state.get("stop")
    state = w.state
    state["github"] = {}
    put(w.folder, "STATE.json", state)
    (w.temp / "github.json").unlink()
    assert "GitHub has not answered" in w.tick() and w.beside() == 3


@case()
def chance(w):
    """a check that is red by chance holds nothing: not in a request, and not when the checks run again on a main that moved"""
    seen = w.temp / "seen"
    steps = WORKFLOW + f"""      - name: red the first time it meets the lines
        run: test -e {seen} || ! grep -q "beside=v0.21.0" matrices/android.cells || {{ touch {seen}; false; }}
"""
    w.push({".github/workflows/data-pipeline.yml": steps})
    w.tick()
    path = w.folder / "request/REQUEST.json"
    found = read(path)["checks"]["beside"]
    assert (found["passed"], found["failed"], len(found["unsteady"])) == (3, 1, 1), found
    # once more, on a main that moved
    seen.unlink()
    w.approve()
    w.push({"docs/notes.md": "words\n"})
    said = w.tick()
    assert w.runs() == 2 and w.beside() == 3 and "3 of 4 checks passed" in said, said


@case()
def chance_switch(w):
    """and the switch lands such a request too; the commit names the check"""
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    w.switch(push_bench=True)
    path = w.folder / "request/REQUEST.json"
    request = read(path)
    row = {"step": "sometimes", "with it": ["FAIL(1)", "PASS"], "without it": ["PASS"]}
    request["checks"]["beside"].update(passed=2, failed=1, failed_steps=["sometimes"], unsteady=[row])
    put(w.folder, "request/REQUEST.json", request)
    said = w.tick()
    assert w.beside() == 3 and "2 of 3 checks passed" in said, said
    assert "none fails because of them.\nSome are not steady, with the lines or without." in git(w.origin, "log", "-1", "--format=%B", "main")


@case()
def side_by_side(w):
    """checks_at_once of ops/local-paths.json has the checks run side by side, in a request and when they run again; without it one by one"""
    meet = "touch {}; for i in $(seq 600); do test ! -e {} || exit 0; sleep 0.1; done; false"
    steps = WORKFLOW + "".join(f"      - run: {meet.format(*names)}\n" for names in (("here", "there"), ("there", "here")))
    w.push({".github/workflows/data-pipeline.yml": steps})
    w.paths(checks_at_once="6")
    assert "checks_at_once in ops/local-paths.json is no number from 1 to 64" in w.road("tick", rc=1)
    w.paths(checks_at_once=6)
    w.tick()
    checks = read(w.folder / "request/REQUEST.json")["checks"]
    assert checks["base"]["passed"] == checks["beside"]["passed"] == 5, checks
    w.approve()
    w.push({"docs/notes.md": "words\n"})
    said = w.tick()
    assert w.runs() == 2 and w.beside() == 3 and "5 of 5 checks passed" in said, said


@case()
def limit_files(w):
    """the switch lands lines beside the pin and the new release's own builds, and no other file"""
    w.tick()
    w.switch(beside_auto=True)
    os.environ.update(w.env)
    road = rr.Road(str(w.top))
    rel = road.releases()[0]
    assert road.allowed(rel) == rr.SWITCH
    patch = (w.folder / "request/beside.patch").read_bytes()
    # the same request with one more file in its patch, everything else in order
    base = rel.request["base"]
    git(w.other, "checkout", "-q", "--detach", base)
    git(w.other, "apply", "--index", str(w.folder / "request/beside.patch"))
    put(w.other, "environment.lock.json", w.on_main("environment.lock.json").replace("v1.5.1", "v1.5.2"))
    git(w.other, "add", "-A")
    more = subprocess.run(["git", "-C", str(w.other), "diff", "--cached", "--binary", base], stdout=subprocess.PIPE, check=True).stdout
    (w.folder / "request/beside.patch").write_bytes(more)
    request = rel.request
    request["beside"].update(sha256=rr.sha(more), tree=git(w.other, "write-tree"))
    git(w.top, "fetch", "-q", str(w.other), "HEAD")
    put(w.folder, "request/REQUEST.json", request)
    assert road.allowed(rel) is None and road.limits(rel) == "it changes environment.lock.json too"
    w.approve()                         # and a person's word does not carry it either
    said = w.tick(1)
    assert "not only lines beside the pin: it changes environment.lock.json" in said and not w.beside(), said
    request["beside"]["tree"] = git(w.other, "rev-parse", f"{base}^{{tree}}")
    put(w.folder, "request/REQUEST.json", request)
    try:
        road.patched(rel)
    except rr.Held as e:
        assert "does not give the tree that was checked" in str(e)
    else:
        raise AssertionError("a tree nobody checked")
    assert patch != more


@case()
def held_back(w):
    """push_bench off and --dry-run push nothing; a pushed commit that is not this step's is never sent along"""
    base = w.tip
    w.switch(beside_auto=True, push_bench=False)
    assert "would push" in w.tick() and "push_bench is off" in w.tick() + w.state["next"] and w.tip == base
    w.switch(push_bench=True)
    assert "would push" in w.tick(0, "--dry-run") and w.tip == base
    w.tick()
    assert w.beside() == 3


def quiet_hours():
    now = datetime.datetime.now()
    return [f"{now + datetime.timedelta(hours=hours):%F %H:%M}" for hours in (-1, 1)]


@case()
def not_dropped(w):
    """a drop that took nothing out never ends with 0: push_bench off, hours without a push, and both while a tick works"""
    w.switch(beside_auto=True)
    w.tick()
    assert w.beside() == 3
    tip = w.tip
    for switch, paths, why in ((dict(push_bench=False), {}, "push_bench is off"),
                               (dict(push_bench=True), dict(no_push=[quiet_hours()]), "nothing is pushed from")):
        w.switch(beside_auto=True, **switch)
        w.paths(**paths)
        said = w.road("drop", NAME, rc=1)
        assert f"NOT taken out: {NAME}: " in said and why in said and "the same command again" in said and "tried again" not in said, said
        assert w.ledger()[-1]["reason"] in said and w.tip == tip and not w.state.get("closed"), w.ledger()[-1]
        assert "would push" in w.road("drop", NAME, "--dry-run") or paths        # a rehearsal says what it would do
    w.switch(beside_auto=True, push_bench=False)
    w.paths()
    with open(w.top / rr.STATES_REL / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        said = w.road("drop", NAME, rc=1)
    assert f"NOT taken out: {NAME}: push_bench is off" in said and (w.folder / rr.WISH).exists() and w.tip == tip, said
    w.switch(beside_auto=True, push_bench=True)
    assert "a person took it out" in w.tick() and w.beside() == 0


@case()
def moves_results(w):
    """commits that touch only results/ keep the word and need no new preparation"""
    w.tick()
    w.approve()
    w.push({"results/raw/2026-12-20-x-android/a.json": "{}\n"}, "results")
    # what a post of the weekly job brings: a session and the plan of the next nights
    tip = w.push({"results/raw/2026-12-21-x-android/a.json": "{}\n", "results/night-plan.json": "{\"nights\": []}\n"}, "results")
    w.tick()
    assert w.runs() == 1 and w.beside() == 3 and git(w.origin, "rev-parse", "main^") == tip


@case()
def evening(w):
    """no line goes onto main between an evening step, which sends the builds of its night, and that night's last firing"""
    schedule = json.loads(w.on_main(SCHEDULE))
    w.push({SCHEDULE: {**schedule, "evening_send": {"from": "20:30", "until": "01:50"}, "slots": [
        {"at": "02:00", "device": "auto"}, {"at": "09:00", "device": "auto", "only": "iphone"},
        {"at": "02:00", "device": "auto", "only": "phone"}, {"at": "05:30", "device": "auto", "only": "phone"}]}})
    w.switch(beside_auto=True)
    os.environ.update(w.env)

    def at(clock):
        return mock.patch.object(rr, "now", lambda: datetime.datetime.fromisoformat(f"2026-12-{clock}"))

    for clock in ("28 20:25", "28 23:59", "29 00:01", "29 05:44"):
        with at(clock):
            assert rr.main(["--root", str(w.top), "tick"]) == 0
        said = w.ledger()[-1]["reason"]
        assert "held: too late for the evening step of 12-28 20:30" in w.state["next"] and not w.beside(), (clock, said)
        assert "first tick from 12-29 05:45 on, and run from the night of 12-30 02:00" in w.state["next"], (clock, said)
        assert w.state["person"] is None and (clock == "28 20:25" or "as before" in said), (clock, said)
    assert w.runs() == 1                # prepared and checked all the same: the landing alone waits
    road = rr.Road(str(w.top))
    rel, tip = road.releases()[0], road.fetch()
    for clock, held in (("28 20:24:59", False), ("28 20:25:00", True), ("29 05:44:59", True), ("29 05:45:00", False)):
        with at(clock):
            assert bool(road.evening(rel, tip)) == held, clock
    clock = ["28 20:20"]                # a timing run here holds the push up until it is too late
    with mock.patch.object(rr, "now", lambda: datetime.datetime.fromisoformat(f"2026-12-{clock[0]}")), \
            mock.patch.object(road, "gap", lambda: clock.__setitem__(0, "28 20:31")):
        try:
            road.send(rel, tip, tip, "landed", by="Somebody", lines=3, builds={}, checks="3 of 3")
        except rr.Waits as e:
            assert "too late for the evening step of 12-28" in str(e)
        else:
            raise AssertionError("pushed after the evening step had begun")
    with at("28 21:00"), mock.patch.object(road, "show", lambda *_: json.dumps({**schedule, "slots": [{"at": "02:00", "only": "phone"}]})):
        assert not road.evening(rel, tip)       # nothing sends in the evening: nothing to be too late for
    with at("29 05:45"):
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    assert w.beside() == 3 and "went onto main" in w.ledger()[-1]["reason"]
    with at("29 22:00"):                # they may go out at any hour: a night without them runs its lists
        assert rr.main(["--root", str(w.top), "drop", NAME]) == 0
    assert not w.beside()


@case()
def no_start(w):
    """the checkout does not follow onto a commit under which the weekly job does not start; the line names it"""
    w.switch(beside_auto=True)
    w.push({"bench": "def\n"})
    at = git(w.top, "rev-parse", "HEAD")
    said = w.tick()
    assert w.beside() == 3 and git(w.top, "rev-parse", "HEAD") == at, said
    assert "this checkout does not have it yet (no fast-forward of main" in said and "SyntaxError: invalid syntax" in said, said


@case()
def moves_else(w):
    """after any other commit the same patch is made and checked again on that tree, and the word still stands"""
    w.tick()
    w.approve()
    tip = w.push({"docs/notes.md": "words\n"})
    w.tick()
    assert w.runs() == 2 and w.beside() == 3 and git(w.origin, "rev-parse", "main^") == tip
    assert w.state["steps"]["checked again"]["base"] == tip and not (w.folder / "request-1").exists()
    assert (w.folder / f"checks-beside-{tip[:9]}.txt").is_file()


@case()
def moves_lists(w):
    """a commit that changes the lists makes it a new request: a person's word is void, the switch still counts"""
    w.tick()
    w.approve()
    w.push({CELLS: w.on_main(CELLS) + "\n" + LINE + "\n", **with_size(w)})
    said = w.tick()
    assert "main changed the lists, so this is a new request; waits for a person's word: 4 lines" in said and not w.beside(), said
    assert (w.folder / "request-1/WORD.json").is_file() and not (w.folder / "request/WORD.json").exists()
    w.switch(beside_auto=True)
    w.push({CELLS: w.on_main(CELLS).replace(LINE, LINE + " runs=2")})
    w.tick()
    assert w.beside() == 4 and f"{LINE} runs=2\n{LINE} runs=2 " in w.on_main(CELLS)


@case()
def moves_under(w):
    """main that moves between the commit and its push is met by a new commit, never by force; a lost answer lands once"""
    w.switch(beside_auto=True)
    os.environ.update(w.env)
    road, moved = rr.Road(str(w.top)), []
    push = road.dp.push

    def late(*args, **kw):
        if not moved:
            moved.append(w.push({"results/raw/2026-12-21-y-android/a.json": "{}\n"}, "results"))
        return push(*args, **kw)

    with mock.patch.object(road.dp, "push", late):
        road.tick()
    assert w.beside() == 3 and git(w.origin, "rev-parse", "main^") == moved[0]
    # the same, with an answer that never came: the state says "sending", main has the commit
    state = w.state
    landed = state["steps"].pop("landed")
    put(w.folder, "STATE.json", {**state, "sending": dict(commit=landed["commit"], step="landed",
                                                              facts=dict(by="Somebody", lines=3, builds={}, checks="3 of 3"))})
    tip = w.tip
    w.tick()
    assert w.tip == tip and w.state["steps"]["landed"]["commit"] == landed["commit"] and "sending" not in w.state
    assert w.state["steps"]["landed"]["by"] == "Somebody"


@case()
def other_bytes(w):
    """a file that is not the one the patch was made from is refused, and so is a patch that is not the request's"""
    w.tick()
    os.environ.update(w.env)
    road = rr.Road(str(w.top))
    rel = road.releases()[0]
    checks = dict(passed=1, total=1, failed=0)
    # far enough from the new entries for `git apply`, but another file
    pins = json.loads(w.on_main(rr.PINS))
    pins["llama.cpp"]["b200"]["litert_lm_main_sha256"] = "0" * 64
    tip = w.push({rr.PINS: pins})
    road.fetch()
    patch = (w.folder / "request/beside.patch").read_bytes()
    for on, change in ((tip, b""), (w.state["steps"]["prepared"]["base"], b"\n")):
        with open(w.folder / "request/beside.patch", "ab") as fh:
            fh.write(change)
        try:
            road.beside_commit(rel, on, checks)
        except rr.Held as e:
            assert "is not the file the patch was made from" in str(e) or "is not the one in the request" in str(e), e
        else:
            raise AssertionError(change)
    # and a word given for other bytes does not count
    (w.folder / "request/beside.patch").write_bytes(patch)
    put(w.folder, "request/WORD.json", dict(by="Somebody", at="now", request_sha256="0" * 64, patches={}))
    assert "a person: then" in w.tick(1) and not w.beside()


def prepared(w, folder, sheet, files, name="executorch-v1.6.0", form="lines", monday=5):
    """A prepared move: the patch of a change to main as it is now, and its .ready file."""
    git(w.other, "pull", "-q", "--rebase")
    for path, text in files.items():
        put(w.other, path, text)
    (sheet / "all.patch").write_bytes(subprocess.run(["git", "-C", str(w.other), "diff", "--binary"], stdout=subprocess.PIPE, check=True).stdout)
    git(w.other, "checkout", "-q", "--", ".")
    monday = (TODAY + datetime.timedelta(days=monday)).isoformat()
    put(folder, name + ".ready", f"tag v1.6.0\nmonday {monday}\npatch {sheet}/all.patch\n" if form == "lines" else
        dict(tag="v1.6.0", monday=monday, base="x", patch=f"{sheet}/all.patch"))


@case()
def waiting_move(w):
    """while another prepared move waits, no line goes onto main that its patch does not provably go on after"""
    w.switch(beside_auto=True)
    folder, sheet = w.temp / "moves", w.temp / "sheet"
    folder.mkdir()
    sheet.mkdir()
    w.paths(pending_moves=str(folder))
    # it changes a line that one of the new ones comes to stand under
    text = w.on_main(CELLS)
    prepared(w, folder, sheet, {CELLS: text.replace("example/excluded", "example/changed")})
    base = w.tip
    said = w.tick()
    assert "held: executorch-v1.6.0 waits to go onto main (it lands by " in said and "would no longer apply with these lines" in said, said
    assert w.tip == base and w.state["person"] is None and not w.state.get("stop") and "went onto main" not in said
    assert w.tick() == f"{NAME}: as before" and w.tip == base
    prepared(w, folder, sheet, {"environment.lock.json": "{}"}, form="json")
    (sheet / "all.patch").unlink()
    w.tick()
    assert w.tip == base and "held: executorch-v1.6.0" in w.state["next"]
    # a folder that cannot be read says nothing about what waits
    w.paths(pending_moves=str(folder / "gone"))
    assert "pending_moves cannot be read" in w.tick(1) and w.tip == base
    w.paths(pending_moves=str(folder))
    # while it waits nothing is prepared again for a push that may not be
    w.push({"docs/notes.md": "words\n"})
    base, runs = w.tip, w.runs()
    w.tick()
    assert w.tip == base and w.runs() == runs == 1
    # another one that is decided is no answer for this one
    put(folder, "b200.ready", dict(monday="", patch=""))
    put(folder, "b200.landed", "done\n")
    w.tick()
    assert w.tip == base
    put(folder, "executorch-v1.6.0.restored", "it was not good\n")
    w.tick()
    assert w.beside() == 3


@case()
def move_goes_on(w):
    """a prepared move whose patch goes on after the lines as it does without them holds nothing, and it goes on then"""
    w.switch(beside_auto=True)
    folder, sheet = w.temp / "moves", w.temp / "sheet"
    folder.mkdir()
    sheet.mkdir()
    w.paths(pending_moves=str(folder))
    pins = json.loads(w.on_main(rr.PINS))
    prepared(w, folder, sheet, {"environment.lock.json": w.on_main("environment.lock.json").replace("v1.5.1", "v1.6.0"),
                                rr.PINS: {**pins, "android_pins": {**pins["android_pins"], "executorch": "v1.6.0"}}})
    out = w.road("tick")
    assert "the waiting move executorch-v1.6.0 still goes on with these lines" in out and w.beside() == 3, out
    git(w.other, "pull", "-q", "--rebase")
    git(w.other, "apply", "--check", str(sheet / "all.patch"))


@case()
def move_is_stale(w):
    """a prepared move whose patch does not apply to main as it is has to be made again anyway: no line waits for it, neither in nor out"""
    w.switch(beside_auto=True)
    folder, sheet = w.temp / "moves", w.temp / "sheet"
    folder.mkdir()
    sheet.mkdir()
    w.paths(pending_moves=str(folder))
    prepared(w, folder, sheet, {CELLS: w.on_main(CELLS).replace("example/excluded", "example/changed")})
    patch = (sheet / "all.patch").read_bytes()
    (sheet / "all.patch").write_bytes(patch.replace(b"example/excluded", b"example/nowhere"))
    out = w.road("tick")
    assert "executorch-v1.6.0 waits to go onto main (it lands by " in out and "its patch is made again before it lands" in out and w.beside() == 3, out
    assert "its patch is made again before it lands" in w.road("status").splitlines()[-1]
    out = w.road("drop", NAME)
    assert "went out of the lists" in out and w.beside() == 0, out


@case()
def no_push(w):
    """in the hours that no_push names nothing is pushed, neither in nor out; a list that cannot be read stops the road"""
    now = datetime.datetime.now()
    at = lambda hours: (now + datetime.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")      # noqa: E731
    w.switch(beside_auto=True)
    base = w.tip
    w.paths(no_push=[[at(-1), at(1)]])
    said = w.tick()
    assert "held: nothing is pushed from " in said and "no_push in ops/local-paths.json" in said and w.tip == base and w.state["person"] is None, said
    for wrong in ("10:00", "Sunday 10:00-12:00", ["Sunday"], ["Sunday 12:00-10:00"], ["Someday 10:00-12:00"], ["Sunday 10:00-25:00"], [["10:00", "12:00"]], [[at(1), at(-1)]], [[at(-1)]], {"a": 1}):
        w.paths(no_push=wrong)
        assert "no_push in ops/local-paths.json is no list of" in w.tick(1) and w.tip == base, wrong
    midday = now.replace(hour=12, minute=0, second=0, microsecond=0)
    today = midday.weekday()
    with mock.patch.object(rr, "now", return_value=midday):
        w.paths(no_push=[f"{push_hours.DAYS[today]} 00:00-23:59"])
        try:
            rr.Road(str(w.top)).quiet_hours()
        except rr.Waits as e:
            assert "held: nothing is pushed from " in str(e), e
        else:
            raise AssertionError("the weekly hours did not hold")
        w.paths(no_push=[f"{day} 00:00-23:59" for n, day in enumerate(push_hours.DAYS) if n != today])
        rr.Road(str(w.top)).quiet_hours()
    w.paths(no_push=[[at(-3), at(-1)], [at(1), at(2)]])
    w.road("retry", NAME)
    w.tick()
    assert w.beside() == 3
    tip = w.tip
    w.paths(no_push=[[at(-1), at(1)]])
    assert "held: nothing is pushed from " in w.road("drop", NAME, rc=1) and w.tip == tip and not w.state.get("closed")


@case()
def waiting_drop(w):
    """lines go out while a move waits only when its patch still goes on without them"""
    w.switch(beside_auto=True)
    w.tick()
    folder, sheet = w.temp / "moves", w.temp / "sheet"
    folder.mkdir()
    sheet.mkdir()
    w.paths(pending_moves=str(folder))
    text, tip = w.on_main(CELLS), w.tip
    # it was prepared with the lines there, and changes the one above them
    prepared(w, folder, sheet, {CELLS: text.replace("example/excluded", "example/changed")})
    assert w.road("status").splitlines()[-1].startswith("executorch-v1.6.0 waits to go onto main (it lands by ") and ": " not in w.road("status").splitlines()[-1]
    ready, home = (folder / "executorch-v1.6.0.ready").read_text(), w.env
    put(folder, "executorch-v1.6.0.ready", ready.replace(str(w.temp), "~"))
    w.env = dict(home, HOME=str(w.temp))
    assert "patch ~/" in (folder / "executorch-v1.6.0.ready").read_text() and "was not found" not in w.road("status")
    w.env = home
    put(folder, "executorch-v1.6.0.ready", ready)
    said = w.road("drop", NAME, rc=1)
    assert "would no longer apply without these lines" in said and w.tip == tip, said
    (sheet / "all.patch").unlink()
    assert "its patch was not found" in w.road("drop", NAME, rc=1) and w.tip == tip
    assert "its patch was not found, and no line goes in or out" in w.road("status")
    put(folder, "executorch-v1.6.0.ready", "tag v1.6.0\n")
    assert "executorch-v1.6.0.ready has no line `patch FILE`, so whether" in w.road("drop", NAME, rc=1) and w.tip == tip
    assert "executorch-v1.6.0 waits to go onto main: executorch-v1.6.0.ready has no line `patch FILE`" in w.road("status")
    # one that takes the lines out itself would leave another tree
    prepared(w, folder, sheet, {"environment.lock.json": w.on_main("environment.lock.json").replace("v1.5.1", "v1.6.0")}, form="json")
    assert "went out of the lists" in w.road("drop", NAME) and w.beside() == 0
    # without --why the words are fixed
    assert "\n\nThe reason (litert-lm): taken out with the drop command.\nThe pinned lines" in git(w.origin, "log", "-1", "--format=%B", "main")


@case()
def past_move(w):
    """a move whose day is over with no word whether it landed still holds, and a person is asked"""
    w.switch(beside_auto=True)
    w.paths(pending_moves=str(w.temp / "moves"))
    put(w.temp, "moves/b200.ready", dict(monday=(TODAY - datetime.timedelta(days=1)).isoformat(), patch="/nowhere/all.patch"))
    said = w.tick()
    assert "b200 was to land by" in said and "nothing says whether it did" in said and w.state["person"] and not w.beside(), said
    assert "b200 was to land by" in w.road("status").splitlines()[-1]
    put(w.temp, "moves/b200.landed", "done\n")
    w.tick()
    assert w.beside() == 3


@case()
def failing_check(w):
    """a check that fails with the lines and passes without them stops the landing; tried twice more, then a person, said once"""
    w.tick()
    w.approve()
    w.push({"planted": "x\n"})
    said = w.tick(1)
    assert "the checks speak against the new lines: fails only with it: ! grep -q" in said and "try 1 of 3, tried again" in said, said
    assert w.ledger()[-1]["verdict"] == "HELD" and w.runs() == 2
    assert "try 2 of 3" in w.tick(1) and w.runs() == 3          # looked at again, not only said again
    assert "try 3 of 3, a person: then `scripts/release_road.py retry" in w.tick(1) and w.runs() == 4
    assert w.state["person"] and w.tick() == f"{NAME}: as before" and w.runs() == 4 and not w.beside()
    # main itself failing the same check is not the patch's doing: a word counts
    workflow = WORKFLOW.replace('! grep -q "beside=v0.21.0" matrices/android.cells || test ! -e planted', "test ! -e planted")
    w.push({".github/workflows/data-pipeline.yml": workflow})
    w.road("retry", NAME)
    w.tick()
    assert w.beside() == 3


@case()
def no_checks(w):
    """a request made without checks, or whose lists the validator refuses, never lands"""
    w.tick()
    w.approve()
    request = read(w.folder / "request/REQUEST.json")
    os.environ.update(w.env)
    road = rr.Road(str(w.top))
    assert request["checks"]["beside"]["total"] == 3
    for change in (dict(checks=dict(base="skipped", beside="skipped", move="skipped")),
                   dict(beside={**request["beside"], "validator": dict(rc=1, output="")}),
                   dict(checks={**request["checks"], "beside": dict(total=0, passed=0, failed=0, failed_steps=[])})):
        put(w.folder, "request/REQUEST.json", {**request, **change})
        try:
            road.checks_pass(road.releases()[0])
        except rr.Held:
            continue
        raise AssertionError(change)
    put(w.folder, "request/REQUEST.json", request)
    road.checks_pass(road.releases()[0])


@case()
def drop(w):
    """drop takes the lines out in one commit, whatever came onto main since; the lists are the old bytes again"""
    before, pins = w.on_main(CELLS), w.on_main(rr.PINS)
    w.switch(beside_auto=True)
    w.tick()
    assert NEW in json.loads(w.on_main(rr.PINS))["litert-lm"]
    w.push({CELLS: w.on_main(CELLS) + "\n" + LINE + "\n", "docs/notes.md": "words\n", **with_size(w)})
    tip = w.tip
    said = w.road("drop", NAME, "--why", "it answers nonsense")
    assert f"its 3 lines beside the pin went out of the lists ({w.tip[:9]}): it answers nonsense" in said, said
    assert git(w.origin, "rev-parse", "main^") == tip and w.on_main(CELLS) == before + "\r\n" + LINE + "\n"      # the list's own end of line
    assert git(w.origin, "diff", "--name-only", tip, "main").split() == [rr.PINS, CELLS] and w.on_main(rr.PINS) == pins
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert message.startswith(f"Weekly lists: litert-lm {NEW} no longer runs beside the pin"), message
    assert "The reason (litert-lm): it answers nonsense.\nThe pinned lines and the records do not change.\n" in message, message
    assert f"Its builds go too, no record names them: {NEW}, {NEW}-pregpu." in message
    assert git(w.top, "rev-parse", "HEAD") == w.tip and w.state["closed"] == "taken out: it answers nonsense"
    tip = w.tip
    assert w.tick() == (f"{NAME}: closed, taken out: it answers nonsense; `python3 scripts/release_road.py retry {NAME}` starts again "
                        "with it") and w.tip == tip     # not put back by itself, and not called an old release
    w.road("drop", NAME)
    assert w.tip == tip
    # but by a person: from the start
    w.road("retry", NAME)
    w.tick()
    assert w.beside() == 4 and (w.folder / "before-1/STATE.json").is_file()


@case()
def drop_builds(w):
    """drop keeps a build that a record names, that another line runs, or that this road did not enter"""
    w.switch(beside_auto=True)
    w.tick()
    tip, state = w.tip, w.state
    builds = lambda: [x for x in json.loads(w.on_main(rr.PINS))["litert-lm"] if x.startswith(NEW)]    # noqa: E731

    def again(files):
        """The same landing, and FILES pushed after it."""
        git(w.origin, "update-ref", "refs/heads/main", tip)
        git(w.other, "fetch", "-q", "origin")
        git(w.other, "reset", "-q", "--hard", "origin/main")
        put(w.folder, "STATE.json", state)
        if files:
            w.push(files)
        w.road("drop", NAME)
        assert w.beside() == 0
        return builds()

    assert again({}) == []
    row = "platform,engine_version,source,campaign,runtime\n{},v0.21.0,s,c,{}\n"
    assert again({"results/summary/device-runs.csv": row.format("android", "litert-lm-cpu")}) == [NEW, NEW + "-pregpu"]
    assert again({"results/summary/device-runs.csv": row.format("mac", "litert-lm")}) == [NEW, NEW + "-pregpu"]
    assert again({"results/summary/device-runs.csv": row.replace(NEW, NEW + "-snapdragon").format("android", "litert-lm-gpu")}) == [NEW, NEW + "-pregpu"]
    assert again({"results/summary/device-runs.csv": row.replace(NEW, NEW + "1").format("android", "litert-lm-gpu")}) == []
    assert again({"results/summary/device-runs.csv": row.format("android", "llama.cpp")}) == []
    assert again({"matrices/anchors.cells": f"{LINE} engine-build={NEW}-pregpu\n"}) == [NEW + "-pregpu"]
    state["steps"]["landed"]["builds"] = {}         # they were on main before the landing
    assert again({}) == [NEW, NEW + "-pregpu"]


@case()
def registered(w):
    """builds that are on main already are left alone: the landing changes the lists only, and its drop too"""
    w.push({rr.PINS: vts.engine_pins(NEW)})
    pins, tip = w.on_main(rr.PINS), w.tip
    w.switch(beside_auto=True)
    w.tick()
    assert w.beside() == 3 and git(w.origin, "diff", "--name-only", tip, "main") == CELLS
    w.road("drop", NAME)
    assert w.beside() == 0 and w.on_main(rr.PINS) == pins


def landed_day(state):
    return datetime.date.fromisoformat(state["steps"]["landed"]["at"][:10])


@case()
def crashes(w):
    """no record on any phone in the first two nights takes the lines out; one night, or one record, does not"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    w.session(landed, failed=2)
    w.tick()
    assert w.beside() == 3 and w.state["nights"]["phone"][0][2:] == [0, 2]
    w.session(landed + datetime.timedelta(days=1), failed=2)
    said = w.tick()
    assert f"went out of the lists ({w.tip[:9]}): {NEW} gave no record on any phone in its first 2 nights" in said and w.beside() == 0, said
    assert w.state["steps"]["dropped"]["by"] == "the first nights"


@case()
def without_room(w):
    """nights without room on a phone say nothing about the release; three in a row are said once, with what is missing, also when the
    evening before did not even send the build"""
    assert f'"{rr.NO_ROOM_SAID}"' in (SCRIPTS / "dashboard_job.py").read_text(encoding="utf-8")
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)

    def night(day, cause="no-room", short=" short=0.9", have=0, at="02:00:00"):
        w.session(landed + datetime.timedelta(days=day), have=have, at=at)
        folder = max(n for n in git(w.other, "ls-tree", "-d", "--name-only", "HEAD", "results/raw/").splitlines() if n.endswith("-android"))
        w.push({f"{folder}/app-path-android/SKIPPED.txt": f"CELL_LEFT_OUT litert-lm-cpu example/cpu short-chat beside={NEW} build=litert-lm/{NEW} cause={cause}{short}\n"})
        return w.tick()
    for day in (0, 1):
        assert "no room" not in night(day) and w.beside() == 3
    assert "no room" not in night(2, "no-time", "", have=1)             # one with a run in between

    def evening(day, why):
        put(w.top, f"logs/dashboard-job/{landed + datetime.timedelta(days=day - 1)}-phone-evening.log",
            f"[20:31:00] left out tonight, their lists run without them: beside v9.9.9 (litert-lm): {rr.NO_ROOM_SAID} (7.7 GB too little) in a; "
            f"beside {NEW} (litert-lm): {why} in a, b; beside b99999 (llama.cpp): {rr.NO_ROOM_SAID} (8.8 GB too little) in a\n")
    for day in (3, 4):
        assert "no room" not in night(day)
    evening(5, "not sent (exit 1: the cable is gone)")
    assert "no room" not in night(5, "not-on-the-phone", "")                # another cause ends the row, whatever other builds lacked
    assert "no room" not in night(6, at="21:32:35") and "no room" not in night(7)       # one night
    evening(8, f"no time left for it in c, {rr.NO_ROOM_SAID} (1.4 GB too little)")
    assert "no room" not in night(8, "not-on-the-phone", "")
    evening(9, f"{rr.NO_ROOM_SAID} (1.2 GB too little)")
    said = night(9, "not-on-the-phone", "")
    assert f"{NEW} had no room on the " in said and "on 3 nights in a row, so its lines wait there; 1.2 GB are missing; the pinned lines ran" in said, said
    assert w.beside() == 3 and not calls(w) and "no room" not in night(10) and not w.state.get("closed")


@case()
def bad_replies(w):
    """records whose replies failed their check are no records: two such nights take the lines out"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    bad = [dict(platform="android", engine_version=NEW, source=f"litert-lm-cpu_example_cpu_short-chat__beside{NEW}_{n}.json",
                text_check="FAIL:repeats") for n in range(2)]
    w.session(landed, failed=2, rows=bad)
    w.tick()
    assert w.beside() == 3 and w.state["nights"]["phone"][0][2:] == [0, 2]
    w.session(landed + datetime.timedelta(days=1), failed=2, rows=bad)
    assert "gave no record on any phone in its first 2 nights" in w.tick() and w.beside() == 0


def on_a_pc(w, by_hand=False):
    """Lines of the release on the phones and on a Windows PC -> (how many the PC has, a session there: its good rows of the release and
    what others did)."""
    pc, _ = windows_list(w)
    w.push({rr.PROGRAM_PINS["windows"]: json.dumps({"litert-lm": {OLD: dict(PROGRAM, tag=OLD, engine_version=OLD), NEW: PROGRAM}}, indent=2) + "\n"})
    if by_hand:
        w.tick()
        git(w.other, "pull", "-q", "--rebase")
        git(w.other, "apply", str(w.folder / "request/beside.patch"))
        commit(w.other, "By hand")
        git(w.other, "push", "-q", "origin", "HEAD:main")
    else:
        w.switch(beside_auto=True)
    w.tick()
    assert (w.beside(), pc()) == (3, 1), (w.beside(), pc())

    landed = landed_day(read(pc_round(w) / "STATE.json"))

    def session(days, good=0, bad=0, admitted=True, platform="windows", runtime="litert-lm-cpu", **failed):
        day = landed + datetime.timedelta(days=days)
        nth = sum(len(w.on_main(f"results/summary/{name}.csv")) for name in ("device-runs", "beside-failures"))      # each one adds to them
        campaign = f"results/raw/{day}-pc-{nth:06}"
        table = list(csv.DictReader(io.StringIO(w.on_main("results/summary/device-runs.csv"))))
        # as each computer names its records; on a PC the engine's version is what the archive is called
        name = f"{runtime}_example_m%d_short-chat" + (f"_beside{NEW.replace('.', '_')}_0123456789ab" if platform == "mac" else f"__beside{NEW}")
        table += [dict(platform=platform, engine_version=NEW if platform == "mac" else f"{NEW}-win-cpu-x64", runtime=runtime,
                       campaign=campaign, source=f"{campaign}/{name % n}.jsonl",
                       decode_tps="9.5", text_check="FAIL:repeats" if n >= good else "PASS") for n in range(good + bad)]
        rows = list(csv.DictReader(io.StringIO(w.on_main("results/summary/beside-failures.csv"))))
        rows += [dict(day=f"{day}", campaign=campaign, platform=platform, device="PC", runtime=runtime, beside_version=NEW, model_id=f"example/{name}",
                      model_file=f"{name}.litertlm", task="short-chat", what=what) for name, what in failed.items()]
        files = {f"{campaign}/SESSION.json": dict(platform=platform, device_key="pc", admitted=admitted)}
        for name, fields, its in (("device-runs.csv", FIELDS, table), ("beside-failures.csv", beside_failures.FIELDS, rows)):
            out = io.StringIO()
            writer = csv.DictWriter(out, fields, lineterminator="\n", restval="", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(its)
            files[f"results/summary/{name}"] = out.getvalue()
        w.push(files, f"results {day}")
    return pc, session


@case()
def numbers_of_a_computer(w):
    """a computer's round has NUMBERS.md too, by the same rule: its records name the release in the file, and an engine there may call itself
    by its archive's name"""
    pc, session = on_a_pc(w)
    folder = pc_round(w)
    landed = landed_day(read(folder / "STATE.json"))
    schedule = json.loads(w.on_main(SCHEDULE))
    schedule["devices"]["pc"]["display"] = "Office PC"
    w.push({SCHEDULE: schedule})
    text = lambda: (folder / "request/NUMBERS.md").read_text()      # noqa: E731

    def measured(old, new, days, platform="windows", key="pc", other=""):
        campaign = f"results/raw/{landed + datetime.timedelta(days=days)}-{key}-{len(w.on_main('results/summary/device-runs.csv')):06}"
        start = datetime.datetime.combine(landed + datetime.timedelta(days=days), datetime.time(9), datetime.timezone.utc)
        table = list(csv.DictReader(io.StringIO(w.on_main("results/summary/device-runs.csv"))))
        table += [dict(platform=platform, engine_version=version, runtime="litert-lm-cpu", campaign=campaign, model_id="example/cpu", model_file="cpu.litertlm",
                       task="short-chat", prompt_tokens="300", decode_tps=v, cold_run="True", context_tokens="2048", device="PC", text_check="PASS",
                       timestamp=(start + datetime.timedelta(minutes=n)).isoformat().replace("+00:00", "Z"),
                       source=f"{campaign}/litert-lm-cpu_example_cpu_short-chat{mark}{n}.jsonl")
                  for version, mark, values in ((OLD, "_", old), (f"{NEW}-win-cpu-x64", f"__beside{NEW}_", new), ("v0.22.0", "__besidev0.22.0_", [1, 1, 1]))
                  for n, v in enumerate(values)]
        out = io.StringIO()
        writer = csv.DictWriter(out, FIELDS, lineterminator="\n", restval="", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(table)
        w.push({f"{campaign}/SESSION.json": dict(platform=platform, device_key=key, admitted=True), "results/summary/device-runs.csv": out.getvalue()}, "results")
    first = read(folder / "STATE.json")
    assert "0 of 1 pairs" in first["next"] and "compared" not in first, first
    measured([10, 11, 12], [13, 14, 15], 0)
    said = w.tick()
    news = f"{NEW} against the pinned {OLD}, 1 of 1 pair measured. Office PC: 1 faster, 0 slower. logs/releases/{folder.name}/request/NUMBERS.md"
    assert "on no phone: 1 of 1 pairs, nothing slower on two nights; logs/releases/" in said, said
    assert [x["what"] for x in rr.news(str(w.top), "2000")][-1] == f"{folder.name}: {news}", rr.news(str(w.top), "2000")
    assert "Every device has its pairs." in text() and "## Office PC\n" in text(), text()
    assert ("| cpu.litertlm | CPU | short-chat | decode | 11.00 (10.00 to 12.00, 3) | 14.00 (13.00 to 15.00, 3) | +27.3 % | "
            "faster, one session so far |") in text(), text()
    assert read(folder / "STATE.json")["person"] is None        # the word about the pin is asked with the phones' round
    # the phone's round has none of it, and a second session gives no second news
    assert "Office PC" not in (w.folder / "request/NUMBERS.md").read_text() or folder == w.folder
    pushes = len(read(folder / "STATE.json")["pushes"])
    measured([10, 11, 12], [7, 8, 9], 7)
    measured([10, 11, 12], [7, 8, 9], 14)
    w.tick()
    assert len(read(folder / "STATE.json")["pushes"]) == pushes and "| -27.3 % |" in text(), text()


def pc_round(w):
    """The folder of the round that brought the PC's line."""
    return next(f for f in (w.folder, w.folder.with_name(f"{NAME}-round2"))
                if read(f / "request/REQUEST.json")["platforms"].get("windows", {}).get("twins"))


@case()
def sick_on_a_pc(w):
    """a computer's first two days without a good run take its lines out; the phones keep theirs, and they do not come back"""
    pc, session = on_a_pc(w)
    session(-2, cpu="crashed")                                          # from before its lines landed
    session(0, admitted=False, cpu="crashed")
    session(0, platform="linux", cpu="crashed")                         # it has no line there
    session(0, runtime="llama.cpp", cpu="crashed")                      # another runtime's release of that name
    session(1, cpu="crashed", gpu="timed out")
    assert "whose line stays" not in w.tick()                           # the first one that counts
    assert (w.beside(), pc()) == (3, 1)
    session(2, bad=1, cpu="crashed")
    said = w.tick()
    assert (w.beside(), pc()) == (3, 0), said
    assert f"{NEW} gave no good run on the Windows PC on its first 2 days there (crashed, timed out)" in git(w.origin, "log", "-1", "--format=%B", "main")
    assert "whose line stays" not in said and not w.state.get("closed")
    state = read(pc_round(w) / "STATE.json")
    assert state["steps"]["dropped"]["by"] == "the first nights" and state["out"] == "windows", state
    assert state["closed"].startswith(f"its windows lines were taken out: {NEW} gave no good run on the Windows PC"), state["closed"]
    tip = w.tip
    w.tick()
    assert w.tip == tip


@case()
def well_on_a_pc(w):
    """one good day of the first two keeps a computer's lines; a model that fails twice there is said once, and its line stays"""
    pc, session = on_a_pc(w)
    session(0, good=2, more="crashed")
    assert "whose line stays" not in w.tick()
    session(1, more="reply failed its check", cpu="crashed")
    said = w.tick()
    assert said.count("whose line stays") == 1, said                    # once, by the round that has the PC's line
    words = (f"{NEW} failed on 2 days on one row, whose line stays: PC litert-lm-cpu example/more more.litertlm short-chat "
             "(crashed, reply failed its check)")
    assert words in said and (w.beside(), pc()) == (3, 1), said
    assert [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if words in x["what"] and not x["person"]]
    session(2, cpu="crashed")
    said = w.tick()
    assert words not in said and "example/cpu cpu.litertlm" in said and pc() == 1, said
    assert "one row" not in w.tick()


def with_a_mac(w):
    """The round that has the PC's line has one for a Mac too."""
    request = read(pc_round(w) / "request/REQUEST.json")
    request["platforms"]["mac"] = request["platforms"]["windows"]
    put(pc_round(w), "request/REQUEST.json", request)
    w.push({"matrices/mac.cells": f"mac litert-lm example/cpu short-chat backend=cpu file=cpu.litertlm context-tokens=2048 beside={NEW}\n"})


@case()
def seen_on_a_mac(w):
    """a Mac's records write a release in their own way: its sessions are seen, the good ones and the others"""
    pc, session = on_a_pc(w)
    with_a_mac(w)
    session(0, good=2, platform="mac")
    session(1, platform="mac", cpu="crashed")
    session(1, good=1)
    git(w.top, "fetch", "-q")
    road = rr.Road(str(w.top))
    rel, = (r for r in road.releases() if r.name == pc_round(w).name)
    seen = {platform: list(days.values()) for platform, days in road.elsewhere(rel, w.tip).items()}
    assert seen == {"windows": [(1, 0)], "mac": [(2, 0), (0, 1)]}, seen


@case()
def one_model_of_a_mac(w):
    """a Mac writes a campaign for each model: one model that crashes in all of its own is said once, on the second day, and no line goes"""
    pc, session = on_a_pc(w)
    with_a_mac(w)
    for day in (0, 1):
        assert "whose line stays" not in w.tick()
        session(day, platform="mac", small="crashed")
        session(day, platform="mac", good=2)
        session(day, platform="mac", small="crashed")
    said = w.tick()
    assert f"{NEW} failed on 2 days on one row, whose line stays: PC litert-lm-cpu example/small small.litertlm short-chat (crashed)" in said, said
    assert f"beside={NEW}" in w.on_main("matrices/mac.cells") and (w.beside(), pc()) == (3, 1) and "whose line stays" not in w.tick()


@case()
def sick_by_hand(w):
    """lines that a person put on a computer's list are not taken out: a person is told"""
    pc, session = on_a_pc(w, by_hand=True)
    session(0, cpu="crashed")
    session(1, cpu="crashed")
    said = w.tick()
    assert "a person put the lines there" in said and f"drop {NAME} --platform windows`" in said and pc() == 1 and w.state["person"], said


@case()
def quiet_pc(w):
    """a computer that gave neither a run nor a failure in two weeks is a person's, once"""
    pc, session = on_a_pc(w)
    with_a_mac(w)
    assert not calls(w)
    state = read(pc_round(w) / "STATE.json")
    state["steps"]["landed"]["at"] = f"{TODAY - datetime.timedelta(days=rr.QUIET_DAYS)} 12:00:00"
    put(pc_round(w), "STATE.json", state)
    w.tick()
    told = calls(w)
    assert len(told) == 1 and "neither a run nor a failure of it there" in told[0]["why"] and "the Windows PC and the Mac" in told[0]["why"], told
    state = read(pc_round(w) / "STATE.json")
    state["call"] = None
    put(pc_round(w), "STATE.json", state)
    w.tick()
    assert not calls(w) and pc() == 1


@case()
def by_hand(w):
    """lines that a person put onto main are followed, and never taken out by themselves"""
    w.tick()
    git(w.other, "pull", "-q", "--rebase")
    git(w.other, "apply", str(w.folder / "request/beside.patch"))
    commit(w.other, "By hand")
    git(w.other, "push", "-q", "origin", "HEAD:main")
    assert "beside the pin since" in w.tick() and w.state["steps"]["landed"]["by"] == rr.FOUND
    landed = landed_day(w.state)
    w.session(landed, failed=2)
    w.session(landed + datetime.timedelta(days=1), failed=2)
    said = w.tick()
    assert "gave no record on any phone" in said and "a person put the lines there" in said and w.state["person"] and w.beside() == 3, said


@case()
def status_of_none(w):
    """`status` says so when no release is on its way"""
    assert w.road("status").strip() == "no release is on its way"
    w.tick()
    assert "no release" not in w.road("status")


@case()
def by_hand_first(w):
    """lines that a person put onto main before this road looked are followed for the phones that they are on"""
    two_phones(w)
    w.switch(beside_auto=["android:phone"], push_bench=False)
    w.tick()
    git(w.other, "pull", "-q", "--rebase")
    git(w.other, "apply", str(w.folder / "request/beside.patch"))
    shutil.rmtree(w.top / rr.STATES_REL)        # another computer made them
    whole, script = (w.other / CELLS).read_text(), "scripts/version_trigger.py"
    text = (w.other / script).read_text()
    git(w.other, "stash", "-q")
    (w.other / script).unlink()             # they are older than the script that prepares a release, or than what it needs
    commit(w.other, "Without it")
    git(w.other, "stash", "pop", "-q")
    last = rr.rows_out(whole, "litert-lm", NEW)[1][-1]
    put(w.other, CELLS, whole.replace(last, ""))
    commit(w.other, "By hand")
    git(w.other, "push", "-q", "origin", "HEAD:main")
    first = w.tip
    w.push({CELLS: whole}, "By hand, the last one")
    w.push({script: text}, "The script")
    w.switch(beside_auto=False, push_bench=True)
    tip, said = w.tip, w.tick()
    assert "beside the pin since" in said and "0 of 3 pairs" in said and w.state["steps"]["landed"]["by"] == rr.FOUND, said
    assert f"on main since {first[:9]}, put there by hand; no checks run, and nothing is added to it; beside the pin since" in said, said
    request = read(w.folder / "request/REQUEST.json")
    assert request["on"] == ["android:phone"] and w.state["nights"].keys() == {"phone"}, request["on"]
    # it was made at main as it is, without the lines: a commit that nobody else gets
    base = request["base"]
    assert git(w.top, "rev-parse", f"{base}^") == tip and git(w.top, "diff", "--name-only", f"{base}^", base).split() == [CELLS], base
    assert not rr.rows_out(git(w.top, "show", f"{base}:{CELLS}"), "litert-lm", NEW)[1] and w.tip == tip
    assert request["checks"]["beside"] == "skipped" and not w.folder.with_name(f"{NAME}-round2").exists()
    runs = w.runs()
    w.tick()
    assert (w.tip, w.beside(), w.runs()) == (tip, 3, runs)
    # checks that go on are not waited for when the lines came onto main after they began
    road, rel = rr.Road(str(w.top)), rr.Release(str(w.top), "litert-lm", NEW)
    for main, words in ((f"{first}^", tip), (first, first), (None, tip)):
        rel.state["run"] = dict(name="x", main=main)
        assert road.made_at(rel, tip) == words, main
    w.road("drop", NAME)
    assert w.beside() == 0


@case()
def by_hand_in_part(w):
    """a release of which a person put only some lines onto main is complete as it stands: those are followed, and nothing is added"""
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    git(w.other, "pull", "-q", "--rebase")
    git(w.other, "apply", str(w.folder / "request/beside.patch"))
    shutil.rmtree(w.top / rr.STATES_REL)
    whole = (w.other / CELLS).read_text()
    lines = rr.rows_out(whole, "litert-lm", NEW)[1]
    put(w.other, CELLS, whole.replace(lines[0], "").replace(lines[2], ""))
    commit(w.other, "One by hand")
    git(w.other, "push", "-q", "origin", "HEAD:main")
    w.switch(push_bench=True)
    tip, said = w.tip, w.tick()
    assert "put there by hand; no checks run, and nothing is added to it; beside the pin since" in said and "0 of 1 pairs" in said, said
    request, runs = read(w.folder / "request/REQUEST.json"), w.runs()
    assert (request["beside"]["twins"], request["platforms"]["android"]["twins"], request["beside"]["phones"]["phone"]["lines"]) == (1, 1, 1), request
    w.tick()
    w.push({"docs/notes.md": "words\n"})
    w.tick()
    assert (w.beside(), w.runs(), w.folder.with_name(f"{NAME}-round2").exists()) == (1, runs, False) and git(w.origin, "rev-parse", "main^") == tip
    # what its request left out for a step by hand gets none of its own either
    request["platforms"]["mac"] = dict(lines=2, twins=0, already_queued=0, reasons={}, left=2)
    put(w.folder, "request/REQUEST.json", request)
    w.tick()
    assert not w.folder.with_name(f"{NAME}-round2").exists()
    next_out(w, days=0)         # and a newer release does not wait for a week that nobody but a person began
    assert "waits: one new version a week" not in w.tick()


@case()
def drop_elsewhere(w):
    """`drop` takes lines out that another computer put onto main, with the builds that came with them"""
    lists, pins = w.on_main(CELLS), w.on_main(rr.PINS)
    w.switch(beside_auto=True)
    w.tick()
    assert w.beside() == 3 and w.on_main(rr.PINS) != pins
    shutil.rmtree(w.top / rr.STATES_REL)
    w.switch(beside_auto=False)
    w.road("drop", "litert-lm-v0.99.0", rc=1)
    w.road("drop", NAME, "--why", "it answers nonsense")
    assert (w.on_main(CELLS), w.on_main(rr.PINS)) == (lists, pins) and w.state["closed"] == "taken out: it answers nonsense"
    tip = w.tip
    said = w.tick()
    assert w.tip == tip and w.runs() == 1 and "closed, taken out: it answers nonsense" in said, said


@case()
def by_hand_build(w):
    """a build of llama.cpp whose lines a person put onto main is followed when nothing is newer; the newest one does not wait behind it"""
    found, line = read(w.newest), "android llama.cpp example/gguf short-chat file=x.gguf context-tokens=2048 beside=b305 engine-build=b305"
    w.push({"matrices/other.cells": line.replace("b305", "b99") + "\n"})       # as old as the pin: nobody's new version
    folders = lambda: sorted(p.name for p in (w.top / rr.STATES_REL).glob("llama.cpp-*"))      # noqa: E731

    def tick():         # whatever its exit: these builds have no archive that could be had
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "release_road.py"), "--root", str(w.top), "tick"], cwd=w.temp, env=w.env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return w.ledger()[-1]["reason"]
    tick()
    assert folders() == [], folders()
    w.push({"matrices/other.cells": line + "\n"})
    put(w.temp, "newest.json", {**found, "llama.cpp": "b303", "llama_builds": dict(newest="b303", builds={}, not_read={"b305": "no answer in 60 s"})})
    said = tick()
    assert folders() == [] and "the lines of llama.cpp b305 on main are not followed yet: no answer in 60 s" in said, said
    put(w.temp, "newest.json", {**found, "llama.cpp": "b303"})      # a named release that is older than the build there
    tick()
    assert folders() == ["llama.cpp-b305"], folders()
    older(w, 2)             # LiteRT-LM's release is none of today's, which would bring the newest build along
    put(w.temp, "newest.json", {**found, "llama.cpp": "b310"})
    said = tick()
    assert folders() == ["llama.cpp-b305", "llama.cpp-b310"] and "waits: one new version" not in said, said
    assert said.index("llama.cpp-b310: ") < said.index("llama.cpp-b305: "), said
    shutil.rmtree(w.top / rr.STATES_REL)        # both come in one tick
    tick()
    state = lambda: read(w.top / rr.STATES_REL / "llama.cpp-b305/STATE.json")      # noqa: E731
    assert folders() == ["llama.cpp-b305", "llama.cpp-b310"] and state()["theirs"] == ["android"], state()
    asked = {build: read(w.top / rr.STATES_REL / f"llama.cpp-{build}/inputs/upstream.json")["llama.cpp"] for build in ("b305", "b310")}
    assert asked == {"b305": "b305", "b310": "b310"}, asked         # each is prepared as itself, whatever is the newest
    # the person took them out again: with nothing newer, a release like any other
    put(w.temp, "newest.json", {**found, "llama.cpp": "b303"})
    shutil.rmtree(w.top / rr.STATES_REL)
    tick()
    assert folders() == ["llama.cpp-b305"] and state()["theirs"] == ["android"], state()
    w.push({"matrices/other.cells": line.replace("b305", "b99") + "\n"})
    tick()
    assert state()["theirs"] is None and not state().get("closed"), state()


@case()
def phone_file_later(w):
    """a phone that a build of llama.cpp had no file for gets a request of its own once the file is there: not before, and one"""
    found, base = read(w.newest), w.top / rr.STATES_REL
    w.push({"matrices/other.cells": "android llama.cpp example/gguf short-chat file=x.gguf context-tokens=2048 beside=b305 engine-build=b305 "
                                    "exclude-on=phone2:release-without-this-phones-file\n"})
    ago = lambda days: (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%F 10:00:00")        # noqa: E731
    day, later = ago(5), ago(1)         # inside the week of b305: b310 does not come along
    plain, whole = "llama-b305-bin-android-arm64.tar.gz", "llama-b305-bin-android-arm64-snapdragon.tar.gz"

    def first(lacks, **state):      # the round whose lines are on main; its own way goes no further here
        put(base, "llama.cpp-b305/STATE.json", {"runtime": "llama.cpp", "version": "b305", "round": 1, "steps": {"found": {"at": day}, "prepared": {"at": day}, "landed": {"at": day, "by": "a person"}},
                                                "stop": {"why": "-", "count": 1, "since": day, "person": True}, "told": "-", "facts": {"archives": {}}, **state})
        put(base, "llama.cpp-b305/request/REQUEST.json", {"platforms": {"android": {"twins": 1, **({"without_file": lacks} if lacks else {})}},
                                                          "beside": {"patch": "beside.patch", "phones": {}}, "out_on": None})

    def tick(*archives):
        put(w.temp, "newest.json", {**found, "llama.cpp": "b310", "on_page": {"b305": {name: {"bytes": 1, "sha256": "0" * 64} for name in archives}},
                                    "llama_builds": dict(newest="b310", builds={"b310": dict(archives={}, release=None)}, not_read={})})
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "release_road.py"), "--root", str(w.top), "tick"], cwd=w.temp, env=w.env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return sorted(p.name for p in base.glob("llama.cpp-*"))
    waits = lambda: rr.waiting_files(str(w.top))        # noqa: E731
    assert rr.waiting_files(str(w.temp)) == [], "no release here yet"
    first({"phone2": "b305-snapdragon", "a-phone": "b305-snapdragon"})
    one = {"tag": "b305", "file": "b305-snapdragon", "phones": ["a-phone", "phone2"], "since": day[:10], "waits_since": day[:10]}
    assert waits() == [one], waits()
    # a newer release closes the one before it: a phone without a file of either has waited since the first
    after = {**read(base / "llama.cpp-b305/STATE.json"), "version": "b310", "steps": {k: {"at": later} for k in ("found", "prepared", "landed")}}
    lacks = {"platforms": {"android": {"twins": 1, "without_file": {"phone2": "b310-snapdragon"}}}, "beside": {"patch": "beside.patch", "phones": {}}, "out_on": None}
    put(base, "llama.cpp-b310/STATE.json", after)
    put(base, "llama.cpp-b310/request/REQUEST.json", lacks)
    first({"phone2": "b305-snapdragon"}, closed="b310 is out")
    new = {"tag": "b310", "file": "b310-snapdragon", "phones": ["phone2"], "since": later[:10]}
    assert waits() == [{**new, "waits_since": day[:10]}], waits()
    first({"a-phone": "b305-snapdragon"}, closed="b310 is out")
    assert waits() == [{**new, "waits_since": later[:10]}], "this phone had the older one's file"
    first({"phone2": "b305-snapdragon"}, closed="b310 is out")
    put(base, "llama.cpp-b305-round2/STATE.json", {"runtime": "llama.cpp", "version": "b305", "round": 2, "on": ["android:phone2"], "steps": {}})
    assert waits() == [{**new, "waits_since": later[:10]}], "the older one's file came"
    for name in ("llama.cpp-b310", "llama.cpp-b305-round2"):
        shutil.rmtree(base / name)
    first({"phone2": "b305-snapdragon"})
    assert tick(plain) == ["llama.cpp-b305"] and [x["phones"] for x in waits()] == [["phone2"]], waits()
    older(w, 2)                 # LiteRT-LM's release is none of today's, which would bring the newest build along
    # taken out by a person, who names the build once more: its lines stay out
    first({"phone2": "b305-snapdragon"}, closed="taken out: slow")
    put(w.top, rr.NAMED_REL, {"llama.cpp": "b305"})
    assert tick(plain, whole) == ["llama.cpp-b305"] and waits() == [], waits()
    os.remove(w.top / rr.NAMED_REL)
    first({})
    assert tick(plain, whole) == ["llama.cpp-b305"]
    first({"phone2": "b305-snapdragon"})
    assert tick(plain, whole) == ["llama.cpp-b305", "llama.cpp-b305-round2"]
    assert waits() == [], "its own request is on the way"
    second = read(base / "llama.cpp-b305-round2/STATE.json")
    assert second["on"] == ["android:phone2"] and whole in second["facts"]["archives"], second
    assert tick(plain, whole) == ["llama.cpp-b305", "llama.cpp-b305-round2"]
    rounds = [r for r in rr.Road(str(w.top)).releases() if r.runtime == "llama.cpp"]
    assert rr.Road.without_file("llama.cpp-b305", rounds[:1]) == {"phone2": "b305-snapdragon"} and not rr.Road.without_file("llama.cpp-b305", rounds)
    assert rr.Road.no_file_words({"phone2": "b305-snapdragon"}) == (
        "; b305 has not run on phone2: the release has no b305-snapdragon, looked for again at every start") and rr.Road.no_file_words({}) == ""


@case()
def morning(w):
    """what the morning check shows: each push of the road, and what waits for a person"""
    since = (datetime.datetime.now() - datetime.timedelta(minutes=5)).strftime("%F %T")
    assert rr.news(str(w.top), since) == []
    w.tick()
    ask, = rr.news(str(w.top), since)
    assert ask["person"] and ask["what"] == NAME and "3 lines beside the pin" in ask["step"] and ask["since"] >= since
    w.approve()
    w.tick()
    push, = rr.news(str(w.top), since)
    assert not push["person"] and all(x in push["what"] for x in (NAME, "3 lines", "3 of 3 checks passed", "release_road.py drop")), push
    assert rr.news(str(w.top), "2999-01-01 00:00:00") == []


@case()
def one_record(w):
    """a night with a record keeps the lines, and so does a phone that has had one night only"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    w.session(landed, failed=1, have=1)
    w.session(landed + datetime.timedelta(days=1), failed=2)
    w.session(landed + datetime.timedelta(days=2), failed=2)
    w.tick()
    assert w.beside() == 3


@case()
def one_night(w):
    """the lists of one night, before midnight and after it, are one night: only a second one takes the lines out"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    day = lambda n: landed + datetime.timedelta(days=n)      # noqa: E731
    for n, name, at in ((0, "phone-a", "21:32:35"), (0, "phone-b", "23:21:55"), (1, "phone-a", "02:00:07"), (1, "phone-t", "02:00:07")):
        w.session(day(n), name=name, failed=2, at=at)
    w.tick()
    (night, first, *counts), = w.state["nights"]["phone"]
    assert w.beside() == 3 and night == str(day(1)) and "phone-a" in first and str(day(0)) in first and counts == [0, 8], w.state["nights"]
    w.session(day(1), name="phone-c", failed=2, at="12:28:48")
    w.tick()
    assert w.beside() == 0


@case()
def one_record_gpu(w):
    """and the record counts too when it is of the release's Snapdragon build"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    w.session(landed, failed=1, have=1, said=NEW + "-snapdragon")
    w.session(landed + datetime.timedelta(days=1), failed=2)
    w.tick()
    assert w.beside() == 3 and [night[2] for night in w.state["nights"]["phone"]] == [1, 0], w.state["nights"]


@case()
def stuck_build(w):
    """a build that kept a phone's list from running on two nights is taken out, so the pinned lines run again"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    evening = (f"[20:31:00] a: not run tonight, nothing sent for it: side build not on the phone and not to be had here: "
               f"engines/{NEW}-pregpu: no archive (by hand: android/README.md, 'Side builds')\n")
    night = f"[02:01:00] side build not on the phone for {CELLS}: /data/local/tmp/llmbench/engines/{NEW}/litert_lm_main — that file is skipped\n"
    day = lambda n: landed + datetime.timedelta(days=n)      # noqa: E731
    logs = "logs/dashboard-job"
    put(w.top, f"{logs}/{day(0)}-phone-evening.log", evening * 2)
    put(w.top, f"{logs}/{day(1)}-phone.log", night)                                     # the same night
    # two lists of it that began before midnight; the second one runs from 23:50 to 06:40
    put(w.top, f"{logs}/{day(0)}-phone.log", night.replace("02:01", "21:33") + "[23:50:00] a: begins\n" + night.replace("02:01", "06:40"))
    put(w.top, f"{logs}/{day(-1)}-phone-evening.log", evening)                          # before the lines were there
    put(w.top, f"{logs}/{day(2)}-phone-evening.log", evening.replace(NEW, NEW + "1"))   # another build
    put(w.top, f"{logs}/{day(2)}-other.log", night)                                     # another phone
    w.tick()
    assert w.beside() == 3 and [n[1] for n in w.state["nights"]["phone"]] == [None]
    put(w.top, f"{logs}/{day(2)}-phone.log", night)
    assert "build was not on the phone on 2 nights" in w.tick() and w.beside() == 0


def older(w, days, name=NAME):
    """What the state of a release says of its steps happened DAYS days earlier."""
    path = w.top / rr.STATES_REL / name / "STATE.json"
    state = read(path)
    for step in state["steps"].values():
        step["at"] = str(datetime.datetime.fromisoformat(step["at"]) - datetime.timedelta(days=days))
    put(w.top, path.relative_to(w.top), state)


@case()
def one_a_week(w):
    """a runtime gets one new version a week: a newer one waits until the last one is beside the pin for seven days"""
    w.switch(beside_auto=True)
    w.tick()
    next_out(w, days=5)
    said = w.tick()
    day = landed_day(w.state) + rr.A_VERSION_EACH
    assert f"litert-lm v0.22.0 waits: one new version a week, the next from {day}" in said and w.beside() == 3 and not w.state.get("closed"), said
    assert "waits: one new version" not in w.tick() and not w.folder.with_name("litert-lm-v0.22.0").exists()
    older(w, 2)
    w.tick()
    assert w.beside() == 0 and len(rr.rows_out(w.on_main(CELLS), "litert-lm", "v0.22.0")[1]) == 3


@case()
def builds(w):
    """llama.cpp: a named release first, its newest build when none was named for a week, one a week; `take` names one that does not wait"""
    base, found = w.top / rr.STATES_REL, read(w.newest)
    folders = lambda: sorted(p.name[len("llama.cpp-"):] for p in base.glob("llama.cpp-*"))      # noqa: E731
    closed = lambda tag: read(base / f"llama.cpp-{tag}/STATE.json").get("closed")               # noqa: E731
    days = lambda ago: f"{TODAY - datetime.timedelta(days=ago)}T10:00:00Z"                      # noqa: E731
    plain = dict(archives={}, release=None)

    def tick(newest, release="b100", named=30):
        """The project's newest build and newest named release, which came out NAMED days ago -> the ledger's words. Whatever the exit:
        these builds have no archive that could be had."""
        put(w.temp, "newest.json", {**found, "llama.cpp": release, "llama_builds": dict(newest=newest, builds={newest: plain}, not_read={}),
                                    "releases": {"llama.cpp": dict(release="v1.4.0", published_at=days(named), archives={})}})
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "release_road.py"), "--root", str(w.top), "tick"], cwd=w.temp, env=w.env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return w.ledger()[-1]["reason"]

    tick("b300", named=5)                   # a release was named this week: no build in between
    older(w, 2)                             # and LiteRT-LM's is none of today's, which would bring one along
    assert folders() == []
    tick("b300", named=7)
    assert folders() == ["b300"] and read(base / "llama.cpp-b300/STATE.json")["facts"] == plain
    assert "b301" not in tick("b301") and folders() == ["b300"]
    # the build under way is the one that is prepared, whatever is the newest by then
    shutil.rmtree(base / "llama.cpp-b300/inputs")
    w.road("retry", "llama.cpp-b300")
    tick("b302")
    assert read(base / "llama.cpp-b300/inputs/upstream.json")["llama.cpp"] == "b300"
    first = read(base / "llama.cpp-b300/STATE.json")["steps"]["found"]["at"]
    day = datetime.date.fromisoformat(first[:10]) + rr.A_VERSION_EACH
    assert f"llama.cpp b305 (v1.4.0) waits: one new version a week, the next from {day}" in tick("b310", "b305", 1) and folders() == ["b300"]
    older(w, 7, "llama.cpp-b300")
    tick("b310", "b305", 1)
    assert folders() == ["b300", "b305"] and closed("b300") == "b305 is out" and not closed("b305")
    # a person's does not wait, and has its week then
    assert "the next tick takes it" in w.road("take", "llama.cpp-b307") and folders() == ["b300", "b305"]
    tick("b310", "b305", 1)
    assert folders() == ["b300", "b305", "b307"] and closed("b305") == "b307 is out" and read(base / "named.json") == {}
    tick("b320")
    assert folders() == ["b300", "b305", "b307"] and not closed("b307")
    for wrong, words in (("llama.cpp-b301", "an older build is not compared after a newer one"), ("litert-lm-v0.22.0", "want llama.cpp-BUILD"),
                         ("llama.cpp-b100", "is not newer than the pinned b100")):
        assert words in w.road("take", wrong, rc=1), wrong
    # closed and tried again: that build, though there are newer ones
    state = read(base / "llama.cpp-b307/STATE.json")
    put(base, "llama.cpp-b307/STATE.json", {**state, "closed": "taken out"})
    w.road("retry", "llama.cpp-b307")
    tick("b320")
    assert folders() == ["b300", "b305", "b307"] and "found" in read(base / "llama.cpp-b307/STATE.json")["steps"]


@case()
def along(w):
    """a new release of LiteRT-LM brings llama.cpp's newest build along, once, in no one's week; the next build of a week is not held back by it"""
    base, plain = w.top / rr.STATES_REL, dict(archives={}, release=None)
    folders = lambda: sorted(p.name[len("llama.cpp-"):] for p in base.glob("llama.cpp-*"))      # noqa: E731

    def tick(newest, release="b100", named=TODAY):
        put(w.temp, "newest.json", {**found, "llama.cpp": release, "llama_builds": dict(newest=newest, builds={newest: plain}, not_read={}),
                                    "releases": {"llama.cpp": dict(release="v1.4.0", published_at=f"{named}T00:00:00Z", archives={})}})
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "release_road.py"), "--root", str(w.top), "tick"], cwd=w.temp, env=w.env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return w.ledger()[-1]["reason"]
    found = read(w.newest)
    tick("b300", "b200")                # a named release, which takes its week; LiteRT-LM's is found with it
    assert folders() == ["b200"] and w.state["steps"]["found"]
    # an older one than what is here does not come, and takes no turn from the one under way
    state = read(base / "llama.cpp-b200/STATE.json")
    put(base, "llama.cpp-b200/STATE.json", {**state, "steps": {"found": state["steps"]["found"]}})
    shutil.rmtree(base / "llama.cpp-b200/inputs", ignore_errors=True)
    tick("b150", "b200")
    assert folders() == ["b200"] and read(base / "llama.cpp-b200/inputs/upstream.json")["llama.cpp"] == "b200"
    tick("b300", "b200")
    assert folders() == ["b200", "b300"], folders()
    assert read(base / "llama.cpp-b300/STATE.json")["along"] == NEW and read(base / "llama.cpp-b200/STATE.json")["closed"] == "b300 is out"
    tick("b301", "b200")
    assert folders() == ["b200", "b300"]                    # once
    # the week is b200's; after it the next newest build waits until b300 had its nights, and a named release does not
    older(w, 7, "llama.cpp-b200")
    tick("b301", "b200", TODAY - datetime.timedelta(days=30))
    assert folders() == ["b200", "b300"], folders()
    assert "waits: one new version a week" not in tick("b310", "b305") and folders() == ["b200", "b300", "b305"], folders()
    # a release of LiteRT-LM that has been here for two days brings nothing along
    shutil.rmtree(base / "llama.cpp-b305")
    shutil.rmtree(base / "llama.cpp-b300")
    older(w, 2)
    tick("b320", "b200")
    assert folders() == ["b200"]


NEXT = "v0.22.0"


@case()
def steps_at_work(w):
    """what has begun and not ended is at work, however it ended and whatever is said of its time; a step that runs again is again"""
    begun = "".join(f"beside: at work: {step}\n" for step in ("the lists", "the page", "the pins", "the rules", "the road"))
    ended = ("beside: PASS in 12 s: the lists\nbeside: FAIL(1) in 3 s (2 s of processor time): the page\n"
             "beside: FAIL(timeout: no processor time for 10 min) in 640 s (0 s of processor time): the pins\nbeside: FAIL(signal 9) in 1 s: the rules\n")
    assert rr.at_work("base: at work: the road\n" + begun + ended) == ["base: the road", "beside: the road"]
    assert rr.at_work(begun + ended + "beside: at work: the page\n") == ["beside: the page", "beside: the road"]


@case()
def another_try(w):
    """a version that was taken out leaves its week to one more, a second one that was taken out to none; one that was replaced, or
    that is the pin now, keeps its week"""
    today = rr.now().date()
    day = lambda n: f"{today - datetime.timedelta(days=n)} 12:00:00"        # noqa: E731

    def turn(*versions):
        """VERSIONS: (landed so many days ago or None, what became of each of its rounds)"""
        known = {}
        for n, (landed, *rounds) in enumerate(versions):
            for m, state in enumerate(rounds):
                rel = rr.Release(str(w.temp), "litert-lm", f"v1.{n}.0", m + 1)
                rel.state = {"steps": {"found": {"at": day(landed or 0)}, **({} if landed is None else {"landed": {"at": day(landed)}}),
                                       **({"dropped": {"at": day(0)}} if state == "dropped" else {})},
                             "closed": {"dropped": "taken out: it stops", "stays": None, "out": "its android lines were taken out: it stops",
                                        "first": "with the first round: taken out: it stops"}.get(state, state),
                             **({"out": "android"} if state == "out" else {})}
                known[rel.name] = rel
        wait = rr.Road(str(w.top)).turn(known, "litert-lm")
        return wait and (wait - today).days
    assert turn() is None and turn((3, "stays")) == 4 and turn((7, "stays")) is None and turn((None, "stays")) == 7
    assert turn((1, "dropped")) is None                                         # one more, at once
    assert turn((3, "dropped"), (2, "stays")) == 5 and turn((3, "dropped"), (None, "stays")) == 7      # and that one has a week of its own
    assert turn((3, "dropped"), (2, "dropped")) == 4                            # none before the week of the first is over
    assert turn((7, "dropped"), (2, "dropped")) is None
    assert turn((3, "dropped"), (3, "stays")) == 4 == turn((3, "dropped"), (3, "dropped"))        # both on one day
    assert turn((8, "dropped"), (1, "dropped")) is None                         # another week, its first try
    assert turn((9, "stays"), (2, "dropped")) is None
    assert turn((2, "v1.1.0 is out")) == 5 and turn((2, "its lines are no longer on main")) == 5 and turn((2, "the pin is on v1.0.0")) == 5
    # with several rounds: the week is free only when no line of the version is left
    assert turn((2, "out", "stays")) == 5 and turn((2, "out", "out")) is None and turn((2, "dropped", "first")) is None


@case()
def another_lands(w):
    """after a drop the next version lands by itself in the same week, and after a second drop no third one does"""
    w.switch(beside_auto=True)
    w.tick()
    left = next_out(w, days=1)
    assert "waits: one new version a week" in w.tick() and left() == 0
    w.road("drop", NAME)
    recorded = read(w.temp / "recorded.json")       # the builds that went out are in no registry any more
    put(w.temp, "recorded.json", {**recorded, "litert-lm": {label: entry for label, entry in recorded["litert-lm"].items() if not label.startswith(NEW)}})
    w.tick()
    assert w.beside() == 0 and left() == 3
    w.road("drop", f"litert-lm-{NEXT}")
    w.push({"releases/index.json": json.loads(w.on_main("releases/index.json").replace("0.22.0", "0.23.0"))})
    day = landed_day(w.state) + rr.A_VERSION_EACH
    said = w.tick()
    assert f"litert-lm v0.23.0 waits: one new version a week, the next from {day}" in said and left() == 0, said


def next_out(w, *platforms, days=7):
    """The release after NEW is out for PLATFORMS (none named: all), DAYS days after NEW got beside the pin."""
    first, index = vts.index_data(), json.loads(json.dumps(vts.index_data()).replace("0.21.0", "0.22.0"))
    for platform, versions in index["latest"].items():
        if not platforms or platform in platforms:
            first["latest"][platform].update(versions)
    first["releases"] += [release for release in index["releases"] if not platforms or release["platform"] in platforms]
    w.push({"releases/index.json": first})
    pins, more = json.loads(w.on_main(rr.PINS)), json.loads(json.dumps(vts.engine_pins(NEW)["litert-lm"]).replace("0.21.0", "0.22.0"))
    other = lambda text: re.sub(r'"([0-9a-f])([0-9a-f]{63})"', lambda m: f'"{(int(m[1], 16) + 1) % 16:x}{m[2]}"', text)      # noqa: E731
    pins["litert-lm"].update(json.loads(other(json.dumps({label: entry for label, entry in more.items() if label.startswith(NEXT)}))))
    put(w.temp, "recorded.json", pins)          # what the pin writer makes of its archives
    if days:
        older(w, days)
    return lambda: len(rr.rows_out(w.on_main(CELLS), "litert-lm", NEXT)[1])


@case()
def newer(w):
    """a release that a newer one overtakes leaves in the one commit that brings the newer one's lines"""
    w.switch(beside_auto=True)
    before = w.on_main(CELLS)
    w.tick()
    assert w.beside() == 3
    there = next_out(w)
    tip = w.tip
    said = w.tick()
    assert f"litert-lm-{NEXT}: 3 lines that run it beside the pin went onto main" in said and (w.beside(), there()) == (0, 3), said
    assert git(w.origin, "rev-list", "--count", f"{tip}..main") == "1" and NEW not in w.on_main(CELLS)
    message = git(w.origin, "log", "-1", "--format=%B", "main")
    assert f"Out of the lists in their place: litert-lm {NEW}.\n" in message, message
    request = w.folder.with_name(f"litert-lm-{NEXT}") / "request"
    assert read(request / "REQUEST.json")["beside"]["over"] == dict(platforms=["android"], lines={NEW: 3}, files=[CELLS])
    assert f"In their place the 3 lines beside={NEW} go out of the android lists" in (request / "SUMMARY.md").read_text()
    w.tick()
    assert w.state["closed"] == f"{NEXT} is out" and (w.beside(), there()) == (0, 3)
    # and out again: the lists are the old bytes without either
    w.road("drop", f"litert-lm-{NEXT}")
    assert w.on_main(CELLS) == before


@case()
def newer_waits(w):
    """the older one's lines and its nights go on while the newer one waits: for a word, for the morning, for its checks"""
    w.switch(beside_auto=True)
    w.tick()
    w.switch(beside_auto=False)
    there = next_out(w)
    tip = w.tip
    said = w.tick()
    assert f"litert-lm-{NEXT}: waits for a person's word" in said and (w.beside(), there(), w.tip) == (3, 0, tip) and not w.state.get("closed"), said
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    assert (w.beside(), there(), w.tip) == (3, 0, tip) and not w.state.get("closed")
    w.switch(push_bench=True)
    at = lambda hours: (datetime.datetime.now() + datetime.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")      # noqa: E731
    w.paths(no_push=[[at(-1), at(1)]])
    w.tick()
    assert (w.beside(), there(), w.tip) == (3, 0, tip) and not w.state.get("closed")
    # a night comes in between and is counted for the older one; then the newer one's word has its day
    w.session(datetime.date.today(), have=3)
    w.tick()
    assert w.state["nights"]["phone"][-1][2] == 3 and (w.beside(), there()) == (3, 0), w.state["nights"]
    w.paths()
    w.tick()
    assert (w.beside(), there()) == (0, 3)


@case()
def newer_elsewhere(w):
    """a newer one that only the Mac has takes no line of the phones out; its round for the phones does"""
    mac = mac_lines(w, ANDROID)
    w.switch(beside_auto=["android"])
    w.tick()
    assert (w.beside(), mac()) == (3, 0)
    there = next_out(w, "macos-arm64")
    w.tick()
    w.tick()
    assert (w.beside(), there()) == (3, 0) and not w.state.get("closed"), w.state
    next_out(w, days=0)
    w.tick()
    w.tick()
    assert (w.beside(), there()) == (0, 3), w.ledger()[-1]


@case()
def over_only(w):
    """the lines that leave are the older one's on the platforms that get newer ones, whole lists of them too; every other byte stays"""
    text = w.on_main(CELLS)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve() / "tree"
        git(w.temp, "clone", "-q", str(w.origin), str(root))
        put(root, rr.PINS, {**json.loads(w.on_main(rr.PINS)), "litert-lm": {**json.loads(w.on_main(rr.PINS))["litert-lm"], **vts.engine_pins(NEW)["litert-lm"]}})
        import version_trigger as vt
        ask = lambda version, over=(): vt.queue_in_place(root, "litert-lm", version, OLD, "2026-12-23", root / "none", over=over)      # noqa: E731
        found, over = ask(NEW)
        first = (root / CELLS).read_bytes().decode("utf-8")
        assert over is None and sum(found[1].values()) == 3 and rr.rows_out(first, "litert-lm", NEW)[0] == text
        # the newer one has no build here: no line of it, and the older ones are as they were
        found, over = ask(NEXT, [NEW])
        assert over is None and not found[1] and (root / CELLS).read_bytes().decode("utf-8") == first
        pins = read(root / rr.PINS)
        next_out(w, days=0)
        put(root, rr.PINS, {**pins, "litert-lm": {**read(w.temp / "recorded.json")["litert-lm"], **pins["litert-lm"]}})
        found, over = ask(NEXT, [NEW])
        after = (root / CELLS).read_bytes().decode("utf-8")
        assert over == dict(platforms=["android"], lines={NEW: 3}, files=[CELLS]) and rr.rows_out(after, "litert-lm", NEXT)[0] == text
        change = {CELLS: first}, {CELLS: after}, "litert-lm", NEXT
        assert rr.only_beside(*change, over) is None and "it changes more in" in rr.only_beside(*change)
        assert "it changes more in" in rr.only_beside({CELLS: first}, {CELLS: after.replace("short-chat", "other-chat", 1)}, "litert-lm", NEXT, over)
        assert "it changes more in" in rr.only_beside(*change, dict(over, platforms=["mac"]))


@case()
def newer_by_hand(w):
    """lines that a person put there stay when a newer release comes, and are followed until the newer one has its own"""
    w.tick()
    w.approve()
    w.tick()
    state = w.state
    state["steps"]["landed"]["by"] = rr.FOUND
    put(w.folder, "STATE.json", state)
    there = next_out(w, days=0)         # a person's lines have no week
    w.tick()
    assert (w.beside(), there()) == (3, 0) and not w.state.get("closed")
    w.switch(beside_auto=True)
    w.tick()
    w.tick()
    assert (w.beside(), there()) == (3, 3) and w.state["closed"] == f"{NEXT} is out; its lines beside the pin stay, a person put them there", w.state


@case()
def pin_moved(w):
    """a release whose pin has moved asks nothing more and stays open until the page shows it"""
    w.tick()
    pins = json.loads(w.on_main(rr.PINS))
    pins = vts.engine_pins(NEW)
    pins["android_pins"]["litert-lm"] = NEW
    lock = json.loads(w.on_main("environment.lock.json"))
    for block in ("mac", "ios", "android"):
        lock["arms"]["litert-lm"][block]["tag"] = NEW
    w.push({rr.PINS: pins, "environment.lock.json": lock,
            "ios/BenchmarkApp/scripts/bootstrap.sh": 'LITERTLM_TAG="${LITERTLM_TAG:-v0.21.0}"\n'})
    said = w.tick()
    assert f"{NAME}: the pin is on {NEW}; not on the page yet: " in said and not w.beside() and w.state["person"] is None, said
    w.build(SECTION.format(name="LiteRT-LM", rest=" · measured 2026-12-20"))
    assert f"{NAME}: the pin is on {NEW}; on the page since" in w.tick() and w.state["closed"]
    shown = [x["what"] for x in rr.news(str(w.top), "2000") if "stands on the page" in x["what"]]
    assert len(shown) == 1 and shown[0].startswith(f"{NAME}: litert-lm {NEW} stands on the page since 20"), shown


@case()
def numbers(w):
    """NUMBERS.md has old against new per phone and model, and the word about the pin is asked when every pair is there and no number
    needs one more night: slower on one night only, too few runs, or slower on a device nobody knows yet"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)

    start = lambda days: datetime.datetime.combine(landed + datetime.timedelta(days=days), datetime.time(17), datetime.timezone.utc)    # noqa: E731
    shown = lambda days: f"{start(days).astimezone():%Y-%m-%d %H:%M}"       # noqa: E731

    def rows(arm, model, file, old, new, days=0, device="Known"):
        return [dict(platform="android", timestamp=(start(days) + datetime.timedelta(minutes=n)).isoformat().replace("+00:00", "Z"), runtime=arm, engine_version=version, model_id=model, model_file=file,
                     task="short-chat", prompt_tokens="300", decode_tps=v, prefill_tps=10 * v, cold_run="True", first_ever="", context_tokens="", device=device,
                     source=f"{arm}_{model.replace('/', '_')}_short-chat{f'__beside{NEW}' if version == NEW else ''}_{n}.json")
                for version, values in ((OLD, old), (NEW, new)) for n, v in enumerate(values)]

    def sheet():
        return (w.folder / "request/NUMBERS.md").read_text()
    gpu = lambda new, days=0: rows("litert-lm-gpu", "example/gpu", "gpu.litertlm", [100, 101, 102], new, days)       # noqa: E731
    w.session(landed, rows=rows("litert-lm-cpu", "example/cpu", "cpu.litertlm", [10, 11, 12], [13, 14, 15]))
    said = w.tick()
    assert "1 of 3 pairs measured; the nights go on" in said and w.state["person"] is None, said
    news = f"{NEW} against the pinned {OLD}, 1 of 3 pairs measured. phone: 2 faster, 0 slower. logs/releases/{NAME}/request/NUMBERS.md"
    assert [x["what"] for x in rr.news(str(w.top), "2000")][-1] == f"{NAME}: {news}", rr.news(str(w.top), "2000")
    # a session that did not count, then one that did
    w.session(landed, rows=rows("litert-lm-cpu", "example/comment", "comment.litertlm", [10, 11, 12], [1, 1, 1]), admitted=False)
    w.tick()
    assert "1 of 3 pairs" in w.state["next"]
    w.session(landed, rows=gpu([90, 91, 92]))
    w.session(landed, rows=rows("litert-lm-cpu", "example/comment", "comment.litertlm", [10, 11, 12], [10.2, 11.2, 12.2]))
    # every pair is there, and one model is slower on one night: one more is measured before anybody is asked
    said = w.tick()
    assert ("3 of 3 pairs measured, 2 numbers slower on one session so far: one more night before the pin is asked about; the nights go on" in said
            and w.state["person"] is None), said
    assert f"{NEW} against the pinned {OLD}, 3 of 3 pairs measured. phone: 2 faster, 2 slower, 2 within 5 % so far (slower: gpu.litertlm, GPU, short-chat, prefill -9.9 %; gpu.litertlm, GPU, short-chat, decode -9.9 %). logs/" in w.state["pushes"][-1]["words"], w.state["pushes"]
    told = len(w.state["pushes"])
    text = sheet()
    assert ("Nothing is slower on two nights or more. One more night is measured before the pin is asked about: 2 numbers slower on one session so "
            "far.") in text, text
    assert "Every device has its pairs." in text and "2 faster, 2 slower, 2 within 5 % so far." in text, text
    assert ("| cpu.litertlm | CPU | short-chat | decode | 11.00 (10.00 to 12.00, 3) | 14.00 (13.00 to 15.00, 3) | +27.3 % | "
            "faster, one session so far |") in text, text
    assert "| comment.litertlm | CPU | short-chat | decode | 11.00 (10.00 to 12.00, 3) | 11.20 (10.20 to 12.20, 3) | +1.8 % | within 5 % so far |" in text
    assert f"- **gpu.litertlm, GPU, short-chat, decode**: -9.9 % on {shown(0)} (101.00 to 91.00); one session so far\n" in text, text
    # where the counts say that a loss is mostly missed the sheet says that its "no difference" is none
    assert '"No difference seen" and "within 5 % so far" say nothing for: comment.litertlm, CPU, short-chat, prefill.\n' in text, text
    # no second night in three weeks: asked with what is there
    state = w.state
    put(w.folder, "STATE.json", {**state, "steps": {**state["steps"], "landed": {
        **state["steps"]["landed"], "at": f"{landed - datetime.timedelta(days=rr.FOLLOW_DAYS)} 11:55:00"}}})
    said = w.tick()
    assert "waits for a person's word about the pin: 3 of 3 pairs, nothing slower on two nights, 2 numbers slower on one session so far; logs/" in said, said
    put(w.folder, "STATE.json", state)
    # the same pair again five hours later: still one night
    w.session(landed, rows=gpu([91, 92, 93], 5 / 24))
    assert w.tick() == f"{NAME}: as before" and "2 numbers slower on one session so far: one more night" in w.state["next"]
    # the second night says the same
    w.session(landed + datetime.timedelta(days=7), rows=gpu([92, 93, 94], 7))
    said = w.tick()
    assert "waits for a person's word about the pin: 3 of 3 pairs, 2 numbers slower on two nights or more; logs/releases/" in said, said
    text = sheet()
    assert text.split("\n")[2] == "2 numbers slower on two nights or more.", text
    assert (f"- **gpu.litertlm, GPU, short-chat, decode**: -9.9 % on {shown(0)} (101.00 to 91.00); -8.9 % on {shown(5 / 24)} (101.00 to 92.00); "
            f"-7.9 % on {shown(7)} (101.00 to 93.00)\n") in text, text
    assert "| -7.9 % | slower, 2 nights |" in text and w.state["person"]
    # and a third that does not: nothing is slower
    w.session(landed + datetime.timedelta(days=14), rows=gpu([100, 101, 103], 14))
    assert "3 of 3 pairs, nothing slower on two nights; logs/releases/" in w.tick() and sheet().split("\n")[2] == "Nothing is slower on two nights or more."
    # two runs a side answer nothing, and nobody knows how far the numbers of a new device move by themselves
    w.session(landed, rows=rows("litert-lm-gpu", "example/few", "few.litertlm", [100, 101], [90, 91]))
    said = w.tick()
    assert "2 numbers with fewer than 3 counted runs: one more night" in said and w.state["person"] is None, said
    assert "| few.litertlm | GPU | short-chat | decode |" in sheet() and "| cannot tell: fewer than 3 counted runs |" in sheet()
    w.session(landed, rows=rows("litert-lm-gpu", "example/few", "few.litertlm", [100, 101, 102], [100, 101, 102]))
    assert "waits for a person's word about the pin" in w.tick()
    w.session(landed, rows=rows("litert-lm-gpu", "example/up", "up.litertlm", [100, 101, 102], [110, 111, 112], device="Phone"))
    assert "waits for a person's word about the pin" in w.tick() and "not enough history on this device yet" in sheet()
    w.session(landed, rows=rows("litert-lm-gpu", "example/down", "down.litertlm", [100, 101, 102], [90, 91, 92], device="Phone"))
    said = w.tick()
    assert "2 numbers slower by too little to tell on a device without history: one more night" in said and w.state["person"] is None, said
    assert len(w.state["pushes"]) == told, w.state["pushes"]        # the first pairs and the last ones are news, once each
    # a build that says <version>-snapdragon in its records is the release; one of another release is not
    w.session(landed, rows=[{**row, "engine_version": {OLD: OLD, NEW: said}[row["engine_version"]]} for file, said in (
        ("snap", NEW + "-snapdragon"), ("third", "v0.22.0-snapdragon")) for row in rows("litert-lm-gpu", f"example/{file}", f"{file}.litertlm", [100, 101, 102],
                                                                                     [100, 101, 102])])
    w.tick()
    assert "| snap.litertlm | GPU | short-chat | decode | 101.00 (100.00 to 102.00, 3) | 101.00 (100.00 to 102.00, 3) |" in sheet()
    assert "third.litertlm" not in sheet()
    # a run on another build's CPU library shows that build's speed, one that does not say whose library it was shows nobody's: no pair
    other, silent = "engine-part-of-another-build-b13368", "engine-part-not-said"
    for n, flags in enumerate(({NEW: other}, {NEW: silent}, {OLD: silent}, {OLD: other, NEW: other}, {})):
        w.session(landed, rows=[{**row, "run_flags": flags.get(row["engine_version"], "")}
                               for row in rows("litert-lm-gpu", f"example/part{n}", f"part{n}.litertlm", [100, 101, 102], [100, 101, 102])])
    # beside this row nothing newer ran in its session, only beside another one: it lacks no pair
    w.session(landed, rows=[*({**row, "run_flags": other} for row in rows("litert-lm-gpu", "example/alone", "alone.litertlm", [100, 101, 102], [1, 2, 3])
                             if row["engine_version"] == OLD), *rows("litert-lm-gpu", "example/part4", "part4.litertlm", [100, 101, 102], [100, 101, 102])])
    w.tick()
    assert [f"| part{n}.litertlm |" in sheet() for n in range(5)] == [False] * 4 + [True], sheet()
    # and the sheet names them, else a pair whose runs are left out every time looks like one that nobody measured
    said = next(ln for ln in sheet().splitlines() if ln.startswith("Not compared, because llama.cpp loaded the CPU library of another build"))
    assert said.endswith(": 3 runs of part0.litertlm, GPU, short-chat; 3 runs of part1.litertlm, GPU, short-chat; 3 runs of part2.litertlm, GPU, short-chat; "
                         "6 runs of part3.litertlm, GPU, short-chat."), said
    # where one night judges nothing a loss waits for the second one, and is not called "no difference"
    w.session(landed, rows=[{**row, "task": "long-context-1024", "source": row["source"].replace("short-chat", "long-context-1024")}
                           for row in rows("litert-lm-gpu", "example/wild", "wild.litertlm", [100, 101, 102], [60, 61, 62])])
    said = w.tick()
    assert "2 numbers slower where one night cannot judge" in said and w.state["person"] is None, said
    line = next(ln for ln in sheet().splitlines() if ln.startswith("| wild.litertlm | GPU | long-context-1024 | decode |"))
    assert "cannot" in line and "no difference" not in line, line
    assert json.loads(w.on_main(rr.PINS))["android_pins"]["litert-lm"] == OLD


# ---------------------------------------------------------------- a release that is out for some platforms only

def out_on(*platforms):
    data = vts.index_data()
    data["latest"] = {platform: tags if platform in platforms else {} for platform, tags in data["latest"].items()}
    return {"releases/index.json": data}


ANDROID, MAC, IPHONE = "android-arm64", "macos-arm64", "ios-arm64"


def prepares(w):
    """Whether a tick starts a preparation."""
    return "preparing at" in w.road("tick")


def measured(w):
    """One night with every pair, nothing slower."""
    landed = landed_day(w.state)

    def rows(arm, model, file):
        return [dict(platform="android", timestamp=f"{landed}T0{n}:00:00Z", runtime=arm, engine_version=version, model_id=model, model_file=file,
                     task="short-chat", decode_tps=10 + n, prefill_tps=100 + n, cold_run="True", device="Phone",
                     source=f"{arm}_{model.replace('/', '_')}_short-chat{f'__beside{NEW}' if version == NEW else ''}_{n}.json")
                for version in (OLD, NEW) for n in range(3)]
    w.session(landed, rows=rows("litert-lm-cpu", "example/cpu", "cpu.litertlm") + rows("litert-lm-gpu", "example/gpu", "gpu.litertlm")
              + rows("litert-lm-cpu", "example/comment", "comment.litertlm"))


@case()
def wanted(w):
    """a pair that had no time in a phone's week stands in WANTED.tsv until its week is over, and is not waited for"""
    w.switch(beside_auto=True)
    w.tick()
    landed = landed_day(w.state)
    path = w.top / rr.WANTED_REL
    assert not path.exists() and rr.wanted(str(w.top), "phone", landed) == []
    request = read(w.folder / "request/REQUEST.json")
    pinned = "android litert-lm example/later short-chat backend=cpu file=later.litertlm"
    beside = f"{pinned} engine-build={NEW} beside={NEW}"
    request["beside"]["phones"]["phone"]["wanted"] = [
        dict(cells=CELLS, pinned=pinned, beside=beside, why="no time", pair=["litert-lm-cpu", "example/later", "later.litertlm", "short-chat"])]
    put(w.folder, "request/REQUEST.json", request)
    w.tick()
    end = lambda days: (landed + datetime.timedelta(days=days)).isoformat()      # noqa: E731
    row = dict(phone="phone", release=NAME, until=end(14), cells=CELLS, pinned=pinned, beside=beside, why="no time")
    assert rr.wanted(str(w.top), "phone", landed) == [row] == rr.wanted(str(w.top), "phone", end(14)), path.read_text()
    assert rr.wanted(str(w.top), "phone", end(15)) == [] == rr.wanted(str(w.top), "other", landed)
    # its first night: seven days more, and it does not count for the pairs of the lists
    night = lambda source, version, n: dict(        # noqa: E731
        platform="android", timestamp=f"{landed}T0{n}:00:00Z", runtime="litert-lm-cpu", engine_version=version, model_id="example/later",
        model_file="later.litertlm", task="short-chat", decode_tps=10 + n, cold_run="True", device="Phone", source=source.format(n))
    w.session(landed, name="phone-gap", rows=[night("a_{}.json", OLD, n) for n in range(3)] + [night(f"a__beside{NEW}_{{}}.json", NEW, n) for n in range(3)])
    w.tick()
    assert rr.wanted(str(w.top), "phone", landed) == [{**row, "until": end(7)}] and w.state["pairs"] == 0, w.state
    older(w, 15)
    w.session(landed, name="phone", have=1)
    w.tick()
    assert path.exists() and not w.state.get("closed")
    w.road("drop", NAME)
    assert not path.exists()
    # another program's pairs stand in a file of its own, which this script leaves alone; a line that cannot be read costs itself alone
    mine, more, row = path.exists(), w.top / rr.STATES_REL / "WANTED-other.tsv", ["phone", "x-1", end(3), CELLS, pinned, beside, "asked for"]
    put(more.parent, more.name, "\n".join(["# what these are", "\t".join(rr.WANTED_HEAD), "\t".join(row), "", "\t".join(row[:-1]),
                                          "\t".join([*row[:2], "soon", *row[3:]]), "\t".join(["other", *row[1:]])]) + "\n")
    put(more.parent, "WANTED-worse.tsv", "phone\tuntil\n")
    before, bad = more.read_bytes(), []
    w.tick()
    assert more.read_bytes() == before and path.exists() == mine
    assert [x["release"] for x in rr.wanted(str(w.top), "phone", landed, bad)][-1] == "x-1" and len(rr.wanted(str(w.top), "other", landed, [])) == 1
    assert bad == ["WANTED-other.tsv, line 5: 6 columns, not 7", "WANTED-other.tsv, line 6: until is 'soon', not a day (YYYY-MM-DD)",
                   "WANTED-worse.tsv has not the columns phone, release, until, cells, pinned, beside, why"], bad


@case()
def android_first(w):
    """a release that only the phones have runs there at once; the others' round adds no line twice and brings the patch for the pin"""
    w.push(out_on(ANDROID))
    w.switch(beside_auto=True)
    said = w.tick()
    assert "3 lines that run it beside the pin went onto main" in said and w.beside() == 3, said
    assert read(w.folder / "request/REQUEST.json")["out_on"] == ["android"]
    later = w.folder.with_name(f"{NAME}-round2")
    assert not prepares(w) and not later.exists()
    measured(w)
    said = w.tick()
    assert "3 of 3 pairs, nothing slower on two nights; the pin cannot move to it yet, it is not out for macos-arm64, ios; logs/" in said, said
    assert w.state["person"] is None
    # the Mac alone adds nothing: looked at once, and again only when main changed
    w.push(out_on(ANDROID, MAC))
    tip, said = w.tip, w.tick()
    assert f"{NAME}-round2: nothing would run beside the pin: " in said and "already queued" in said and "by a person" not in said, said
    assert "it is not out for ios; logs/" in w.state["next"], w.state["next"]
    assert not prepares(w) and w.tip == tip and w.beside() == 3
    w.push(out_on(ANDROID, MAC, IPHONE))
    tip, said = w.tip, w.tick()
    assert "waits for a person's word about the pin: 3 of 3 pairs" in said and "no further line runs beside the pin; logs/releases/" in said, said
    request = read(later / "request/REQUEST.json")
    assert request["beside"]["patch"] is None and request["move"]["patch"] and "out_on" not in request and w.tip == tip
    assert not prepares(w) and w.beside() == 3 and not w.folder.with_name(f"{NAME}-round3").exists()


@case()
def not_yet(w):
    """the word about the pin is not asked while the Windows PC has no program of the release or has never run it; when that has stood
    for a week a person is told; beside the question stands which of its processors has no run yet"""
    pc, _ = windows_list(w)
    w.push({"matrices/pc.cells": f"{WINDOWS}\n{WINDOWS.replace('backend=cpu', 'backend=gpu')}\n"})
    w.switch(beside_auto=["android"])
    w.tick()
    measured(w)
    said = w.tick()
    assert f"3 of 3 pairs, nothing slower on two nights; the pin cannot move to it yet, Windows has no build of {NEW}: none in windows/engine-pins.json; logs/" in said, said
    day = datetime.date.fromisoformat(w.state["against"])
    line = w.ledger()[-1]
    assert not calls(w) and line["started"][:10] <= str(day) <= line["ended"][:10]
    put(w.folder, "STATE.json", {**w.state, "against": str(day - datetime.timedelta(days=rr.NOT_YET_DAYS))})
    said = w.tick()
    assert "none in windows/engine-pins.json; this has stood for 7 days or more; logs/" in said and len(calls(w)) == 1, said
    # its program comes, then a run of it on one of the two processors
    w.push({rr.PROGRAM_PINS["windows"]: json.dumps({"litert-lm": {OLD: dict(PROGRAM, tag=OLD, engine_version=OLD), NEW: PROGRAM}}, indent=2) + "\n"})
    assert f"Windows has not measured {NEW} yet" in w.tick()
    w.session(landed_day(w.state), name="pc", rows=[dict(platform="windows", runtime="litert-lm-cpu", engine_version=NEW, decode_tps="9.5", source="a.jsonl")])
    said = w.tick()
    assert (f"waits for a person's word about the pin: 3 of 3 pairs, nothing slower on two nights; Windows has no run of {NEW} on its GPU yet; logs/" in said
            and not w.state["against"]), said


@case()
def move_later(w):
    """a release whose move cannot be written on its first morning is asked for again when main has changed, until the move is there"""
    bump = w.on_main("scripts/pin_bump.py")
    here = "    if '--beside' not in sys.argv:\n        pins["
    assert bump.count(here) == 1
    w.push({"scripts/pin_bump.py": bump.replace(here, "    if '--beside' not in sys.argv and not Path('programs-on-record').exists():\n"
                                                "        sys.exit('the Windows program is not on record')\n" + here)})
    w.switch(beside_auto=True)
    later = w.folder.with_name(f"{NAME}-round2")
    assert "3 lines that run it beside the pin went onto main" in w.tick() and w.beside() == 3
    move = read(w.folder / "request/REQUEST.json")["move"]
    assert move["patch"] is None and move["again"] and not later.exists(), move
    measured(w)
    said = w.tick()
    assert "the pin cannot move to it yet, its move could not be written: pin_bump exited 1" in said and w.state["person"] is None, said
    assert f"{NAME}-round2: nothing would run beside the pin: " in said and "the pin's move cannot be written yet (pin_bump exited 1: the Windows program is not on record), and 0 of " in said, said
    assert not prepares(w)              # main is as it was
    w.push({"programs-on-record": "both\n"})
    tip, said = w.tip, w.tick()
    request = read(later / "request/REQUEST.json")
    assert request["move"]["patch"] == "move.patch" and request["beside"]["patch"] is None and w.tip == tip and w.beside() == 3, request["move"]
    assert "no further line runs beside the pin; logs/releases/" in said and "waits for a person's word about the pin: 3 of 3 pairs" in w.tick(), said
    assert not prepares(w) and not w.folder.with_name(f"{NAME}-round3").exists()


@case()
def apple_first(w):
    """a release that the phones do not have yet costs one look, and is one round once they have it"""
    w.push(out_on(MAC, IPHONE))
    w.switch(beside_auto=True)
    said = w.tick()
    assert "nothing would run beside the pin" in said and not w.beside(), said
    w.push({"results/raw/2026-01-01-x/README": "records\n"}, "results of a night")
    assert not prepares(w) and "nothing would run beside the pin" in w.state["next"] and w.state["person"] is None
    w.push(out_on(ANDROID, MAC, IPHONE))
    assert "3 lines that run it beside the pin went onto main" in w.tick() and w.beside() == 3
    assert not prepares(w) and "out_on" not in read(w.folder / "request/REQUEST.json") and not w.folder.with_name(f"{NAME}-round2").exists()


@case()
def round_taken_out(w):
    """a later round whose lines a person took out is not made again, though another platform comes"""
    mac = mac_lines(w, ANDROID)
    w.switch(beside_auto=True)
    w.tick()
    w.push(out_on(ANDROID, MAC))
    assert "by the switch beside_auto" in w.tick()
    w.tick()
    assert (w.beside(), mac()) == (3, 2)
    w.push({f"matrices/{n}.cells": "".join(ln for ln in w.on_main(f"matrices/{n}.cells").splitlines(True) if f"beside={NEW}" not in ln) for n in ("mac", "mac-r1")})
    w.tick()
    w.push(out_on(ANDROID, MAC, IPHONE))
    w.tick()
    assert (w.beside(), mac()) == (3, 0) and not w.folder.with_name(f"{NAME}-round3").exists()
    w.tick()
    assert (w.beside(), mac()) == (3, 0)


@case()
def two_at_once(w):
    """a release that all platforms have and a newer one that the phones have: the newer one takes the place, and is prepared alone"""
    whole, newer = vts.index_data(), json.loads(json.dumps(vts.index_data()).replace("0.21.0", "0.22.0"))
    whole["latest"][ANDROID].update(newer["latest"][ANDROID])
    whole["releases"] += [release for release in newer["releases"] if release["platform"] == ANDROID]
    w.push({"releases/index.json": whole})
    put(w.temp, "recorded.json", json.loads(json.dumps(vts.engine_pins(NEW)).replace("v0.21.0", "v0.22.0")))
    w.switch(beside_auto=True)
    out = w.road("tick")
    assert not w.folder.exists() and out.count("preparing at") == 1 and w.beside() == 0, out
    assert len(rr.rows_out(w.on_main(CELLS), "litert-lm", "v0.22.0")[1]) == 3, out
    for log in (w.temp / "here/runs").glob("*/log"):
        assert "litert-lm-v0.22.0" in log.read_text() and "litert-lm-v0.21.0" not in log.read_text(), log.read_text()


def mac_lines(w, *platforms):
    """The release is out for PLATFORMS, and the Mac's lines may run it beside the pin: its published program is in the index of
    releases then -> how many of them main has."""
    lists = [f"matrices/{n}.cells" for n in ("mac", "mac-r1")]
    w.push({**out_on(*platforms), **{name: "mac litert-lm example/mac short-chat\n" + w.on_main(name) for name in lists}})
    return lambda: sum(len(rr.rows_out(w.on_main(f"matrices/{n}.cells"), "litert-lm", NEW)[1]) for n in ("mac", "mac-r1"))


@case()
def mac_switch(w):
    """a published Mac program waits for the switch, and dropping that round leaves the phones' bytes alone"""
    mac = mac_lines(w, ANDROID, MAC, IPHONE)
    w.switch(beside_auto=["android"])
    before = w.on_main("matrices/mac.cells")
    w.tick()
    tip = w.tip
    assert (w.beside(), mac(), w.runs()) == (3, 0, 1) and w.on_main("matrices/mac.cells") == before
    assert "Mac" not in w.tick() and w.tip == tip and w.runs() == 1
    w.switch(beside_auto=["android", "mac"])
    said = w.tick()
    assert "by the switch beside_auto, 3 of 3 checks passed" in said and mac() == 2, said
    assert git(w.origin, "diff", "--name-only", tip, "main").split() == ["matrices/mac-r1.cells", "matrices/mac.cells"]
    w.road("drop", NAME, "--platform", "mac")
    w.tick()
    assert git(w.origin, "diff", tip, "main") == "" and (w.beside(), mac(), w.runs()) == (3, 0, 2)


@case(host=True)
def mac_swift(w):
    """MLX Swift waits for a record, then sends it to the checks host in the first round"""
    from test_release_programs import mac
    w.push(out_on())
    put(w.temp, "newest.json", {**read(w.newest), "mlx-swift": "9.1.0"})
    w.switch(beside_auto=True)
    records = w.temp / "records"
    w.paths(page_host="stand-in", page_host_dir="~/page", release_programs=str(records))
    folder = w.folder.with_name("mlx-swift-9.1.0")
    assert w.tick() == "the Mac waits for a program with mlx-swift 9.1.0" and not folder.exists() and w.runs() == 0
    name = "mac-mlx-swift-9.1.0.json"
    put(records, name, mac())
    assert "another pinned program" in w.tick() and not folder.exists() and w.runs() == 0
    assert w.tick() == "no release newer than its pin"
    record = mac(pin="0.33.0")
    put(records, name, record)
    before = w.on_main(rr.MAC_PINS)
    said = w.tick()
    assert "mlx-swift-9.1.0: 2 lines that run it beside the pin went onto main" in said and "by the switch beside_auto" in said, said
    assert w.runs() == 1 and read(folder / "request/REQUEST.json")["on"] == ["mac"]
    assert read(folder / "inputs/programs.json") == {rr.MAC_PINS: record["entries"]}
    assert json.loads(w.on_main(rr.MAC_PINS))["mlx-swift"] == record["entries"]
    assert "beside=9.1.0" in w.on_main("matrices/mac.cells")
    put(w.temp, "newest.json", {**read(w.newest), "mlx-swift": "9.2.0"})
    assert "waits: one new version a week" in w.tick() and w.runs() == 1
    w.road("drop", folder.name, "--platform", "mac")
    assert w.on_main(rr.MAC_PINS) == before and "beside=9.1.0" not in w.on_main("matrices/mac.cells")


def llama_on_mac(w, published):
    """The phones have b200 already. Only the Mac needs a second program."""
    files = out_on()
    if published:
        release = next(r for r in files["releases/index.json"]["releases"] if r["platform"] == MAC)
        release["engines"]["llama.cpp"] = {"version": "b200"}
    for name in ("matrices/mac.cells", "matrices/mac-r1.cells"):
        files[name] = w.on_main(name) + "mac llama.cpp example/llama short-chat\n"
    w.push({**files, "scripts/llama_release_check.py": 'print("both servers answered")\n'})
    w.switch(beside_auto=["android", "mac"])
    put(w.temp, "newest.json", {**read(w.newest), "llama.cpp": "b200"})
    return lambda: "beside=b200" in w.on_main("matrices/mac.cells")


@case()
def mac_llama(w):
    """a bad record costs the Mac alone its round, and the good one brings the llama.cpp entry with its lines"""
    from test_release_programs import mac
    paired = llama_on_mac(w, False)
    before = w.on_main(rr.MAC_PINS)
    w.paths(release_programs=str(w.temp / "records"))
    name = "records/mac-llama.cpp-b200.json"
    put(w.temp, name, "{")
    said = w.tick()
    assert "no mac program of llama.cpp b200" in said and "by the switch" in said and not paired() and w.runs() == 1, said
    tip = w.tip
    record = mac("llama.cpp", "b200", "b100")
    put(w.temp, name, record)
    said = w.tick()
    assert "llama.cpp-b200-round2: 2 lines that run it beside the pin went onto main" in said and paired(), said
    assert "by the switch beside_auto" in said and "beside=b200" in w.on_main("matrices/llama.cells")
    assert json.loads(w.on_main(rr.MAC_PINS)) == {**json.loads(before), "llama.cpp-mac": record["entries"]}
    w.road("drop", "llama.cpp-b200", "--platform", "mac")
    w.tick()
    diff = git(w.origin, "diff", tip, "main")
    assert diff == "" and w.runs() == 2, (diff, w.runs())


@case()
def mac_llama_published(w):
    """a published llama.cpp program needs no record even when the Mac gets the first round"""
    paired = llama_on_mac(w, True)
    w.switch(beside_auto=["mac"])
    before = w.on_main(rr.MAC_PINS)
    said = w.tick()
    assert paired() and "by the switch beside_auto" in said and w.runs() == 1, said
    assert w.on_main(rr.MAC_PINS) == before and "beside=b200" not in w.on_main("matrices/llama.cells")
    failures = "day,campaign,platform,runtime,beside_version,what,device,model_id,model_file,task\n"
    landed = landed_day(read(w.top / rr.STATES_REL / "llama.cpp-b200" / "STATE.json"))
    for day in (landed, landed + datetime.timedelta(days=1)):
        campaign = f"results/raw/{day}-mac"
        failures += f"{day},{campaign},mac,llama.cpp,b200,crashed,mac,example/llama,x.gguf,short-chat\n"
        w.push({"results/summary/beside-failures.csv": failures, f"{campaign}/SESSION.json": {"admitted": True}})
        w.tick()
        assert paired() == (day == landed)
    assert "gave no good run on the Mac" in git(w.origin, "log", "-1", "--format=%B", "main")


WINDOWS = "windows litert-lm example/cpu short-chat backend=cpu file=cpu.litertlm context-tokens=2048"
PROGRAM = {"tag": NEW, "engine_version": NEW, "program_sha256": "5" * 64, "url": f"https://example.com/{NEW}/program.zip", "size": 7}


def windows_list(w):
    """A Windows list whose lines can run a release beside the pin once its program is on record; the facts of a program are what
    logs/programs.json says -> how many such lines main has, and the registry."""
    schedule = json.loads(w.on_main(SCHEDULE))
    schedule["devices"]["pc"] = {"platform": "windows", "cells": "matrices/pc.cells", "release_mornings": {"on": True}}
    w.push({SCHEDULE: schedule, "matrices/pc.cells": WINDOWS + "\n", rr.PROGRAM_PINS["windows"]: json.dumps({"litert-lm": {OLD: dict(PROGRAM, tag=OLD, engine_version=OLD)}}, indent=2) + "\n",
            "scripts/release_programs.py": '''import json, os
def programs(top, runtime, version):
    path = os.path.join(top, "logs", "programs.json")
    return json.load(open(path)) if os.path.exists(path) else {}
'''})
    git(w.top, "pull", "-q")
    return (lambda: len(rr.rows_out(w.on_main("matrices/pc.cells"), "litert-lm", NEW)[1]),
            lambda: json.loads(w.on_main(rr.PROGRAM_PINS["windows"]))["litert-lm"])


@case()
def program_later(w):
    """a program for the Windows list that comes after the phones' landing brings its lines and its facts in one commit of their own"""
    pc, registry = windows_list(w)
    w.switch(beside_auto=["android", "windows"])
    put(w.top, "logs/programs.json", "cut in ha")       # a record that cannot be read holds the PC alone
    said = w.tick()
    assert (w.beside(), pc()) == (3, 0) and "went onto main" in said, said
    assert f"the programs of litert-lm {NEW} cannot be read: JSONDecodeError" in said, said
    (w.top / "logs/programs.json").unlink()
    assert "windows" in read(w.folder / "request/REQUEST.json")["platforms"]
    w.tick()
    second = w.top / rr.STATES_REL / f"{NAME}-round2"
    assert not second.exists() and registry().keys() == {OLD}
    # a record that cannot be used is said, and holds nobody
    put(w.top, "logs/programs.json", {"windows": f"no windows program of litert-lm {NEW}: its size is another"})
    assert "its size is another" in w.tick() and not second.exists()
    put(w.top, "logs/programs.json", {"windows": {NEW: PROGRAM}})
    tip, said = w.tip, w.tick()
    assert f"{NAME}-round2: 1 line that runs it beside the pin went onto main" in said and (w.beside(), pc()) == (3, 1), said
    assert registry() == {OLD: dict(PROGRAM, tag=OLD, engine_version=OLD), NEW: PROGRAM}
    assert git(w.origin, "diff", "--name-only", tip, "main").split() == ["matrices/pc.cells", rr.PROGRAM_PINS["windows"]]
    assert git(w.origin, "rev-list", "--count", f"{tip}..main") == "1"
    tip = w.tip
    w.tick()
    assert w.tip == tip and not w.folder.with_name(f"{NAME}-round3").exists()
    # the phones' lines go, the PC's stay and keep their program; then the PC's go with it
    w.road("drop", NAME, "--platform", "android")
    assert (w.beside(), pc()) == (0, 1) and NEW in registry()
    w.road("drop", NAME, "--platform", "windows")
    assert (w.beside(), pc()) == (0, 0) and registry().keys() == {OLD}
    tip = w.tip
    w.tick()
    assert w.tip == tip


@case()
def program_there(w):
    """a program that is on main already needs no record; a machine that the switch does not name gets nothing"""
    pc, registry = windows_list(w)
    put(w.top, "logs/programs.json", {"windows": {NEW: PROGRAM}})
    w.switch(beside_auto=["android"])
    w.tick()
    w.tick()
    assert (w.beside(), pc()) == (3, 0) and registry().keys() == {OLD}
    (w.top / "logs/programs.json").unlink()
    w.push({rr.PROGRAM_PINS["windows"]: json.dumps({"litert-lm": {**registry(), NEW: PROGRAM}}, indent=2) + "\n"})
    w.switch(beside_auto=["android", "windows"])
    tip = w.tip
    w.tick()
    assert (w.beside(), pc()) == (3, 1) and git(w.origin, "diff", "--name-only", tip, "main") == "matrices/pc.cells"
    w.road("drop", NAME, "--platform", "windows")
    assert pc() == 0 and NEW in registry()          # the landing did not enter it


@case()
def program_other(w):
    """a program with other facts than main has for that release stops its own round, not the phones'"""
    pc, registry = windows_list(w)
    entry = dict(PROGRAM, tag="another")             # so that it does not count as this release's
    w.push({rr.PROGRAM_PINS["windows"]: json.dumps({"litert-lm": {**registry(), "x": entry}}, indent=2) + "\n"})
    put(w.top, "logs/programs.json", {"windows": {"x": PROGRAM}})
    w.switch(beside_auto=True)
    said = w.tick(1)
    assert w.beside() == 3 and pc() == 0 and f"{NAME}-round2: the preparation failed" in said and "has another litert-lm x already" in said, said


@case()
def registries(w):
    """the road can take an entry out of each registry of this repository and leave every other byte"""
    for name in rr.SWITCH_BUILDS:
        path = SCRIPTS.parent / name
        if path.exists():
            text = path.read_text(encoding="utf-8")
            doc = json.loads(text)
            runtime = next(key for key in ("llama.cpp", "litert-lm", "executorch") if key in doc)
            assert rr.builds_out(text, runtime, []) == text, name
            more = json.loads(text)
            more[runtime]["b999999"] = {"tag": "b999999"}
            grown = json.dumps(more, indent=2, ensure_ascii="\\u" in text) + ("\n" if text.endswith("\n") else "")
            assert rr.builds_out(grown, runtime, ["b999999"]) == text and rr.only_beside({name: text}, {name: grown}, runtime, "b999999") is None, name
            assert "names b999999" in rr.only_beside({name: text}, {name: grown.replace('"b999999": {', '"b999998-x": {')}, runtime, "b999998"), name


@case()
def phones_later(w):
    """the phones' lines that come second are followed and counted like a first round's, and end with the pin"""
    mac = mac_lines(w, MAC, IPHONE)
    w.switch(beside_auto=True)
    said = w.tick()
    assert "by the switch beside_auto" in said, said
    assert (w.beside(), mac()) == (0, 2) and "on no phone: 0 of 1 pairs; logs/releases/" in said, said
    w.push(out_on(ANDROID, MAC, IPHONE))
    second = f"{NAME}-round2"
    said = w.tick()
    assert f"{second}: 3 lines that run it beside the pin went onto main" in said and (w.beside(), mac()) == (3, 2), said
    assert "0 of 3 pairs measured; the nights go on; not on the page yet" in said, said
    measured(w)
    said = w.tick()
    assert f"{second}: waits for a person's word about the pin: 3 of 3 pairs" in said and f"{NAME}: as before" in said, said
    pins = json.loads(w.on_main(rr.PINS))
    first = read(w.folder / "STATE.json")
    put(w.folder, "STATE.json", {**first, "closed": "the pin is on it"})
    w.tick()
    assert read(w.top / rr.STATES_REL / second / "STATE.json")["closed"] == "with the first round: the pin is on it" and pins == json.loads(w.on_main(rr.PINS))


@case()
def later_lines(w):
    """the lines of a platform that comes later land on their own, hold nothing up while they wait, and go out with the release"""
    mac = mac_lines(w, ANDROID)
    w.switch(beside_auto=True)
    w.tick()
    assert (w.beside(), mac()) == (3, 0)
    w.push(out_on(ANDROID, MAC))
    at = datetime.datetime.now()
    w.paths(no_push=[[(at + datetime.timedelta(hours=h)).strftime("%Y-%m-%d %H:%M") for h in (-1, 1)]])
    said = w.tick()
    second = f"{NAME}-round2"
    assert f"{second}: held: nothing is pushed" in said and (w.beside(), mac()) == (3, 0), said
    measured(w)
    said = w.tick()         # the phones' numbers go on while the Mac's lines wait
    assert f"{NAME}: beside the pin since" in said and "3 of 3 pairs" in said and f"{second}: as before" in said, said
    w.paths()
    said = w.tick()
    assert "by the switch beside_auto" in said, said
    assert f"{second}: 2 lines that run it beside the pin went onto main" in said and f"drop {NAME}`" in said and (w.beside(), mac()) == (3, 2), said
    w.tick()
    assert (w.beside(), mac()) == (3, 2)
    w.road("drop", NAME)
    w.tick()
    tip = w.tip
    assert (w.beside(), mac()) == (0, 0) and read(w.top / rr.STATES_REL / second / "STATE.json")["closed"].startswith("with the first round: taken out")
    w.tick()
    assert w.tip == tip and not w.folder.with_name(f"{NAME}-round3").exists()
    # Both rounds start again, and the move follows when the last platform has it.
    w.road("retry", NAME)
    said = w.tick()
    assert (w.beside(), mac()) == (3, 2) and (w.folder / f"before-1/{second}/STATE.json").is_file() and said.count("by the switch") == 2, said
    tip = w.tip
    w.tick()
    assert w.tip == tip and (w.beside(), mac()) == (3, 2)
    w.push(out_on(ANDROID, MAC, IPHONE))
    w.tick()
    assert read(w.top / rr.STATES_REL / f"{NAME}-round3/request/REQUEST.json")["move"]["patch"] and (w.beside(), mac()) == (3, 2)


# ---------------------------------------------------------------- the page, the lookups, the host

@case()
def page(w):
    """the last step is the pair on a build of the page; until then the line names the missing link, and the exporter runs only when it can"""
    exporter = put(w.temp, "exporter.py", "import sys\nfrom pathlib import Path\nPath(__file__).with_name('called').open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                                          "print('2 files read')\nprint('no room for the third')\nsys.exit(Path(__file__).with_name('fails').exists())\n")
    called = lambda: len((w.temp / "called").read_text().splitlines()) if (w.temp / "called").exists() else 0   # noqa: E731
    assert "not on the page yet: the page has no part that compares two versions yet" in w.tick()
    w.paths(version_exporter=str(exporter))
    w.tick()
    assert not called()                 # the switch is off
    w.switch(export_versions=True)
    assert "comparisons not written for the page: the page cannot take them yet" in w.tick() and not called()
    assert "comparisons" not in w.tick()        # said once
    w.build("<html>still none</html>", ["data/versions/releases.json"])
    assert "no build since the page got its part on versions" in w.tick() and called() == 1
    assert (w.temp / "called").read_text() == f"--repo {w.page} --bench {w.top}\n"
    w.build(SECTION.format(name="LiteRT-LM", rest=" · released, not measured yet"))
    assert "not on the page yet: no finished comparison of it yet" in w.tick()
    w.build(SECTION.format(name="LiteRT-LM", rest=" · released, not measured yet") + " ", [f"data/versions/litert-lm-{OLD}-{NEW}.json"])
    assert "no build since its comparison came" in w.tick()
    w.build(SECTION.format(name="llama.cpp", rest=" · measured 2026-12-20"))
    assert "not on the page yet" in w.state["next"] + w.tick() and "shown" not in w.state["steps"]      # another runtime's card
    w.build(SECTION.format(name="LiteRT-LM", rest=" · measured 2026-12-20"))
    assert "; on the page since" in w.tick() and w.state["steps"]["shown"]["build"]
    (w.temp / "fails").touch()
    assert "comparisons not written for the page (exit 1): no room for the third" in w.tick()
    w.switch(push_page=False)
    n = called()
    w.tick()
    assert called() == n


@case()
def lookups(w):
    """a release lookup that fails is said once and stops nothing; another runtime's new release gets its own folder"""
    found = read(w.newest)
    w.newest.unlink()
    said = w.tick()
    assert "waits for a person's word" in said and "the newest release of llama.cpp is not known: no answer in 60 s" in said, said
    assert "is not known" not in w.tick()
    put(w.temp, "newest.json", {**found, "executorch": "v1.7.0"})
    said = w.tick()
    assert "executorch-v1.7.0: nothing would run beside the pin: " in said and "no runners for v1.7.0" in said and w.state["person"], said
    path = w.top / rr.STATES_REL / "executorch-v1.7.0/STATE.json"
    state = read(path)
    assert state["steps"]["found"]["pinned"] == "v1.5.1" and state["person"] is None and "prepared" not in state["steps"]
    # nothing to run asks nobody, and is looked at again: now main has a build
    assert "executorch-v1.7.0: as before" in w.tick() and "prepared" not in read(path)["steps"]
    w.push({rr.MAC_PINS: {"executorch": {"v1.7.0": {"mac_llama_main_sha256": "c" * 64}}}})
    said = w.tick()
    assert "executorch-v1.7.0: waits for a person's word: 2 lines beside the pin" in said and "before that the Mac (mac) step in it, by hand" in said, said
    # a build that cannot be had is tried again, and stops no other release
    put(w.temp, "newest.json", {**found, "llama.cpp": "b300"})
    said = w.tick(1)
    assert "llama.cpp-b300: the preparation failed: " in said and "SHA-256" in said and "try 1 of 3, tried again at the next tick" in said, said


@case()
def template():
    """the launchd template starts a tick every half hour, one at a time"""
    import plistlib
    text = (SCRIPTS.parent / "ops/dashboard-v1/com.edge-llm-bench.release-road.plist.template").read_bytes()
    doc = plistlib.loads(text)
    assert doc["ProgramArguments"][1:] == ["__REPO__/scripts/release_road.py", "tick"] and not doc["RunAtLoad"]
    times = doc["StartCalendarInterval"]
    assert [list(at) for at in times] == [["Minute"], ["Minute"]] and times[1]["Minute"] - times[0]["Minute"] == 30, times


@case()
def twice(w):
    """a second tick beside a running one ends at once"""
    os.makedirs(w.top / rr.STATES_REL)
    with open(w.top / rr.STATES_REL / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        w.tick()
        assert w.ledger()[-1]["verdict"] == "BUSY" and w.runs() == 0
        w.road("retry", NAME, rc=1)
    w.tick()
    assert w.ledger()[-1]["verdict"] == "OK" and w.runs() == 1


@case()
def timing(w):
    """git and the reading of numbers wait while a timing run uses this computer; a dead holder holds nothing, nor does a run that only checks answers"""
    lock = put(w.temp, "timing", f"a run pid {os.getpid()} since now\n")
    w.paths(mac_timing_lock=str(lock))
    os.environ.update(w.env)
    road = rr.Road(str(w.top))
    with mock.patch.object(rr, "START_LIMIT_S", 0):
        try:
            road.fetch()
        except rr.Waits as e:
            assert "a timing run used this computer" in str(e)
        else:
            raise AssertionError("it did not wait")
        gone = subprocess.Popen(["true"])
        gone.wait()
        for text in ("", f"a run pid {gone.pid} since then\n"):
            lock.write_text(text)
            road.fetch()
        line = f"another run pid {os.getpid()} since now\n"
        for end in (".accuracy", ".gpu-alone"):
            lock.write_text(line)
            beside = put(w.temp, "timing" + end, line)
            road.fetch()
            beside.write_text("an older run\n")
            try:
                road.fetch()
            except rr.Waits as e:
                assert "a timing run used this computer" in str(e)
            else:
                raise AssertionError(f"the line of another run in {end} let it go on")
            beside.unlink()


@case()
def server_check(w):
    """a build of llama.cpp is tried before its checks run: without a yes there is no request, and its last words are the reason"""
    source, home = w.temp / "engine-source", w.temp / "engine-home"
    git(w.temp, "init", "-q", "-b", "main", str(source))
    put(source, "scripts/version_trigger.py", f"""import json, os, pathlib, sys, tempfile
if tempfile.gettempdir() != os.path.join(os.getcwd(), "work", "tmp"):
    sys.exit("the checks' files would lie in " + tempfile.gettempdir())
said = lambda key: sys.argv[sys.argv.index(key) + 1]
out = pathlib.Path(said("--out")) / (said("--only") + "-" + said("--release"))
out.mkdir(parents=True)
(out / "beside.patch").write_text("x")
(out / "REQUEST.json").write_text(json.dumps(dict(pinned="b100", beside=dict(patch="beside.patch"), move=dict(patch=None), platforms={{}})))
with open({str(w.temp / "calls")!r}, "a") as fh:
    print("checks" if "--no-checks" not in sys.argv else "lines", os.nice(0), file=fh)
""")
    put(source, "scripts/llama_release_check.py", f"""import json, os, sys, tempfile
if tempfile.gettempdir() != os.path.join(os.getcwd(), "work", "tmp"):
    sys.exit("its files would stay in " + tempfile.gettempdir())
with open({str(w.temp / "calls")!r}, "a") as fh:
    print("server", *sys.argv[1:], os.nice(0), file=fh)
code, words = json.load(open({str(w.temp / "answer.json")!r}))
print("b305 beside b100")
print(words)
sys.exit(code)
""")
    base = commit(source, "Two scripts")
    # the lines and the checks give way to other work, and the server's check, which has a time limit, does not
    here = os.nice(0)
    lines, asked, checks_ran = (f"{words} {nice}" for words, nice in (
        ("lines", min(19, here + 10)), (f"server b305 --pinned b100 --cache {home / 'engines'}", here), ("checks", min(19, here + 10))))
    os.environ.update(w.env)
    for n, (code, words, runtime, checks, kind, why, calls) in enumerate((
            (0, "the same", "llama.cpp", True, "request", "a new request", [lines, asked, checks_ran]),
            (1, "it names its address in other words", "llama.cpp", True, None, "llama_release_check.py", [lines, asked]),
            (2, "not tried: no network", "llama.cpp", True, None, "exit 2: not tried", [lines, asked]),
            (1, "x", "llama.cpp", False, "request", "a new request without checks", [lines]),
            (1, "x", "litert-lm", True, "request", "a new request", [lines, checks_ran]))):
        folder = home / f"runs/{n}"
        put(folder, "free.json", {})
        put(folder, "job.json", dict(url=str(source), base=base, runtime=runtime, version="b305", date="2026-12-24", at_once=1, checks=checks))
        put(w.temp, "answer.json", [code, words])
        (w.temp / "calls").write_text("")
        with contextlib.redirect_stdout(io.StringIO()):
            rr.prepare_there(str(folder))
        end, done = read(folder / "END"), (w.temp / "calls").read_text().splitlines()
        assert (end["kind"], end["rc"], done) == (kind, 0 if kind else 1, calls) and why in end["why"], (n, end, done)
        assert kind or words in end["why"], end


@case(host=True)
def host(w):
    """on the page host: started once, found again after a cut connection, brought back whole or not at all"""
    if not shutil.which("setsid"):
        print("SKIP host: no setsid here (the page host is a Linux machine)")
        return
    w.switch(beside_auto=True)
    (w.bin / "ssh.off").touch()
    os.environ.update(w.env)
    with mock.patch.object(rr, "START_LIMIT_S", 0):
        assert rr.main(["--root", str(w.top), "tick"]) == 1
    assert "nothing was prepared: the page host: it does not answer" in w.ledger()[-1]["reason"]
    (w.bin / "ssh.off").unlink()
    # a tick that ends before the preparation: the next one finds the same run
    with mock.patch.object(rr, "HOST_LIMIT_S", 0):
        assert rr.main(["--root", str(w.top), "tick"]) == 1
    assert "no end of the preparation on the page host" in w.ledger()[-1]["reason"] and w.runs() == 1
    w.tick()
    assert w.runs() == 1 and w.beside() == 3
    # what comes back is not what was sent
    place = rr.There("stand-in", "~/page/road")
    run = next((w.bin / "host/page/road/runs").iterdir())
    os.symlink("/etc/passwd", run / "back/link")
    try:
        place.bring(run.name, str(w.temp / "came"))
    except rr.Held as e:
        assert "no file of a request" in str(e)
    else:
        raise AssertionError("a link came back")


@case()
def free(w):
    """what keeps the checks from beginning on a computer; the line of checks that were cut off goes, everybody else's stays"""
    ps = put(w.bin, "ps", "#!/bin/bash\necho \"python3 -B road.py _there /runs/${!#}\"\n")
    ps.chmod(0o755)
    memory = put(w.temp, "meminfo", "MemTotal: 200000000 kB\nMemAvailable: 41943040 kB\n")
    quiet, hours, mark, at = w.temp / "quiet", w.temp / "hours", w.temp / "mark", int(time.time())
    ask = dict(quiet=str(quiet), hours=str(hours), mark=str(mark), gb=40, minutes=60)
    runs, cut_off = "release-road pid 7 /runs/7", "release-road pid 7 /runs/8"         # `ps` names the folder by the number
    os.environ.update(w.env, BENCH_ROAD_MEMINFO=str(memory))
    say = lambda **more: rr.free_here({**ask, **more}).get("why")       # noqa: E731
    assert say() is None and not quiet.exists() and not hours.exists()
    assert say(gb=41) == "40 GB of memory are free there and the checks need 41"
    with mock.patch.object(rr.shutil, "disk_usage", return_value=mock.Mock(free=30 * 1024 ** 3 - 1)) as looked:
        assert say(disk=30) == "29 GB of disk are free there and the checks need 30" and say(disk=29) is None and say() is None
    assert looked.call_args_list == [mock.call(str(SCRIPTS))] * 2
    for text, words in (("", "it is kept quiet"), ("a measurement\n", "it is kept quiet"), (f"{runs}\n", None), (f"{runs}\nx\n", "it is kept quiet")):
        quiet.write_text(text)
        assert say() == words and quiet.read_text() == text, (text, say())
    quiet.write_text(f"{cut_off}\nx\n")
    assert say() == "it is kept quiet" and quiet.read_text() == "x\n"
    quiet.write_text(f"{cut_off}\n")
    assert say() is None and not quiet.exists()
    mark.touch()
    assert say() == "something is measured there" and rr.measured(ask)
    mark.unlink()
    for begins, ends, words, now in ((-9000, -1, None, False), (-60, 60, "it is booked", True), (80, 9000, "it is booked", True),
                                     (3500, 9000, "it is booked", False), (3700, 9000, None, False)):
        text = f"# {at - 60} {at + 60} over\n# road {at - 60} {at + 60} x\n{at + begins} {at + ends} a measurement\n"
        hours.write_text(text)
        assert (say(), rr.measured(ask), hours.read_text()) == (words, now, text), (begins, ends, say())
    # the lines of checks that run
    for before in ("", "1 2 old\n", "1 2 old"):
        hours.write_text(before)
        kept = rr.Kept(ask, "/runs/9")
        kept.book(30)
        assert quiet.read_text() == f"release-road pid {os.getpid()} /runs/9\n"
        old, *lines = [""] * (not before) + hours.read_text().splitlines()
        assert old == before.strip() and all(ln.endswith("the checks of 9; they end by themselves for a measurement") for ln in lines), lines
        (a, b), (c, d) = (map(int, re.match(r"# road (\d+) (\d+) ", ln).groups()) for ln in lines)
        assert (b - a, d - c, c) == (3600, 1800, b) and at <= a <= at + 60 and not rr.measured(ask)
        kept.let_go()
        assert not quiet.exists() and len(hours.read_text().splitlines()) == 2 + bool(before)
    # an empty file keeps everything away: it stays when it was there before, and none is left by two at once or by somebody's touch
    quiet.write_text("")
    rr.Kept(ask, "/runs/9").let_go()
    assert quiet.read_text() == ""
    quiet.unlink()
    kept, other = rr.Kept(ask, "/runs/9"), rr.Kept(ask, "/runs/10")
    os.utime(quiet, (at + 5, at + 5))
    kept.let_go()
    assert quiet.read_text() == f"release-road pid {os.getpid()} /runs/10\n"
    other.let_go()
    assert not quiet.exists()
    kept = rr.Kept(ask, "/runs/9")
    quiet.write_text(quiet.read_text() + "x\n")
    kept.let_go()
    assert quiet.read_text() == "x\n"


TWO_HOSTS = dict(page_host="stand-in", page_host_dir="~/page", checks_host="other", checks_free_gb=50)


@case()
def road_host(w):
    """the road can name its own computer without handing the page to a job"""
    import dashboard_post
    here = dashboard_post.page_host(w.top)
    keys = dict(road_host="stand-in", road_host_dir="~/work", road_host_quiet="/quiet")
    w.paths(**keys)
    assert dashboard_post.page_host(w.top) == here == (None, None)
    rel = rr.Release(str(w.top), "litert-lm", NEW)
    road = rr.Road(str(w.top))
    place, = road.places(rel)
    assert place.name == keys["road_host"] and place.words == "the road host" and road.needs(rel, place)["quiet"] == "/quiet"
    w.paths(**{**TWO_HOSTS, "page_host": "bad name", "page_host_dir": "..", "page_host_quiet": "bad", **keys})
    road = rr.Road(str(w.top))
    first, second = road.places(rel)
    assert [p.name for p in (first, second)] == [TWO_HOSTS["checks_host"], keys["road_host"]]
    assert first.home == second.home == '"$HOME"/work/road'
    assert [road.needs(rel, p) for p in (first, second)] == [dict(quiet="/quiet", minutes=m, gb=50) for m in (60, 240)]
    w.paths(**TWO_HOSTS, page_host_quiet="/page", road_host="third", road_host_dir="~/work")
    road = rr.Road(str(w.top))
    assert all("quiet" not in road.needs(rel, p) for p in road.places(rel))


@case()
def road_keys(w):
    """a part of the road's address stops for a person even with a page host"""
    def stopped(keys, why):
        w.paths(**TWO_HOSTS, **keys)
        try:
            rr.Road(str(w.top))
        except rr.Held as e:
            assert e.person and str(e) == why, e
        else:
            raise AssertionError(keys)
    stopped(dict(road_host="third"), "road_host_dir in ops/local-paths.json is missing")
    for keys in (dict(road_host_dir="~/work"), dict(road_host_quiet="/quiet"), dict(road_host_quiet=None)):
        stopped(keys, "road_host in ops/local-paths.json is missing")
    for key, bad in (("road_host", "bad name"), ("road_host_dir", "~/.."), ("road_host_quiet", "relative"), ("road_host_quiet", 1)):
        stopped({**dict(road_host="third", road_host_dir="~/work"), key: bad}, f"{key} in ops/local-paths.json cannot be used")


@case()
def road_words(w):
    """the road names the computer that takes over the checks and sends the request back"""
    os.environ.update(w.env)
    w.paths(checks_host=TWO_HOSTS["checks_host"], road_host="stand-in", road_host_dir="~/work")
    with mock.patch.object(rr.There, "look", side_effect=[dict(kind=rr.GAVE_WAY, why="busy", ended=1), None]), \
            mock.patch.object(rr.Road, "begin", lambda self, rel, tip, run, folder, places: places[0]), mock.patch.object(rr, "TICK_S", 0):
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    assert "all of them begin again on the road host" in " ".join(row["reason"] for row in w.ledger())
    rel = rr.Release(str(w.top), "litert-lm", "v0.22.0")
    checks, main = rr.Road(str(w.top)).places(rel)
    w.paths(**TWO_HOSTS)
    old, _ = rr.Road(str(w.top)).places(rel)
    for n, (place, words) in enumerate(((old, "did not come back from the page host"), (checks, "did not come back from the computer for the checks"),
                                       (main, "did not come back from the road host"), (main, "the road host sent"))):
        if n == 3:
            put(w.bin / "host", "work/road/runs/test/back/bad name", "")
        try:
            place.bring("test", str(w.temp / str(n)))
        except rr.Held as e:
            assert words in str(e), e
        else:
            raise AssertionError(words)


def two_hosts(w):
    """A computer for the checks beside the page host -> (their folders, how much memory one has, its runs)."""
    first, second = w.bin / "other", w.bin / "host"
    first.mkdir()
    w.paths(**TWO_HOSTS, page_host_quiet=str(w.temp / "quiet"), quiet_hours=str(w.temp / "hours"), quiet_mark=str(w.temp / "mark"))
    w.switch(beside_auto=True, push_bench=False)
    os.environ.update(w.env)
    memory = lambda host, gb: put(host, "meminfo", f"MemAvailable: {gb * 1024 ** 2} kB\n")      # noqa: E731
    memory(first, 60)
    memory(second, 60)
    return first, second, memory, lambda host: sorted(p.name for p in (host / "page/road/runs").glob("*"))


@case(host=True)
def second_host(w):
    """the checks go to the page host when the computer for them is not free, are found there again, and wait when neither is"""
    if not shutil.which("setsid"):
        print("SKIP second_host: no setsid here (the hosts are Linux machines)")
        return
    for wrong, words in ((dict(checks_free_gb="50"), "checks_free_gb in ops/local-paths.json is no number from 0 to 1024"),
                         (dict(checks_disk_gb=-1), "checks_disk_gb in ops/local-paths.json is no number from 0 to 1024"),
                         (dict(checks_minutes=901), "checks_minutes in ops/local-paths.json is no number from 0 to 900"),
                         (dict(checks_host="a b"), "checks_host in ops/local-paths.json cannot be used"),
                         (dict(quiet_hours="hours"), "quiet_hours in ops/local-paths.json cannot be used")):
        w.paths(**{**TWO_HOSTS, **wrong})
        assert words in w.road("tick", rc=1)
    w.paths(checks_host="other")
    assert "checks_host in ops/local-paths.json has the folders of page_host, which is missing" in w.road("tick", rc=1)
    first, second, memory, runs = two_hosts(w)
    memory(first, 10)
    memory(second, 20)
    sheet = lambda: [x for x in rr.news(str(w.top), f"{TODAY} 00:00:00") if "wait for a computer" in x["what"]]     # noqa: E731
    out = io.StringIO()
    with mock.patch.object(rr, "START_LIMIT_S", 0), contextlib.redirect_stdout(out):
        for _ in range(4):          # not a failure: no number of tries makes it a person's
            assert rr.main(["--root", str(w.top), "tick"]) == 0
    words = "the computer for the checks: 10 GB of memory are free there and the checks need 50; the page host: 20 GB of memory are free there"
    assert out.getvalue().count(f"its checks wait for a computer: {words}") == 4, out.getvalue()        # when it begins, not at its end
    said = [row["reason"] for row in w.ledger() if f"nothing was prepared: {words}" in row["reason"]]
    assert len(said) == 1 and not runs(first) and not runs(second), w.ledger()
    assert len(sheet()) == 1 and not sheet()[0]["person"] and w.state["person"] is None, sheet()
    # somebody has booked it for an hour that the checks would reach on the page host, where they take longer
    memory(second, 60)
    hour = int(time.time()) + 3 * 3600
    put(w.temp, "hours", f"{hour} {hour + 3600} a measurement\n")
    with mock.patch.object(rr, "START_LIMIT_S", 0):
        rr.main(["--root", str(w.top), "tick"])
    assert f"the page host: it is booked from {datetime.datetime.fromtimestamp(hour):%m-%d %H:%M} to " in w.ledger()[-1]["reason"]
    (w.temp / "hours").unlink()
    # the page host takes it, and keeps it when it does not answer
    with mock.patch.object(rr, "HOST_LIMIT_S", 0):
        rr.main(["--root", str(w.top), "tick"])
    assert "no end of the preparation on the page host" in w.ledger()[-1]["reason"] and len(runs(second)) == 1 and not runs(first)
    memory(first, 60)
    (w.bin / "host.off").touch()
    with mock.patch.object(rr, "START_LIMIT_S", 0):
        rr.main(["--root", str(w.top), "tick"])
    assert "nothing was prepared: the page host: it does not answer" in w.ledger()[-1]["reason"] and not runs(first), w.ledger()[-1]
    (w.bin / "host.off").unlink()
    since = w.state["run"]["since"]
    w.tick()
    assert w.state["run"]["since"] == since         # found where it was begun, not begun again
    assert w.state["steps"].keys() == {"found", "prepared"} and len(runs(second)) == 1 and not runs(first), w.state
    assert not (w.temp / "quiet").exists() and len((w.temp / "hours").read_text().splitlines()) == 1
    assert w.state["full"] is None


@case(host=True)
def gives_way(w):
    """a measurement ends the checks at once, whoever sees it first, and they begin again on the page host"""
    if not shutil.which("setsid") or not Path("/proc/self/environ").exists():
        print("SKIP gives_way: no setsid or no /proc here (the hosts are Linux machines)")
        return
    first, second, _, runs = two_hosts(w)
    # checks that take as long as nobody ends them, and that do not end by themselves when they are told to
    slow = w.on_main("scripts/version_trigger.py").replace("\ndef main(", """
if __name__ == "__main__" and "--no-checks" not in sys.argv and "/bin/other/" in __file__:
    print("base: PASS in 1 s: a", flush=True)
    loop = "trap '' TERM; for n in $(seq 900); do sleep 0.1; done"
    child = subprocess.Popen(["bash", "-c", loop], start_new_session=True, env={})
    # what a preparation leaves that one of the checks has started, with a mark of its own
    below = subprocess.Popen(["bash", "-c", f"({loop}) > /dev/null & echo $!"], start_new_session=True, stdout=subprocess.PIPE, text=True,
                             env={"BENCH_ROAD_RUN": os.environ["BENCH_ROAD_RUN"] + "/work/1"})
    Path(__file__).parents[2].joinpath("at-work").write_text(f"{child.pid} {below.communicate()[0].strip()} .")
    time.sleep(90)


def main(""", 1)
    w.push({"scripts/version_trigger.py": slow})

    def work():
        try:
            return next(iter((first / "page/road").rglob("at-work")), None)
        except FileNotFoundError:       # the road renames its copy while this walks through it
            return None

    alive = lambda numbers: any(rr.began_at(n) is not None for n in numbers)         # noqa: E731
    seen = []

    def measure(place):         # beside the tick: as soon as the checks are at work a measurement begins
        limit = time.monotonic() + 60
        while not (work() and work().read_text().endswith(".")) and time.monotonic() < limit:
            time.sleep(0.1)
        seen.append([int(n) for n in work().read_text().split()[:2]])
        at = int(time.time())
        put(w.temp, "hours", (w.temp / "hours").read_text() + f"{at} {at + 60} a measurement\n")
        while alive(seen[0]) and time.monotonic() < limit:
            time.sleep(0.1)
        seen.append(time.time() - at)
        (w.temp / "hours").unlink()
    beside = threading.Thread(target=measure, args=(first,))
    beside.start()
    with mock.patch.dict(os.environ, BENCH_ROAD_POLL_S="20"):       # so seldom looks this side: the one that sits there ends them
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    beside.join()
    said = " ".join(row["reason"] for row in w.ledger())
    assert "the checks gave way on the computer for the checks: something is measured there (1 check had ended); all of them begin again on the page host" in said, said
    assert len(seen[0]) == 2 and not alive(seen[0]) and seen[1] < 15, seen
    assert w.state["steps"].keys() == {"found", "prepared"} and w.state["gave_way"] == ["other"], w.state
    # the road there was ended before it could take its files away: that is work for the disk
    assert (first / "page/road/runs" / runs(first)[0] / "work").is_dir()
    assert [n.endswith(rr.AWAY) for n in runs(first)] == [True] and len(runs(second)) == 1 and not (w.temp / "quiet").exists()


@case()
def sleeps(w):
    """a preparation that slept beside a measurement ends when it wakes; one that sleeps is ended by the look from outside"""
    if not Path("/proc/self/environ").exists():
        print("SKIP sleeps: no /proc here (the hosts are Linux machines)")
        return
    ask = dict(quiet=str(w.temp / "quiet"), hours=str(w.temp / "hours"), mark=str(w.temp / "mark"), minutes=60)
    at = int(time.time())

    def run(name):
        folder = w.temp / "home/runs" / name
        put(folder, "free.json", ask)
        put(folder, "log", "base: PASS in 1 s: a\nbeside: FAIL(rc 1) in 2 s: a\nbase: at work: b\n")
        program = "import subprocess, sys, time; subprocess.Popen(['sleep', '600']); time.sleep(600)"
        p = subprocess.Popen([sys.executable, "-c", program], env={**os.environ, rr.RUN_MARK: str(folder)})
        put(folder, "pid", str(p.pid))
        while len(rr.processes_of(str(folder))) < 2:
            time.sleep(0.05)
        return folder, p
    others = subprocess.Popen(["sleep", "600"], env={**os.environ, rr.RUN_MARK: str(w.temp / "home/runs/a2")})
    try:
        for name, wake in (("a", True), ("b", False)):
            folder, p = run(name)
            assert rr.look_here(str(folder)) == "runs"
            known = rr.processes_of(str(folder))
            for number in known:
                os.kill(number, signal.SIGSTOP)
            if wake:            # its own look, after a long time without one
                with mock.patch.object(rr, "SLEPT_S", -1):
                    rr.watch(str(folder), rr.Kept({}, str(folder)), os.getppid())
                why = "it slept beside a measurement"
            else:
                put(w.temp, "hours", f"{at} {at + 600} a measurement\n")
                put(w.temp, "quiet", f"release-road pid {p.pid} {folder}\n")
                assert rr.look_here(str(folder))["kind"] == rr.GAVE_WAY
                why = "something is measured there"
            p.wait(10)
            assert read(folder / "END") == dict(rc=1, kind=rr.GAVE_WAY, why=why, ended=2, run=name) and not any(map(rr.began_at, known))
            assert not (w.temp / "quiet").exists()
        assert others.poll() is None, "another run's process was ended"
        # its first process is ended by somebody's hand, and nothing is measured: nothing that it started goes on, whoever sees it
        (w.temp / "hours").unlink()
        for name, by in (("e", "watch"), ("f", "look"), ("g", "both"), ("h", "none")):
            folder, p = run(name)
            put(w.temp, "quiet", f"release-road pid {p.pid} {folder}\n")
            known = rr.processes_of(str(folder))
            p.kill()
            p.wait(10)
            if by == "watch":
                rr.watch(str(folder), rr.Kept({}, str(folder)), p.pid)
            elif by == "both":          # the one that sits there was at it, for a measurement that is over, and knew one more process
                more = subprocess.Popen(["sleep", "600"], env={})
                known[more.pid] = rr.began_at(more.pid)
                put(folder, "ENDING", dict(kind=rr.GAVE_WAY, why="something is measured there", known={
                    number: rr.began_at(number).decode() for number in (more.pid, os.getpid())}))
            elif by == "none":
                rr.end_all(str(folder), p.pid, known)
            said = rr.look_here(str(folder))
            assert not any(map(rr.began_at, known)), by
            if by == "none":
                assert said == "gone"
                continue
            assert (said["kind"], said["why"]) == ((rr.GAVE_WAY, "something is measured there") if by == "both" else (None, rr.CUT_OFF)), said
            assert said["rc"] == 1 and not (w.temp / "quiet").exists()
        # it came to its end, and one of its steps has left something: that ends, END stays
        folder, p = run("i")
        known = rr.processes_of(str(folder))
        p.kill()
        p.wait(10)
        put(folder, "END", dict(rc=0, kind="request", run="i"))
        rr.watch(str(folder), rr.Kept({}, str(folder)), p.pid)
        assert read(folder / "END")["rc"] == 0 and not any(map(rr.began_at, known))
        put(w.temp, "hours", "")
        # one that has come to its end keeps its END
        put(folder, "END", dict(rc=0, kind="request", run="b"))
        assert rr.look_here(str(folder))["rc"] == 0
        rr.make_room(str(folder), "x")
        assert read(folder / "END")["rc"] == 0 and others.poll() is None
        # longer than booked: more time, or room for the next
        (w.temp / "hours").unlink()
        folder, p = run("d")
        kept, looks = rr.Kept({"hours": ask["hours"], "minutes": 0}, str(folder)), []
        real = time.sleep

        def sleep(seconds):
            if seconds == rr.WATCH_S:
                looks.append(seconds)
                put(w.temp, "hours", (w.temp / "hours").read_text() + f"{at + 900} {at + 1800} x\n")
                kept.until = 0
            else:
                real(seconds)
        with mock.patch.object(rr.time, "sleep", sleep):
            rr.watch(str(folder), kept, os.getppid())
        p.wait(10)
        assert read(folder / "END")["why"] == "its time was over, and the computer is booked soon" and len(looks) == 1
        assert [ln.split()[0] for ln in (w.temp / "hours").read_text().splitlines()] == ["#", "#", str(at + 900)]
    finally:
        others.kill()
        others.wait()


@case()
def taken_meanwhile(w):
    """a computer that somebody books between the question and the first step: nothing begins, and no file is taken away beside a measurement"""
    runs, hours, at = w.temp / "home/runs", w.temp / "hours", int(time.time())
    put(runs / f"old-1{rr.AWAY}", "log", "x")
    shell = put(w.temp, "pwsh", "")
    for n, text in enumerate((f"{at + 600} {at + 900} a measurement\n", "")):
        folder = runs / str(n)
        put(folder, "job.json", dict(url=str(w.temp / "nowhere"), base="0" * 40))
        put(folder, "free.json", dict(hours=str(hours), minutes=60))
        hours.write_text(text)
        with mock.patch.dict(os.environ), mock.patch.object(rr, "PWSH", str(shell)):
            os.environ.pop("BENCH_PWSH", None)
            rr.prepare_there(str(folder))
            assert os.environ["BENCH_PWSH"] == str(shell)
        end = read(folder / "END")
        assert (end["kind"], (runs / f"old-1{rr.AWAY}").exists()) == ((rr.GAVE_WAY, True), (None, False))[n], (n, end)
        assert hours.read_text().startswith(text + "# road ")
    assert end["why"].startswith("git clone") and not (runs / "0/work").exists()


@case()
def wish(w):
    """a drop typed while a tick works keeps that tick from landing, or takes the lines out before it ends"""
    w.switch(beside_auto=True, push_bench=False)
    w.tick()

    def while_it_works():
        with open(w.top / rr.STATES_REL / ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            on = json.loads((w.top / SWITCH).read_text())["push_bench"]
            assert ("another tick runs: it puts no line" if on else "NOT taken out") in w.road("drop", NAME, "--why", "it answers nonsense", rc=0 if on else 1)
    while_it_works()
    os.environ.update(w.env)
    road = rr.Road(str(w.top))
    road.fetch()
    try:
        road.land(road.releases()[0], "a person")
    except rr.Waits as e:
        assert "a person takes it out" in str(e)
    else:
        raise AssertionError("it landed")
    w.switch(push_bench=True)
    said = w.tick()
    assert "a person took it out" in said and w.beside() == 0 and w.state["closed"] == "taken out: it answers nonsense" and not (w.folder / rr.WISH).exists(), said
    w.road("retry", NAME)
    w.tick()
    assert w.beside() == 3
    while_it_works()
    # not in hours without a push: it stays asked for
    w.paths(no_push=[quiet_hours()])
    assert "a person takes it out: held: nothing is pushed" in w.tick() and w.beside() == 3 and (w.folder / rr.WISH).exists()
    w.paths()
    w.tick()
    assert w.beside() == 0 and w.state["closed"] == "taken out: it answers nonsense"


@case()
def long_checks(w):
    """checks that take longer than one tick go on there, named, and the next tick has their end; a drop does not wait behind them"""
    import version_trigger as vt
    limits = getattr(vt, "STEP_LIMITS", None)       # one step that hangs in every tree: how often it runs, one after another, and how long
    assert rr.HOST_LIMIT_S > (4 * limits.wall if limits else (3 * (1 + vt.AGAIN) + 1) * vt.STEP_TIMEOUT)
    text = w.on_main(rr.WORKFLOW)
    here = text.index("      - ", text.index("    steps:\n"))
    w.push({rr.WORKFLOW: text[:here] + f"      - run: |\n          : it waits\n          for i in $(seq 3000); do [ ! -e {w.temp}/go ] || exit 0; sleep 0.2; done; exit 1\n" + text[here:]})
    w.switch(beside_auto=True)
    os.environ.update(w.env)
    with mock.patch.object(rr, "TICK_S", 1):
        for _ in range(100):
            assert rr.main(["--root", str(w.top), "tick"]) == 0
            if "at work: base: : it waits" in w.state["next"]:
                break
    assert "the checks go on on this computer, at work: base: : it waits" in w.state["next"] and w.state["person"] is None and not w.state.get("stop"), w.state
    # a night's records come onto main between two ticks: the same checks go on, and the time they have taken counts
    begun = w.state["run"]
    for n in range(2):
        w.push({f"results/raw/{n}/SESSION.json": "{}"}, "A night's records")
        with mock.patch.object(rr, "TICK_S", 1):
            assert rr.main(["--root", str(w.top), "tick"]) == 0
        assert w.runs() == 1 and w.state["run"] == begun and begun["main"] != w.tip, (w.state["run"], begun)
    with mock.patch.object(rr, "HOST_LIMIT_S", 0):
        assert rr.main(["--root", str(w.top), "tick"]) == 1
    assert "no end of the preparation on this computer after 0 h, at work: base: : it waits" in w.ledger()[-1]["reason"]
    look = rr.Here.look

    # another release on its way does not wait behind them: the tick ends soon, and the next one begins with that release's step
    def ticked(state, looks):
        def seen(self, run):
            looks.append(run)
            put(w.top / "logs/releases/llama.cpp-b9", "STATE.json", dict(schema=1, runtime="llama.cpp", version="b9", **state))
            assert len(looks) < 9, "it still waits"
            return look(self, run)
        try:
            with mock.patch.object(rr, "OTHERS_S", 0), mock.patch.object(rr.Here, "look", seen):
                return rr.main(["--root", str(w.top), "tick"]), w.state["next"], len(looks)
        finally:
            shutil.rmtree(w.top / "logs/releases/llama.cpp-b9")
    code, said, looks = ticked(dict(steps={}, stop=dict(why="held", count=1, person=False)), [])
    assert code == 0 and "the checks go on on this computer" in said and looks < 9 and w.runs() == 1, (code, said, looks)
    for state in (dict(steps={}, closed="b10 is out"), dict(steps=dict(landed=dict(at=time.strftime("%F %T"))))):      # these want nothing of the next tick
        code, said, looks = ticked(state, [])
        assert code == 1 and "it still waits" in w.state["stop"]["why"], (state, code, said, looks)

    # a drop that is typed while the tick waits ends the wait, not the checks
    def typed(self, run):
        if not (w.folder / rr.WISH).exists():
            put(w.folder, rr.WISH, dict(why="it answers nonsense", platform=None))
        return look(self, run)
    with mock.patch.object(rr, "TICK_S", 60), mock.patch.object(rr.Here, "look", typed):
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    said = w.ledger()[-1]["reason"]
    assert "the preparation goes on on this computer; first a person takes a release out" in said and "a person took it out" in said, said
    assert w.state["closed"] == "taken out: it answers nonsense" and w.runs() == 1 and "END" not in os.listdir(next((w.temp / "here/runs").iterdir()))
    w.road("retry", NAME)
    with mock.patch.object(rr, "TICK_S", 1):
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    base = w.tip
    w.push({"results/raw/2/SESSION.json": "{}"}, "A night's records")
    (w.temp / "go").write_text("")
    w.tick()
    assert w.beside() == 3 and read(w.folder / "request/REQUEST.json")["base"] == base and "main" not in w.state["run"], w.state["run"]


@case()
def long_checks_again(w):
    """checks that run again because main has changed go on over more than one tick too, and what they say is taken"""
    text, wait = w.on_main(rr.WORKFLOW), f"      - run: |\n          : it waits\n          for i in $(seq 3000); do [ ! -e {w.temp}/wait ] && exit 0; sleep 0.2; done; exit 1\n"
    here = text.index("      - ", text.index("    steps:\n"))
    w.push({rr.WORKFLOW: text[:here] + wait + text[here:]})
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    assert "prepared" in w.state["steps"] and w.beside() == 0
    (w.temp / "wait").write_text("")
    w.switch(push_bench=True)
    changed = w.push({"docs/other.md": "x"}, "Something else")
    os.environ.update(w.env)
    for n in range(3):
        with mock.patch.object(rr, "TICK_S", 1):
            assert rr.main(["--root", str(w.top), "tick"]) == 0
        assert w.runs() == 2 and w.state["run"]["main"] == changed and w.beside() == 0, w.state["run"]
        w.push({f"results/raw/{n}/SESSION.json": "{}"}, "A night's records")
    (w.temp / "wait").unlink()
    w.tick()
    assert w.beside() == 3 and w.runs() == 2 and w.state["checked"]["base"] == changed, w.state


def two_lengths(w, version):
    """A long check and a short one that is red with VERSION's lines once `broken` is on main; how often the long one ran, and
    what makes it the long one in the request that is there."""
    ran = w.temp / "ran"
    w.push({rr.WORKFLOW: WORKFLOW + f"""      - name: the long one
        run: echo run >> {ran}
      - name: the short one
        run: |
          test ! -e broken || ! grep -q "beside={version}" matrices/android.cells
"""})

    def by_length(seconds=100):
        request = read(w.folder / "request/REQUEST.json")
        for tree in request["checks"].values():
            tree["took"] = [[step, seconds if step.startswith("echo run") else 1, 1] for step, *_ in tree["took"]]
        put(w.folder, "request/REQUEST.json", request)
    return lambda: ran.read_text().count("run"), by_length


@case()
def short_first(w):
    """what each check took for the last release goes with the next one's preparation: red in a short one, it does not begin the long ones"""
    ran, by_length = two_lengths(w, NEXT)
    w.switch(beside_auto=True)
    w.tick()
    assert w.beside() == 3 and ran() == 3 and not (w.folder / "inputs/last.json").exists()
    by_length()
    w.push({"broken": ""})
    next_out(w)
    assert "the checks speak against the new lines" in w.tick(1)
    later = w.folder.with_name(f"litert-lm-{NEXT}")
    assert read(later / "inputs/last.json") == read(w.folder / "request/REQUEST.json")
    checks = read(later / "request/REQUEST.json")["checks"]
    assert checks["beside"]["new_failures"] == [f'test ! -e broken || ! grep -q "beside={NEXT}" matrices/android.cells'], checks
    # the lines did not begin the long one; the pin moved did, and so did main beside it
    assert ran() == 5 and not any(step.startswith("echo run") for step, *_ in checks["beside"]["took"]), (ran(), checks)
    assert not [name for name in os.listdir(later / "request") if name.startswith("last")]       # and the older one is no part of it
    # a damaged one costs the lengths alone
    (w.folder / "request/REQUEST.json").write_text("{")
    (later / "request/REQUEST.json").write_text("[]")
    assert rr.Road(str(w.top)).last_checked() is None


@case()
def long_ones_once(w):
    """a long check that passed with the lines does not run again on a main that moves, however often; GitHub's run of it counts then"""
    ran, by_length = two_lengths(w, NEW)
    w.switch(beside_auto=True, push_bench=False)
    w.tick()
    first, whole = w.tip, read(w.folder / "request/REQUEST.json")["checks"]["beside"]
    assert ran() == 3 and not w.beside()
    by_length(300)
    w.push({"docs/notes.md": "words\n"})
    w.switch(push_bench=True)
    run = on_github(w)
    os.environ.update(w.env)
    road, moved = rr.Road(str(w.top)), []
    push = road.dp.push

    def late(*args, **kw):          # main moves once more between the checks and the push
        if not moved:
            moved.append(w.push({"docs/notes.md": "other words\n"}))
        return push(*args, **kw)
    with mock.patch.object(road.dp, "push", late):
        road.tick()
    said, checked, words = w.state["pushes"][-1]["words"], w.state["checked"], git(w.origin, "show", "-s", "--format=%B", "main")
    assert ran() == 3 and w.beside() == 3 and git(w.origin, "rev-parse", "main^") == moved[0] == checked["base"] and w.runs() == 3, (ran(), said)
    assert [checked["beside"][key] for key in ("passed", "failed", "total")] == [whole[key] for key in ("passed", "failed", "total")], checked
    assert checked["earlier"]["on"] == first and checked["earlier"]["checks"] == 1 and "left_out" not in checked["beside"], checked
    assert f"{whole['passed']} of {whole['total']} checks passed (1 of the longer ones on {first[:9]}, before main moved)" in said, said
    assert "\nSome of the longer ones ran on an earlier commit." in words and first[:9] not in words, words
    # red with the lines on GitHub alone, twice: they go out, as for a check that could not run where the others ran
    commit = w.tip
    run(moved[0], ("linux", "success", ()))
    run(commit, ("linux", "failure", ["the long one"]))
    said = w.tick()
    assert "is red, so GitHub runs the failed jobs once more: linux: the long one" in said and w.beside() == 3, said
    run(commit, ("linux", "failure", ["the long one"]), attempt=2)
    assert "is red, twice: linux: the long one" in w.tick() and w.beside() == 0


@case()
def long_ones_again(w):
    """when a check spoke against the lines, all of them run again on the next main, the long ones too"""
    ran, by_length = two_lengths(w, NEW)
    w.push({"broken": ""})
    w.switch(beside_auto=True)
    assert "the checks speak against the new lines" in w.tick(1) and not w.beside()
    before = ran()
    by_length(300)
    git(w.other, "rm", "-q", "broken")
    commit(w.other, "Whole again")
    git(w.other, "push", "-q", "origin", "HEAD:main")
    w.tick()
    assert ran() == before + 2 and w.beside() == 3 and "earlier" not in w.state["checked"], (before, ran(), w.state["checked"])


@case()
def newer_code(w):
    """checks that go on while this checkout gets newer code go on to their end and are read: they do not begin a second time"""
    text, wait = w.on_main(rr.WORKFLOW), f"      - run: |\n          : it waits\n          for i in $(seq 3000); do [ ! -e {w.temp}/wait ] && exit 0; sleep 0.2; done; exit 1\n"
    here = text.index("      - ", text.index("    steps:\n"))
    w.push({rr.WORKFLOW: text[:here] + wait + text[here:]})
    (w.temp / "wait").write_text("")
    w.switch(beside_auto=True)
    os.environ.update(w.env)
    with mock.patch.object(rr, "TICK_S", 1):
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    name, newer = w.state["run"]["name"], w.temp / "release_road.py"
    newer.write_bytes(Path(rr.__file__).read_bytes() + b"# a later commit\n")
    with mock.patch.object(rr, "__file__", str(newer)):
        with mock.patch.object(rr, "TICK_S", 1):
            assert rr.main(["--root", str(w.top), "tick"]) == 0
        assert w.runs() == 1 and w.state["run"]["name"] == name, w.state["run"]
        (w.temp / "wait").unlink()
        assert rr.main(["--root", str(w.top), "tick"]) == 0
    assert w.beside() == 3 and w.runs() == 1, w.ledger()[-1]


@case()
def short_first_again(w):
    """and what they took in a request goes with its checks on a main that moved"""
    ran, by_length = two_lengths(w, NEW)
    w.tick()
    assert ran() == 3
    by_length()
    w.approve()
    w.push({"broken": ""})
    said = w.tick(1)
    assert w.runs() == 2 and ran() == 3 and not w.beside() and "the checks speak against the new lines" in said, (ran(), said)


@case()
def damaged(w):
    """a preparation that was cut short, or that came back damaged, is started again and never used"""
    os.environ.update(w.env)
    bring = rr.Here.bring

    def bent(self, run, to):
        bring(self, run, to)
        with open(os.path.join(to, "beside.patch"), "ab") as fh:
            fh.write(b"\n")

    with mock.patch.object(rr.Here, "bring", bent):
        assert rr.main(["--root", str(w.top), "tick"]) == 1
    assert "the request came back damaged: beside.patch" in w.ledger()[-1]["reason"] and not (w.folder / "request").exists()
    run = next((w.temp / "here/runs").iterdir())
    (run / "END").unlink()
    (run / "pid").write_text("999999999")
    state = w.state
    state["run"]["since"] -= rr.HOST_LIMIT_S - 60
    put(w.folder, "STATE.json", state)
    assert "was cut short" in w.tick(1) and not run.exists()
    assert "waits for a person's word" in w.tick()
    assert datetime.datetime.now().timestamp() - w.state["run"]["since"] < 3600         # the one started again has its whole time


@case()
def loud(w):
    """a version trigger that fails stops the release with its words"""
    w.push({"scripts/version_trigger.py": "raise SystemExit('no such option')\n"})
    said = w.tick(1)
    assert "the preparation failed: " in said and "no such option" in said and "exit 1" in said, said
    kept = w.folder / "preparation.log"
    assert f"all of it: {kept.relative_to(w.top)}" in said and "$ " in kept.read_text() and "no such option" in kept.read_text()
    # tried again by a person, it reads the index of that day
    stamp = w.folder / "inputs/index.json"
    stamp.write_text("{}")
    w.road("retry", NAME)
    w.tick(1)
    assert read(stamp) == vts.index_data()
    with tempfile.TemporaryDirectory() as tmp:
        assert not os.listdir(tmp)


@case()
def iphone():
    """A weekly line leads to a signed app, two mornings, a retried post and a table on main."""
    from types import SimpleNamespace
    import build_summary
    import dashboard_job as job
    import dashboard_post
    import iphone_beside as beside
    import test_build_ios_apps as tools
    import test_iphone_beside as ios

    with contextlib.ExitStack() as stack:
        apps, phone = tools.Apps(), ios.Beside()
        for fixture in (phone, apps):
            stack.callback(fixture.doCleanups)
            fixture.setUp()
        root, tag = apps.root, "v0.22.0"
        apps.both("llama.cpp=b123")
        pin = apps.app(0)
        shelf = beside.iphone_app.Shelf("p", root)
        rel = rr.Release(str(root), "litert-lm", tag)
        put(Path(rel.request_dir), "REQUEST.json", dict(platforms={}, pinned=pin["engines"]["litert-lm"], beside=dict(phones={})))
        put(root, ".gitignore", "/logs/\n/ios/BenchmarkApp/Vendored/\n")
        put(root, "ops/autopilot/switch.json", {})
        put(root, "matrices/anchors.cells", "")
        put(root, "matrices/all.cells", f"android litert-lm example/m short-chat beside={tag}\n")
        schedule = dict(cells="matrices/all.cells", anchors="matrices/anchors.cells", devices={})
        put(root, SCHEDULE, schedule)
        road = rr.Road(str(root))
        first = commit(root, "A release on the weekly list")
        assert road.numbers(rel, first)["want"] == 0
        sheet = Path(rel.request_dir) / "NUMBERS.md"
        before = sheet.read_bytes()
        assert not road.against(rel, first)[0]
        short = "matrices/short.cells"
        put(root, short, f"ios litert-lm {ios.SMALL} short-chat cooldown=0\nios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat\n")
        plan = dict(cells=short, until=phone.args().until, sittings=2)
        dev = dict(platform="iphone", display="Test iPhone", udid=ios.THIS, app=tools.BUNDLE, beside=plan)
        schedule["devices"]["p"] = dev
        put(root, SCHEDULE, schedule)
        main = commit(root, "A short list for the phone")
        git(root, "update-ref", "refs/remotes/origin/main", main)
        road.numbers(rel, main)
        assert not road.against(rel, main)[0] and sheet.read_bytes() == before
        shelf.write(shelf.path, dict(number=pin["number"]))
        assert road.against(rel, main)[0] == [f"Test iPhone has not measured {tag} yet"]
        code, said = apps.main("due")
        assert not code, said
        new = apps.app(1)
        phone.phone(number=pin["number"], apps={a["number"]: dict(stamps=a["stamps"], rates=[rate])
                                                for a, rate in ((pin, 50), (new, 30))})
        logs = root / "logs/dashboard-job"
        logs.mkdir(parents=True)
        args = SimpleNamespace(dry_run=False, no_page_commit=True)
        calls = []

        def run(hold, cmd, **kw):
            def earlier(n, folder):
                for path in folder.glob("device-jsonl/*.json"):
                    record = read(path)
                    t = datetime.datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
                    record["timestamp"] = (t - shift).isoformat()
                    record["outputSample"] = ("On-device AI runs the model on the phone itself. It works offline and gives quick answers "
                                              "without sending your private data to a cloud server.")
                    path.write_text(json.dumps(record))
            a = phone.args(root=root, cells=root / short, new=new["number"], campaign=cmd[-1], runner=phone.spoiled(earlier),
                           wanted=int(cmd[cmd.index("--wanted") + 1]))
            return beside.sit(a, sleep=lambda s: None)

        def post(code, dirs, dry, extra, *, on_start):
            on_start()
            calls.append(dirs)
            assert not dry and not code and "--no-page-commit" in extra
            if len(calls) == 1:
                return
            checked = dashboard_post.check(str(root), dirs, "", str(apps.tmp))
            assert checked["dirs"][0]["verdict"] == "PASS", checked
            facts = dashboard_post.sitting_facts(str(root), dirs, checked["dirs"])
            assert "two launches" in dashboard_post.anchor_text(facts)
            build_summary.build_device(out_dir=str(root / "results/summary"))
            git(root, "add", *dirs, "results/summary")
            git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "Post the session with its summary")

        stack.enter_context(mock.patch.object(build_summary, "ROOT", str(root)))
        stack.enter_context(mock.patch.multiple(job, ROOT=str(root), LOG_DIR=str(logs), NO_POST=False, _LOCKS={".post.lock.p": 1},
                            _AFTER=[], post_sitting=post, run_on_phone=run, hold_acquire=lambda *a, **kw: True, hold_release=lambda h: None,
                            device_lock=lambda k: None, _unlock=lambda k: None, phone_gate_env=lambda *a, **kw: {}, device_env=lambda d: {}))
        for day in (1, 0):
            shift = datetime.timedelta(days=day)
            now = datetime.datetime.now() - shift
            with mock.patch.object(beside, "stamp", return_value=now.isoformat(timespec="seconds")), \
                    mock.patch.object(beside, "clock", return_value=time.time() + 5400):
                result = beside.morning(job, schedule, "p", now.timestamp(), args)
            assert (": not every row has its pair" if day else ": every row has its pair") in result, result
            if day:
                assert job.owed_posts("p")[0]["tries"] == 1
                job.take_owed("p", dev, args)
                job.after_phone()
                assert calls[0] == calls[1] and not job.owed_posts("p")
        assert len(calls) == 3 and not beside.morning(job, schedule, "p")
        tip = git(root, "rev-parse", "HEAD")
        assert len(road.runs_beside(rel, tip, "ios")) == 32
        assert not road.against(rel, tip)[0]
        found = road.numbers(rel, tip)
        assert found["want"] == found["have"] == 1 and found["back"], (found, sheet.read_text())
        assert "## Test iPhone" in sheet.read_text() and "| short-chat | decode |" in sheet.read_text()


def main(half=0):
    """The cases that are named, `all` of them, or without a name every second one: scripts/release_road_2_selftest.py runs the others,
    because together they take longer than one CI job may."""
    names = sys.argv[1:] or [*CASES][half::2]
    if names == ["all"]:
        names = [*CASES]
    if len(names) == 1:
        CASES[names[0]]()
        return 0
    # each in a process and a folder of its own, some at a time
    from concurrent.futures import ThreadPoolExecutor

    def one(name):
        """A case takes its days from the one it began on: red, and midnight has passed meanwhile, it runs once more."""
        while True:
            day = datetime.date.today()
            run = subprocess.run([sys.executable, "-B", __file__, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            if not run.returncode or datetime.date.today() == day:
                return run
    with ThreadPoolExecutor(int(os.environ.get("ROAD_TESTS_AT_ONCE") or min(6, (os.cpu_count() or 2) + 1))) as pool:
        runs = pool.map(one, names)
        failed = []
        for name, run in zip(names, runs):
            if run.returncode:
                failed.append(name)
            print(run.stdout.strip() if run.returncode else next(ln for ln in run.stdout.splitlines() if ln.startswith(("PASS", "SKIP"))), flush=True)
    print(f"FAILED {len(failed)}: {' '.join(failed)}" if failed else f"OK {len(names)} cases")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
