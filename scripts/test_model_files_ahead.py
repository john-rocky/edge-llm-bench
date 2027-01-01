#!/usr/bin/env python3
"""model_files_ahead.py on a made-up Hub and a made-up cache: what is fetched and what is not, the news, the keep list, the
one line in the ledger. The download is a real child process that copies from a folder. No network, no phone, no model."""
import contextlib
import datetime
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measured_files import NAME, NEW, OLD, R1, R2, R3, REPO, ROOT, Cache, mf, sha  # noqa: E402
import model_files_ahead as ahead  # noqa: E402

REAL_CHILD = ahead.CHILD

# stands in for the Hub's library: HUB/<repo with __>/<commit>/<file> -> the cache, as a blob and a link to it
CHILD = """import hashlib, os, sys, time
repo, name, revision, cache, force = sys.argv[1:]
with open(os.environ["FAKE_HUB"] + "/asked", "a") as fh:
    fh.write(f"{name} {revision} {force}\\n")
time.sleep(float(os.environ.get("FAKE_SECONDS", "0")))
source = os.path.join(os.environ["FAKE_HUB"], repo.replace("/", "__"), revision, name)
if not os.path.exists(source):
    sys.exit("404 no such file")
data = open(source, "rb").read()
base = os.path.join(cache, "models--" + repo.replace("/", "--"))
blob = os.path.join(base, "blobs", os.environ.get("FAKE_NAME") or hashlib.sha256(data).hexdigest())
entry = os.path.join(base, "snapshots", revision, name)
for path in (blob, entry):
    os.makedirs(os.path.dirname(path), exist_ok=True)
open(blob, "wb").write(data)
if not os.path.lexists(entry):
    os.symlink(blob, entry)
print(hashlib.sha256(data).hexdigest())
"""
USERS = (("phone", "matrices/a.cells", "litert-lm-gpu", REPO), ("mac", "matrices/b.cells", "litert-lm", REPO))
SMALL_FILE = b'{"words": 1}'
HANGS_S = 30        # seconds: what a test has to cut off lasts longer than a busy computer can need for the cut


def git_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Ahead(Cache):
    def setUp(self):
        super().setUp()
        self.far = self.top / "far"
        self.far.mkdir()
        self.logs = self.top / "logs"
        self.timing = self.top / "timing"
        self.timing.write_text("")
        self.siblings = {}
        self.needed = [ahead.Need(REPO, (NAME,), NAME, None, USERS)]
        schedule = self.top / "schedule.json"
        schedule.write_text(json.dumps({"devices": {
            "phone": {"platform": "android"}, "mac": {"platform": "mac"}, "iphone": {"platform": "iphone"},
            "by-hand": {"platform": "android", "auto": False}}}))
        self.args = ["--schedule", str(schedule)]
        os.environ.update(FAKE_HUB=str(self.far), BENCH_MAC_TIMING_LOCK=str(self.timing))
        self.local = self.top / "local-paths.json"
        for target, name, value in (
                (ahead, "CHILD", CHILD), (ahead, "FREE_FOR_S", 0), (ahead, "POLL_S", 0.05), (ahead, "RETRY_S", 0),
                (ahead, "needs", lambda schedule, devices=None: self.needed), (ahead, "local_files", lambda schedule: {}),
                (ahead.dj, "LOG_DIR", str(self.logs)), (ahead.dj, "register_devices", lambda schedule: None),
                (ahead.dj, "LOCAL_PATHS", str(self.local)), (ahead.prefetch_models, "MIN_FREE", 0)):
            self.enterContext(mock.patch.object(target, name, value))

    def offer(self, revision, data, name=NAME, repo=REPO, main=False):
        """A file of the made-up Hub at a commit."""
        path = self.far / repo.replace("/", "__") / revision / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if main:
            big = types.SimpleNamespace(sha256=sha(data)) if name.endswith(".litertlm") else None
            self.siblings.setdefault(repo, {})[name] = types.SimpleNamespace(
                rfilename=name, size=len(data), lfs=big, blob_id=git_id(data))

    def api(self):
        def info(repo, files_metadata):
            if repo not in self.siblings:
                raise OSError("gated")
            return types.SimpleNamespace(sha=R3, siblings=list(self.siblings[repo].values()))

        def paths(repo, names, expand):
            return [types.SimpleNamespace(last_commit=types.SimpleNamespace(date=datetime.datetime(2026, 12, 16, 3)))]

        def small(repo, name, revision, local_dir, cache_dir):
            path = Path(local_dir) / "x"
            path.write_bytes((self.far / repo.replace("/", "__") / revision / name).read_bytes())
            return str(path)
        return types.SimpleNamespace(model_info=info, get_paths_info=paths, hf_hub_download=small)

    def fire(self, *more):
        """One firing -> (exit code, the words of its line)."""
        before = len(self.lines())
        with contextlib.redirect_stdout(io.StringIO()):
            code = ahead.main([*self.args, *more], api=self.api())
        lines = self.lines()
        self.assertEqual(len(lines), before + 1, "every firing leaves one line")
        row = lines[-1].split("\t")
        self.assertEqual((len(row), row[2], row[6]), (9, "model-files", str(code)))
        return code, row[5]

    def lines(self):
        path = self.logs / "ledger.tsv"
        return path.read_text().splitlines()[1:] if path.exists() else []

    def asked(self):
        path = self.far / "asked"
        return path.read_text().splitlines() if path.exists() else []


