"""The bench app's storage on the iPhone (iphone_store.py): what is there, what is missing, what may go; fake device tools."""
import dataclasses
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import iphone_store as st
from iphone_store import Drop, Item, Store

GB = 10**9
DEV = {"udid": "FAKE", "app": "x.bench"}


def hub(repo, file="", size=GB, runtime="mlx-swift", cached=""):
    return Item(runtime, repo, size, repo, file, f"{st.STAGED}{runtime}/{repo.replace('/', '__')}/", cached=cached)


A, B, C = hub("o/a"), hub("o/b", "b.gguf", 2 * GB, "llama.cpp"), hub("o/c", "c.litertlm", 3 * GB, "litert-lm", "c.litertlm")
CORE = Item("core-ai", "core-ai/q", GB, bundle="q_gpu")


def store(*items, free=10 * GB, more=()):
    files = {"Documents/results/r.json": 1}
    for i in items:
        if i.bundle:
            files[f"{st.BUNDLES}{i.bundle}/metadata.json"] = 600
            files[f"{st.BUNDLES}{i.bundle}/main.mlirb"] = i.size
        else:
            files[f"{i.folder}blobs/{i.model[-1]}"] = i.size
            files[f"{i.folder}snapshots/1/{i.file or 'model.safetensors'}"] = 76
    files.update(more)
    return Store(files, free)