class Fetch(Ahead):
    def test_the_measured_file_is_fetched_and_not_the_newest(self):
        self.measure(OLD)
        self.offer(R1, OLD)
        self.offer(R3, NEW, main=True)
        code, words = self.fire()
        self.assertEqual(self.asked(), [f"{NAME} {R1} 0"])
        self.assertEqual(mf.find(REPO, NAME).sha256, sha(OLD))
        self.assertIn("1 of 1 files here", words)
        self.assertIn("fetched 1", words)
        self.assertFalse((self.repo() / "refs").exists())
        self.fire()
        self.assertEqual(len(self.asked()), 1)

    def test_a_file_for_an_iphone_or_a_device_run_by_hand_is_not_fetched(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.needed = [ahead.Need(REPO, (NAME,), NAME, None, (("iphone", "x", "y", "z"), ("by-hand", "x", "y", "z")))]
        self.assertEqual(self.fire(), (0, "0 of 0 files here"))
        self.assertIn(NAME, (self.logs / "model-files-keep.tsv").read_text())

    def test_three_tries_and_named_once(self):
        self.measure(OLD)
        self.offer(R3, OLD, main=True)      # not at the commit the record names
        code, words = self.fire()
        self.assertEqual((code, len(self.asked())), (ahead.PERSON, 3))
        self.assertIn(f"{REPO} {NAME} for mac,phone: 3 tries: the download ended with 1: 404 no such file", words)
        code, words = self.fire()
        self.assertEqual((code, len(self.asked())), (ahead.PERSON, 3))
        self.assertNotIn("404", words)
        self.assertIn("told before: 1", words)
        self.offer(R1, OLD)
        self.assertIn("fetched 1", self.fire("--again")[1])

    def test_a_new_entry_of_the_record_is_tried_again(self):
        self.measure(OLD)
        self.offer(R2, NEW, main=True)
        self.fire()
        self.measure(NEW, revision=R2, since="2026-12-20")
        self.assertIn("fetched 1", self.fire()[1])

    def test_one_that_fails_does_not_hold_the_others(self):
        self.measure(OLD)
        self.measure(NEW + NEW, name="other.litertlm")
        self.offer(R1, NEW + NEW, name="other.litertlm", main=True)
        self.needed.append(ahead.Need(REPO, ("other.litertlm",), "other.litertlm", None, USERS))
        code, words = self.fire()
        self.assertIn("1 of 2 files here", words)
        self.assertEqual(self.asked()[1].split()[0], "other.litertlm")

    def test_other_bytes_than_their_name_says_are_not_taken(self):
        self.measure(OLD)
        self.offer(R1, NEW, main=True)
        with mock.patch.dict(os.environ, {"FAKE_NAME": sha(OLD)}):
            code, words = self.fire()
        self.assertEqual(code, ahead.PERSON)
        self.assertIn(f"what came has sha256 {sha(NEW)[:8]}", words)
        self.assertIsNone(mf.find(REPO, NAME).path)
        self.assertEqual([p.name for p in (self.repo() / "blobs").iterdir()], [sha(OLD) + ".other-bytes"])

    def test_a_cut_copy_is_fetched_whole(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.put(R1, OLD)
        (self.repo() / "blobs" / sha(OLD)).write_bytes(OLD[:4])
        self.fire()
        self.assertEqual(self.asked(), [f"{NAME} {R1} 1"])


class Room(Ahead):
    def disk(self, free):
        return mock.patch.object(ahead.shutil, "disk_usage", lambda path: types.SimpleNamespace(free=free))

    def test_the_room_the_computer_keeps(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        with mock.patch.object(ahead.prefetch_models, "MIN_FREE", 1000):
            with self.disk(1000 + len(OLD) - 1):
                code, words = self.fire()
                self.assertEqual((code, self.asked()), (ahead.PERSON, []))
                self.assertIn("less than the 1e-06 GB its disk keeps", words)
                code, words = self.fire()
                self.assertEqual(code, ahead.PERSON)
                self.assertIn("told before: 1", words)
                self.assertNotIn("less than", words)
                self.assertEqual(ahead.load_state()["tries"], {})    # not one of the file's tries
            with self.disk(1000 + len(OLD)):
                self.assertEqual((self.fire()[0], self.asked()), (ahead.PERSON, []))
            with self.disk(1000 + 2 * len(OLD)):
                self.assertIn("fetched 1", self.fire()[1])

    def test_a_volume_s_own_number(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.local.write_text(json.dumps({"volume_floors_gb": {str(self.top): 5, "/": 1}}))
        with self.disk(4_000_000_000):
            self.assertIn("keeps", self.fire()[1])
        self.assertEqual(self.asked(), [])
        self.local.write_text(json.dumps({"volume_floors_gb": {str(self.top) + "-else": 5, "/": 1}}))
        with self.disk(4_000_000_000):
            self.assertIn("fetched 1", self.fire()[1])

    def test_a_smaller_file_still_comes(self):
        self.measure(OLD)
        self.measure(OLD * 100, name="big.litertlm")
        self.offer(R1, OLD, main=True)
        self.offer(R1, OLD * 100, name="big.litertlm", main=True)
        self.needed.append(ahead.Need(REPO, ("big.litertlm",), "big.litertlm", None, USERS))
        with self.disk(len(OLD) * 50):
            self.fire()
        self.assertEqual([line.split()[0] for line in self.asked()], [NAME])

    def test_a_repo_on_a_disk_that_is_not_mounted(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.repo().mkdir(parents=True)
        (self.repo() / "blobs").symlink_to("/Volumes/no-such-disk/blobs")
        code, words = self.fire()
        self.assertIn("not mounted", words)
        self.assertEqual(self.asked(), [])


    def test_a_file_whose_disk_is_away_is_not_fetched_a_second_time(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.link(R1, Path("/Volumes/no-such-disk/blobs") / sha(OLD))
        code, words = self.fire()
        self.assertEqual(self.asked(), [])
        self.assertIn("a disk that is not mounted", words)
        self.assertEqual(ahead.load_state()["tries"], {})


class Pause(Ahead):
    def setUp(self):
        super().setUp()
        self.measure(OLD)
        self.offer(R1, OLD, main=True)

    def test_nothing_starts_beside_a_measurement(self):
        self.timing.write_text("a timing run\n")
        with mock.patch.object(ahead, "deadline", lambda text, now: time.time() + 0.4):
            code, words = self.fire("--until", "17:30")
        self.assertEqual((code, self.asked()), (ahead.BUSY, []))
        self.assertIn("1 still to fetch", words)
        self.assertEqual(ahead.load_state()["tries"], {})
        self.timing.write_text("")
        self.assertIn("fetched 1", self.fire()[1])

    def test_a_download_ends_when_a_measurement_begins_and_goes_on_after_it(self):
        os.environ["FAKE_SECONDS"] = str(HANGS_S)

        def measurement():
            while not self.asked():
                time.sleep(0.01)
            self.timing.write_text("a timing run\n")
            time.sleep(0.6)
            os.environ["FAKE_SECONDS"] = "0"
            self.arrived = mf.find(REPO, NAME).path
            self.timing.write_text("")

        other = threading.Thread(target=measurement)
        other.start()
        code, words = self.fire()
        other.join()
        self.assertIsNone(self.arrived)
        self.assertEqual(len(self.asked()), 2)
        self.assertIn("fetched 1", words)
        self.assertEqual(ahead.load_state()["tries"], {})

    def test_a_line_whose_process_is_gone_holds_nothing_up(self):
        child = subprocess.Popen([sys.executable, "-c", ""])
        child.wait()
        self.timing.write_text(f"a timing run pid {child.pid} since this morning\n")
        self.assertIn("fetched 1", self.fire()[1])

    def test_quiet_for_a_while_before_a_start(self):
        self.enterContext(mock.patch.object(ahead, "FREE_FOR_S", 0.3))
        begun = time.time()
        ahead.wait_quiet(None)
        self.assertGreaterEqual(time.time() - begun, 0.3)

    def test_a_computer_whose_measurements_cannot_be_seen(self):
        os.environ.pop("BENCH_MAC_TIMING_LOCK")
        code, words = self.fire()
        self.assertEqual((code, self.asked()), (ahead.PERSON, []))
        self.assertIn("mac_timing_lock", words)
        self.assertIn("fetched 1", self.fire("--no-timing-here")[1])

    def test_the_end_of_the_window(self):
        noon = datetime.datetime(2026, 12, 23, 12)
        self.assertEqual(ahead.deadline("17:30", noon), datetime.datetime(2026, 12, 23, 17, 30).timestamp())
        self.assertEqual(ahead.deadline("11:30", noon), datetime.datetime(2026, 12, 24, 11, 30).timestamp())


class News(Ahead):
    def proposed(self):
        return json.loads((self.logs / "model-files-proposed.json").read_text())["files"]

    def test_a_file_replaced_on_the_hub(self):
        self.measure(OLD)
        self.put(R1, OLD)
        self.offer(R3, NEW, main=True)
        record = self.record.read_text()
        code, words = self.fire()
        self.assertEqual(code, ahead.PERSON)
        self.assertIn(f"{REPO} {NAME}: {sha(OLD)[:8]} is {sha(NEW)[:8]} on the Hub now, since 2026-12-16; 2 rows, mac,phone; "
                      "the old one stays measured", words)
        line, = self.proposed()
        self.assertEqual({k: line[k] for k in ("repo", "file", "sha256", "bytes", "revision", "replaces", "changed_on_hub")},
                         {"repo": REPO, "file": NAME, "sha256": sha(NEW), "bytes": len(NEW), "revision": R3,
                          "replaces": sha(OLD), "changed_on_hub": "2026-12-16"})
        self.assertEqual((self.record.read_text(), self.asked()), (record, []))
        code, words = self.fire()
        self.assertEqual(code, 0)
        self.assertIn("changed on the Hub, told before: 1", words)
        self.offer(R3, OLD, main=True)
        self.assertEqual(self.fire()[1], "1 of 1 files here")
        self.assertEqual(self.proposed(), [])

    def test_change_notice_distinguishes_apple_apps(self):
        self.measure(OLD)
        self.put(R1, OLD)
        self.offer(R3, NEW, main=True)
        self.assertIn("Apple apps can follow main", self.fire()[1])

    def test_a_commit_that_leaves_the_file_as_it_is_is_no_news(self):
        self.measure(OLD)
        self.put(R1, OLD)
        self.offer(R3, OLD, main=True)
        self.assertEqual(self.fire(), (0, "1 of 1 files here"))

    def test_a_small_file_by_its_git_id(self):
        self.needed = [ahead.Need(REPO, ("*.json",), "config.json", None, USERS)]
        self.measure(SMALL_FILE, name="config.json", git_id=git_id(SMALL_FILE))
        self.offer(R1, SMALL_FILE, name="config.json")
        self.offer(R3, SMALL_FILE, name="config.json", main=True)
        self.assertNotIn("changed", self.fire()[1])
        self.offer(R3, b"{}", name="config.json", main=True)
        self.assertIn("changed on the Hub", self.fire()[1])
        line, = self.proposed()
        self.assertEqual((line["sha256"], line["git_id"]), (sha(b"{}"), git_id(b"{}")))

    def test_a_file_gone_and_a_repo_that_does_not_answer(self):
        self.measure(OLD)
        self.put(R1, OLD)
        self.siblings[REPO] = {}
        self.assertIn(f"{sha(OLD)[:8]} is gone from the Hub", self.fire()[1])
        del self.siblings[REPO]
        self.offer(R3, NEW, repo="org/other", main=True)
        self.measure(NEW, repo="org/other")
        self.put(R1, NEW, repo="org/other")
        self.needed.append(ahead.Need("org/other", (NAME,), NAME, None, USERS))
        self.assertEqual(self.fire(), (ahead.PERSON, f"2 of 2 files here; not asked: {REPO} (OSError)"))

    def test_a_day_without_a_network(self):
        self.measure(OLD)
        self.offer(R3, NEW, main=True)
        self.fire()
        proposed = self.proposed()
        self.siblings.clear()
        before = len(self.asked())
        code, words = self.fire("--again")
        self.assertEqual((code, len(self.asked()) - before), (ahead.BUSY, 0))
        self.assertIn("the Hub did not answer", words)
        self.assertEqual(self.proposed(), proposed)

    def test_a_file_that_came_to_an_mlx_folder(self):
        self.needed = [ahead.Need(REPO, ahead.prefetch_models.MLX_PATTERNS, "config.json", None, USERS)]
        for name, data in (("config.json", b"{}"), ("model.safetensors", b"weights")):
            self.measure(data, name=name, git_id=git_id(data))
            self.put(R1, data, name=name)
            self.offer(R3, data, name=name, main=True)
        self.offer(R3, b"readme", name="README.md", main=True)
        self.assertEqual(self.fire(), (0, "2 of 2 files here"))
        self.offer(R3, b"template", name="chat_template.jinja", main=True)
        code, words = self.fire()
        self.assertEqual(code, ahead.PERSON)
        self.assertIn("chat_template.jinja: on a list and not in models/measured-files.json", words)
        self.assertEqual([p["file"] for p in self.proposed()], ["chat_template.jinja"])

    def test_a_row_with_no_line_in_the_record(self):
        self.offer(R3, NEW, main=True)
        code, words = self.fire()
        self.assertEqual((code, self.asked()), (ahead.PERSON, []))
        self.assertIn("on a list and not in models/measured-files.json", words)
        line, = self.proposed()
        self.assertEqual((line["sha256"], line["replaces"]), (sha(NEW), None))

    def test_a_row_that_names_its_commit_is_not_compared(self):
        self.needed = [ahead.Need(REPO, (NAME,), NAME, R1, USERS)]
        self.measure(OLD)
        self.put(R1, OLD)
        self.offer(R3, NEW, main=True)
        self.assertEqual(self.fire(), (0, "1 of 1 files here"))


class Keep(Ahead):
    def rows(self):
        text = (self.logs / "model-files-keep.tsv").read_text().splitlines()
        self.assertTrue(text[0].startswith("#") and text[1].startswith("#"))
        names = text[2].split("\t")
        return [dict(zip(names, line.split("\t"))) for line in text[3:]]

    def busy(self):
        """A firing that writes the list and fetches nothing."""
        self.timing.write_text("a timing run")
        with mock.patch.object(ahead, "deadline", lambda text, now: time.time()):
            self.fire("--until", "17:30")

    def test_the_paths_of_what_the_lists_need(self):
        self.measure(OLD)
        entry = self.put(R1, OLD)
        self.offer(R3, OLD, main=True)
        self.fire()
        row, = self.rows()
        until = str(datetime.date.today() + datetime.timedelta(days=14))
        self.assertEqual((row["path"], row["bytes_path"], row["bytes"], row["sha256"], row["devices"], row["until"]),
                         (str(entry), os.path.realpath(entry), str(len(OLD)), sha(OLD), "mac,phone", until))

    def test_what_was_fetched_is_on_it(self):
        self.measure(OLD)
        self.offer(R1, OLD, main=True)
        self.fire()
        self.assertEqual(self.rows()[0]["path"], str(self.repo() / "snapshots" / R1 / NAME))

    def test_another_version_is_not_kept_and_an_unmounted_one_is(self):
        self.measure(OLD)
        self.put(R1, NEW)
        self.busy()
        self.assertEqual(self.rows()[0]["path"], "-")
        (self.repo() / "snapshots" / R1 / NAME).unlink()
        self.link(R1, Path("/Volumes/no-such-disk/blobs") / sha(OLD))
        self.busy()
        self.assertEqual(self.rows()[0]["bytes_path"], f"/Volumes/no-such-disk/blobs/{sha(OLD)}")

    def test_a_file_built_here(self):
        own = self.top / "own.pte"
        own.write_bytes(b"built here")
        self.needed = []
        with mock.patch.object(ahead, "local_files", lambda schedule: {str(own): {USERS[0]}}):
            self.fire()
        self.assertEqual([(r["path"], r["bytes"], r["devices"]) for r in self.rows()], [(str(own), "10", "phone")])


class Firing(Ahead):
    def test_a_second_firing_beside_the_first(self):
        self.measure(OLD)
        with mock.patch.object(ahead.dj, "_try_lock", lambda name: "4711"):
            self.assertEqual(self.fire(), (ahead.BUSY, "another firing of this step runs (pid 4711)"))

    def test_a_failure_of_the_step_itself(self):
        with mock.patch.object(ahead, "files_of", side_effect=KeyError("odd")):
            code, words = self.fire()
        self.assertEqual(code, ahead.PERSON)
        self.assertIn("the step itself failed: KeyError", words)
        self.assertIsNone(ahead.dj._try_lock(".job.lock.model-files"))
        ahead.dj._unlock(".job.lock.model-files")

    def test_a_dry_run_writes_nothing(self):
        self.measure(OLD)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(ahead.main([*self.args, "--dry-run"]), 0)
        self.assertIn(f"{REPO} {NAME}", said.getvalue())
        self.assertFalse(self.logs.exists())

    def test_nothing_is_deleted(self):
        self.measure(NEW)
        self.offer(R1, NEW, main=True)
        self.put(R2, OLD, main=True)
        self.put(R2, b"else", name="other")
        before = {str(p) for p in self.hub.rglob("*")}
        self.fire()
        self.assertLessEqual(before, {str(p) for p in self.hub.rglob("*")})


class Check(Ahead):
    def check(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            return ahead.main([*self.args, "check"]), said.getvalue()

    def test_a_list_and_its_record(self):
        self.record.write_text(json.dumps({"files": []}))
        code, said = self.check()
        self.assertEqual(code, 1)
        self.assertIn(f"no content on record: {REPO} {NAME} (matrices/a.cells, mac,phone)", said)
        self.measure(OLD)
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.lines(), [])

    def test_the_faults_of_a_record(self):
        self.measure(OLD)
        for line, words in (({"since": "2026-12-01"}, "two lines of one date"), ({"since": "soon"}, "not a date"),
                            ({"since": "2026-12-02", "sha256": "a" * 40}, "is no sha256"),
                            ({"since": "2026-12-03", "revision": ""}, "no revision")):
            before = self.record.read_text()
            self.measure(NEW, **{"since": "2026-12-05", **line})
            code, said = self.check()
            self.assertEqual(code, 1, words)
            self.assertIn(words, said)
            self.record.write_text(before)

    def test_mlx_weights_must_be_on_record_too(self):
        self.needed = [ahead.Need(REPO, ahead.prefetch_models.MLX_PATTERNS, "config.json", None, USERS)]
        self.measure(b"{}", name="config.json")
        self.assertEqual(self.check()[0], 1)
        self.measure(b"weights", name="model.safetensors")
        self.assertEqual(self.check()[0], 0)


class Record(Ahead):
    FOLDER = {"config.json": b"{}", "model.safetensors": b"weights", "tokenizer.json": b"words", "README.md": b"readme"}

    def setUp(self):
        super().setUp()
        self.record.write_text('{\n "_about": "the pins",\n "files": [\n\n ]\n}\n')
        self.files = []
        self.follow(NAME, sha(OLD), len(OLD))
        self.hub_asked = self.enterContext(mock.patch.object(ahead.model_bits, "hub_files", side_effect=OSError("no answer")))
        self.enterContext(mock.patch.object(ahead.model_bits, "open_hub", lambda url: io.BytesIO(self.FOLDER[url.rsplit("/", 1)[1]])))

    def follow(self, file, content, size, repo=REPO):
        self.files.append({"repo": repo, "file": file, "revision": R1, "sha256": content, "shards": 1, "bytes": size})
        self.tracked.write_text(json.dumps({"models": [{"files": self.files}]}))

    def folder(self, content=None, repo="maker/Folder-MLX"):
        """A followed MLX folder; the Hub gives a sha256 for its large file alone."""
        self.needed.append(ahead.Need(repo, ahead.prefetch_models.MLX_PATTERNS, "config.json", None, USERS))
        shas = {name: sha(data) for name, data in self.FOLDER.items() if name != "README.md"}
        self.follow("", content or ahead.model_bits.content_key(shas), 7, repo)
        self.hub_asked.side_effect = lambda repo, revision: (revision, {
            name: {"size": len(data), "sha256": sha(data) if name.endswith(".safetensors") else None} for name, data in self.FOLDER.items()})
        return repo

    def fill(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            return ahead.main([*self.args, "record"]), said.getvalue()

    def entries(self):
        return json.loads(self.record.read_text())["files"]

    def test_a_file_in_one_piece_needs_no_question_to_the_hub(self):
        self.assertEqual(self.fill(), (0, f"models/measured-files.json: 1 lines for {REPO}\n"))
        line, = self.entries()
        self.assertEqual((line["repo"], line["file"], line["sha256"], line["bytes"], line["revision"]), (REPO, NAME, sha(OLD), len(OLD), R1))
        self.hub_asked.assert_not_called()
        before = self.record.read_bytes()
        self.assertEqual(self.fill(), (0, ""))
        self.assertEqual(self.record.read_bytes(), before)

    def test_a_folder_gets_every_file_that_the_lists_fetch(self):
        repo = self.folder()
        self.assertEqual(self.fill()[0], 0)
        lines = {e["file"]: e for e in self.entries() if e["repo"] == repo}
        self.assertEqual({name: e["sha256"] for name, e in lines.items()},
                         {name: sha(data) for name, data in self.FOLDER.items() if name != "README.md"})
        self.assertEqual(lines["config.json"]["git_id"], git_id(b"{}"))
        self.assertNotIn("git_id", lines["model.safetensors"])

    def test_a_folder_with_other_files_than_the_followed_ones(self):
        repo = self.folder(content=sha(b"another"))
        code, said = self.fill()
        self.assertEqual(code, 1)
        self.assertIn(f"no line written for {repo} config.json: the files at {R1} are not the ones", said)
        self.assertEqual([e["repo"] for e in self.entries()], [REPO], "the other need gets its line")

    def test_what_has_no_line_is_named(self):
        self.folder()
        self.hub_asked.side_effect = OSError("no answer")
        self.needed.append(ahead.Need("maker/Unknown", ("x.gguf",), "x.gguf", None, USERS))
        code, said = self.fill()
        self.assertEqual((code, [e["repo"] for e in self.entries()]), (1, [REPO]))
        for words in ("maker/Folder-MLX config.json: no answer", "maker/Unknown x.gguf: models/tracked-models.json follows no such file",
                      "no content on record: maker/Unknown x.gguf"):
            self.assertIn(words, said)

    def test_a_folder_with_one_line_of_another_content_gets_no_line(self):
        repo = self.folder()
        self.measure(b"another config", name="config.json", repo=repo, since="2026-12-01")
        code, said = self.fill()
        self.assertEqual(code, 1)
        self.assertIn("config.json is on record with another content since 2026-12-01", said)
        self.assertEqual([(e["file"], e["sha256"]) for e in self.entries() if e["repo"] == repo], [("config.json", sha(b"another config"))])

    def test_the_missing_lines_of_a_folder_join_the_ones_that_are_there(self):
        repo = self.folder()
        self.measure(self.FOLDER["config.json"], name="config.json", repo=repo, since="2026-12-01")
        self.assertEqual(self.fill()[0], 0)
        self.assertEqual(sorted((e["file"], e["since"] == "2026-12-01") for e in self.entries() if e["repo"] == repo),
                         [("config.json", True), ("model.safetensors", False), ("tokenizer.json", False)])

    def test_two_commits_of_one_folder(self):
        repo = self.folder()
        first = self.needed.pop()
        self.files[-1].update(revision=R2)
        self.follow("", self.files[-1]["sha256"], 7, repo)      # the same files at R1 and at R2
        self.needed += [first._replace(revision=R1), first._replace(revision=R2)]
        code, said = self.fill()
        self.assertEqual(code, 1, "two lines of one date would leave open which is measured")
        self.assertIn("is on record at another commit", said)
        self.assertEqual({e["revision"] for e in self.entries() if e["repo"] == repo}, {R1})
        self.assertEqual(ahead.record_faults(str(self.record)), [])

    def test_a_row_at_another_commit_does_not_say_what_the_others_measure(self):
        repo, older = self.folder(), {**self.FOLDER, "config.json": b"[]"}
        self.needed.insert(0, self.needed[-1]._replace(revision=R2))      # the list names the row at the older commit first
        self.follow("", ahead.model_bits.content_key({name: sha(data) for name, data in older.items() if name != "README.md"}), 7, repo)
        self.files[-1].update(revision=R2)
        self.tracked.write_text(json.dumps({"models": [{"files": self.files}]}))
        with mock.patch.object(ahead.model_bits, "open_hub", lambda url: io.BytesIO((older if R2 in url else self.FOLDER)[url.rsplit("/", 1)[1]])):
            code, said = self.fill()
        self.assertEqual(code, 1)
        self.assertEqual({e["revision"] for e in self.entries() if e["repo"] == repo}, {R1})
        self.assertIn("config.json is on record with another content", said)

    def test_an_empty_file_of_a_folder(self):
        repo = self.folder()
        with mock.patch.dict(self.FOLDER, {"notes.json": b""}):
            code, said = self.fill()
        self.assertEqual((code, [e["repo"] for e in self.entries()]), (1, [REPO]))
        self.assertIn(f"no line written for {repo} config.json: notes.json is empty", said)

    def test_an_answer_that_breaks_off(self):
        repo = self.folder()
        with mock.patch.object(ahead.model_bits, "open_hub", side_effect=http.client.IncompleteRead(b"")):
            code, said = self.fill()
        self.assertEqual((code, [e["repo"] for e in self.entries()]), (1, [REPO]))
        self.assertIn(f"no line written for {repo} config.json: IncompleteRead", said)

    def test_an_answer_that_is_too_short(self):
        repo = self.folder()
        with mock.patch.object(ahead.model_bits, "open_hub", lambda url: io.BytesIO(b"{")):
            code, said = self.fill()
        self.assertEqual((code, [e["repo"] for e in self.entries()]), (1, [REPO]))
        self.assertIn(f"no line written for {repo} config.json: config.json came with 1 bytes of its 2", said)

    def test_a_folder_that_lost_a_file_since_its_line_was_written(self):
        repo = self.folder()
        self.measure(b"old words", name="tokenizer.model", repo=repo, since="2026-12-01")
        code, said = self.fill()
        self.assertEqual((code, [e["file"] for e in self.entries() if e["repo"] == repo]), (1, ["tokenizer.model"]))
        self.assertIn("tokenizer.model: on record, and not among the files at", said)

    def test_a_trial_writes_nothing(self):
        before = self.record.read_bytes()
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(ahead.main([*self.args, "record", "--dry-run"]), 1)
        self.assertIn(f"1 lines to write for {REPO}", said.getvalue())
        self.assertEqual(self.record.read_bytes(), before)

    def meanwhile(self, data, name, since):
        """Somebody else adds a line to the record while this command asks the Hub."""
        answer, left = self.hub_asked.side_effect, [1]

        def asked(repo, revision):
            if left:
                left.pop()
                self.measure(data, name=name, repo=repo, since=since)
            return answer(repo, revision)
        self.hub_asked.side_effect = asked

    def test_a_line_of_another_file_that_comes_while_the_hub_is_asked(self):
        repo = self.folder()
        self.meanwhile(b"words of another model", "another.gguf", "2026-12-01")
        code, said = self.fill()
        self.assertEqual(code, 0, said)
        self.assertEqual(sorted(e["file"] for e in self.entries() if e["repo"] == repo),
                         ["another.gguf", "config.json", "model.safetensors", "tokenizer.json"])
        self.assertEqual(self.hub_asked.call_count, 2, "the lines are chosen again")
        self.assertEqual(list(self.record.parent.glob(".*" + self.record.name + "*")), [], "no half-written file is left")

    def another_config(self, since):
        repo = self.folder()
        self.meanwhile(b"another config", "config.json", since)
        code, said = self.fill()
        self.assertEqual(code, 1)
        self.assertIn(f"config.json is on record with another content since {since}", said)
        self.assertEqual([(e["file"], e["sha256"]) for e in self.entries() if e["repo"] == repo], [("config.json", sha(b"another config"))])
        self.assertEqual(ahead.record_faults(str(self.record)), [])

    def test_an_older_line_of_the_same_file_that_comes_while_the_hub_is_asked(self):
        self.another_config("2026-12-01")

    def test_a_line_of_today_of_the_same_file_that_comes_while_the_hub_is_asked(self):
        self.another_config(str(ahead.datetime.datetime.now(ahead.datetime.timezone.utc).date()))

    def test_a_record_with_a_fault_is_not_touched(self):
        self.record.write_text(json.dumps({"files": [{"repo": REPO, "file": "other.litertlm"}]}))
        before = self.record.read_bytes()
        code, said = self.fill()
        self.assertEqual((code, self.record.read_bytes()), (1, before))
        self.assertIn("other.litertlm since None: no sha256", said)


class Safety(Ahead):
    def setUp(self):
        super().setUp()
        self.measure(OLD)
        self.offer(R1, OLD, main=True)

    def test_existing_blob_with_same_size_but_wrong_bytes(self):
        entry = self.put(R1, OLD)
        bad = b"x" * len(OLD)
        entry.write_bytes(bad)
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertEqual(entry.read_bytes(), bad)

    def test_unread_copy_does_not_count_by_size(self):
        self.put(R2, b"x" * len(OLD), blob=self.repo() / "blobs" / "unknown")
        with mock.patch.object(mf, "SMALL", 1):
            self.fire()
        self.assertEqual(self.asked(), [f"{NAME} {R1} 0"])
        self.assertEqual(Path(mf.find(REPO, NAME).path).read_bytes(), OLD)

    def test_cache_entry_written_during_fetch_survives(self):
        blob = self.repo() / "blobs" / sha(OLD)
        with mock.patch.object(ahead, "CHILD", CHILD + f"open({str(blob)!r}, 'wb').write(b'other writer')\n"):
            code, words = self.fire()
        self.assertEqual(blob.read_bytes(), b"other writer")
        self.assertEqual(code, ahead.PERSON)

    def test_bad_fetch_leaves_previous_quarantine_alone(self):
        saved = self.repo() / "blobs" / (sha(OLD) + ".other-bytes")
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"saved")
        self.offer(R1, NEW)
        with mock.patch.dict(os.environ, {"FAKE_NAME": sha(OLD)}):
            self.fire()
        self.assertEqual(saved.read_bytes(), b"saved")

    def test_success_without_a_file_is_failure(self):
        with mock.patch.object(ahead, "CHILD", "print(%r)" % sha(OLD)):
            self.assertEqual(self.fire()[0], ahead.PERSON)

    def test_child_cannot_publish_wrong_size(self):
        self.record.write_text(self.record.read_text().replace('"bytes": %d' % len(OLD), '"bytes": 1'))
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertFalse((self.repo() / "snapshots" / R1 / NAME).exists())

    def test_both_copies_fit_before_start(self):
        with mock.patch.object(ahead.shutil, "disk_usage", return_value=types.SimpleNamespace(free=2 * len(OLD) - 1)):
            self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertFalse(self.asked())

    def test_incomplete_cut_and_existing_link_unchanged(self):
        entry = self.put(R1, OLD)
        entry.write_bytes(b"cut")
        partial = self.repo() / "blobs" / (sha(OLD) + ".incomplete")
        partial.write_bytes(b"part")
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertEqual((entry.read_bytes(), partial.read_bytes()), (b"cut", b"part"))

    def test_main_and_pinned_user_still_get_news(self):
        self.needed.append(self.needed[0]._replace(revision=R1))
        self.offer(R3, NEW, main=True)
        self.assertIn("changed on the Hub", self.fire()[1])

    def test_no_unrecorded_success_when_remote_file_is_gone(self):
        self.record.write_text('{"files":[]}')
        self.siblings[REPO] = {}
        self.assertEqual(self.fire()[0], ahead.PERSON)

    def test_disappearing_timing_setting_cannot_restart_a_transfer(self):
        original = ahead.download
        def interrupted(*args):
            if os.environ.pop("BENCH_MAC_TIMING_LOCK", None):
                raise ahead.Paused
            return original(*args)
        with mock.patch.object(ahead, "download", interrupted):
            self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertFalse(self.asked())

    def test_unreadable_timing_marker(self):
        self.timing.unlink()
        self.timing.mkdir()
        with mock.patch.object(ahead, "deadline", return_value=time.time() + 0.3):
            self.assertNotEqual(self.fire("--until", "17:30")[0], ahead.OK)
        self.assertFalse(self.asked())

    def test_no_start_in_gap_after_short_measurement(self):
        """Two looks at the file find it empty, and a measurement began and ended between them. The quiet time starts over. The clock here moves with each
        sleep alone, however busy the computer is."""
        def waited(until, measured):
            now = [1000.0]
            def sleep(seconds):
                if now[0] <= 1000 + measured < now[0] + seconds:
                    before = self.timing.stat().st_mtime_ns
                    self.timing.write_text("measuring")
                    self.timing.write_text("")
                    os.utime(self.timing, ns=(before + 10**9, before + 10**9))      # a file system can give two quick writes one time
                now[0] += seconds
            clock = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=sleep)
            with mock.patch.multiple(ahead, FREE_FOR_S=25, POLL_S=10, time=clock):
                ahead.wait_quiet(1000 + until)
            return now[0] - 1000
        self.assertEqual(waited(37, measured=99), 30)
        with self.assertRaises(ahead.Paused):
            waited(37, measured=7)
        self.assertEqual(waited(99, measured=7), 40)

    def test_no_small_download_during_measurement(self):
        self.needed = [ahead.Need(REPO, ("config.json",), "config.json", None, USERS)]
        self.offer(R3, b"{}", "config.json", main=True)
        api = self.api()
        original = api.model_info
        def start(*args, **kwargs):
            self.timing.write_text("measuring")
            return original(*args, **kwargs)
        api.model_info = start
        api.hf_hub_download = mock.Mock(wraps=api.hf_hub_download)
        with mock.patch.object(self, "api", return_value=api), mock.patch.object(
                ahead, "deadline", return_value=time.time() + 0.25):
            self.fire("--until", "17:30")
        api.hf_hub_download.assert_not_called()

    def test_metadata_timeout_and_release(self):
        api = self.api()
        original = api.model_info
        def slow(*args, **kwargs):
            time.sleep(HANGS_S)
            return original(*args, **kwargs)
        api.model_info = slow
        start = time.time()
        with mock.patch.object(self, "api", return_value=api), mock.patch.object(
                ahead, "deadline", return_value=start + 0.2):
            self.assertEqual(self.fire("--until", "17:30")[0], ahead.BUSY)
        self.assertLess(time.time() - start, HANGS_S)
        self.assertEqual(self.fire()[0], ahead.OK)

    def test_retry_sleep_cannot_outlast_window(self):
        self.offer(R1, NEW)
        start = time.time()
        with mock.patch.object(ahead, "deadline", return_value=start + 0.3), mock.patch.object(ahead, "RETRY_S", HANGS_S):
            self.fire("--until", "17:30")
        self.assertLess(time.time() - start, HANGS_S)

    def test_hung_child_without_until(self):
        with mock.patch.object(ahead.prefetch_models, "GRACE", 0.1), mock.patch.dict(
                os.environ, {"FAKE_SECONDS": "1.5"}):
            self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertIsNone(mf.find(REPO, NAME).path)

    def test_missing_and_partial_failures_keep_a_nonzero_exit(self):
        self.siblings[REPO] = {}
        self.offer(R1, NEW)
        self.fire()
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertEqual(len(self.asked()), 3)

    def test_bad_size_revision_and_path(self):
        for key, value in (("bytes", -1), ("revision", "main"), ("file", "../outside")):
            data = json.loads(self.record.read_text())
            data["files"][0][key] = value
            self.record.write_text(json.dumps(data))
            self.assertTrue(ahead.record_faults(self.record))

    def test_lock_against_another_process(self):
        self.logs.mkdir()
        lock = str(self.logs / ".job.lock.model-files")
        script = ("import fcntl,sys; f=open(sys.argv[1],'a+'); fcntl.flock(f,fcntl.LOCK_EX); "
                  "print('locked',flush=True); sys.stdin.read()")
        with subprocess.Popen([sys.executable, "-c", script, lock], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
            try:
                self.assertEqual(p.stdout.readline(), b"locked\n")
                self.assertEqual(self.fire()[0], ahead.BUSY)
                self.assertFalse(self.asked())
            finally:
                p.stdin.close()
        self.assertEqual(self.fire()[0], ahead.OK)


    def test_incomplete_numbered_weights(self):
        pattern = ahead.prefetch_models.MLX_PATTERNS
        self.needed = [ahead.Need(REPO, pattern, "config.json", None, USERS)]
        self.measure(b"{}", name="config.json")
        self.measure(b"x", name="model-00001-of-00002.safetensors")
        self.assertEqual(ahead.files_of(self.needed)[1], self.needed)

    def test_missing_onnx_weights(self):
        self.needed = [ahead.Need(REPO, ("x/*",), "x/genai_config.json", R1, USERS)]
        self.measure(b"{}", name="x/genai_config.json")
        self.assertEqual(ahead.files_of(self.needed)[1], self.needed)

    def test_missing_split_gguf(self):
        name = "model-00001-of-00002.gguf"
        self.needed = [ahead.Need(REPO, ("model-*.gguf",), name, None, USERS)]
        self.measure(b"x", name=name)
        self.assertEqual(ahead.files_of(self.needed)[1], self.needed)

    def test_edited_snapshot_during_comparison(self):
        entry = self.put(R1, OLD)
        api = self.api()
        original = api.model_info
        def edit(*args, **kwargs):
            entry.write_bytes(b"x" * len(OLD))
            return original(*args, **kwargs)
        api.model_info = edit
        with mock.patch.object(self, "api", return_value=api):
            self.assertEqual(self.fire()[0], ahead.PERSON)

    def test_recheck_space_during_download(self):
        def available(path):
            return types.SimpleNamespace(free=1 if self.asked() else 1000)
        with mock.patch.dict(os.environ, {"FAKE_SECONDS": str(HANGS_S)}), mock.patch.object(
                ahead.shutil, "disk_usage", side_effect=available):
            self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertEqual(ahead.load_state()["tries"], {})
        self.assertIsNone(mf.find(REPO, NAME).path)

    def test_no_fetch_after_todays_stop(self):
        self.assertEqual(self.fire("--until", "00:00")[0], ahead.BUSY)
        self.assertFalse(self.asked())

    def test_no_silent_git_change_when_missing_locally(self):
        self.needed = [ahead.Need(REPO, ("config.json",), "config.json", None, USERS)]
        self.measure(b'{"v":1}', name="config.json")
        self.offer(R1, b'{"v":1}', "config.json")
        self.offer(R3, b'{"v":2}', "config.json", main=True)
        self.assertIn("changed on the Hub", self.fire()[1])

    def test_private_stage_with_production_child(self):
        package = self.top / "huggingface_hub.py"
        package.write_text("""import os, time
from pathlib import Path
def hf_hub_download(repo, name, revision, cache_dir, force_download):
    assert cache_dir == os.environ["HF_HUB_CACHE"]
    stage = Path(cache_dir)
    (stage / 'partial').write_bytes(b'partial')
    dest = stage / ('models--' + repo.replace('/', '--')) / 'snapshots' / revision / name
    dest.parent.mkdir(parents=True)
    dest.write_bytes((Path(os.environ['FAKE_HUB']) / repo.replace('/', '__') / revision / name).read_bytes())
    return dest
""")
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(self.top)}), mock.patch.object(ahead, "CHILD", REAL_CHILD):
            self.assertEqual(self.fire()[0], ahead.OK)
        self.assertFalse((self.hub / "partial").exists())
        self.assertEqual(Path(mf.find(REPO, NAME).path).read_bytes(), OLD)


    def gone(self):
        """Whether the process of the download that began has ended."""
        try:
            os.kill(int((self.far / "started").read_text()), 0)
        except ProcessLookupError:
            return True
        return False

    def test_termination_reaps_download_and_releases_lock(self):
        module = self.top / "huggingface_hub.py"
        module.write_text("""import os, time
from pathlib import Path
os.getppid = lambda: int(os.environ["BENCH_DOWNLOAD_PARENT"])      # it never sees by itself that nobody waits for it
def hf_hub_download(*a, **k):
    far = Path(os.environ["FAKE_HUB"])
    (far / "begins").write_text(str(os.getpid()))
    (far / "begins").rename(far / "started")
    time.sleep(60)
    (far / "escaped").touch()
    raise OSError()
""")
        script = """from test_model_files_ahead import *
case = Safety()
case.setUp()
try:
    ahead.CHILD = REAL_CHILD
    ahead.dj.LOG_DIR = sys.argv[1]
    os.environ['FAKE_HUB'] = sys.argv[2]
    ahead.main(case.args, api=case.api())
finally:
    case.doCleanups()
"""
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(self.top), str(ROOT / "scripts")]))
        with subprocess.Popen([sys.executable, "-c", script, str(self.logs), str(self.far)], env=env,
                              stdout=subprocess.DEVNULL) as p:
            try:
                end = time.monotonic() + 60
                while not (self.far / "started").exists() and time.monotonic() < end and p.poll() is None:
                    time.sleep(0.01)
                self.assertTrue((self.far / "started").exists())
            finally:
                p.terminate()
                p.wait(timeout=60)
        self.assertTrue(self.gone())
        self.assertFalse((self.far / "escaped").exists())
        self.assertEqual(self.fire()[0], ahead.OK)


    def test_killed_parent_does_not_leave_a_download_running(self):
        module = self.top / "huggingface_hub.py"
        module.write_text("""import os, time
from pathlib import Path
def hf_hub_download(*a, **k):
    far = Path(os.environ["FAKE_HUB"])
    (far / "begins").write_text(str(os.getpid()))
    (far / "begins").rename(far / "started")
    time.sleep(60)
    (far / "escaped").touch()
    raise OSError()
""")
        script = """from test_model_files_ahead import *
case = Safety()
case.setUp()
ahead.CHILD = REAL_CHILD
ahead.dj.LOG_DIR = sys.argv[1]
os.environ["FAKE_HUB"] = sys.argv[2]
ahead.main(case.args, api=case.api())
"""
        env = dict(os.environ, TMPDIR=str(self.top), PYTHONPATH=os.pathsep.join([str(self.top), str(ROOT / "scripts")]))
        with subprocess.Popen([sys.executable, "-c", script, str(self.logs), str(self.far)], env=env,
                              stdout=subprocess.DEVNULL) as p:
            try:
                end = time.monotonic() + 60
                while not (self.far / "started").exists() and time.monotonic() < end and p.poll() is None:
                    time.sleep(0.01)
                self.assertTrue((self.far / "started").exists())
            finally:
                p.kill()
                p.wait(timeout=60)
        end = time.monotonic() + 60
        while not self.gone() and time.monotonic() < end:       # the download sees by itself that nobody waits for it
            time.sleep(0.01)
        self.assertFalse((self.far / "escaped").exists())
        self.assertFalse(list(self.top.rglob(".ahead-*")))
        self.assertEqual(self.fire()[0], ahead.OK)

    def test_complete_bytes_in_a_partial_destination_are_not_a_hit(self):
        self.put(R1, OLD, blob=self.repo() / "blobs" / (sha(OLD) + ".incomplete"))
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertNotEqual(mf.find(REPO, NAME).link, str(self.repo() / "snapshots" / R1 / NAME))

    def test_inventory_does_not_read_weights_while_measuring(self):
        self.put(R1, OLD, blob=self.repo() / "blobs" / "unknown")
        self.timing.write_text("measuring")
        with mock.patch.object(mf, "sha256_of", wraps=mf.sha256_of) as read, mock.patch.object(
                ahead, "deadline", return_value=time.time() + 0.1):
            self.fire("--until", "17:30")
        read.assert_not_called()

    def test_dry_run_does_not_claim_unverified_content(self):
        self.put(R1, b"x" * len(OLD), blob=self.repo() / "blobs" / "unknown")
        said = io.StringIO()
        with contextlib.redirect_stdout(said), mock.patch.object(mf, "SMALL", 1):
            self.assertEqual(ahead.main([*self.args, "--dry-run"]), 0)
        self.assertIn(NAME, said.getvalue())

    def test_fetched_file_changed_while_another_downloads(self):
        other = "other.litertlm"
        self.measure(NEW, name=other)
        self.offer(R1, NEW, name=other, main=True)
        self.needed.append(ahead.Need(REPO, (other,), other, None, USERS))
        download = ahead.download
        def fetch(file, *args):
            if file.name == other:
                (self.repo() / "blobs" / sha(OLD)).write_bytes(b"x" * len(OLD))
            return download(file, *args)
        with mock.patch.object(ahead, "download", fetch):
            self.assertEqual(self.fire()[0], ahead.PERSON)

    def test_wrong_git_blob_id_is_not_published(self):
        self.needed = [ahead.Need(REPO, ("config.json",), "config.json", None, USERS)]
        self.measure(b"{}", name="config.json", git_id=git_id(b"xx"))
        self.offer(R1, b"{}", "config.json", main=True)
        self.fire()
        self.assertFalse((self.repo() / "blobs" / git_id(b"xx")).exists())

    def test_changes_to_the_pins_stop_a_stale_plan(self):
        api = self.api()
        original = api.model_info
        def edit(*args, **kwargs):
            self.measure(NEW, revision=R2, since="2026-12-20")
            return original(*args, **kwargs)
        api.model_info = edit
        with mock.patch.object(self, "api", return_value=api):
            self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertFalse(self.asked())


    def test_second_start_does_not_spend_tries_when_state_is_damaged(self):
        self.logs.mkdir()
        (self.logs / "model-files-state.json").write_text("{")
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.assertFalse(self.asked())

    def test_existing_unmounted_repo_without_blobs(self):
        self.hub.mkdir()
        self.repo().symlink_to("/Volumes/no-such-disk/model")
        code, words = self.fire()
        self.assertEqual(code, ahead.PERSON)
        self.assertIn("not mounted", words)
        self.assertFalse(self.asked())

    def test_child_window_shorter_than_a_poll(self):
        start = time.time()
        with mock.patch.multiple(ahead, POLL_S=HANGS_S, deadline=lambda *args: start + 0.3), mock.patch.dict(
                os.environ, {"FAKE_SECONDS": str(HANGS_S)}):
            self.assertEqual(self.fire("--until", "17:30")[0], ahead.BUSY)
        self.assertLess(time.time() - start, HANGS_S)
        self.assertIsNone(mf.find(REPO, NAME).path)

    def test_missing_sha_diagnosed_before_lookup(self):
        data = json.loads(self.record.read_text())
        del data["files"][0]["sha256"]
        self.record.write_text(json.dumps(data))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(ahead.main([*self.args, "check"]), 1)
        self.assertIn("no sha256", text.getvalue())

    def test_repairing_revision_resets_retry_count(self):
        self.offer(R1, NEW)
        self.assertEqual(self.fire()[0], ahead.PERSON)
        self.measure(OLD, revision=R2, since="2026-12-20")
        self.offer(R2, OLD, main=True)
        self.assertIn("fetched 1", self.fire()[1])


class Repository(unittest.TestCase):
    """The lists and the launchd template of this repository."""

    def test_who_is_served(self):
        with open(ahead.dj.SCHEDULE, encoding="utf-8") as fh:
            schedule = json.load(fh)
        ahead.dj.register_devices(schedule)
        keys = ahead.served(schedule)
        self.assertFalse({key for key in keys if schedule["devices"][key]["platform"] == "iphone"})
        self.assertIn("m4max", keys)
        self.assertFalse(any(schedule["devices"][key]["platform"] in ("windows", "linux") for key in keys))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.sep)   # from any folder
        users = {user[0] for need in ahead.needs(schedule) for user in need.users}
        self.assertEqual(users, set(schedule["devices"]))

    def test_standing_and_active_lists_and_helper(self):
        schedule = {"devices": {"phone": {"platform": "android"}}}
        def weekly(s, dev):
            return {dev.get("list", "standing")}
        active = {"devices": {"phone": {"platform": "android", "list": "extra"}}}
        def row(cells, dev):
            opts = {"file": cells, "drafter": "on", "drafter-file": "helper"}
            return [({"runtime": "llama.cpp", "model_id": REPO, "opts": opts}, REPO)]
        with mock.patch.multiple(ahead.dj, weekly_files=weekly, part_rows=row,
                                 standing_or_changed=mock.Mock(return_value=active)):
            self.assertEqual({n.primary for n in ahead.needs(schedule)}, {"standing", "extra", "helper"})

    def test_the_template(self):
        path = ROOT / "ops" / "dashboard-v1" / "com.edge-llm-bench.model-files.plist.template"
        text = path.read_text().replace("__REPO_SH__", "/repo").replace("__REPO__", "/repo")
        self.assertNotIn("__", text.split("-->", 1)[1])
        job = plistlib.loads(text.encode())
        self.assertEqual((job["Label"], job["RunAtLoad"]), ("com.edge-llm-bench.model-files", False))
        command = job["ProgramArguments"][-1]
        script, *flags = command.split("&& ")[-1].split()[1:]
        self.assertEqual(script, "scripts/model_files_ahead.py")
        self.assertRegex(" ".join(flags), r"^--until \d\d:\d\d$")


if __name__ == "__main__":
    unittest.main()