class Holds(unittest.TestCase):
    def test_a_model_is_there_by_name_by_size_or_staged(self):
        self.assertTrue(all(store(A, B, C, CORE).has(i) for i in (A, B, C, CORE)))
        self.assertEqual(st.lacks(store(A), [A, B, CORE]), [B, CORE])
        blob = Store({f"{B.folder}blobs/x": B.size})                # a listing that names no links
        self.assertTrue(blob.has(B))
        self.assertFalse(Store({f"{B.folder}blobs/x": B.size // 2}).has(B))      # a download that ended half way
        self.assertTrue(Store({f"{B.staged}b.gguf": B.size}).has(B))
        self.assertFalse(Store({f"{st.BUNDLES}q_gpu/main.mlirb": GB}).has(CORE))

    def test_the_caches_of_an_app_that_keeps_its_versions_apart(self):
        apart = f"{st.TMP}litert-v1-20261224.1/"
        mine = {f"{st.TMP}{C.cached}_1_2_cache.bin": 5, f"{apart}{C.cached}_1_2_cache.bin": 7}
        s = store(C, more={**mine, f"{apart}else.bin": 3, f"{st.TMP}deep/er/{C.cached}_1.bin": 2})
        self.assertEqual(s.caches(C), mine)
        self.assertEqual(s.caches(A), {})
        others = dict(st.largest_others(s, [C], n=9))
        self.assertEqual({p: n for p, n in others.items() if p.startswith(st.TMP)}, {apart[:-1]: 3, f"{st.TMP}deep": 2})

    def test_a_bundle_whose_copy_broke_off_is_not_there(self):
        s = store(A, CORE)
        self.assertTrue(s.whole("q_gpu", {"metadata.json": 600, "main.mlirb": GB}))
        for files in ({"metadata.json": 600, "main.mlirb": 3 * GB}, {"metadata.json": 600, "tokenizer/t.json": 3}):
            self.assertFalse(s.whole("q_gpu", files))
        s.cut = frozenset(["q_gpu"])
        self.assertEqual((st.lacks(s, [A, CORE]), st.to_come(s, [A, CORE])), ([CORE], (CORE.size, CORE.size)))

    def test_another_file_of_the_same_repo_is_not_the_model(self):
        other = hub("o/b", "other.gguf", 7 * GB, "llama.cpp")
        self.assertFalse(store(other).has(B))

    def test_what_is_to_come(self):
        files, caches = st.to_come(store(A), [A, B, B, C, C])
        self.assertEqual((files, caches), (B.size + C.size, int(C.size * st.CACHE_RATIO)))
        there = store(A, B, C, more={"tmp/c.litertlm_1_mldrift_weight_cache.bin": 5})
        self.assertEqual(st.to_come(there, [A, B, C]), (0, 0))
        # a Core AI bundle is copied into its cache once more, whether it is there already or not
        self.assertEqual(st.to_come(store(A), [A, CORE, CORE]), (CORE.size, CORE.size))
        self.assertEqual(st.to_come(store(A, CORE), [A, CORE]), (0, CORE.size))

    def test_what_a_run_has_no_room_for(self):
        def out(free, first=(), items=(A, B, C, CORE), there=(CORE,)):
            return st.no_room(store(*there, free=free), list(items), first, 0)
        cached = C.size + int(C.size * st.CACHE_RATIO)
        self.assertEqual(out(CORE.size + A.size + B.size + cached), [])
        self.assertEqual(out(CORE.size + A.size + B.size + cached - 1), [C])       # the cache its engine writes counts
        self.assertEqual(out(CORE.size + A.size), [B, C])                          # the smallest first
        self.assertEqual(out(A.size), [A, B, C])                                   # the caches of what is there count
        self.assertEqual(out(cached, first={C.name}), [A, B])                      # the anchors' come before all of it
        twin = dataclasses.replace(B, runtime="other")
        self.assertEqual(out(B.size, items=(B, twin), there=()), [])               # one file for two rows
        self.assertEqual(out(B.size - 1, items=(B, twin), there=()), [B, twin])

    def test_what_does_not_come_in_time(self):
        def out(spare, first=(), items=(A, B, C, CORE), there=(CORE,), rows=100):
            return st.no_time(store(*there), list(items), first, spare, {i.name: rows for i in items})
        a, b, c = (i.size / st.DOWNLOAD_BPS for i in (A, B, C))
        self.assertEqual(out(a + b + c), [])
        self.assertEqual(out(a + b + c - 1), [C])               # the smallest come first, a row left out gives its time back
        self.assertEqual(out(a + b - 101), [B, C])
        self.assertEqual(out(a - 1 - 200), [A, B, C])           # nothing comes, though the rows left out give back 300 s
        self.assertEqual(out(c - 200, first={C.name}), [A, B])
        self.assertEqual(out(0, there=(A, B, C, CORE)), [])
        twin = dataclasses.replace(B, runtime="other")
        self.assertEqual(out(b, items=(B, twin), there=()), [])     # one file for two rows

    def test_the_neural_engine_rows_by_their_ids(self):
        rows = [Item("core-ai", "core-ai/qwen3-0.6b-ane"), Item("core-ai", "core-ai/qwen3-0.6b-ane-june"),
                Item("core-ai-ane", "core-ai/x"), Item("core-ai", "core-ai/qwen3-4b-gpu"), Item("mlx-swift", "o/x-ane")]
        self.assertEqual([r.neural for r in rows], [True, True, True, False, False])


class WhichFile(unittest.TestCase):
    H1, H2, H3 = "1" * 64, "2" * 64, "3" * 64

    def test_the_blob_s_name_is_the_hash_and_the_snapshot_the_revision(self):
        s = Store({f"{A.folder}blobs/{self.H1}": 7, f"{A.folder}blobs/{'a' * 40}": 3, f"{A.folder}snapshots/r1/model.safetensors": 76,
                   f"{B.folder}blobs/{self.H2}": B.size, f"{B.folder}blobs/{self.H3}": B.size * 2,
                   f"{B.folder}snapshots/r2/b.gguf": 76, f"{B.folder}snapshots/r3/other.gguf": 76})
        self.assertEqual(st.model_files(s, [A, B, C]), {
            A.name: {"revision": "r1", "files": [{"file": None, "bytes": 7, "sha256": self.H1}]},
            B.name: {"revision": "r2", "files": [{"file": "b.gguf", "bytes": B.size, "sha256": self.H2}]}})

    def test_what_is_not_known_is_said_and_never_guessed(self):
        two = Store({f"{B.folder}blobs/{self.H2}": B.size, f"{B.folder}blobs/{self.H3}": B.size,        # two of its size
                     f"{B.folder}snapshots/r2/b.gguf": 76, f"{B.folder}snapshots/r3/b.gguf": 76})
        self.assertEqual(st.model_files(two, [B]), {B.name: {"revision": None, "files": [
            {"file": "b.gguf", "bytes": None, "sha256": None}]}})
        staged = Store({f"{B.staged}b.gguf": 5, f"{B.folder}blobs/{self.H2}": B.size})
        self.assertEqual(st.model_files(staged, [B])[B.name]["files"], [{"file": "b.gguf", "bytes": 5, "sha256": None}])

    def test_a_bundle_has_the_hashes_of_this_host_s_copy_when_it_is_that_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, cache = Path(tmp) / "q_gpu", str(Path(tmp) / "logs" / "hashes.json")
            source.mkdir()
            (source / "metadata.json").write_text("{}")
            self.assertEqual(st.bundle_hashes(source, cache, read=False), {})
            mine = st.bundle_hashes(source, cache)
            self.assertEqual(mine, {"metadata.json": (2, hashlib.sha256(b"{}").hexdigest())})
            self.assertEqual(st.bundle_hashes(source, cache, read=False), mine)
            (source / "metadata.json").write_text("[1]")        # another export under the same name
            self.assertEqual(st.bundle_hashes(source, cache, read=False), {})
            for size, want in ((2, mine["metadata.json"][1]), (3, None)):
                s = Store({f"{st.BUNDLES}q_gpu/metadata.json": size})
                self.assertEqual(st.model_files(s, [CORE], {"q_gpu": mine})[CORE.name]["files"],
                                 [{"file": "metadata.json", "bytes": size, "sha256": want}])


class Fetch(unittest.TestCase):
    def test_what_a_download_that_failed_says(self):
        end = "LAUNCH_TIMING first_line_s=1.0 begin_s=none end_s=9.0\n"
        for out, want in (("YARDSTICK_RUN_OK run=1\n" + end, ""),
                          ("YARDSTICK_RUN_FAIL run=1 error=Model download failed: No space left on device\n" + end, st.FULL),
                          ("Launched\nERROR: the tunnel closed\n\n" + end, "ERROR: the tunnel closed"), (end, "exit 7"), ("", "exit 7")):
            with mock.patch.object(st, "call", return_value=(7, out)):
                self.assertEqual(st.fetch_model(DEV, A, 60), want)


class ModelList(unittest.TestCase):
    """models/extra-catalog.json, from which the app learns the models its build does not name."""
    PATH = st.ROOT / "models/extra-catalog.json"

    def test_the_app_can_read_every_entry(self):
        """One entry without a field the app's decoder needs, or of another type, and it ignores the whole file."""
        swift = (st.ROOT / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift").read_text(encoding="utf-8")
        body = swift[swift.index("public struct ModelInfo"):swift.index("    public init(")]
        fields = dict(re.findall(r"public let (\w+): ([\w\[\]?]+)", body))
        self.assertEqual((len(fields), fields["id"], fields["hfFilePatterns"]), (10, "String", "[String]"), fields)
        kind = {"String": str, "[String]": list, "Double": (int, float), "Bool": bool}
        entries = [(rt, m) for rt, models in json.loads(self.PATH.read_text(encoding="utf-8")).items() if rt[0] != "_" for m in models]
        self.assertGreater(len(entries), 100)
        for rt, m in entries:
            for name, swift_type in fields.items():
                with self.subTest(f"{rt} {m.get('id')} {name}"):
                    if m.get(name) is None:
                        self.assertTrue(swift_type.endswith("?"), "the app needs it")
                    else:
                        self.assertIsInstance(m[name], kind[swift_type.rstrip("?")])

    def test_every_weekly_row_is_in_the_build_or_in_the_list(self):
        swift = (st.ROOT / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift").read_text(encoding="utf-8")
        schedule = json.loads((st.ROOT / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))
        names, only = st.catalog_names(self.PATH), set()
        for part in schedule["devices"]["iphone18pro"]["parts"]:
            for i in st.items_of(part["cells"]):
                if not i.bundle and f'id: "{i.model}"' not in swift:
                    self.assertIn(i.name, names)
                    only.add(part["tag"])
        self.assertEqual(only, {"a", "b1", "b2", "k", "native", "t"})       # the parts that wait when the app does not take the list

    def test_which_file(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("BENCH_EXTRA_CATALOG", None)
            self.assertEqual(st.catalog_file(), self.PATH)
            self.assertEqual(st.catalog_file("models/x.json"), st.ROOT / "models/x.json")
            os.environ["BENCH_EXTRA_CATALOG"] = "/a/b.json"
            self.assertEqual((st.catalog_file(), st.catalog_file("~/c.json")), (Path("/a/b.json"), Path.home() / "c.json"))

    def test_the_copy_is_tried_twice(self):
        for answers, calls, want in (([(0, "")], 1, ""), ([(1, "ERROR 3"), (0, "")], 2, ""), ([(1, "a\n b"), (1, "c\n d")], 2, "c d"),
                                     ([(7, ""), (7, "")], 2, "exit 7")):
            with mock.patch.object(st, "call", side_effect=answers) as call:
                self.assertEqual(st.send_catalog(DEV, self.PATH), want)
            self.assertEqual(call.call_count, calls)
            cmd = call.call_args[0][0]
            self.assertEqual(cmd[-4:], ["--source", str(self.PATH), "--destination", "Documents/models/extra-catalog.json"])
            self.assertEqual(cmd[cmd.index("--domain-identifier") + 1], "x.bench")

    def test_an_id_the_app_does_not_know(self):
        said = {st.error_words(f"YARDSTICK_FATAL model={m} not_in_catalog runtime=mlx-swift\n") for m in ("o/a", "o/b")}
        self.assertEqual(said, {"the app does not know this model: neither its build nor the list it was sent names it"})


class NothingLivesOn(unittest.TestCase):
    """The launch of the app is a child of a child (iphone_store -> iphone_screen.py launch -> xcrun): it has ended before the
    phone goes back, also after the time limit and when this process is told to stop."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.pid_file = os.path.join(self.dir.name, "pid")

    def tool(self, ignores=""):
        """A folder whose xcrun stands for a launch that downloads for a minute."""
        path = os.path.join(self.dir.name, "xcrun")
        Path(path).write_text(f"#!{sys.executable}\nimport os, signal, time\n{ignores}\n"
                              f"open({self.pid_file + '.new'!r}, 'w').write(str(os.getpid()))\n"
                              f"os.replace({self.pid_file + '.new'!r}, {self.pid_file!r})\n"
                              "print('YARDSTICK_BEGIN runtime=x', flush=True)\ntime.sleep(60)\n")
        os.chmod(path, 0o755)
        return dict(os.environ, PATH=self.dir.name + os.pathsep + os.environ["PATH"])

    def launched(self):
        end = time.monotonic() + 30
        while not os.path.exists(self.pid_file):
            self.assertLess(time.monotonic(), end, "the launch never began")
            time.sleep(0.05)
        return int(Path(self.pid_file).read_text())

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(state) and not state.startswith("Z")

    def test_a_download_past_its_time_limit(self):
        for ignores in ("", "signal.signal(signal.SIGTERM, signal.SIG_IGN)"):
            if os.path.exists(self.pid_file):
                os.unlink(self.pid_file)
            with mock.patch.dict(os.environ, self.tool(ignores)), mock.patch.object(st, "END_S", 2):
                self.assertEqual(st.fetch_model(DEV, A, 6), "no answer in 6 s")
            self.assertFalse(self.alive(self.launched()), f"the launch lives on ({ignores or 'a plain one'})")

    def test_a_stop_during_the_download(self):
        code = ("import signal, sys; import iphone_store as st\n"
                "def stop(n, f): raise SystemExit(128 + n)\n"
                "signal.signal(signal.SIGTERM, stop)\n"
                f"st.fetch_model({DEV!r}, st.Item('mlx-swift', 'o/a', 1, 'o/a'), 50)\n")
        p = subprocess.Popen([sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(st.__file__)), env=self.tool())
        launch = self.launched()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(40), 143)
        self.assertFalse(self.alive(launch), "the launch lives on after the job has ended")

    def test_a_kill_during_the_download_leaves_the_phone_taken(self):
        """A job killed hard cannot end its launch: the hold then names the launch's process group (phone_line.job_record), so
        the next program sees that something still runs on the phone. The job is one of its own; the hold is a real file."""
        hold = os.path.join(self.dir.name, ".device_hold")
        code = ("import json, os; import dashboard_job as dj; import iphone_store as st\n"
                f"path = {hold!r}\n"
                "json.dump({'pid': os.getpid(), 'script': 'x', 'padding': ' ' * 300}, open(path, 'w'))\n"
                "st.RUN = dj.phone_tool(dj.PhoneHold(None, path, [path]))\n"
                f"st.fetch_model({DEV!r}, st.Item('mlx-swift', 'o/a', 1, 'o/a'), 50)\n")
        p = subprocess.Popen([sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(st.__file__)), env=self.tool())
        launch = self.launched()
        try:
            p.kill()
            p.wait(10)
            self.assertTrue(self.alive(launch), "this case is about a launch that lives on")
            self.assertIn(os.getpgid(launch), json.loads(Path(hold).read_text())["job"]["groups"])
        finally:
            os.killpg(os.getpgid(launch), signal.SIGKILL)

    def test_under_the_hold_a_tool_answers_as_without_it(self):
        import dashboard_job as dj
        with mock.patch.object(dj, "log"):
            run = dj.phone_tool(dj.PhoneHold(None, None))
            with mock.patch.object(st, "RUN", run):
                self.assertEqual(st.call([sys.executable, "-c", "import sys; print('x', flush=True); print('y', file=sys.stderr); raise SystemExit(7)"]),
                                 (7, "x\ny\n"))
                self.assertEqual(st.call([sys.executable, "-c", "raise SystemExit(124)"]), (124, ""))
                self.assertEqual(st.call([sys.executable, "-c", "import time; time.sleep(60)"], timeout=1), (124, "no answer in 1 s"))
                with mock.patch.dict(os.environ, self.tool()):
                    self.assertEqual(st.fetch_model(DEV, A, 3), "no answer in 3 s")
                self.assertFalse(self.alive(self.launched()), "the launch lives on")

    def test_a_tool_that_ends_by_itself(self):
        self.assertEqual(st.call([sys.executable, "-c", "print('x'); raise SystemExit(7)"]), (7, "x\n"))
        self.assertEqual(st.call(["/no/such/tool"]), (127, "/no/such/tool: No such file or directory"))


class MayGo(unittest.TestCase):
    CACHE = "tmp/c.litertlm_1_mldrift_weight_cache.bin"

    def test_order_and_keep(self):
        old = hub("o/old")
        s = store(A, B, C, old, more={self.CACHE: 4 * GB, st.HUB + "models--who--knows/blobs/1": GB,
                                      st.STAGED + "litert-lm/own__x/x.litertlm": GB})
        drops = st.removable(s, [A], [A, B, C, old], [[B, A], [C]])
        self.assertEqual([d.path for d in drops], [i.folder.rstrip("/") for i in (old, B, C)] + [self.CACHE])
        self.assertNotIn(A.folder.rstrip("/"), [d.path for d in drops])
        kept = st.removable(s, [A, C], [A, B, C, old], [[B, A], [C]])
        self.assertEqual([d.path for d in kept], [i.folder.rstrip("/") for i in (old, B)])

    def test_a_folder_two_models_share_stays_for_the_one_that_is_needed(self):
        twin = hub("o/b", "other.gguf", GB, "llama.cpp")
        self.assertEqual(st.removable(store(B), [twin], [B, twin], [[B]]), [])

    def test_room(self):
        drops = [Drop("a", 2 * GB), Drop("b", 3 * GB), Drop("c", 9 * GB)]
        s = store(free=1 * GB)
        self.assertEqual(st.room_for(s, GB, drops), [])
        self.assertEqual(st.room_for(s, 5 * GB, drops), drops[:2])
        self.assertIsNone(st.room_for(s, 99 * GB, drops))

    def test_only_caches_and_downloads_are_deleted(self):
        with mock.patch.object(st, "call", return_value=(0, "")) as call:
            for path in ("Documents/models/x", st.HUB, "tmp/", "tmp/../Documents/x", "Library/Preferences/p", "Documents"):
                self.assertIn("not the bench's to delete", st.remove(DEV, Drop(path, 1)))
            call.assert_not_called()
            self.assertEqual(st.remove(DEV, Drop(A.folder.rstrip("/"), 1)), "")
            self.assertEqual(st.remove(DEV, Drop(self.CACHE, 1)), "")
            self.assertEqual(call.call_count, 2)

    def test_the_largest_other_folders(self):
        s = store(A, more={st.HUB + "models--who--knows/blobs/1": 4 * GB, "Documents/other/x/y": 5 * GB})
        self.assertEqual(st.largest_others(s, [A])[:2], [("Documents/other", 5 * GB),
                                                         (st.HUB + "models--who--knows", 4 * GB)])


class Phone(unittest.TestCase):
    def listing(self, fails, files=None):
        """A device tool whose first `fails` listings end with an error."""
        left = [fails]

        def call(cmd, timeout=0):
            if left[0]:
                left[0] -= 1
                return 1, "ERROR: CoreDeviceError error 3"
            entries = [{"relativePath": p, "resources": {"isDirectory": n is None or p.endswith("/")}, "metadata": {"size": n}}
                       for p, n in (files or {"Documents/": 0, "Documents/a": 5, "tmp/b": 6}).items()]
            Path(cmd[cmd.index("-j") + 1]).write_text(json.dumps({"result": {"files": entries}}))
            return 0, ""
        return mock.patch.object(st, "call", call)

    def test_download_leftovers(self):
        good = "tmp/CFNetworkDownload_X0y.tmp"
        other = ("tmp/CFNetworkDownload_x.tmp/file", "Documents/CFNetworkDownload_x.tmp", "tmp/CFNetworkDownload_.txt",
                 "tmp/CFNetworkDownload_.tmp", "tmp/CFNetworkDownload_x_.tmp", "tmp/CFNetworkDownload_é.tmp",
                 "tmp/CFNetworkDownload_x.tmp.bak", "tmp/sub/CFNetworkDownload_x.tmp", "tmp/CFNetworkDownload_x.tmp/")
        with self.listing(0, {good: GB, "tmp/CFNetworkDownload_dir.tmp": None, **dict.fromkeys(other, 3)}):
            self.assertEqual(st.leftovers(Store(st.read_files(DEV))), [Drop(good, GB)])

    def test_a_listing_that_fails_once_is_read_again(self):
        with self.listing(1):
            self.assertEqual(st.read_files(DEV), {"Documents/a": 5, "tmp/b": 6})
        with self.listing(2), self.assertRaisesRegex(st.Unread, "CoreDeviceError error 3"):
            st.read_files(DEV)

    def test_a_listing_that_is_not_the_container_is_not_read(self):
        with self.listing(0, {"results/a": 5}), self.assertRaisesRegex(st.Unread, "names no Documents folder"):
            st.read_files(DEV)

    def test_free_space(self):
        text = '{\n    "AmountDataAvailable": 31900000000,\n    "TotalDataAvailable": 90000000000\n}\n'
        for answer, want in (((0, text), 31900000000), ((1, text), None), ((0, "{}"), None), ((124, "no answer"), None)):
            with mock.patch.object(st, "call", return_value=answer):
                self.assertEqual(st.read_free(DEV), want)

    def test_bundle_of_this_host(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "tokenizer"))
            for name, size in (("metadata.json", 600), ("main.mlirb", 1000), ("tokenizer/t.json", 3)):
                Path(d, name).write_bytes(b"x" * size)
            part = Store({f"{st.BUNDLES}q_gpu/metadata.json": 600, f"{st.BUNDLES}q_gpu/main.mlirb": 500})
            self.assertEqual(st.bundle_lacks(part, CORE, d), ["tokenizer/t.json"])
            self.assertEqual(sorted(st.bundle_lacks(part, CORE, d, sent=True)), ["main.mlirb", "tokenizer/t.json"])

    def test_a_bundle_that_holds_a_link_is_not_sent(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(st, "call", return_value=(0, "")) as call:
            bundle = Path(d, "q_gpu")
            (bundle / "delegates").mkdir(parents=True)
            Path(d, "far.bin").write_bytes(b"x" * 1000)
            for name in ("metadata.json", "main.mlirb"):
                (bundle / name).write_bytes(b"x")
            self.assertEqual(st.send_bundle(DEV, CORE, bundle, 9), "")
            self.assertEqual(call.call_count, 1)
            for target in ("far.bin", "gone.bin"):      # also a link whose file is away
                link = bundle / "delegates" / "resources.bin"
                link.symlink_to(Path(d, target))
                self.assertEqual(st.send_bundle(DEV, CORE, bundle, 9),
                                 "1 of its entries on this host are links, not files, the first delegates/resources.bin")
                link.unlink()
            self.assertEqual(call.call_count, 1)


class Rows(unittest.TestCase):
    def test_every_weekly_row_of_the_iphone_is_known(self):
        schedule = json.loads((st.ROOT / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))
        files = [schedule["anchors"], *(p["cells"] for p in schedule["devices"]["iphone18pro"]["parts"])]
        items = [i for f in files for i in st.items_of(f)]
        self.assertGreater(len(items), 30)
        self.assertEqual([i.name for i in items if not (i.repo or i.bundle)], [])
        self.assertEqual([i.name for i in items if not i.size], [])

    def test_a_file_that_nobody_has_measured_has_its_size_from_the_list_of_files(self):
        """A file of the extra catalog can be in a list before its first measurement, and the catalog need not say how large it is."""
        real = st.prefetch_models.resolve_rows

        def of_no_size(*a):
            rows = real(*a)
            for row in rows:
                row.estimate = None
            return rows
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(st, "known_sizes", return_value={}), mock.patch.object(st.prefetch_models, "resolve_rows", of_no_size):
            cells = Path(tmp) / "new.cells"
            cells.write_text("ios litert-lm litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int4_gpu_ekv2048 native-benchmark-1024x256 runs=4\n", encoding="utf-8")
            self.assertEqual([i.size for i in st.items_of(cells)], [989282304])


if __name__ == "__main__":
    unittest.main()
